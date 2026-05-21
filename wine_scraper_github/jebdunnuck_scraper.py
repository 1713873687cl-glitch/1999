"""
JebDunnuck 文章抓取模块
支持：
- 按日期范围自动扫描首页文章
- 抓取单篇文章正文（含图片）
"""

import asyncio
import logging
import os
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page, extract_article_content

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class JebDunnuckArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class JebDunnuckArticlesByDateRequest(BaseModel):
    """按日期范围抓取所有匹配文章"""
    days_back: int = 1
    timeout: int = 60


# ─── 登录凭证 ─────────────────────────────────────────────────────

JD_SITE_CREDENTIALS = {
    "login_url": "https://jebdunnuck.com/login",
    "email": os.environ.get("JD_EMAIL", ""),
    "password": os.environ.get("JD_PASSWORD", ""),
}


# ─── 登录 ─────────────────────────────────────────────────────────

async def ensure_jd_login(page) -> bool:
    """
    检查并确保 JebDunnuck 登录状态。
    WooCommerce 登录: /my-account/
    """
    creds = JD_SITE_CREDENTIALS
    email = creds["email"]
    password = creds["password"]

    if not email or not password:
        logger.warning("[JD登录] 未配置账号密码，跳过登录")
        return False

    try:
        # 先检查当前是否已登录
        await page.goto("https://jebdunnuck.com/my-account/", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        # 关 cookie 弹窗
        try:
            all_btns = await page.query_selector_all("button")
            for b in all_btns:
                t = await b.inner_text()
                if "Accept" in t or "Cookie" in t:
                    await b.click()
                    logger.info("[JD登录] 已关闭 cookie 弹窗")
                    break
        except Exception:
            pass
        await asyncio.sleep(2)

        # 检查是否已登录 - 登录框存在说明未登录
        login_form = await page.query_selector(".woocommerce-form-login")
        if not login_form:
            logger.info("[JD登录] 已是登录状态（无登录框）")
            return True

        logger.info("[JD登录] 未登录，开始自动登录...")
        await page.fill("#username", email)
        await asyncio.sleep(0.5)
        await page.locator("#password").click(click_count=3)
        await page.fill("#password", password)
        await asyncio.sleep(1)
        logger.info(f"[JD登录] username={email}, password chars={len(password)}")
        await page.click(".woocommerce-form-login__submit")
        await asyncio.sleep(8)

        # 验证登录结果 - 检查登录框是否消失
        login_form_after = await page.query_selector(".woocommerce-form-login")
        if login_form_after:
            logger.warning("[JD登录] 登录框仍存在，登录可能失败")
            return False

        logger.info("[JD登录] 登录成功")
        return True

    except Exception as e:
        logger.error(f"[JD登录] 登录过程出错: {e}")
        return False


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_jd_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 JebDunnuck 文章日期字符串，返回 datetime。
    """
    date_str = date_str.strip()
    if "T" in date_str or "Z" in date_str:
        try:
            if "Z" in date_str:
                date_str = date_str.replace("Z", "+00:00")
            dt = datetime.fromisoformat(date_str.replace("+00:00", ""))
            return dt
        except ValueError:
            pass

    date_str_clean = date_str.replace('\n', ' ').strip()
    month_year_match = re.search(r'([A-Za-z]+),?\s*(\d{4})', date_str_clean)
    if month_year_match:
        try:
            month_str, year_str = month_year_match.groups()
            month_str = month_str.strip()
            year = int(year_str)
            for fmt in ["%B", "%b"]:
                try:
                    dt = datetime.strptime(month_str, fmt)
                    dt = dt.replace(year=year)
                    return dt
                except ValueError:
                    continue
        except Exception:
            pass

    for fmt in (
        "%A, %b %d, %Y",
        "%B %d, %Y",
        "%b %d, %Y",
        "%d %B %Y",
        "%d %b %Y",
        "%B %d",
        "%b %d",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(date_str, fmt)
            if dt.year == 1900:
                dt = dt.replace(year=year_hint)
            return dt
        except ValueError:
            pass
    return None


# ─── 首页文章扫描 ─────────────────────────────────────────────────

async def scan_jd_homepage(page) -> list[dict]:
    """
    扫描 JebDunnuck 首页，收集所有文章链接。
    首页卡片不显示日期，日期需进文章页提取。
    """
    await page.goto("https://jebdunnuck.com", wait_until="networkidle", timeout=45000)
    await asyncio.sleep(5)

    # 关 cookie 弹窗
    try:
        all_btns = await page.query_selector_all("button")
        for b in all_btns:
            t = await b.inner_text()
            if "Accept" in t or "Cookie" in t:
                await b.click()
                break
        await asyncio.sleep(2)
    except Exception:
        pass

    # 用 JS 从首页卡片提取所有文章链接
    articles_data = await page.evaluate("""
        () => {
            const seen = new Set();
            const results = [];
            // 匹配首页各种卡片里的文章链接：.card-title a, .card-content a, .card-image a
            const selectors = [
                '.card-title a[href*="/20"]',
                '.card-content h2 a[href*="/20"]',
                '.card-content h4 a[href*="/20"]',
                '.card-content h6 a[href*="/20"]',
                'a[href*="/2026/"]',
                'a[href*="/2025/"]',
            ];
            for (const sel of selectors) {
                const links = document.querySelectorAll(sel);
                for (const a of links) {
                    const href = a.href;
                    if (!href || !href.includes('jebdunnuck.com')) continue;
                    // 过滤非文章链接（tag、category、wine 页面）
                    if (href.includes('/tag/') || href.includes('/category/') || href.includes('/wines/')) continue;
                    // 规范化去重
                    const norm = href.split('?')[0].replace(/\\/$/, '');
                    if (seen.has(norm)) continue;
                    seen.add(norm);
                    const title = a.innerText.trim().slice(0, 200);
                    if (!title) continue;
                    // 从 URL 提取年月：/YYYY/MM/ 或 /YYYY/MM/DD/
                    let yearMonth = '';
                    const m = href.match(/\\/(\\d{4})\\/(\\d{2})\\//);
                    if (m) yearMonth = m[1] + '-' + m[2];
                    results.push({ href: norm, title, yearMonth });
                }
                if (results.length >= 5) break;  // 找到一个选择器有结果就够
            }
            return results;
        }
    """)

    logger.info(f"[JD扫描] 首页提取到 {len(articles_data)} 篇文章链接")
    for a in articles_data:
        logger.info(f"[JD扫描]   {a['title'][:50]} | {a['yearMonth']}")
    return articles_data


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_jd_article(page, url: str) -> dict:
    """
    抓取单篇 JebDunnuck 文章正文（含日期提取）。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(6)

        # 提取文章发布日期（meta 或 time 标签）
        pub_date = await page.evaluate("""
            () => {
                const meta = document.querySelector('meta[property="article:published_time"]');
                if (meta) return meta.getAttribute('content') || '';
                const time = document.querySelector('time[datetime]');
                if (time) return time.getAttribute('datetime') || '';
                // fallback: 找包含日期的文本节点
                const dateEl = document.querySelector('[class*="date"], [class*="posted"], [class*="published"], .entry-meta');
                if (dateEl) {
                    const t = dateEl.innerText.trim();
                    const m = t.match(/(\\d{4})[\\/-](\\d{1,2})[\\/-](\\d{1,2})/);
                    if (m) return m[1] + '-' + m[2].padStart(2,'0') + '-' + m[3].padStart(2,'0');
                }
                return '';
            }
        """)

        # 精准 paywall 检测
        paywall = await page.evaluate("""
            () => {
                const wallSelectors = [
                    '.paywall-overlay', '.paywall-js', '[class*="paywall"]',
                    '.subscribe-overlay', '.subscribe-wall',
                    '.premium-overlay', '.premium-wall',
                    '.members-only', '#paywall', '#subscribe-wall',
                ];
                for (const sel of wallSelectors) {
                    const el = document.querySelector(sel);
                    if (el && el.offsetParent !== null) return true;
                }
                if (document.body.classList.contains('paywall-js')) return true;
                const article = document.querySelector('article, [class*="post-content"], [class*="entry-content"], [class*="article-body"]');
                if (!article) return false;
                const text = article.innerText.toLowerCase();
                if (text.includes('subscribe') && text.includes('to continue reading')) return true;
                if (text.includes('sign in') && text.includes('to continue')) return true;
                if (text.includes('members only')) return true;
                if (text.includes('this article is reserved for subscribers')) return true;
                return false;
            }
        """)

        if paywall:
            logger.info(f"[JD文章] 检测到 paywall，跳过: {url}")
            return {"url": url, "title": await page.title(), "published_at": pub_date or None, "skipped": True, "reason": "paywall", "content": ""}

        article_sel = None
        for sel in ["article", "[class*=post-content]", "[class*=entry-content]", "[class*=article-body]", "main", "[class*=content]", "[class*=prose]"]:
            el = await page.query_selector(sel)
            if el:
                text = await el.inner_text()
                if len(text) > 200:
                    article_sel = sel
                    break

        if not article_sel:
            logger.warning(f"[JD文章] 找不到正文容器: {url}")
            return {"url": url, "title": await page.title(), "published_at": pub_date or None, "skipped": True, "reason": "no_content", "content": ""}

        content = await extract_article_content(page, article_sel)
        if not content:
            logger.warning(f"[JD文章] 正文为空: {url}")
            return {"url": url, "title": await page.title(), "published_at": pub_date or None, "skipped": True, "reason": "empty_content", "content": ""}

        return {
            "url": url,
            "title": await page.title(),
            "content": content,
            "published_at": pub_date or None,
            "paywall": False,
        }
    except Exception as e:
        logger.warning(f"[JD文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_jebdunnuck_article(req: JebDunnuckArticleRequest) -> dict:
    """
    抓取单篇 JebDunnuck 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_jd_login(page)
        result = await scrape_jd_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("JD 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_jebdunnuck_articles_by_date(req: JebDunnuckArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内所有 JebDunnuck 文章。
    首页卡片无日期 → 先进文章页提取日期 → 日期匹配 → 提取正文。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_jd_login(page)

        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))
        # 同时收集目标月份用于 URL 粗筛
        target_months = set()
        for d in target_dates:
            target_months.add((d.year, d.month))

        logger.info(f"[JD批量] 目标日期: {len(target_dates)} 天, 目标月份: {target_months}")

        # 扫描首页获取所有文章链接
        candidates = await scan_jd_homepage(page)
        logger.info(f"[JD批量] 首页收集到 {len(candidates)} 篇候选文章")

        if not candidates:
            return {"success": True, "count": 0, "articles": [], "message": "首页未找到文章链接"}

        # 先按 URL 中的年月粗筛
        filtered = []
        for c in candidates:
            ym = c.get("yearMonth", "")
            if ym:
                parts = ym.split("-")
                if len(parts) == 2:
                    y, m = int(parts[0]), int(parts[1])
                    if (y, m) in target_months:
                        filtered.append(c)
                        continue
            # 没有年月信息的也保留，进文章页再判
            filtered.append(c)

        logger.info(f"[JD批量] 年月粗筛后: {len(filtered)} 篇")

        # 逐篇访问文章页，提取日期和正文
        results = []
        for art in filtered:
            try:
                result = await scrape_jd_article(page, art["href"])
                result["title"] = art.get("title") or result.get("title", "")

                if result.get("skipped"):
                    results.append(result)
                    logger.info(f"[JD批量] 跳过: {art['title'][:40]} reason={result.get('reason')}")
                    await asyncio.sleep(1)
                    continue

                # 检查日期是否在目标范围内
                pub_str = result.get("published_at", "")
                pub_date = None
                if pub_str:
                    try:
                        # 处理 ISO 格式
                        pub_str_clean = pub_str.replace("Z", "+00:00").split("T")[0]
                        pub_date = datetime.strptime(pub_str_clean, "%Y-%m-%d").date()
                    except ValueError:
                        pass

                if not pub_date:
                    # 从文章标题或 URL 提取日期兜底
                    url_date = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", art["href"])
                    if url_date:
                        pub_date = datetime(int(url_date.group(1)), int(url_date.group(2)), int(url_date.group(3))).date()
                        logger.info(f"[JD批量] 从URL提取日期: {pub_date}")
                    else:
                        logger.info(f"[JD批量] 无法确定日期，跳过: {art['title'][:40]}")
                        results.append({**result, "date": "", "skipped": True, "reason": "no_date"})
                        await asyncio.sleep(1)
                        continue

                logger.info(f"[JD批量] 文章日期: {pub_date} 目标: {target_dates}")

                if pub_date in target_dates:
                    results.append({**result, "date": pub_date.strftime("%Y-%m-%d")})
                    logger.info(f"[JD批量] ✓ 匹配: {art['title'][:50]} | {pub_date}")
                else:
                    logger.info(f"[JD批量] ✗ 日期不匹配: {pub_date}")
                    results.append({**result, "date": pub_date.strftime("%Y-%m-%d"), "skipped": True, "reason": "date_mismatch"})

                await asyncio.sleep(2)

            except Exception as e:
                logger.info(f"[JD批量] 处理失败: {art.get('href', '')[:60]} - {e}")
                continue

        # 只返回成功抓取的文章
        articles_out = [r for r in results if not r.get("skipped")]
        return {
            "success": True,
            "count": len(articles_out),
            "articles": articles_out,
        }

    except Exception as e:
        logger.exception("JD 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
