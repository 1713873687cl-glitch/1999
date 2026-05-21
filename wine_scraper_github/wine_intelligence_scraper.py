"""
Wine Intelligence 文章抓取模块
- 列表页: https://wine-intelligence.com/blogs/
- 文章页: https://wine-intelligence.com/blogs/{slug}
URL 格式: /blogs/wine-news-insights-wine-intelligence-trends-data-reports
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class WI_ArticlesByDateRequest(BaseModel):
    blog_slug: str = "wine-news-insights-wine-intelligence-trends-data-reports"
    days_back: int = 1
    timeout: int = 60


class WI_ArticleRequest(BaseModel):
    url: str
    timeout: int = 60


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_wi_date(date_str: str) -> datetime | None:
    date_str = date_str.strip()
    if not date_str:
        return None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", date_str)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            pass
    logger.info(f"[WI] parse_wi_date 无法解析: '{date_str}'")
    return None


# ─── 通过 Atom 订阅源获取文章列表 ───────────────────────────────────

async def fetch_wi_feed_articles(blog_slug: str, target_dates: set) -> list[dict]:
    """
    通过 Shopify Atom 订阅源获取博客文章列表。
    订阅源格式: https://wine-intelligence.com/blogs/{slug}.atom
    """
    import feedparser
    import urllib.request

    feed_url = f"https://wine-intelligence.com/blogs/{blog_slug}.atom"

    def _fetch():
        req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8")

    try:
        xml_text = await asyncio.to_thread(_fetch)
    except Exception as ex:
        logger.warning(f"[WI] 订阅源获取失败: {ex}")
        return []

    feed = feedparser.parse(xml_text)
    logger.info(f"[WI] 订阅源解析到 {len(feed.entries)} 条记录")

    matched = []
    for entry in feed.entries:
        url = ""
        for link in entry.get("links", []):
            if link.get("rel") == "alternate" or link.get("type") == "text/html":
                url = link.get("href", "")
                break
        if not url:
            url = entry.get("link", "")

        title = entry.get("title", "")
        date_str = entry.get("published") or entry.get("updated") or ""

        if not url:
            continue

        # 解析 ISO 日期: 2026-04-21T11:33:12+02:00
        dt = None
        if date_str:
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", date_str)
            if m:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                               int(m.group(4)), int(m.group(5)), int(m.group(6)))

        if not dt:
            logger.info(f"[WI] 无法解析日期，跳过: {title[:40]} | date='{date_str}'")
            continue

        if dt.date() in target_dates:
            matched.append({
                "url": url,
                "title": title.strip()[:300],
                "date": dt.strftime("%Y-%m-%d")
            })
            logger.info(f"[WI] 匹配: {title[:60]} | {dt.strftime('%Y-%m-%d')}")

    return matched


# ─── 抓取单篇文章正文（批量用） ───────────────────────────────────

async def scrape_wi_article(page, url: str) -> dict:
    """
    打开文章页，提取正文（图片：xxx\n正文：xxx 格式）。
    """
    from wine_scraper import wait_for_real_content, wait_through_challenges
    title = ""
    content_text = ""
    img_count = 0

    try:
        await page.goto(url, wait_until="commit", timeout=45000)
        await asyncio.sleep(3)

        # 关闭登录弹窗
        try:
            closeBtn = await page.query_selector("div[class*='_closeText_'], div[class*='ecomsend__Modal__CloseText']")
            if closeBtn:
                await closeBtn.click()
                await asyncio.sleep(1)
        except Exception:
            pass

        status = await wait_for_real_content(page, timeout=20)
        if status == "challenge":
            try:
                passed = await asyncio.wait_for(
                    wait_through_challenges(page, max_retries=1), timeout=8
                )
                if not passed:
                    logger.warning("[WI] 验证未能通过")
            except asyncio.TimeoutError:
                logger.warning("[WI] 验证处理超时(8s)，跳过")
            except Exception:
                pass
            await asyncio.sleep(1)
        await asyncio.sleep(2)

        try:
            title = await page.evaluate(
                "() => { try { const h = document.querySelector('h1'); return h && h.innerText ? h.innerText : (document.title || ''); } catch(e) { return document.title || ''; } }"
            )
        except Exception:
            pass

        try:
            content_result = await page.evaluate("""
                () => {
                    const seen = new Set();
                    const images = [];
                    const paragraphs = [];
                    const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE"]);
                    const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment",
                        "related","promo","banner","popup","modal","cookie","tracking","advert",
                        "navigation","nav-item","breadcrumb","pagination","widget","author",
                        "meta","newsletter","subscribe","donate","tag","share","print","email"];
                    const skipImgPatterns = ["logo","avatar","icon","data:image","placeholder","spacer","1x1","banner","ad ","advertisement"];
                    function shouldSkipImg(src) {
                        if (!src) return true;
                        src = src.toLowerCase();
                        if (skipImgPatterns.some(function(p){return src.indexOf(p)!==-1;})) return true;
                        return false;
                    }
                    function normalizeUrl(src) {
                        try {
                            const u = new URL(src);
                            u.searchParams.delete("t"); u.searchParams.delete("width");
                            u.searchParams.delete("height"); u.searchParams.delete("quality");
                            u.searchParams.delete("format"); u.searchParams.delete("fit");
                            return u.toString().split("?")[0];
                        } catch(e) { return src; }
                    }
                    let root = document.querySelector("article");
                    if (!root) root = document.querySelector("[class*='post-content']");
                    if (!root) root = document.querySelector(".article-body");
                    if (!root) root = document.querySelector(".story-body");
                    if (!root) root = document.querySelector("main");
                    if (!root) {
                        let best = null, bestLen = 0;
                        document.querySelectorAll("div").forEach(function(d){
                            const cls = d.className || "";
                            if (typeof cls !== "string") return;
                            if (cls.toLowerCase().indexOf("nav")!==-1 || cls.toLowerCase().indexOf("menu")!==-1 ||
                                cls.toLowerCase().indexOf("footer")!==-1 || cls.toLowerCase().indexOf("sidebar")!==-1) return;
                            const txt = d.innerText ? d.innerText : "";
                            if (txt.length > bestLen && txt.length > 300) { bestLen = txt.length; best = d; }
                        });
                        root = best;
                    }
                    if (root) {
                        root.querySelectorAll("img").forEach(function(img){
                            let src = img.src || (img.getAttribute ? img.getAttribute("data-src") : "") || "";
                            if (shouldSkipImg(src)) return;
                            const norm = normalizeUrl(src);
                            if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                        });
                        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                        let node;
                        while ((node = walker.nextNode())) {
                            if (skipTags.has(node.tagName.toUpperCase())) continue;
                            let cn = "";
                            try { cn = (node.className && typeof node.className === "string") ? node.className.toLowerCase() : ""; } catch(e) {}
                            if (skipClasses.some(function(c){return cn.indexOf(c)!==-1;})) continue;
                            const tag = node.tagName.toUpperCase();
                            if (tag === "IMG") {
                                let src = node.src || (node.getAttribute ? node.getAttribute("data-src") : "") || "";
                                if (src && !shouldSkipImg(src)) {
                                    const norm = normalizeUrl(src);
                                    if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                                }
                            } else if (["P","H1","H2","H3","H4","H5","H6","BLOCKQUOTE","LI"].indexOf(tag)!==-1) {
                                const txt = node.innerText ? node.innerText : "";
                                if (txt.length > 20) paragraphs.push(txt.trim().replace(/\\s+/g, " "));
                            } else if ((tag === "DIV" || tag === "SECTION") && !node.querySelector("div")) {
                                const txt = node.innerText ? node.innerText : "";
                                if (txt.length > 80) paragraphs.push(txt.trim().replace(/\\s+/g, " "));
                            }
                        }
                    }
                    const parts = [];
                    let last_was_image = false;
                    for (let i=0; i<images.length; i++) {
                        parts.push('图片：' + images[i]);
                    }
                    for (let i=0; i<paragraphs.length; i++) {
                        parts.push((last_was_image ? "正文：" : "") + paragraphs[i]);
                        last_was_image = false;
                    }
                    return { text: parts.join("\\n"), imageCount: images.length };
                }
            """)
            if content_result:
                content_text = content_result.get("text", "") or ""
                img_count = content_result.get("imageCount", 0) or 0
        except Exception as ex:
            logger.warning(f"[WI] 内容提取失败: {ex}")

    except Exception as e:
        logger.exception("WI scrape_wi_article 异常")

    return {
        "url": url,
        "title": title,
        "content": content_text,
        "imageCount": img_count,
    }


# ─── 批量接口 ─────────────────────────────────────────────────────

async def do_get_wi_articles_by_date(req: WI_ArticlesByDateRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[WI] 目标日期: {target_dates}")

        # 通过 Atom 订阅源获取文章列表
        articles = await fetch_wi_feed_articles(req.blog_slug, target_dates)
        logger.info(f"[WI] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        results = []
        for art in articles:
            logger.info(f"[WI] 抓取: {art['title'][:60]}")
            detail = await scrape_wi_article(page, art["url"])
            results.append({**art, **detail})
            await asyncio.sleep(1)

        return {"success": True, "count": len(results), "articles": results}
    except Exception as e:
        logger.exception("WI 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


# ─── 单篇接口 ─────────────────────────────────────────────────────

async def do_get_wi_article(req: WI_ArticleRequest) -> dict:
    from wine_scraper import wait_for_real_content, wait_through_challenges
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        logger.info(f"[WI] 抓取单篇: {req.url}")
        await page.goto(req.url, wait_until="commit", timeout=45000)
        await asyncio.sleep(3)

        # 关闭登录弹窗
        try:
            closeBtn = await page.query_selector("div[class*='_closeText_'], div[class*='ecomsend__Modal__CloseText']")
            if closeBtn:
                await closeBtn.click()
                await asyncio.sleep(1)
        except Exception:
            pass

        status = await wait_for_real_content(page, timeout=min(req.timeout, 20))
        if status == "challenge":
            try:
                challenge_passed = await asyncio.wait_for(
                    wait_through_challenges(page, max_retries=1), timeout=8
                )
                if not challenge_passed:
                    logger.warning("[WI] 验证未能通过，继续尝试获取内容")
            except asyncio.TimeoutError:
                logger.warning("[WI] 验证处理超时(8s)，跳过继续获取内容")
            except Exception:
                pass
            await asyncio.sleep(1)
        elif status == "timeout":
            logger.warning(f"[WI] 页面内容加载超时，继续获取已有内容")

        try:
            title = await page.evaluate(
                "() => { try { const h = document.querySelector('h1'); return h && h.innerText ? h.innerText : (document.title || ''); } catch(e) { return document.title || ''; } }"
            )
        except Exception:
            title = ""

        content_result = None
        try:
            content_result = await page.evaluate("""
                () => {
                const seen = new Set();
                const images = [];
                const paragraphs = [];
                const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE"]);
                const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment",
                    "related","promo","banner","popup","modal","cookie","tracking","advert",
                    "navigation","nav-item","breadcrumb","pagination","widget","author",
                    "meta","newsletter","subscribe","donate","tag","share","print","email"];
                const skipImgPatterns = ["logo","avatar","icon","data:image","placeholder","spacer","1x1","banner","ad ","advertisement"];
                function shouldSkipImg(src) {
                    if (!src) return true;
                    src = src.toLowerCase();
                    if (skipImgPatterns.some(function(p){return src.indexOf(p)!==-1;})) return true;
                    return false;
                }
                function normalizeUrl(src) {
                    try {
                        const u = new URL(src);
                        u.searchParams.delete("t"); u.searchParams.delete("width");
                        u.searchParams.delete("height"); u.searchParams.delete("quality");
                        u.searchParams.delete("format"); u.searchParams.delete("fit");
                        return u.toString().split("?")[0];
                    } catch(e) { return src; }
                }
                let root = document.querySelector("article");
                if (!root) root = document.querySelector("[class*='post-content']");
                if (!root) root = document.querySelector(".article-body");
                if (!root) root = document.querySelector(".story-body");
                if (!root) root = document.querySelector("main");
                if (!root) {
                    let best = null, bestLen = 0;
                    document.querySelectorAll("div").forEach(function(d){
                        const cls = d.className || "";
                        if (typeof cls !== "string") return;
                        if (cls.toLowerCase().indexOf("nav")!==-1 || cls.toLowerCase().indexOf("menu")!==-1 ||
                            cls.toLowerCase().indexOf("footer")!==-1 || cls.toLowerCase().indexOf("sidebar")!==-1) return;
                        const txt = d.innerText || "";
                        if (txt.length > bestLen && txt.length > 300) { bestLen = txt.length; best = d; }
                    });
                    root = best;
                }
                if (root) {
                    root.querySelectorAll("img").forEach(function(img){
                        let src = img.src || (img.getAttribute ? img.getAttribute("data-src") : "") || "";
                        if (shouldSkipImg(src)) return;
                        const norm = normalizeUrl(src);
                        if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                    });
                    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                    let node;
                    while ((node = walker.nextNode())) {
                        if (skipTags.has(node.tagName.toUpperCase())) continue;
                        const cn = (function(){
                        try { return (node.className && typeof node.className === "string") ? node.className.toLowerCase() : ""; }
                        catch(e) { return ""; }
                    })();
                        if (skipClasses.some(function(c){return cn.indexOf(c)!==-1;})) continue;
                        const tag = node.tagName.toUpperCase();
                        if (tag === "IMG") {
                            let src = node.src || (node.getAttribute ? node.getAttribute("data-src") : "") || "";
                            if (src && !shouldSkipImg(src)) {
                                const norm = normalizeUrl(src);
                                if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                            }
                        } else if (["P","H1","H2","H3","H4","H5","H6","BLOCKQUOTE","LI"].indexOf(tag)!==-1) {
                            const txt = (node.innerText || "").trim().replace(/\\s+/g, " ");
                            if (txt.length > 20) paragraphs.push(txt);
                        } else if ((tag === "DIV" || tag === "SECTION") && !node.querySelector("div")) {
                            const txt = (node.innerText || "").trim().replace(/\\s+/g, " ");
                            if (txt.length > 80) paragraphs.push(txt);
                        }
                    }
                }
                const parts = [];
                let last_was_image = false;
                for (let i=0; i<images.length; i++) {
                    parts.push((last_was_image ? "" : "图片：") + images[i]);
                    last_was_image = true;
                }
                for (let i=0; i<paragraphs.length; i++) {
                    parts.push((last_was_image ? "正文：" : "") + paragraphs[i]);
                    last_was_image = false;
                }
                return { text: parts.join("\\n"), imageCount: images.length, paraCount: paragraphs.length };
            }
        """)
        except Exception:
            pass

        return {
            "success": True,
            "url": req.url,
            "title": title,
            "content": content_result.get("text", "") if content_result else "",
            "imageCount": content_result.get("imageCount", 0) if content_result else 0,
        }
    except Exception as e:
        logger.exception("WI do_get_wi_article 异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()