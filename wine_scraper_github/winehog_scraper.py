"""
Winehog 文章抓取模块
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

class WinehogArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class WinehogArticlesByDateRequest(BaseModel):
    """按日期范围抓取所有匹配文章"""
    days_back: int = 1  # 默认抓取昨天(today-1)的文章
    timeout: int = 60


# ─── 登录凭证 ─────────────────────────────────────────────────────

WINEHOG_SITE_CREDENTIALS = {
    "login_url": "https://winehog.org/login/",
    "email": os.environ.get("WINEHOG_EMAIL", ""),
    "password": os.environ.get("WINEHOG_PASSWORD", ""),
}


# ─── 登录 ─────────────────────────────────────────────────────────

async def ensure_winehog_login(page) -> bool:
    """
    检查并确保 Winehog 登录状态。
    Winehog 使用 Restrict Content Pro (rcp) 插件。
    """
    creds = WINEHOG_SITE_CREDENTIALS
    email = creds["email"]
    password = creds["password"]

    if not email or not password:
        logger.warning("[Winehog登录] 未配置账号密码，跳过登录")
        return False

    try:
        # 先访问首页检查登录状态
        await page.goto("https://winehog.org", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        # 检查是否已登录（找 LOGIN 按钮的文字变化）
        body_text = await page.evaluate("document.body.innerText")
        if "LOGOUT" in body_text.upper() or "MY ACCOUNT" in body_text.upper():
            logger.info("[Winehog登录] 已是登录状态，无需重新登录")
            return True

        # 关 cookie 弹窗
        try:
            cookie_btn = await page.query_selector("#cn-accept-cookie, .cn-set-cookie, button:has-text('OK')")
            if cookie_btn:
                await cookie_btn.click()
                await asyncio.sleep(1)
        except Exception:
            pass

        logger.info("[Winehog登录] 检测到未登录，开始自动登录...")

        # 访问登录页面
        await page.goto("https://winehog.org/login/", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        # 填写登录表单
        await page.fill("#rcp_user_login", email)
        await asyncio.sleep(0.5)
        await page.fill("#rcp_user_pass", password)
        await asyncio.sleep(0.5)

        # 点击记住我（可选）
        try:
            remember_me = await page.query_selector("#rcp_user_remember")
            if remember_me:
                await remember_me.click()
        except Exception:
            pass

        # 提交表单
        await page.click("#rcp_login_submit")
        logger.info("[Winehog登录] 登录表单已提交，等待...")

        # 等待登录完成
        for i in range(15):
            await asyncio.sleep(1)
            try:
                body_text = await page.evaluate("document.body.innerText")
                if "LOGOUT" in body_text.upper() or "MY ACCOUNT" in body_text.upper():
                    logger.info("[Winehog登录] 登录成功")
                    return True
                # 检查是否还在登录页
                login_btn = await page.query_selector("#rcp_login_submit")
                if not login_btn:
                    logger.info("[Winehog登录] 登录成功（提交按钮消失）")
                    return True
            except Exception:
                pass

        logger.warning("[Winehog登录] 登录可能未成功")
        return True  # 继续尝试

    except Exception as e:
        logger.error(f"[Winehog登录] 登录过程出错: {e}")
        return False


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_winehog_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 Winehog 文章日期字符串，返回 datetime。
    支持格式如：April 14, 2026 / Apr 14, 2026
    也支持 ISO 格式：2026-04-14T15:24:20+01:00
    """
    import re
    date_str = date_str.strip()

    # 处理 ISO 格式 datetime 属性
    if "T" in date_str or "+" in date_str:
        try:
            # 移除时区信息
            date_str_clean = re.sub(r'[+-]\d{2}:\d{2}$', '', date_str)
            dt = datetime.fromisoformat(date_str_clean)
            return dt
        except ValueError:
            pass

    # 处理 "April 14, 2026" 或 "Apr 14, 2026" 格式
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            dt = datetime.strptime(date_str, fmt)
            if dt.year == 1900:
                dt = dt.replace(year=year_hint)
            return dt
        except ValueError:
            pass

    # 兜底：从字符串中用正则匹配日期
    m = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2}),?\s+(\d{4})", date_str)
    if m:
        try:
            dt = datetime.strptime(f"{m.group(1)} {m.group(2)}, {m.group(3)}", "%b %d, %Y")
            return dt
        except ValueError:
            pass

    return None


# ─── 首页文章扫描 ─────────────────────────────────────────────────

