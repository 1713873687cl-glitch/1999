"""
Wine Industry Advisor 文章抓取模块
- xw (新闻): https://wineindustryadvisor.com/news/
- zy (专业): https://wineindustryadvisor.com/articles/
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class WIA_XW_ArticlesByDateRequest(BaseModel):
    days_back: int = 1
    timeout: int = 60


class WIA_ZY_ArticlesByDateRequest(BaseModel):
    days_back: int = 1
    timeout: int = 60


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_wia_date(date_str: str) -> datetime | None:
    date_str = date_str.strip()
    if not date_str:
        return None
    # ISO 格式 2026-04-06T07:00:00-07:00
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", date_str)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    # 人类可读 April 6, 2026
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            pass
    logger.info(f"[WIA] parse_wia_date 无法解析: '{date_str}'")
    return None


# ─── 扫描列表页，找日期匹配的文章 URL ─────────────────────────────

async def scan_wia_urls(page, url: str, target_dates: set) -> list[dict]:
    """
    访问列表页，从 <time> 元素的 datetime 属性解析日期，
    匹配则收集文章 URL 和标题。
    """
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    # 等待 time 元素出现（内容渲染）
    try:
        await page.wait_for_selector("time", timeout=15000)
    except Exception:
        pass
    await asyncio.sleep(5)

    # 关 cookie 弹窗
    try:
        btns = await page.query_selector_all("button")
        for b in btns:
            t = await b.inner_text()
            if "Accept" in t or "Cookie" in t or "agree" in t.lower():
                await b.click()
                break
        await asyncio.sleep(2)
    except Exception:
        pass

    # 用 JS 提取所有 time 元素及其最近 article 的链接
    time_articles = await page.evaluate("""
        () => {
            const results = [];
            const seenUrls = new Set();
            const times = document.querySelectorAll("time");
            for (const t of times) {
                const dt = t.getAttribute("datetime") || "";
                // 向上找 article 元素
                let article = t.closest("article");
                if (!article) continue;
                const link = article.querySelector("a[href]");
                if (!link) continue;
                const href = link.href;
                if (!href || seenUrls.has(href)) continue;
                // 排除 event / news-releases 等
                if (href.includes("/event/") || href.includes("/news-releases/") ||
                    href.includes("/videos/") || href.includes("/people/") ||
                    href.includes("/author/") || href.includes("/page/")) continue;
                // URL 必须是 /YYYY/MM/DD/slug 格式
                if (!href.match(/\\/\\d{4}\\/\\d{2}\\/\\d{2}\\//)) continue;
                seenUrls.add(href);
                const h = article.querySelector("h2, h3, h4");
                const title = h ? h.innerText.trim() : link.innerText.trim();
                results.push({ url: href, title: title.slice(0, 200), datetime: dt });
            }
            return results;
        }
    """)

    logger.info(f"[WIA] 扫描到 {len(time_articles)} 个文章")

    matched = []
    for art in time_articles:
        dt = parse_wia_date(art["datetime"])
        date_source = "datetime attr"
        if not dt:
            # 尝试从 URL 路径解析日期
            m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", art["url"])
            if m:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                date_source = "URL path"

        if not dt:
            logger.info(f"[WIA] 无法解析日期，跳过: {art['title'][:40]} | datetime='{art['datetime']}'")
            continue

        logger.info(f"[WIA] 文章: {art['title'][:40]} | 解析日期={dt.strftime('%Y-%m-%d')}(来源:{date_source}) | 目标={target_dates}")

        if dt.date() in target_dates:
            matched.append({
                "url": art["url"],
                "title": art["title"],
                "date": dt.strftime("%Y-%m-%d")
            })
            logger.info(f"[WIA] 匹配: {art['title'][:50]} | {dt.strftime('%Y-%m-%d')}")

    return matched


# ─── 抓取单篇文章正文和图片 ───────────────────────────────────────

async def scrape_wia_article(page, url: str) -> dict:
    """
    打开文章页，提取正文（图片：xxx\n正文：xxx 格式）。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3)

        # 用 JS 提取文章正文和图片
        # 找 Elementor 的 post-content div，或者找最大文本块
        result = await page.evaluate("""
            () => {
                // 先找文章正文容器
                let root = document.querySelector("[class*='elementor-widget-theme-post-content']");
                if (!root) root = document.querySelector("[class*='post-content']");
                if (!root) root = document.querySelector(".entry-content");
                if (!root) {
                    // 找最大文本块
                    let best = null, bestLen = 0;
                    document.querySelectorAll("div").forEach(d => {
                        const txt = d.innerText || "";
                        if (txt.length > bestLen && txt.length > 500 &&
                            !d.className.includes("nav") && !d.className.includes("menu") &&
                            !d.className.includes("footer") && !d.className.includes("sidebar") &&
                            !d.className.includes("social") && !d.className.includes("header")) {
                            bestLen = txt.length;
                            best = d;
                        }
                    });
                    root = best;
                }
                if (!root) return { text: "", images: [] };

                const seen = new Set();
                const images = [];
                const paragraphs = [];

                // 收集图片
                root.querySelectorAll("img").forEach(img => {
                    let src = img.src || "";
                    if (!src || src.includes("data:image") || src.includes("logo") ||
                        src.includes("avatar") || src.includes("icon")) return;
                    if (src.includes("/_next/image")) {
                        try {
                            const u = new URL(src);
                            const orig = u.searchParams.get("url");
                            if (orig) src = orig.startsWith("http") ? orig : window.location.origin + orig;
                        } catch(e) {}
                    }
                    if (src && !seen.has(src)) { seen.add(src); images.push(src); }
                });
                root.querySelectorAll("figure img").forEach(img => {
                    let src = img.src || "";
                    if (src && !seen.has(src)) { seen.add(src); images.push(src); }
                });

                // 收集文字段落
                const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE"]);
                const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment","related","promo","banner","popup","modal","cookie","tracking","advert","navigation","nav-item","breadcrumb","pagination","widget"];
                const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                let node;
                while ((node = walker.nextNode())) {
                    if (skipTags.has(node.tagName.toUpperCase())) continue;
                    const cn = (node.className || "").toLowerCase();
                    if (skipClasses.some(c => cn.includes(c))) continue;
                    const tag = node.tagName.toUpperCase();
                    if (tag === "IMG") {
                        let src = node.src || "";
                        if (src && !seen.has(src) && !src.includes("data:image") &&
                            !src.includes("logo") && !src.includes("avatar") && !src.includes("icon")) {
                            seen.add(src); images.push(src);
                        }
                    } else if (["P","H1","H2","H3","H4","H5","H6","BLOCKQUOTE","LI"].includes(tag)) {
                        const txt = (node.innerText || "").trim().replace(/\\s+/g, " ");
                        if (txt.length > 10) paragraphs.push(txt);
                    } else if (tag === "DIV" || tag === "SECTION") {
                        const txt = (node.innerText || "").trim().replace(/\\s+/g, " ");
                        if (txt.length > 50 && !node.querySelector("div")) paragraphs.push(txt);
                    }
                }

                // 组装图文交替格式
                const parts = [];
                let last_was_image = false;
                for (const img of images) {
                    parts.push((last_was_image ? "" : "图片：") + img);
                    last_was_image = true;
                }
                for (const p of paragraphs) {
                    parts.push((last_was_image ? "正文：" : "") + p);
                    last_was_image = false;
                }
                return { text: parts.join("\\n"), imageCount: images.length, paraCount: paragraphs.length };
            }
        """)

        content = result.get("text", "") if result else ""
        title = await page.title()

        return {
            "url": url,
            "title": title,
            "content": content or "",
            "imageCount": result.get("imageCount", 0) if result else 0,
            "paywall": False
        }
    except Exception as e:
        return {"url": url, "title": "", "content": "", "error": str(e)}


# ─── XW 新闻接口 ─────────────────────────────────────────────────

async def do_get_wia_xw_articles_by_date(req: WIA_XW_ArticlesByDateRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[WIA-XW] 目标日期: {target_dates}")

        articles = await scan_wia_urls(page, "https://wineindustryadvisor.com/news/", target_dates)
        logger.info(f"[WIA-XW] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        results = []
        for art in articles:
            logger.info(f"[WIA-XW] 抓取: {art['title'][:60]}")
            detail = await scrape_wia_article(page, art["url"])
            results.append({**art, **detail})
            await asyncio.sleep(1)

        return {"success": True, "count": len(results), "articles": results}
    except Exception as e:
        logger.exception("WIA-XW 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


# ─── ZY 专业接口 ─────────────────────────────────────────────────

async def do_get_wia_zy_articles_by_date(req: WIA_ZY_ArticlesByDateRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[WIA-ZY] 目标日期: {target_dates}")

        articles = await scan_wia_urls(page, "https://wineindustryadvisor.com/articles/", target_dates)
        logger.info(f"[WIA-ZY] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        results = []
        for art in articles:
            logger.info(f"[WIA-ZY] 抓取: {art['title'][:60]}")
            detail = await scrape_wia_article(page, art["url"])
            results.append({**art, **detail})
            await asyncio.sleep(2)

        return {"success": True, "count": len(results), "articles": results}
    except Exception as e:
        logger.exception("WIA-ZY 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
