"""
Robert Parker 文章抓取模块
支持：
- 按日期范围自动扫描首页文章
- 抓取单篇文章正文
"""

import asyncio
import logging
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page, extract_article_content
from rp_login import ensure_rp_login

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class RpArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class RpArticlesByDateRequest(BaseModel):
    """按日期范围抓取所有匹配文章"""
    days_back: int = 1  # 默认抓取昨天(today-1)的文章
    timeout: int = 60


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_rp_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 RP 文章日期字符串，返回 datetime。
    支持格式如：Jan 15, 2025 / January 15, 2025 / Apr 02, 2026
    """
    import re
    date_str = date_str.strip()

    # 先尝试从 "By AUTHOR\nMmm DD, YYYY" 格式中单独提取日期行
    # 格式：作者名和日期在同一文本中，用换行分隔
    lines = date_str.split("\n")
    for line in lines:
        line = line.strip()
        for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
            try:
                dt = datetime.strptime(line, fmt)
                if dt.year == 1900:
                    dt = dt.replace(year=year_hint)
                return dt
            except ValueError:
                pass

    # 原有格式兜底
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%B %d", "%b %d"):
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

async def scan_rp_homepage(page, target_dates: list[datetime]) -> list[dict]:
    """
    扫描 Robert Parker 首页，收集目标日期内的所有文章链接。
    """
    await page.goto("https://www.robertparker.com", wait_until="domcontentloaded", timeout=45000)
    await asyncio.sleep(3)

    # 一次性提取所有文章卡片，避免滚动导致的存档加载问题
    cards_info = await page.evaluate("""
        () => {
            // article.post--vertical 是文章卡片，article.post--overlay 是葡萄酒卡片
            const cards = document.querySelectorAll('article.post--vertical');
            const results = [];
            const seenHrefs = new Set();
            for (const card of cards) {
                const linkEl = card.querySelector('a[href*="/articles/"]');
                if (!linkEl) continue;
                const href = linkEl.href;
                if (!href || seenHrefs.has(href)) continue;
                seenHrefs.add(href);
                // 提取标题
                const titleEl = card.querySelector('h2, h3, [class*="title"], [class*="headline"]') || linkEl;
                const title = titleEl.innerText.trim().slice(0, 100);
                // 找日期元素
                let dateText = '';
                const dateEl = card.querySelector('time, [class*="date"], [class*="time"]');
                if (dateEl) {
                    dateText = (dateEl.innerText || dateEl.getAttribute('datetime') || '').trim();
                }
                results.push({ href, title, dateText });
            }
            return results;
        }
    """)
    logger.info(f"[RP扫描] 首页找到 {len(cards_info)} 个文章卡片")

    year_hint = datetime.now().year
    results = []
    seen_urls = set()

    for card in cards_info:
        try:
            href = card["href"]
            title = card["title"]
            date_str = card["dateText"]

            if not href or href in seen_urls:
                continue
            seen_urls.add(href)

            logger.info(f"[RP扫描] 文章: {title[:40]} | 日期原始: '{date_str}'")
            dt = parse_rp_date(date_str, year_hint)
            logger.info(f"[RP扫描] 文章: {title[:40]} | 解析后: {dt}")

            if dt and dt.date() in target_dates:
                if href and not href.startswith("http"):
                    href = "https://www.robertparker.com" + href
                results.append({
                    "url": href,
                    "title": title[:200],
                    "date": dt.strftime("%Y-%m-%d"),
                })
                logger.info(f"[RP扫描] 匹配文章: {title[:60]} | {dt.strftime('%Y-%m-%d')}")
        except Exception as e:
            logger.debug(f"[RP扫描] 解析单条失败: {e}")
            continue

    return results


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_rp_article(page, url: str) -> dict:
    """
    抓取单篇 RP 文章正文（图文交替格式）。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(2)

        # 更精准的 paywall 检测：只在文章内容区域检查，不扫描全页（避免页脚 newsletter Subscribe 误杀）
        paywall = await page.evaluate("""
            () => {
                // 先检查是否有明显的 paywall 遮罩/弹窗
                const wallSelectors = [
                    '.paywall-overlay', '.paywall-js', '[class*="paywall"]',
                    '.subscribe-overlay', '.subscribe-wall', '[class*="subscribe-wall"]',
                    '.premium-overlay', '.premium-wall',
                    '.members-only', '[class*="members-only"]',
                    '.sign-in-wall', '[class*="sign-in-wall"]',
                    '#paywall', '#subscribe-wall',
                ];
                for (const sel of wallSelectors) {
                    const el = document.querySelector(sel);
                    if (el && el.offsetParent !== null) return true;  // visible paywall element
                }

                // 检查 body 是否有明确的 paywall class
                if (document.body.classList.contains('paywall-js')) return true;

                // 只在文章容器内检查 paywall 文本信号，避免页脚导航干扰
                const article = document.querySelector('.single-content, article, [class*="article-body"], [class*="post-content"]');
                if (!article) return false;
                const text = article.innerText.toLowerCase();

                // 更严格的关键词组合：必须是"订阅才能读"的语义
                if (text.includes('subscribe') && text.includes('to continue reading')) return true;
                if (text.includes('subscribe') && text.includes('to read this article')) return true;
                if (text.includes('sign in') && text.includes('to continue')) return true;
                if (text.includes('members only') || text.includes('member only')) return true;
                if (text.includes('premium content') && text.includes('subscribe')) return true;
                if (text.includes('unlock this article')) return true;
                if (text.includes('this article is reserved for subscribers')) return true;

                return false;
            }
        """)

        if paywall:
            logger.info(f"[RP文章] 检测到 paywall，跳过: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "paywall", "content": ""}

        # RP uses .single-content as the main article container
        article_sel = None
        for sel in [".single-content", "article", "[class*=article-body]", "[class*=post-content]", "[class*=content]", "[class*=article]", "[class*=prose]"]:
            result = await page.evaluate(f"""
                () => {{
                    const el = document.querySelector('{sel}');
                    if (!el) return null;
                    return {{textLen: el.innerText.trim().length}};
                }}
            """)
            if result and result.get('textLen', 0) > 200:
                article_sel = sel
                logger.info(f"[RP文章] 选择器 '{sel}' 匹配, textLen={result['textLen']}")
                break

        if not article_sel:
            logger.warning(f"[RP文章] 找不到正文容器: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "no_content", "content": ""}

        content = await extract_article_content(page, article_sel)
        if not content:
            logger.warning(f"[RP文章] 正文为空: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "empty_content", "content": ""}

        logger.info(f"[RP文章] 提取内容长度: {len(content)}")

        return {
            "url": url,
            "title": await page.title(),
            "content": content,
            "paywall": False,
        }
    except Exception as e:
        logger.warning(f"[RP文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_rp_article(req: RpArticleRequest) -> dict:
    """
    抓取单篇 Robert Parker 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_rp_login(page)
        result = await scrape_rp_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("RP 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_rp_articles_by_date(req: RpArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内所有 Robert Parker 文章。
    days_back=1 表示昨天(today-1)，days_back=3 表示前3天内。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_rp_login(page)

        # 计算目标日期（只用日期部分，避免时间不匹配）
        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))

        logger.info(f"[RP批量] 开始扫描，目标日期: {target_dates}")

        # 扫描首页获取文章列表
        articles = await scan_rp_homepage(page, target_dates)
        logger.info(f"[RP批量] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        # 逐个抓取文章正文
        results = []
        for art in articles:
            logger.info(f"[RP批量] 抓取: {art['title'][:60]}")
            content = await scrape_rp_article(page, art["url"])
            results.append({**art, **content})
            await asyncio.sleep(2)

        return {
            "success": True,
            "count": len(results),
            "articles": results,
        }

    except Exception as e:
        logger.exception("RP 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
