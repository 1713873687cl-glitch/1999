"""
Wine Business 文章抓取模块
- 列表页: https://www.winebusiness.com/news
- 文章页: https://www.winebusiness.com/news/link/{id}
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page, extract_article_content

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class WineBusinessRequest(BaseModel):
    days_back: int = 1
    timeout: int = 60


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_wb_date(date_str: str) -> datetime | None:
    date_str = date_str.strip()
    if not date_str:
        return None
    # 格式: Apr 16, 2026 或 Apr 16 2026
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            pass
    return None


# ─── 扫描列表页 ───────────────────────────────────────────────────

async def scan_wb_urls(page, url: str, target_dates: set) -> list[dict]:
    """
    访问列表页，从页面文本提取文章 URL、标题、日期。
    日期格式: Apr 16, 2026
    """
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    # 等待内容加载
    try:
        await page.wait_for_selector("a[href*='/news/link/']", timeout=15000)
    except Exception:
        pass
    await asyncio.sleep(3)

    # 用 JS 提取所有新闻链接及日期
    articles = await page.evaluate("""
        () => {
            const results = [];
            const seen = new Set();
            const links = document.querySelectorAll("a[href*='/news/link/']");
            for (const a of links) {
                const href = a.href;
                if (!href.includes('/news/link/') || seen.has(href)) continue;
                seen.add(href);

                const text = a.innerText.trim();
                if (text.length < 5) continue;

                // 找父级容器中的日期
                let dateStr = '';
                const container = a.closest('ul') || a.closest('.news-item') || a.closest('.row') || a.parentElement;
                if (container) {
                    const containerText = container.innerText || '';
                    // 匹配 Apr 16, 2026 或 April 16, 2026 格式
                    const m = containerText.match(/(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}/i);
                    if (m) dateStr = m[0].replace(/,/g, '').replace(/\s+/g, ' ');
                }

                results.push({ url: href, title: text.slice(0, 200), dateStr: dateStr });
            }
            return results;
        }
    """)

    logger.info(f"[WB] 扫描到 {len(articles)} 个文章")

    matched = []
    for art in articles:
        dt = parse_wb_date(art["dateStr"])
        if not dt:
            logger.info(f"[WB] 无法解析日期: '{art['dateStr']}' | {art['title'][:40]}")
            continue

        if dt.date() in target_dates:
            matched.append({
                "url": art["url"],
                "title": art["title"],
                "date": dt.strftime("%Y-%m-%d"),
                "source": "winebusiness"
            })
            logger.info(f"[WB] 匹配: {art['title'][:50]} | {dt.strftime('%Y-%m-%d')}")

    return matched


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_wb_article(page, url: str) -> dict:
    """
    打开文章页，用共用提取器提取正文（图片：xxx\\n正文：xxx 格式）。
    只抓取 winebusiness.com 本站文章，跳转到外部站点的直接跳过。
    """
    try:
        await page.goto(url, wait_until="load", timeout=30000)
        await asyncio.sleep(2)

        final_url = page.url

        # 跳转到外部站点的转载文章不抓取
        if "winebusiness.com" not in final_url:
            logger.info(f"[WB] 跳过外部站点: {final_url}")
            return {"url": url, "title": "", "content": "", "imageCount": 0,
                    "error": f"external redirect: {final_url}"}

        logger.info(f"[WB] 抓取页面: {final_url}")

        # 阻止页面在提取过程中跳转（移除 meta refresh，拦截 beforeunload）
        await page.evaluate("""
            () => {
                document.querySelectorAll('meta[http-equiv="refresh"]').forEach(m => m.remove());
                window.addEventListener('beforeunload', e => {
                    e.preventDefault();
                    e.returnValue = '';
                });
            }
        """)

        content = await extract_article_content(page, "article")

        title = await page.evaluate("""
            () => {
                const h1 = document.querySelector('h1');
                if (h1) { const t = h1.innerText.trim(); if (t.length > 3) return t; }
                const ogTitle = document.querySelector('meta[property="og:title"]');
                if (ogTitle) { const t = ogTitle.getAttribute('content').trim(); if (t) return t; }
                return document.title.trim();
            }
        """)

        # 跳过被拒绝访问的页面
        if "denied" in title.lower() or "access to this page" in (content or "").lower():
            return {"url": url, "title": title, "content": "", "error": "access denied"}

        # 站点级二次过滤：移除已知的非内容图片
        if content:
            site_noise = ['/includes/img/', 'wm_calc', 'publicationissuecovers', 'magazine-cover']
            lines = content.split('\n')
            filtered = [
                line for line in lines
                if not (line.startswith('图片：') and any(n in line.lower() for n in site_noise))
            ]
            content = '\n'.join(filtered)

        image_count = content.count("图片：") if content else 0

        return {
            "url": url,
            "title": title,
            "content": content or "",
            "imageCount": image_count,
        }
    except Exception as e:
        return {"url": url, "title": "", "content": "", "error": str(e)}


# ─── 接口 ─────────────────────────────────────────────────────────

async def do_get_winebusiness_articles(req: WineBusinessRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[WB] 目标日期: {target_dates}")

        articles = await scan_wb_urls(page, "https://www.winebusiness.com/news", target_dates)
        logger.info(f"[WB] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        results = []
        for art in articles:
            logger.info(f"[WB] 抓取: {art['title'][:60]}")
            detail = await scrape_wb_article(page, art["url"])
            # 跳过外部转载和无图片的文章
            err = detail.get("error", "")
            if err and "external redirect" in err:
                logger.info(f"[WB] 跳过（外部转载）: {art['title'][:60]} → {err}")
                continue
            if detail.get("imageCount", 0) == 0 and not err:
                logger.info(f"[WB] 跳过（无图片）: {art['title'][:60]}")
                continue
            results.append({**art, **detail})
            await asyncio.sleep(1)

        return {"success": True, "count": len(results), "articles": results}
    except Exception as e:
        logger.exception("WB 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
