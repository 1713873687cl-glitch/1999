"""
Wine Industry Insight 文章抓取模块
基于 beehiiv 平台，URL 格式：/p/slug
每日新闻聚合，每天一篇，标题用 // 分隔多条新闻，
每条新闻都有外部原站链接，点击后获取完整正文+图片
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class WII_ArticlesByDateRequest(BaseModel):
    days_back: int = 1
    timeout: int = 60


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_wii_date(date_str: str) -> datetime | None:
    date_str = date_str.strip()
    if not date_str:
        return None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", date_str)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            pass
    logger.info(f"[WII] parse_wii_date 无法解析: '{date_str}'")
    return None


# ─── 扫描首页列表 ─────────────────────────────────────────────────

async def scan_wii_home_urls(page, target_dates: set) -> list[dict]:
    """
    访问首页 https://wineindustryinsight.com/，
    从 <time> 元素 + article 解析日期匹配的文章链接。
    """
    await page.goto("https://wineindustryinsight.com/", wait_until="domcontentloaded", timeout=45000)

    # 等验证通过 + 真实内容出现
    from wine_scraper import wait_for_real_content, is_challenge_page, handle_challenge, wait_through_challenges
    status = await wait_for_real_content(page, timeout=60)
    if status == "challenge":
        passed = await wait_through_challenges(page)
        if not passed:
            logger.warning("[WII] 验证未能通过")
        else:
            await wait_for_real_content(page, timeout=20)
    elif status == "timeout":
        logger.warning("[WII] 等待内容加载超时")

    try:
        await page.wait_for_selector("time", timeout=15000)
    except Exception:
        pass
    await asyncio.sleep(3)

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

    # 提取 time + 最近 article 里的链接
    time_articles = await page.evaluate("""
        () => {
            const results = [];
            const seenUrls = new Set();
            const times = document.querySelectorAll("time");
            for (const t of times) {
                const dt = t.getAttribute("datetime") || "";
                // 向上找离 time 最近的 <a href="/p/...">
                let link = t.closest("a[href]");
                if (!link || !link.href.match(/\\/p\\//)) {
                    // 试试找最近的 article 再找其中的链接
                    const article = t.closest("article") || t.closest("div");
                    if (article) {
                        const links = article.querySelectorAll("a[href]");
                        for (const a of links) {
                            if (a.href.match(/\\/p\\//)) { link = a; break; }
                        }
                    }
                }
                if (!link || !link.href.match(/\\/p\\//)) continue;
                const href = link.href;
                if (seenUrls.has(href)) continue;
                seenUrls.add(href);
                // 取标题：优先 h2/h3/h4，否则取 link 文本
                const article = t.closest("article") || t.closest("div");
                let title = link.innerText?.trim() || "";
                if (article) {
                    const h = article.querySelector("h2, h3, h4");
                    if (h) title = h.innerText.trim();
                }
                results.push({ url: href, title: title.slice(0, 300), datetime: dt });
            }
            return results;
        }
    """)

    logger.info(f"[WII] 首页扫描到 {len(time_articles)} 个文章条目")

    matched = []
    for art in time_articles:
        dt = parse_wii_date(art["datetime"])
        date_source = "datetime attr"
        if not dt:
            m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", art["url"])
            if m:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                date_source = "URL path"

        if not dt:
            logger.info(f"[WII] 无法解析日期，跳过: {art['title'][:40]} | datetime='{art['datetime']}'")
            continue

        if dt.date() in target_dates:
            matched.append({
                "url": art["url"],
                "title": art["title"],
                "date": dt.strftime("%Y-%m-%d")
            })
            logger.info(f"[WII] 匹配: {art['title'][:60]} | {dt.strftime('%Y-%m-%d')}")

    return matched


# ─── 抓取单篇文章正文 ─────────────────────────────────────────────

async def scrape_wii_article(page, url: str) -> dict:
    """
    打开 beehiiv 文章页，解析每个 generic-embed--root 块，
    提取外部原文链接 + 标题摘要，再访问原站抓正文。
    返回多条独立新闻条目。
    """
    from wine_scraper import wait_for_real_content, wait_through_challenges
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3)

        status = await wait_for_real_content(page, timeout=60)
        if status == "challenge":
            await wait_through_challenges(page)
            await wait_for_real_content(page, timeout=20)
        await asyncio.sleep(2)

        # 解析所有 generic-embed--root，提取外部链接、标题、摘要、图片
        news_items = await page.evaluate("""
            () => {
                const roots = document.querySelectorAll(".generic-embed--root");
                const results = [];
                for (const root of roots) {
                    const linkEl = root.closest("a[href]") || root.querySelector("a[href]");
                    if (!linkEl) continue;
                    let href = linkEl.href || "";
                    // 跳过 WII 内部链接、作者页等
                    if (!href || href.includes("wineindustryinsight.com/authors") ||
                        href.includes("wineindustryinsight.com/subscribe") ||
                        href.includes("wineindustryinsight.com/sponsors") ||
                        href.includes("wineindustryinsight.com/advertise") ||
                        href.includes("facebook.com") || href.includes("twitter.com") ||
                        href.includes("linkedin.com") || href.includes("threads.net")) continue;

                    const titleEl = root.querySelector(".generic-embed--title");
                    const title = titleEl ? (titleEl.innerText.trim() || titleEl.querySelector("p")?.innerText.trim() || "") : "";
                    const descEl = root.querySelector(".generic-embed--description");
                    const desc = descEl ? (descEl.innerText.trim() || descEl.querySelector("p")?.innerText.trim() || "") : "";
                    const imgEl = root.querySelector("img");
                    let img = imgEl ? (imgEl.src || imgEl.getAttribute("data-src") || "") : "";
                    if (img && !img.match(/width=\\d+/) && !img.includes("worldoffinewine")) img = "";
                    results.push({ url: href, title, desc, image: img });
                }
                return results;
            }
        """)

        logger.info(f"[WII] 解析到 {len(news_items)} 条外部新闻")

        if not news_items:
            # 没有解析到外部链接，返回空
            return {"url": url, "items": [], "count": 0}

        # 对每条新闻访问原站抓正文（最多处理前5条，其余用摘要兜底）
        strong_blocklist = ["nytimes.com", "wsj.com", "ft.com", "economist.com",
                           "barrons.com", "bloomberg.com", "washingtonpost.com",
                           "latimes.com", "sjchronicle.com", "sfchronicle.com",
                           "worldoffinewine.com"]  # 加个超时多的也跳过
        MAX_EXTERNAL = 5  # 最多处理前5条
        # 先过滤已知的强反爬（不占配额）
        filtered = []
        for idx, item in enumerate(news_items):
            url = item.get("url", "")
            hostname = ""
            try:
                h = url.split("/")[2]
                hostname = h.replace("www.", "").replace("www2.", "")
            except: pass
            if hostname in strong_blocklist:
                item["content"] = item.get("desc", "")
                item["imageCount"] = 1 if item.get("image") else 0
                item["source_type"] = "summary_blocked"
                continue
            filtered.append((idx, item, hostname))

        # 只处理 filtered 中的前 MAX_EXTERNAL 个
        for i, (orig_idx, item, hostname) in enumerate(filtered[:MAX_EXTERNAL]):
            # 优先用我们自己的 scraper 抓 wineindustryadvisor.com
            if hostname == "wineindustryadvisor.com":
                from wineindustryadvisor_scraper import scrape_wia_article as _scrape_wia
                try:
                    detail = await _scrape_wia(page, item["url"])
                    item["content"] = detail.get("content", "") or item.get("desc", "")
                    item["imageCount"] = detail.get("imageCount", 0)
                    item["source_type"] = "full_wia_scraper"
                    logger.info(f"[WII] WIA scraper 成功: {item['title'][:40]}")
                except Exception as ex:
                    logger.warning(f"[WII] WIA scraper 失败: {ex}")
                    item["content"] = item.get("desc", "")
                    item["imageCount"] = 1 if item.get("image") else 0
                    item["source_type"] = "summary_fallback"
                await asyncio.sleep(1)
                continue

            logger.info(f"[WII] [{i+1}/{min(len(filtered), MAX_EXTERNAL)}] 抓取原站: {item['title'][:50]}")
            try:
                await page.goto(item["url"], wait_until="domcontentloaded", timeout=20000)
                await asyncio.sleep(3)  # 等待内容渲染

                # 等内容出现（最多等25秒）
                st = await wait_for_real_content(page, timeout=25)
                if st == "challenge":
                    # 外部站不值得解验证，直接用摘要
                    item["content"] = item.get("desc", "")
                    item["imageCount"] = 1 if item.get("image") else 0
                    item["source_type"] = "summary_challenge"
                    logger.info(f"[WII] 外部站有验证，跳过: {hostname}")
                    continue

                await asyncio.sleep(2)  # 额外等渲染完成

                content_result = await page.evaluate("""
                    () => {
                        const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE"]);
                        const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment",
                            "related","promo","banner","popup","modal","cookie","tracking","advert",
                            "navigation","nav-item","breadcrumb","pagination","widget","comment","author",
                            "meta","newsletter","subscribe","donate","tag"];
                        const skipImgPatterns = ["logo","avatar","icon","data:image","placeholder","spacer","1x1"];

                        function shouldSkipImg(src) {
                            if (!src) return true;
                            if (skipImgPatterns.some(function(p){return src.indexOf(p)!==-1;})) return true;
                            if (src.indexOf("beehiiv.com/cdn-cgi")!==-1 && !src.match(/width=\\d+/)) return true;
                            return false;
                        }

                        function normalizeUrl(src) {
                            try {
                                const u = new URL(src);
                                u.searchParams.delete("t"); u.searchParams.delete("width");
                                u.searchParams.delete("height"); u.searchParams.delete("quality");
                                u.searchParams.delete("format"); u.searchParams.delete("fit");
                                const base = u.toString().split("?")[0];
                                return base;
                            } catch(e) { return src; }
                        }

                        const seenUrls = new Set();
                        const images = [];
                        const paragraphs = [];

                        let root = document.querySelector("article");
                        if (!root) root = document.querySelector("[class*='post-content']");
                        if (!root) root = document.querySelector(".article-body");
                        if (!root) root = document.querySelector(".story-body");
                        if (!root) root = document.querySelector("main");
                        if (!root) {
                            let best = null, bestLen = 0;
                            document.querySelectorAll("div").forEach(function(d){
                                const cls = d.className || "";
                                if (cls.indexOf("nav")!==-1 || cls.indexOf("menu")!==-1 ||
                                    cls.indexOf("footer")!==-1 || cls.indexOf("sidebar")!==-1) return;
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
                                if (norm && !seenUrls.has(norm)) { seenUrls.add(norm); images.push(src); }
                            });

                            const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                            let node;
                            while ((node = walker.nextNode())) {
                                if (skipTags.has(node.tagName.toUpperCase())) continue;
                                const cn = (node.className && typeof node.className === "string" ? node.className : "").toLowerCase();
                                if (skipClasses.some(function(c){return cn.indexOf(c)!==-1;})) continue;
                                const tag = node.tagName.toUpperCase();
                                if (tag === "IMG") {
                                    let src = node.src || (node.getAttribute ? node.getAttribute("data-src") : "") || "";
                                    if (src && !shouldSkipImg(src)) {
                                        const norm = normalizeUrl(src);
                                        if (norm && !seenUrls.has(norm)) { seenUrls.add(norm); images.push(src); }
                                    }
                                } else if (["P","H1","H2","H3","H4","H5","H6","BLOCKQUOTE","LI"].indexOf(tag)!==-1) {
                                    const el = node;
                                    const txt = (el.innerText || "").trim().replace(/\\s+/g, " ");
                                    if (txt.length > 20) paragraphs.push(txt);
                                } else if ((tag === "DIV" || tag === "SECTION") && !node.querySelector("div")) {
                                    const el = node;
                                    const txt = (el.innerText || "").trim().replace(/\\s+/g, " ");
                                    if (txt.length > 80) paragraphs.push(txt);
                                }
                            }
                        }

                        // 组装图文交替格式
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
                item["content"] = content_result.get("text", "") if content_result else ""
                item["imageCount"] = content_result.get("imageCount", 0) if content_result else 0
                item["source_type"] = "full_content"

            except Exception as ex:
                logger.warning(f"[WII] 原站抓取失败 {item['url']}: {ex}")
                item["content"] = item.get("desc", "")
                item["imageCount"] = 1 if item.get("image") else 0
                item["source_type"] = "summary_fallback"

            await asyncio.sleep(1)

        # 超出配额的条目用摘要兜底
        for _, item, _ in filtered[MAX_EXTERNAL:]:
            if "content" not in item:
                item["content"] = item.get("desc", "")
                item["imageCount"] = 1 if item.get("image") else 0
                item["source_type"] = "summary_limit"

        # 组装返回
        wii_title = await page.evaluate("() => document.querySelector('h1')?.innerText || ''")
        return {
            "url": url,
            "title": wii_title,
            "items": news_items,
            "count": len(news_items),
        }

    except Exception as e:
        logger.exception("WII scrape_wii_article 异常")
        return {"url": url, "items": [], "count": 0, "error": str(e)}


# ─── 批量接口 ─────────────────────────────────────────────────────

async def do_get_wii_articles_by_date(req: WII_ArticlesByDateRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[WII] 目标日期: {target_dates}")

        articles = await scan_wii_home_urls(page, target_dates)
        logger.info(f"[WII] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        # scrape_wii_article 返回多个外部新闻条目（每条 // 分隔的新闻独立一条）
        # 扁平收集所有条目
        all_items = []
        for art in articles:
            logger.info(f"[WII] 抓取 WII 列表页: {art['title'][:60]}")
            result = await scrape_wii_article(page, art["url"])
            wii_items = result.get("items", [])
            for item in wii_items:
                all_items.append({
                    "wii_url": art["url"],
                    "wii_date": art["date"],
                    "source_url": item.get("url", ""),
                    "title": item.get("title", ""),
                    "summary": item.get("desc", ""),
                    "content": item.get("content", ""),
                    "image": item.get("image", ""),
                    "imageCount": item.get("imageCount", 0),
                })
            await asyncio.sleep(1)

        return {"success": True, "count": len(all_items), "articles": all_items}
    except Exception as e:
        logger.exception("WII 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