async def scan_winehog_homepage(page, target_dates: set) -> list[dict]:
    """
    扫描 Winehog 首页 wp-block-latest-posts 板块，用日期筛选文章。
    target_dates: set of datetime.date objects
    """
    await page.goto("https://winehog.org", wait_until="domcontentloaded", timeout=45000)
    await asyncio.sleep(4)

    results = []

    # 从 wp-block-latest-posts 板块提取文章列表（含 ISO 格式日期）
    articles_data = await page.evaluate("""
        () => {
            const list = document.querySelector('ul.wp-block-latest-posts__list');
            if (!list) return [];
            const items = list.querySelectorAll('li');
            const results = [];
            for (const li of items) {
                const link = li.querySelector('a.wp-block-latest-posts__post-title');
                const time = li.querySelector('time.wp-block-latest-posts__post-date');
                if (link && link.href) {
                    results.push({
                        href: link.href.split('?')[0].replace(/\\/$/, ''),
                        title: link.innerText.trim().slice(0, 200),
                        datetime: time ? time.getAttribute('datetime') : ''
                    });
                }
            }
            return results;
        }
    """)

    logger.info(f"[Winehog扫描] wp-block-latest-posts 找到 {len(articles_data)} 篇文章")

    for art in articles_data:
        href = art["href"]
        title = art["title"]
        dt_str = art.get("datetime", "")

        if not href or not title:
            continue

        # 解析 ISO 日期格式：2026-05-04T06:53:10+01:00
        pub_date = None
        if dt_str:
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", dt_str)
            if m:
                pub_date = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()

        logger.info(f"[Winehog扫描] 文章: {title[:50]} | datetime: '{dt_str}' | date: {pub_date}")

        if pub_date and pub_date in target_dates:
            results.append({
                "url": href,
                "title": title[:200],
                "date": pub_date.strftime("%Y-%m-%d"),
            })
            logger.info(f"[Winehog扫描] ✓ 匹配: {title[:60]} | {pub_date}")
        elif not pub_date:
            logger.info(f"[Winehog扫描] 无法解析日期，跳过: {title[:40]}")

    return results


# ─── Winehog 专用内容提取 ─────────────────────────────────────────

async def extract_winehog_content(page) -> str:
    """
    Winehog/WordPress 文章专用提取。
    直接遍历 .entry-content 下的 P/H2-H4/FIGURE/IMG，过滤掉作者简介框。
    """
    result = await page.evaluate("""
        () => {
            const root = document.querySelector('.entry-content');
            if (!root) return '';

            const skipClasses = [
                'gb-profile-box', 'gb-profile-column', 'gb-profile-image-wrap',
                'gb-profile-avatar', 'gb-profile-name', 'gb-profile-title',
                'gb-social-links', 'sharedaddy', 'jp-relatedposts',
                'author-bio', 'entry-author', 'post-author',
            ];

            const shouldSkipEl = (el) => {
                const cn = (el.className && typeof el.className === 'string') ? el.className.toLowerCase() : '';
                if (skipClasses.some(s => cn.includes(s))) return true;
                let p = el.parentElement;
                while (p && p !== root) {
                    const pc = (p.className && typeof p.className === 'string') ? p.className.toLowerCase() : '';
                    if (skipClasses.some(s => pc.includes(s))) return true;
                    p = p.parentElement;
                }
                return false;
            };

            const normalizeImgUrl = (url) => {
                if (!url) return url;
                return url.replace(/-\\d+x\\d+(?=\\.[a-z]{3,4}(\\?|$))/i, '');
            };
            const seenImgs = new Set();
            const seenNormalized = new Set();
            const tryAddImg = (url) => {
                if (!url || seenImgs.has(url)) return false;
                const norm = normalizeImgUrl(url);
                if (seenNormalized.has(norm)) return false;
                seenImgs.add(url);
                seenNormalized.add(norm);
                return true;
            };
            const seenTexts = new Set();
            const parts = [];

            // Add og:image as main image first
            const ogImage = document.querySelector('meta[property="og:image"]');
            if (ogImage) {
                const ogUrl = ogImage.getAttribute('content');
                if (ogUrl && tryAddImg(ogUrl)) {
                    parts.push('图片：' + ogUrl);
                }
            }

            const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
            let node;
            while ((node = walker.nextNode())) {
                if (shouldSkipEl(node)) continue;
                const tag = node.tagName.toUpperCase();
                if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'IFRAME') continue;

                // Hidden check
                const style = node.getAttribute('style') || '';
                if (style.includes('display:none') || style.includes('display: none')) continue;

                if (tag === 'IMG') {
                    let url = node.src || node.getAttribute('data-src') || '';
                    if (url && url.startsWith('http') && !url.includes('avatar') && !url.includes('gravatar')) {
                        const srcset = node.srcset || '';
                        if (srcset) {
                            let bestW = 0, bestUrl = '';
                            srcset.split(',').forEach(p => {
                                const parts = p.trim().split(' ');
                                const u = parts[0];
                                const w = parseInt(parts[1]) || 0;
                                if (u.startsWith('http') && w > bestW) { bestW = w; bestUrl = u; }
                            });
                            if (bestUrl) url = bestUrl;
                        }
                        if (tryAddImg(url)) parts.push('图片：' + url);
                    }
                } else if (tag === 'FIGURE') {
                    const img = node.querySelector('img');
                    if (img) {
                        let url = img.src || img.getAttribute('data-src') || '';
                        if (url && url.startsWith('http') && !url.includes('avatar') && !url.includes('gravatar')) {
                            const srcset = img.srcset || '';
                            if (srcset) {
                                let bestW = 0, bestUrl = '';
                                srcset.split(',').forEach(p => {
                                    const pa = p.trim().split(' ');
                                    const u = pa[0];
                                    const w = parseInt(pa[1]) || 0;
                                    if (u.startsWith('http') && w > bestW) { bestW = w; bestUrl = u; }
                                });
                                if (bestUrl) url = bestUrl;
                            }
                            if (tryAddImg(url)) parts.push('图片：' + url);
                        }
                    }
                } else if (tag === 'P' || tag === 'H2' || tag === 'H3' || tag === 'H4') {
                    const text = node.innerText.trim().replace(/\\s+/g, ' ');
                    if (text.length < 15) continue;
                    const key = text.slice(0, 120).replace(/\\s+/g, '');
                    if (seenTexts.has(key)) continue;
                    seenTexts.add(key);
                    parts.push('正文：' + text);
                } else if (tag === 'BLOCKQUOTE') {
                    const text = node.innerText.trim().replace(/\\s+/g, ' ');
                    if (text.length > 10) {
                        parts.push('正文：' + text);
                    }
                }
            }
            return parts.join('\\n');
        }
    """)
    return result or ""
# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_winehog_article(page, url: str) -> dict:
    """
    抓取单篇 Winehog 文章正文（图文交替格式）。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3)

        # 检查页面内容
        body_text = await page.evaluate("document.body.innerText")
        body_lower = body_text.lower()

        # 检查是否需要登录（premium 内容）
        paywall = ("login" in body_lower and "premium" in body_lower) or \
                  ("sign in" in body_lower and "read more" in body_lower) or \
                  ("members only" in body_lower) or \
                  ("subscribe" in body_lower and "premium content" in body_lower)

        if paywall:
            logger.info(f"[Winehog文章] 检测到 paywall，跳过: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "paywall", "content": ""}

        # Winehog 是 WordPress 站点，正文在 .entry-content 里
        # 使用专用提取逻辑，避免通用 extract_article_content 过度过滤
        content = await extract_winehog_content(page)
        if not content:
            content = (await page.evaluate("document.body.innerText")).strip()[:3000]

        logger.info(f"[Winehog文章] 提取内容长度: {len(content)}")

        return {
            "url": url,
            "title": await page.title(),
            "content": content,
            "paywall": paywall,
        }
    except Exception as e:
        logger.warning(f"[Winehog文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_winehog_article(req: WinehogArticleRequest) -> dict:
    """
    抓取单篇 Winehog 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_winehog_login(page)
        result = await scrape_winehog_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("Winehog 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_winehog_articles_by_date(req: WinehogArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内所有 Winehog 文章。
    days_back=1 表示昨天(today-1)，days_back=3 表示前3天内。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_winehog_login(page)

        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))

        logger.info(f"[Winehog批量] 开始扫描，目标日期: {target_dates}")

        # 扫描首页获取文章列表
        articles = await scan_winehog_homepage(page, target_dates)
        logger.info(f"[Winehog批量] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        # 逐个抓取文章正文
        results = []
        for art in articles:
            logger.info(f"[Winehog批量] 抓取: {art['title'][:60]}")
            content = await scrape_winehog_article(page, art["url"])
            results.append({**art, **content})
            await asyncio.sleep(2)

        return {
            "success": True,
            "count": len(results),
            "articles": results,
        }

    except Exception as e:
        logger.exception("Winehog 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
