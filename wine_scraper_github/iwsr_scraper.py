"""
IWSR Insight 文章抓取模块
- 目录页: https://www.theiwsr.com/insight/
- 文章页: https://www.theiwsr.com/insight/{slug}
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class IWSR_ArticlesByDateRequest(BaseModel):
    days_back: int = 1
    timeout: int = 60


class IWSR_ArticleRequest(BaseModel):
    url: str
    timeout: int = 60


# ─── 从目录页扫描文章（含图片）────────────────────────────────────

# ─── 通过 RSS 获取文章列表（备用）────────────────────────────────────

async def fetch_iwsr_feed_articles(target_dates: set) -> list[dict]:
    """
    通过 RSS 订阅源获取 IWSR Insight 文章列表，按日期过滤。
    订阅源: https://www.theiwsr.com/feed/
    """
    import feedparser
    import ssl

    feed_url = "https://www.theiwsr.com/feed/"

    def _fetch():
        import urllib.request
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
            return resp.read().decode("utf-8")

    xml_text = None
    for attempt in range(3):
        try:
            xml_text = await asyncio.to_thread(_fetch)
            break
        except Exception as ex:
            logger.warning(f"[IWSR] 订阅源获取失败 (尝试 {attempt+1}/3): {ex}")
            if attempt < 2:
                await asyncio.sleep(3)
            continue

    if xml_text is None:
        logger.warning("[IWSR] 订阅源获取最终失败")
        return []

    feed = feedparser.parse(xml_text)
    logger.info(f"[IWSR] 订阅源解析到 {len(feed.entries)} 条记录")

    matched = []
    for entry in feed.entries:
        link = entry.get("link", "")
        if not link or "/insight/" not in link:
            continue

        title = entry.get("title", "")
        date_str = entry.get("published") or entry.get("updated") or ""

        dt = None
        if date_str:
            try:
                dt_str = date_str.replace(" +0000", " +0000").replace(" +0000", "")
                dt = datetime.strptime(dt_str, "%a, %d %b %Y %H:%M:%S %z")
                dt = dt.replace(tzinfo=None)
            except Exception:
                pass

        if not dt:
            try:
                dt = datetime.strptime(date_str[:25], "%a, %d %b %Y %H:%M:%S")
            except Exception:
                pass

        if not dt:
            logger.info(f"[IWSR] 无法解析日期，跳过: {title[:40]}")
            continue

        if dt.date() in target_dates:
            matched.append({
                "url": link,
                "title": title.strip()[:300],
                "date": dt.strftime("%Y-%m-%d"),
                "thumbnail": "",  # RSS 没有图片，后续从 og:image 获取
            })
            logger.info(f"[IWSR] RSS 匹配: {title[:60]} | {dt.strftime('%Y-%m-%d')}")

    return matched


# ─── 从目录页扫描文章（含图片）────────────────────────────────────

async def scan_iwsr_listing(page, target_dates: set) -> list[dict]:
    """
    访问 https://www.theiwsr.com/insight/ 目录页，
    从文章卡片提取标题、链接、日期、主图。
    如果目录页无法访问，尝试 RSS 订阅源作为备用。
    """
    from wine_scraper import wait_for_real_content, wait_through_challenges

    try:
        await page.goto("https://www.theiwsr.com/insight/",
                        wait_until="commit", timeout=30000)
    except Exception as ex:
        logger.warning(f"[IWSR] 目录页访问失败，改用 RSS: {ex}")
        return await fetch_iwsr_feed_articles(target_dates)

    status = await wait_for_real_content(page, timeout=60)
    if status == "challenge":
        passed = await wait_through_challenges(page)
        if not passed:
            logger.warning("[IWSR] 验证未能通过")
        else:
            await wait_for_real_content(page, timeout=20)
    elif status == "timeout":
        logger.warning("[IWSR] 等待内容加载超时")

    await asyncio.sleep(3)

    # 关闭 cookie 弹窗
    try:
        btns = await page.query_selector_all("button")
        for b in btns:
            t = await b.inner_text()
            if any(x in t for x in ["Accept", "Cookie", "agree", "Allow"]):
                await b.click()
                break
        await asyncio.sleep(2)
    except Exception:
        pass

    matched = []
    page_num = 1

    for _ in [1]:
        # 用 JS 提取当前页所有文章卡片（只看第一页）
        cards = await page.evaluate("""
            () => {
                const results = [];
                const seen = new Set();

                // IWSR insight 页面结构：文章卡片是 <a> 链接周围的容器
                const links = document.querySelectorAll('a[href*="/insight/"]');
                for (const link of links) {
                    const href = link.href.split('?')[0].replace(/\\/$/, '');
                    if (!href.includes('/insight/') || href.includes('/page/') || href.endsWith('/insight/')) continue;
                    if (seen.has(href)) continue;
                    seen.add(href);

                    // 找卡片容器：往上找有意义的父级
                    let card = link.closest('[class*="card"], [class*="item"], [class*="post"], li, .copy, [class*="image full-width"]');
                    if (!card) card = link.closest('div[class]');
                    if (!card) card = link.parentElement;
                    if (!card) continue;

                    // 从卡片文本中提取日期和标题
                    const cardText = (card.innerText || '').trim();
                    const lines = cardText.split('\\n').filter(l => l.trim());

                    // 第一行通常是日期: DD/MM/YYYY
                    let dateStr = '';
                    let title = (link.innerText || link.textContent || '').trim();
                    for (const line of lines) {
                        const m = line.trim().match(/^(\\d{2}\\/\\d{2}\\/\\d{4})$/);
                        if (m) { dateStr = m[1]; break; }
                    }

                    // 如果链接文本为空，从卡片文本中取
                    if (!title && lines.length > 1) {
                        title = lines[1].trim().slice(0, 300);
                    } else if (!title && lines.length > 0) {
                        title = lines[0].trim().slice(0, 300);
                    }

                    // 图片
                    let imgUrl = '';
                    const img = card.querySelector('img');
                    if (img) {
                        imgUrl = img.getAttribute('data-src') || img.getAttribute('data-lazy-src') || img.src || '';
                        if (imgUrl) {
                            const srcset = img.getAttribute('srcset') || img.srcset || '';
                            if (srcset) {
                                const parts = srcset.split(',').map(p => p.trim().split(' ')[0])
                                    .filter(u => u && (u.startsWith('http') || u.startsWith('//')));
                                if (parts.length > 0) imgUrl = parts[parts.length - 1]; // largest
                            }
                        }
                    }

                    if (title && href) {
                        results.push({ url: href, title: title.slice(0, 300), dateStr: dateStr, imgUrl: imgUrl || '' });
                    }
                }
                return results;
            }
        """)

        logger.info(f"[IWSR] 第 {page_num} 页，找到 {len(cards)} 个文章卡片")

        for card in cards:
            # 解析日期
            dt = None
            date_str = card["dateStr"]
            if date_str:
                m = re.search(r"(\d{4})-(\d{2})-(\d{2})", date_str)
                if m:
                    dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                else:
                    for fmt in ("%d/%m/%Y", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
                        try:
                            dt = datetime.strptime(date_str.strip(), fmt)
                            break
                        except ValueError:
                            pass

            # 兜底：从 URL slug 解析日期
            if not dt:
                m = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", card["url"])
                if m:
                    dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))

            if not dt:
                logger.info(f"[IWSR] 无法解析日期，跳过: {card['title'][:40]}")
                continue

            # 清理图片 URL
            img_url = card["imgUrl"] or ""
            if img_url:
                if img_url.startswith("//"):
                    img_url = "https:" + img_url
                img_lower = img_url.lower()
                if any(x in img_lower for x in ["logo", "avatar", "icon", "data:image", "placeholder", "spacer"]):
                    img_url = ""

            logger.info(f"[IWSR] 匹配: {card['title'][:50]} | {dt.strftime('%Y-%m-%d')} | 图: {img_url[:80] if img_url else '无'}")
            matched.append({
                "url": card["url"],
                "title": card["title"],
                "date": dt.strftime("%Y-%m-%d"),
                "thumbnail": img_url,
            })

        # 不翻页，只看第一页

    return matched


# ─── 抓取单篇文章正文 ──────────────────────────────────────────────

async def scrape_iwsr_article(page, url: str) -> dict:
    """
    打开文章页，提取正文（图片：xxx\\n正文：xxx 格式）。
    """
    from wine_scraper import wait_for_real_content, wait_through_challenges

    title = ""
    content_text = ""
    img_count = 0

    try:
        await page.goto(url, wait_until="commit", timeout=30000)
        await asyncio.sleep(2)

        # 关闭 cookie 弹窗
        try:
            btns = await page.query_selector_all("button")
            for b in btns:
                t = await b.inner_text()
                if any(x in t for x in ["Accept", "Cookie", "agree", "Allow"]):
                    await b.click()
                    break
            await asyncio.sleep(1)
        except Exception:
            pass

        status = await wait_for_real_content(page, timeout=30)
        if status == "challenge":
            passed = await wait_through_challenges(page)
            if not passed:
                logger.warning("[IWSR] 验证未能通过")
            await wait_for_real_content(page, timeout=20)
        elif status == "timeout":
            logger.warning("[IWSR] 页面内容加载超时")

        await asyncio.sleep(3)

        try:
            title = await page.evaluate(
                "() => { try { const h = document.querySelector('h1'); return (h && h.innerText) ? h.innerText : (document.querySelector('.entry-title') ? document.querySelector('.entry-title').innerText : (document.title || '')); } catch(e) { return document.title || ''; } }"
            )
        except Exception:
            pass

        try:
            content_result = await page.evaluate("""
                () => {
                    const seen = new Set();
                    const images = [];
                    const paragraphs = [];
                    const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE","NOSCRIPT"]);
                    const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment",
                        "promo","banner","popup","modal","cookie","tracking","advert",
                        "breadcrumb","pagination","widget","author",
                        "meta","newsletter","subscribe","donate","tag","print","email",
                        "hamburger","cta-button","smallprint","header-featured"];
                    const skipImgPatterns = ["logo","avatar","icon","data:image","placeholder","spacer","1x1","ad ","advertisement","favicon"];

                    function shouldSkipImg(src) {
                        if (!src) return true;
                        src = src.toLowerCase();
                        if (skipImgPatterns.some(function(p){return src.indexOf(p)!==-1;})) return true;
                        return false;
                    }

                    function extractImgUrl(img) {
                        // 1. 先检查 srcset
                        const srcset = img.srcset || "";
                        if (srcset) {
                            const parts_s = srcset.split(',').map(function(p){return p.trim().split(' ')[0];})
                                .filter(function(u){return u && !u.includes('data:image') && !u.includes('logo') && !u.includes('avatar') && !u.includes('icon') && !u.includes('/_next/placeholder');});
                            let best = '';
                            for (const u of parts_s) {
                                if (u.includes('/_next/image')) {
                                    try {
                                        const rawUrl = u.split('?')[1] ? new URLSearchParams(u.split('?')[1]).get('url') : '';
                                        if (rawUrl && !rawUrl.includes('logo') && !rawUrl.includes('avatar')) { best = u; }
                                    } catch(e) {}
                                } else if ((u.startsWith('http://') || u.startsWith('https://')) && !seen.has(u)) { best = u; }
                            }
                            if (best) return best;
                        }
                        // 2. data-src 懒加载
                        let src = img.getAttribute ? (img.getAttribute("data-src") || img.getAttribute("data-lazy-src") || "") : "";
                        if (!src) src = img.src || "";
                        if (!src) return "";
                        // 3. Next.js /_next/image?url=...
                        if (src.includes('/_next/image?url=')) {
                            try {
                                const rawUrl = new URLSearchParams(src.split('?')[1]).get('url');
                                if (rawUrl) return src;
                            } catch(e) {}
                        }
                        return src;
                    }

                    function normalizeUrl(src) {
                        if (!src) return "";
                        try {
                            if (src.includes('/_next/image?url=')) {
                                try {
                                    const rawUrl = new URLSearchParams(src.split('?')[1]).get('url');
                                    if (rawUrl) return rawUrl;
                                } catch(e) {}
                            }
                            const u = new URL(src);
                            u.searchParams.delete("t"); u.searchParams.delete("width");
                            u.searchParams.delete("height"); u.searchParams.delete("quality");
                            u.searchParams.delete("format"); u.searchParams.delete("fit");
                            u.searchParams.delete("url");
                            return u.toString().split("?")[0];
                        } catch(e) { return src; }
                    }

                    // 找文章主体
                    let root = document.querySelector("article");
                    if (!root) root = document.querySelector(".single-layouts");
                    if (!root) root = document.querySelector(".single-featured");
                    if (!root) root = document.querySelector(".article-body");
                    if (!root) root = document.querySelector(".post-content");
                    if (!root) root = document.querySelector(".entry-content");
                    if (!root) root = document.querySelector("main");
                    if (!root) {
                        let best = null, bestLen = 0;
                        document.querySelectorAll("div").forEach(function(d){
                            const cls = (d.className || "").toString();
                            if (cls.toLowerCase().indexOf("nav")!==-1 || cls.toLowerCase().indexOf("menu")!==-1 ||
                                cls.toLowerCase().indexOf("footer")!==-1 || cls.toLowerCase().indexOf("sidebar")!==-1) return;
                            const txt = d.innerText || "";
                            if (txt.length > bestLen && txt.length > 300) { bestLen = txt.length; best = d; }
                        });
                        root = best;
                    }

                    if (root) {
                        root.querySelectorAll("img").forEach(function(img){
                            const src = extractImgUrl(img);
                            if (!src || shouldSkipImg(src)) return;
                            const norm = normalizeUrl(src);
                            if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                        });
                        root.querySelectorAll("figure img").forEach(function(img){
                            const src = extractImgUrl(img);
                            if (!src || shouldSkipImg(src)) return;
                            const norm = normalizeUrl(src);
                            if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                        });

                        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                        let node;
                        while ((node = walker.nextNode())) {
                            if (skipTags.has(node.tagName.toUpperCase())) continue;
                            const cn = (node.className && typeof node.className === "string" ? node.className : "").toLowerCase();
                            if (skipClasses.some(function(c){return cn.indexOf(c)!==-1;})) continue;
                            const tag = node.tagName.toUpperCase();
                            if (tag === "IMG") {
                                const src = extractImgUrl(node);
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
                    for (let i=0; i<images.length; i++) {
                        parts.push('图片：' + images[i]);
                    }
                    for (let i=0; i<paragraphs.length; i++) {
                        parts.push('正文：' + paragraphs[i]);
                    }
                    return { text: parts.join("\\n"), imageCount: images.length };
                }
            """)
            if content_result:
                content_text = content_result.get("text", "") or ""
                img_count = content_result.get("imageCount", 0) or 0
        except Exception as ex:
            logger.warning(f"[IWSR] 内容提取失败: {ex}")

    except Exception as e:
        logger.exception("IWSR scrape_iwsr_article 异常")

    return {
        "url": url,
        "title": title,
        "content": content_text,
        "imageCount": img_count,
    }


# ─── 批量接口 ─────────────────────────────────────────────────────

async def do_get_iwsr_articles_by_date(req: IWSR_ArticlesByDateRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        today = datetime.now().date()
        target_dates = {today - timedelta(days=i) for i in range(1, req.days_back + 1)}
        logger.info(f"[IWSR] 目标日期: {target_dates}")

        articles = await scan_iwsr_listing(page, target_dates)
        logger.info(f"[IWSR] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        results = []
        for art in articles:
            logger.info(f"[IWSR] 抓取正文: {art['title'][:60]}")
            article_page = await new_stealth_page(context)
            try:
                detail = await scrape_iwsr_article(article_page, art["url"])
                thumb = art.get("thumbnail", "")

                # 如果目录页无图，尝试 og:image
                if not thumb:
                    try:
                        og_img = await article_page.evaluate(
                            "() => { const m = document.querySelector(\"meta[property='og:image']\"); return m ? (m.getAttribute('content') || '') : ''; }"
                        )
                        if og_img:
                            thumb = og_img
                            logger.info(f"[IWSR] 使用 og:image: {og_img[:80]}")
                    except Exception:
                        pass

                # 收集所有图片
                all_images = []
                if thumb:
                    all_images.append(thumb)
                body_lines = detail.get("content", "").split("\n")
                for line in body_lines:
                    if line.startswith("图片："):
                        img_url = line.replace("图片：", "").strip()
                        if img_url and img_url not in all_images:
                            all_images.append(img_url)

                results.append({
                    "url": art["url"],
                    "title": art["title"],
                    "date": art["date"],
                    "thumbnail": thumb,
                    "content": detail.get("content", ""),
                    "imageCount": len(all_images),
                    "images": all_images,
                })
                logger.info(f"[IWSR] 完成: {art['title'][:40]} | thumbnail={thumb[:60] if thumb else '无'} | imageCount={len(all_images)}")
            finally:
                await article_page.close()
            await asyncio.sleep(1)

        return {"success": True, "count": len(results), "articles": results}
    except Exception as e:
        logger.exception("IWSR 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


# ─── 单篇接口 ─────────────────────────────────────────────────────

async def do_get_iwsr_article(req: IWSR_ArticleRequest) -> dict:
    from wine_scraper import wait_for_real_content, wait_through_challenges

    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        logger.info(f"[IWSR] 抓取单篇: {req.url}")
        await page.goto(req.url, wait_until="commit", timeout=30000)
        await asyncio.sleep(2)

        # 关闭 cookie 弹窗
        try:
            btns = await page.query_selector_all("button")
            for b in btns:
                t = await b.inner_text()
                if any(x in t for x in ["Accept", "Cookie", "agree", "Allow"]):
                    await b.click()
                    break
            await asyncio.sleep(1)
        except Exception:
            pass

        status = await wait_for_real_content(page, timeout=30)
        if status == "challenge":
            passed = await wait_through_challenges(page)
            if not passed:
                logger.warning("[IWSR] 验证未能通过")
            await wait_for_real_content(page, timeout=20)
        elif status == "timeout":
            logger.warning("[IWSR] 页面内容加载超时")

        await asyncio.sleep(3)

        try:
            title = await page.evaluate(
                "() => { try { const h = document.querySelector('h1'); return (h && h.innerText) ? h.innerText : (document.querySelector('.entry-title') ? document.querySelector('.entry-title').innerText : (document.title || '')); } catch(e) { return document.title || ''; } }"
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
                const skipTags = new Set(["SCRIPT","STYLE","IFRAME","FORM","NAV","HEADER","FOOTER","ASIDE","NOSCRIPT"]);
                const skipClasses = ["sidebar","nav","menu","footer","header","social","share","comment",
                    "promo","banner","popup","modal","cookie","tracking","advert",
                    "breadcrumb","pagination","widget","author",
                    "meta","newsletter","subscribe","donate","tag","print","email",
                    "hamburger","cta-button","smallprint","header-featured"];
                const skipImgPatterns = ["logo","avatar","icon","data:image","placeholder","spacer","1x1","ad ","advertisement","favicon"];

                function shouldSkipImg(src) {
                    if (!src) return true;
                    src = src.toLowerCase();
                    if (skipImgPatterns.some(function(p){return src.indexOf(p)!==-1;})) return true;
                    return false;
                }

                function extractImgUrl(img) {
                    const srcset = img.srcset || "";
                    if (srcset) {
                        const parts_s = srcset.split(',').map(function(p){return p.trim().split(' ')[0];})
                            .filter(function(u){return u && !u.includes('data:image') && !u.includes('logo') && !u.includes('avatar') && !u.includes('icon') && !u.includes('/_next/placeholder');});
                        let best = '';
                        for (const u of parts_s) {
                            if (u.includes('/_next/image')) {
                                try {
                                    const rawUrl = u.split('?')[1] ? new URLSearchParams(u.split('?')[1]).get('url') : '';
                                    if (rawUrl && !rawUrl.includes('logo') && !rawUrl.includes('avatar')) { best = u; }
                                } catch(e) {}
                            } else if ((u.startsWith('http://') || u.startsWith('https://')) && !seen.has(u)) { best = u; }
                        }
                        if (best) return best;
                    }
                    let src = img.getAttribute ? (img.getAttribute("data-src") || img.getAttribute("data-lazy-src") || "") : "";
                    if (!src) src = img.src || "";
                    if (!src) return "";
                    if (src.includes('/_next/image?url=')) {
                        try {
                            const rawUrl = new URLSearchParams(src.split('?')[1]).get('url');
                            if (rawUrl) return src;
                        } catch(e) {}
                    }
                    return src;
                }

                function normalizeUrl(src) {
                    if (!src) return "";
                    try {
                        if (src.includes('/_next/image?url=')) {
                            try {
                                const rawUrl = new URLSearchParams(src.split('?')[1]).get('url');
                                if (rawUrl) return rawUrl;
                            } catch(e) {}
                        }
                        const u = new URL(src);
                        u.searchParams.delete("t"); u.searchParams.delete("width");
                        u.searchParams.delete("height"); u.searchParams.delete("quality");
                        u.searchParams.delete("format"); u.searchParams.delete("fit");
                        u.searchParams.delete("url");
                        return u.toString().split("?")[0];
                    } catch(e) { return src; }
                }

                let root = document.querySelector("article");
                if (!root) root = document.querySelector(".single-layouts");
                if (!root) root = document.querySelector(".single-featured");
                if (!root) root = document.querySelector(".article-body");
                if (!root) root = document.querySelector(".post-content");
                if (!root) root = document.querySelector(".entry-content");
                if (!root) root = document.querySelector("main");
                if (!root) {
                    let best = null, bestLen = 0;
                    document.querySelectorAll("div").forEach(function(d){
                        const cls = (d.className || "").toString();
                        if (cls.toLowerCase().indexOf("nav")!==-1 || cls.toLowerCase().indexOf("menu")!==-1 ||
                            cls.toLowerCase().indexOf("footer")!==-1 || cls.toLowerCase().indexOf("sidebar")!==-1) return;
                        const txt = d.innerText || "";
                        if (txt.length > bestLen && txt.length > 300) { bestLen = txt.length; best = d; }
                    });
                    root = best;
                }

                if (root) {
                    root.querySelectorAll("img").forEach(function(img){
                        const src = extractImgUrl(img);
                        if (!src || shouldSkipImg(src)) return;
                        const norm = normalizeUrl(src);
                        if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                    });
                    root.querySelectorAll("figure img").forEach(function(img){
                        const src = extractImgUrl(img);
                        if (!src || shouldSkipImg(src)) return;
                        const norm = normalizeUrl(src);
                        if (norm && !seen.has(norm)) { seen.add(norm); images.push(src); }
                    });

                    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
                    let node;
                    while ((node = walker.nextNode())) {
                        if (skipTags.has(node.tagName.toUpperCase())) continue;
                        const cn = (node.className && typeof node.className === "string" ? node.className : "").toLowerCase();
                        if (skipClasses.some(function(c){return cn.indexOf(c)!==-1;})) continue;
                        const tag = node.tagName.toUpperCase();
                        if (tag === "IMG") {
                            const src = extractImgUrl(node);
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
                for (let i=0; i<images.length; i++) {
                    parts.push('图片：' + images[i]);
                }
                for (let i=0; i<paragraphs.length; i++) {
                    if (paragraphs[i].length < 20) continue;
                    parts.push('正文：' + paragraphs[i]);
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
        logger.exception("IWSR do_get_iwsr_article 异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
