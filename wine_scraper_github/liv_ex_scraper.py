"""
Liv-ex Blog 文章抓取模块
访问 https://www.liv-ex.com/resources/category/blog/ 博客列表页，
解析每个 article 卡片，通过 URL slug 解析日期，再点进文章获取正文+图片。
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class LivEx_ArticlesByDateRequest(BaseModel):
    days_back: int = 1
    timeout: int = 60


# ─── 日期解析 ─────────────────────────────────────────────────────

def parse_livex_slug_date(url: str) -> Optional[datetime]:
    """从 URL slug 解析文章日期，如 /talking-trade-17th-of-april-... → April 17"""
    # 匹配: 17th-of-april, 10th-of-april, 30th-of-march, 23rd-of-march 等
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)-of-(\w+)", url, re.I)
    if not m:
        return None
    day = int(m.group(1))
    month_str = m.group(2).lower()
    month_map = {"january": 1, "february": 2, "march": 3, "april": 4,
                 "may": 5, "june": 6, "july": 7, "august": 8,
                 "september": 9, "october": 10, "november": 11, "december": 12}
    month = month_map.get(month_str)
    if not month:
        return None
    # 文章年份取当前年份（博客文章通常是当年的）
    year = datetime.now().year
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


# ─── 扫描列表页 ─────────────────────────────────────────────────────

async def scan_livex_listing(page, target_dates: set) -> list[dict]:
    """
    访问博客列表页第一页，收集文章链接，再逐个进文章页提取发布日期筛选。
    因为 Liv-ex 列表卡片不显示日期，只能从文章页 meta 标签获取。
    """
    from wine_scraper import wait_for_real_content, wait_through_challenges

    await page.goto("https://www.liv-ex.com/resources/category/blog/",
                    wait_until="domcontentloaded", timeout=45000)

    status = await wait_for_real_content(page, timeout=60)
    if status == "challenge":
        passed = await wait_through_challenges(page)
        if not passed:
            logger.warning("[LivEx] 验证未能通过")
        else:
            await wait_for_real_content(page, timeout=20)
    elif status == "timeout":
        logger.warning("[LivEx] 等待内容加载超时")

    await asyncio.sleep(3)

    # 关闭 cookie 弹窗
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

    # 从列表页收集所有文章链接和标题
    candidates = await page.evaluate("""
        () => {
            const articles = document.querySelectorAll('article');
            const results = [];
            for (const art of articles) {
                const link = art.querySelector('a[href]');
                if (!link) continue;
                const href = link.href;
                if (!href || !href.includes('liv-ex.com')) continue;
                const norm = href.split('?')[0].replace(/\\/$/, '');
                const titleEl = art.querySelector('h5, h4, h3');
                const title = titleEl ? titleEl.innerText.trim().slice(0, 200) : '';
                results.push({href: norm, title});
            }
            return results;
        }
    """)

    logger.info(f"[LivEx] 列表页收集到 {len(candidates)} 个候选文章")

    # 逐个访问文章页提取日期
    matched = []
    for c in candidates:
        try:
            await page.goto(c["href"], wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(2)

            pub_date_str = await page.evaluate("""
                () => {
                    const meta = document.querySelector('meta[property="article:published_time"]');
                    return meta ? meta.getAttribute('content') : '';
                }
            """)

            if not pub_date_str:
                logger.info(f"[LivEx] 无发布日期: {c['title'][:40]}")
                continue

            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", pub_date_str)
            if not m:
                continue

            pub_date = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()

            if pub_date in target_dates:
                matched.append({
                    "url": c["href"],
                    "title": c["title"][:200],
                    "date": pub_date.strftime("%Y-%m-%d")
                })
                logger.info(f"[LivEx] 匹配: {c['title'][:50]} | {pub_date}")
            else:
                logger.info(f"[LivEx] 日期不匹配: {pub_date} (目标: {target_dates})")

        except Exception as e:
            logger.info(f"[LivEx] 检查文章失败: {c.get('href', '')[:60]} - {e}")
            continue

    return matched


# ─── 抓取单篇文章正文+图片 ─────────────────────────────────────────────

async def scrape_livex_article(page, url: str) -> dict:
    """
    打开 Liv-ex 文章页，提取正文段落和所有图片。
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

        result = await page.evaluate("""
            () => {
                const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE","NOSCRIPT"]);
                const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment",
                    "related","promo","banner","popup","modal","cookie","tracking","advert",
                    "navigation","breadcrumb","pagination","widget","author","meta",
                    "newsletter","subscribe","donate","tag","share","print"];
                const skipImgPatterns = ["logo","avatar","icon","data:image","placeholder","spacer","1x1","favicon"];

                function shouldSkipImg(src) {
                    if (!src) return true;
                    const s = src.toLowerCase();
                    if (skipImgPatterns.some(p => s.indexOf(p) !== -1)) return true;
                    if (s.indexOf("emoji") !== -1) return true;
                    return false;
                }

                function normalizeUrl(src) {
                    try {
                        const u = new URL(src);
                        // 去掉 QueryLite 等参数
                        u.searchParams.delete("t"); u.searchParams.delete("width");
                        u.searchParams.delete("height"); u.searchParams.delete("quality");
                        u.searchParams.delete("format"); u.searchParams.delete("fit");
                        u.searchParams.delete("io");
                        return u.toString().split("?")[0];
                    } catch(e) { return src; }
                }

                // 找文章主体
                let root = document.querySelector("article");
                if (!root) root = document.querySelector(".post-content, .article-body, .entry-content, [class*='content']");
                if (!root) {
                    let best = null, bestLen = 0;
                    document.querySelectorAll("div, section").forEach(d => {
                        const cls = (d.className || "").toLowerCase();
                        if (cls.indexOf("nav") !== -1 || cls.indexOf("menu") !== -1 ||
                            cls.indexOf("footer") !== -1 || cls.indexOf("sidebar") !== -1) return;
                        const txt = d.innerText || "";
                        if (txt.length > bestLen && txt.length > 200) { bestLen = txt.length; best = d; }
                    });
                    root = best;
                }

                const seenUrls = new Set();
                const images = [];
                const paragraphs = [];

                if (root) {
                    // 先收集图片
                    root.querySelectorAll("img").forEach(img => {
                        let src = img.src || (img.getAttribute ? img.getAttribute("data-src") : "") || "";
                        if (!src || shouldSkipImg(src)) return;
                        const norm = normalizeUrl(src);
                        if (norm && !seenUrls.has(norm)) { seenUrls.add(norm); images.push(src); }
                    });

                    // 收集正文段落
                    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                    let node;
                    while ((node = walker.nextNode())) {
                        if (skipTags.has(node.tagName.toUpperCase())) continue;
                        const cn = (node.className && typeof node.className === "string" ? node.className : "").toLowerCase();
                        if (skipClasses.some(c => cn.indexOf(c) !== -1)) continue;
                        const tag = node.tagName.toUpperCase();
                        if (tag === "IMG") {
                            let src = node.src || (node.getAttribute ? node.getAttribute("data-src") : "") || "";
                            if (src && !shouldSkipImg(src)) {
                                const norm = normalizeUrl(src);
                                if (norm && !seenUrls.has(norm)) { seenUrls.add(norm); images.push(src); }
                            }
                        } else if (["P", "H2", "H3", "H4", "H5", "H6", "BLOCKQUOTE", "LI"].indexOf(tag) !== -1) {
                            const txt = (node.innerText || "").trim().replace(/\\s+/g, " ");
                            if (txt.length > 15) paragraphs.push(txt);
                        } else if ((tag === "DIV" || tag === "SECTION") && !node.querySelector("div")) {
                            const txt = (node.innerText || "").trim().replace(/\\s+/g, " ");
                            if (txt.length > 60) paragraphs.push(txt);
                        }
                    }
                }

                // 组装图文交替格式
                const parts = [];
                let last_was_image = false;
                for (let i = 0; i < images.length; i++) {
                    parts.push('图片：' + images[i]);
                }
                for (let i = 0; i < paragraphs.length; i++) {
                    if (paragraphs[i].length < 20) continue;
                    parts.push((last_was_image ? "正文：" : "") + paragraphs[i]);
                    last_was_image = false;
                }
                return { text: parts.join("\\n"), imageCount: images.length };
            }
        """)

        return {
            "content": result.get("text", "") if result else "",
            "imageCount": result.get("imageCount", 0) if result else 0,
        }

    except Exception as e:
        logger.warning(f"[LivEx] 文章抓取失败 {url}: {e}")
        return {"content": "", "imageCount": 0}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_livex_articles_by_date(req: LivEx_ArticlesByDateRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[LivEx] 目标日期: {target_dates}")

        # 扫描列表页
        articles = await scan_livex_listing(page, target_dates)
        logger.info(f"[LivEx] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [],
                    "message": "未找到匹配日期的文章"}

        # 逐篇抓取正文
        results = []
        for art in articles:
            logger.info(f"[LivEx] 抓取: {art['title'][:50]}")
            detail = await scrape_livex_article(page, art["url"])
            results.append({
                "url": art["url"],
                "title": art["title"],
                "date": art["date"],
                "content": detail.get("content", ""),
                "imageCount": detail.get("imageCount", 0),
            })
            await asyncio.sleep(1)

        return {"success": True, "count": len(results), "articles": results}

    except Exception as e:
        logger.exception("LivEx 批量抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
