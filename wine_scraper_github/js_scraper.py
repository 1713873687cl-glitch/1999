"""
James Suckling 文章抓取模块
支持：
- 按日期范围自动扫描首页文章
- 抓取单篇文章正文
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

class JsArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class JsArticlesByDateRequest(BaseModel):
    """按日期范围抓取所有匹配文章"""
    days_back: int = 1  # 默认抓取昨天(today-1)的文章
    timeout: int = 60


# ─── 登录凭证 ─────────────────────────────────────────────────────

JS_SITE_CREDENTIALS = {
    "login_url": "https://www.jamessuckling.com/login",
    "email": os.environ.get("JS_EMAIL", ""),
    "password": os.environ.get("JS_PASSWORD", ""),
}


# ─── 登录 ─────────────────────────────────────────────────────────

async def ensure_js_login(page) -> bool:
    """
    检查并确保 James Suckling 登录状态。
    """
    creds = JS_SITE_CREDENTIALS
    email = creds["email"]
    password = creds["password"]

    if not email or not password:
        logger.warning("[JS登录] 未配置账号密码，跳过登录")
        return False

    try:
        await page.goto("https://www.jamessuckling.com", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        # 关 cookie 弹窗
        try:
            all_btns = await page.query_selector_all("button")
            for b in all_btns:
                t = await b.inner_text()
                if "Accept" in t:
                    await b.click()
                    logger.info("[JS登录] 已关闭 cookie 弹窗")
                    break
        except Exception:
            pass
        await asyncio.sleep(2)

        # 检查是否已登录（找 Sign In 按钮）
        signin_btn = None
        all_buttons = await page.query_selector_all("button")
        for b in all_buttons:
            t = await b.inner_text()
            if "Sign In" in t:
                signin_btn = b
                break

        if not signin_btn:
            logger.info("[JS登录] 已是登录状态，无需重新登录")
            return True

        logger.info("[JS登录] 检测到未登录，开始自动登录...")
        await signin_btn.click()
        await asyncio.sleep(3)

        # 输入用户名密码
        await page.fill("#sign-username", email)
        await page.fill("#sign-password", password)
        await page.click("#sign-password")
        await page.keyboard.press("Enter")
        logger.info("[JS登录] 登录已提交，等待...")
        await asyncio.sleep(8)

        # 验证登录结果
        all_btns_after = await page.query_selector_all("button")
        for b in all_btns_after:
            t = await b.inner_text()
            if "Sign In" in t:
                logger.warning("[JS登录] Sign In 按钮仍存在，登录可能未成功")
                return False
        logger.info("[JS登录] 登录成功")
        return True

    except Exception as e:
        logger.error(f"[JS登录] 登录过程出错: {e}")
        return False


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_js_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 JS 文章日期字符串，返回 datetime。
    支持格式如：Jan 15, 2025 / Wednesday, Apr 01, 2026 / July, 2025 / 2026-04-06T12:00:00Z
    """
    date_str = date_str.strip()
    # 处理 ISO 格式 datetime 属性
    if "T" in date_str or "Z" in date_str:
        try:
            if "Z" in date_str:
                date_str = date_str.replace("Z", "+00:00")
            dt = datetime.fromisoformat(date_str.replace("+00:00", ""))
            return dt
        except ValueError:
            pass
    # 从多行动态中提取日期 (如 "Title\n\nMonth, Year")
    date_str_clean = date_str.replace('\n', ' ').strip()
    # 处理 "Month, Year" 格式 (如 "July, 2025" 或 "April, 2025")
    month_year_match = re.search(r'([A-Za-z]+),?\s*(\d{4})', date_str_clean)
    if month_year_match:
        try:
            month_str, year_str = month_year_match.groups()
            month_str = month_str.strip()
            year = int(year_str)
            # 尝试解析月份
            for fmt in ["%B", "%b"]:
                try:
                    dt = datetime.strptime(month_str, fmt)
                    dt = dt.replace(year=year)
                    return dt
                except ValueError:
                    continue
        except Exception:
            pass
    # 处理 "Wednesday, Apr 01, 2026" 格式
    for fmt in (
        "%A, %b %d, %Y",  # Wednesday, Apr 01, 2026
        "%B %d, %Y",       # January 15, 2025
        "%b %d, %Y",       # Jan 15, 2025
        "%d %B %Y",        # 15 January 2025
        "%d %b %Y",        # 15 Jan 2025
        "%B %d",           # January 15
        "%b %d",           # Jan 15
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

async def scan_js_homepage(page, target_dates: list[datetime]) -> list[dict]:
    """
    扫描 James Suckling 首页，只获取当天的文章。
    不滚动历史，只看首页当前展示的文章。
    如果第一篇文章日期就超过目标日期，说明没有新文章，停止扫描。
    """
    await page.goto("https://www.jamessuckling.com", wait_until="networkidle", timeout=45000)
    await asyncio.sleep(5)

    # 关 cookie 弹窗
    try:
        all_btns = await page.query_selector_all("button")
        for b in all_btns:
            t = await b.inner_text()
            if "Accept" in t:
                await b.click()
                break
        await asyncio.sleep(2)
    except Exception:
        pass

    year_hint = datetime.now().year
    results = []
    seen_urls = set()

    # 收集首页所有文章链接（不做日期过滤，因为首页可能不显示日期）
    article_selectors = [
        "a[href*='/wine-tasting-reports/']",
        "a[href*='/wine-reviews/']",
    ]

    links = []
    for sel in article_selectors:
        try:
            all_links = await page.query_selector_all(sel)
            logger.info(f"[JS扫描] 选择器 {sel} 找到 {len(all_links)} 个链接")
            if all_links:
                links = all_links
                break
        except Exception as e:
            logger.info(f"[JS扫描] 选择器失败 {sel}: {e}")
            continue

    # 处理每个链接 - 收集所有文章链接和标题
    for link in links:
        try:
            href = await link.get_attribute("href")
            # 排除栏目链接和无效链接
            if not href or href == "/wine-tasting-reports" or href == "/wine-reviews" or href == "#":
                continue
            # 确保是文章链接（路径深度 > 1）
            if "/wine-tasting-reports/" not in href and "/wine-reviews/" not in href:
                continue

            # 获取标题
            title = ""
            for title_sel in ["h2", "h3", "[class*=title]", "[class*=heading]"]:
                try:
                    title_el = await link.query_selector(title_sel)
                    if title_el:
                        title = (await title_el.inner_text()).strip()
                        if title:
                            break
                except Exception:
                    continue
            if not title:
                title = (await link.inner_text()).strip()[:100]

            # 获取日期 - 从链接所在文章卡片中获取
            date_str = ""
            try:
                # 使用 evaluate 直接在浏览器上下文中执行 JavaScript
                result = await page.evaluate("""
                    (linkEl) => {
                        var parent = linkEl;
                        var selectors = ['article', '[class*="card"]', '[class*="post"]', '[class*="item"]'];
                        for (var i = 0; i < selectors.length; i++) {
                            var found = parent.closest(selectors[i]);
                            if (found) { parent = found; break; }
                        }
                        var dateEl = parent.querySelector('p#card-detail, [id="card-detail"], [class*="card-detail"]');
                        if (dateEl) {
                            var text = dateEl.innerText || '';
                            var lines = text.split(/\\n/).filter(function(l) { return l.trim(); });
                            return lines[lines.length - 1] || '';
                        }
                        return '';
                    }
                """, link)
                if result:
                    date_str = result
            except Exception as e:
                logger.info(f"[JS扫描] JS日期获取失败: {e}")

            full_url = href if href.startswith("http") else f"https://www.jamessuckling.com{href}"

            # 规范化 URL 用于去重（去除尾部斜杠、查询参数差异）
            normalized = full_url.split("?")[0].rstrip("/")
            if normalized in seen_urls:
                continue
            seen_urls.add(normalized)

            logger.info(f"[JS扫描] 文章: {title[:40]} | 日期: '{date_str}'")

            # 解析日期
            dt = parse_js_date(date_str, year_hint) if date_str else None
            dt_date = dt.date() if dt else None

            # 如果没有日期，跳过
            if not dt_date:
                continue

            # 日期匹配，加入结果
            if dt_date in target_dates:
                results.append({
                    "url": full_url,
                    "title": title[:200],
                    "date": dt.strftime("%Y-%m-%d"),
                    "content": None,
                })
                logger.info(f"[JS扫描] 匹配: {title[:50]} | {dt_date}")

        except Exception as e:
            logger.info(f"[JS扫描] 解析链接失败: {e}")
            continue

    logger.info(f"[JS扫描] 首页共收集 {len(results)} 篇文章")
    return results


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_js_article(page, url: str) -> dict:
    """
    抓取单篇 JS 文章正文（图文交替格式）。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(8)

        # Check for paywall after login
        body_text = await page.evaluate("document.body.innerText")
        body_lower = body_text.lower()
        paywall = ("subscribe" in body_lower and "premium" in body_lower) or \
                  ("sign in" in body_lower and "read more" in body_lower) or \
                  ("members only" in body_lower) or \
                  ("unlock" in body_lower and "subscribe" in body_lower)
        if paywall:
            logger.info(f"[JS文章] 检测到 paywall，跳过: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "paywall", "content": ""}

        # James Suckling uses .main-content as the primary content area
        article_sel = None
        for sel in [".main-content", ".content-width-68rem", "[class*=article-body]", "[class*=post-content]", "article", "main", "[class*=content]", "[class*=prose]"]:
            el = await page.query_selector(sel)
            if el:
                text = await el.inner_text()
                if len(text) > 200:
                    article_sel = sel
                    break

        if not article_sel:
            logger.warning(f"[JS文章] 找不到正文容器: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "no_content", "content": ""}

        content = await extract_article_content(page, article_sel)
        if not content:
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "empty_content", "content": ""}

        return {
            "url": url,
            "title": await page.title(),
            "content": content,
            "paywall": paywall,
        }
    except Exception as e:
        logger.warning(f"[JS文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_js_article(req: JsArticleRequest) -> dict:
    """
    抓取单篇 James Suckling 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_js_login(page)
        result = await scrape_js_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("JS 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_js_articles_by_date(req: JsArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内所有 James Suckling 文章。
    days_back=1 表示昨天(today-1)，days_back=3 表示前3天内。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_js_login(page)

        # 计算目标日期（只用日期部分，避免时间不匹配）
        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))

        logger.info(f"[JS批量] 开始扫描，目标日期: {target_dates}")

        # 扫描首页获取文章列表（包含日期）
        articles = await scan_js_homepage(page, target_dates)
        logger.info(f"[JS批量] 首页收集到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        # 获取匹配文章的正文（图文交替格式）
        results = []
        for art in articles:
            try:
                await page.goto(art["url"], wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(5)

                # Check paywall
                body_text = await page.evaluate("document.body.innerText")
                body_lower = body_text.lower()
                paywall = ("subscribe" in body_lower and "premium" in body_lower) or \
                          ("sign in" in body_lower and "read more" in body_lower) or \
                          ("members only" in body_lower) or \
                          ("unlock" in body_lower and "subscribe" in body_lower)
                if paywall:
                    logger.info(f"[JS批量] 检测到 paywall，跳过: {art['url']}")
                    results.append({
                        "url": art["url"],
                        "title": art["title"],
                        "date": art["date"],
                        "skipped": True,
                        "reason": "paywall",
                        "content": "",
                    })
                    continue

                article_sel = None
                for sel in [".main-content", ".content-width-68rem", "[class*=article-body]", "[class*=post-content]", "article", "main", "[class*=content]", "[class*=prose]"]:
                    el = await page.query_selector(sel)
                    if el:
                        text = await el.inner_text()
                        if len(text) > 200:
                            article_sel = sel
                            break
                if not article_sel:
                    logger.info(f"[JS批量] 找不到正文容器: {art['url'][:60]}")
                    results.append({
                        "url": art["url"],
                        "title": art["title"],
                        "date": art["date"],
                        "skipped": True,
                        "reason": "no_content",
                        "content": "",
                    })
                    continue

                content = await extract_article_content(page, article_sel)
                if not content:
                    results.append({
                        "url": art["url"],
                        "title": art["title"],
                        "date": art["date"],
                        "skipped": True,
                        "reason": "empty_content",
                        "content": "",
                    })
                    continue

                results.append({
                    "url": art["url"],
                    "title": art["title"],
                    "date": art["date"],
                    "content": content,
                })
                logger.info(f"[JS批量] 获取完成: {art['title'][:50]}")
                await asyncio.sleep(2)

            except Exception as e:
                logger.info(f"[JS批量] 获取正文失败: {art['url'][:60]} - {e}")
                continue

        return {
            "success": True,
            "count": len(results),
            "articles": results,
        }

    except Exception as e:
        logger.exception("JS 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
