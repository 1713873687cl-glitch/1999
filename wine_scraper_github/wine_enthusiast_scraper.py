"""
Wine Enthusiast 文章抓取模块
支持：
- 按日期范围自动扫描首页 The Latest Serving 区块文章
- 抓取单篇文章正文
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from edge_connector import connect_edge, new_stealth_page, extract_article_content

logger = logging.getLogger(__name__)


# ─── 请求模型 ─────────────────────────────────────────────────────

class WEArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class WEArticlesByDateRequest(BaseModel):
    """按日期范围抓取所有匹配文章"""
    days_back: int = 1  # 默认抓取昨天(today-1)的文章
    timeout: int = 60


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_we_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 Wine Enthusiast 文章日期字符串，返回 datetime。
    支持格式如：Apr 15, 2025 / April 15, 2025 / 2025-04-15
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
    # 处理 "Month Day, Year" 格式 (如 "April 15, 2025")
    for fmt in (
        "%B %d, %Y",       # April 15, 2025
        "%b %d, %Y",       # Apr 15, 2025
        "%d %B %Y",        # 15 April 2025
        "%d %b %Y",        # 15 Apr 2025
        "%Y-%m-%d",        # 2025-04-15
        "%Y/%m/%d",        # 2025/04/15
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

async def scan_we_homepage(page, target_dates: list[datetime]) -> list[dict]:
    """
    扫描 Wine Enthusiast 杂志首页，只获取 "The Latest Serving" 区块的文章。
    只看首页当前展示的文章。
    """
    await page.goto("https://www.wineenthusiast.com/magazine/", wait_until="domcontentloaded", timeout=60000)
    await asyncio.sleep(5)

    # 关 cookie 弹窗
    try:
        all_btns = await page.query_selector_all("button")
        for b in all_btns:
            t = await b.inner_text()
            if "Accept" in t or "accept" in t.lower():
                await b.click()
                logger.info("[WE扫描] 已关闭 cookie 弹窗")
                break
        await asyncio.sleep(2)
    except Exception:
        pass

    year_hint = datetime.now().year

    # 用 JS 一次性提取 "The Latest Serving" 区块下所有文章卡片
    articles_data = await page.evaluate("""
        () => {
            const h = document.querySelector("h2#h-the-latest-serving");
            if (!h) return JSON.stringify({error: "h2 not found", links: []});

            // 向上找区块容器
            let section = h;
            for (let i = 0; i < 10; i++) {
                section = section.parentElement;
                if (!section) break;
                if (section.tagName === "SECTION" || section.tagName === "MAIN") break;
            }
            if (!section) section = h.parentElement;

            // 在区块内找所有文章卡片
            const cards = section.querySelectorAll(
                "article, .wp-block-post, [class*='post-block'], [class*='article-card'], [class*='card']"
            );

            const results = [];
            const seen = new Set();

            for (const card of cards) {
                const a = card.querySelector("a[href]");
                if (!a) continue;
                const href = a.href;

                // 过滤：排除导航、购物、登录等链接，保留文章链接
                if (!href || href.includes("/shop/") || href.includes("/customer/") ||
                    href.includes("/login") || href === "https://www.wineenthusiast.com/" ||
                    href.endsWith("/magazine") || href.endsWith("/magazine/") ||
                    href.includes("/tag/") || href.includes("/category/") && !href.match(/\\/\\d{4}\\//)) {
                    continue;
                }

                // 去重
                if (seen.has(href)) continue;
                seen.add(href);

                // 标题
                let title = "";
                const titleEl = card.querySelector("h2, h3, [class*='title'], [class*='heading']");
                if (titleEl) title = titleEl.innerText.trim();
                if (!title) title = a.innerText.trim().substring(0, 100);
                if (!title || title.length < 5) continue;

                // 日期
                let dateStr = "";
                const timeEl = card.querySelector("time");
                if (timeEl) {
                    dateStr = timeEl.dateTime || timeEl.innerText.trim();
                }
                if (!dateStr) {
                    const metaEls = card.querySelectorAll("[class*='date'], [class*='publish'], [class*='time']");
                    for (const m of metaEls) {
                        const t = m.innerText.trim();
                        if (t.match(/\\d+/) && t.length < 40) { dateStr = t; break; }
                    }
                }

                results.push({href, title, dateStr});
            }

            return JSON.stringify({sectionClass: section.className, results});
        }
    """)

    import json
    data = json.loads(articles_data)
    if "error" in data:
        logger.warning(f"[WE扫描] {data['error']}")
        return []

    logger.info(f"[WE扫描] 区块容器 class: {data.get('sectionClass', '')}")
    logger.info(f"[WE扫描] 共找到 {len(data['results'])} 篇文章")

    results = []
    for art in data["results"]:
        href = art["href"]
        title = art["title"]
        date_str = art["dateStr"]

        dt = parse_we_date(date_str, year_hint) if date_str else None
        dt_date = dt.date() if dt else None

        # 如果没有日期，跳过
        if not dt_date:
            logger.info(f"[WE扫描] 无日期，跳过: {title[:40]}")
            continue

        # 日期匹配，加入结果
        if dt_date in target_dates:
            results.append({
                "url": href,
                "title": title[:200],
                "date": dt.strftime("%Y-%m-%d"),
                "content": None,
            })
            logger.info(f"[WE扫描] 匹配: {title[:50]} | {dt_date}")
        else:
            logger.info(f"[WE扫描] 日期不匹配 '{date_str}' -> {dt_date} not in {target_dates}, 跳过: {title[:40]}")

    logger.info(f"[WE扫描] 首页共收集 {len(results)} 篇匹配文章")
    return results


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_we_article(page, url: str) -> dict:
    """
    抓取单篇 Wine Enthusiast 文章正文（图文交替格式）。
    只保留标题、主图、正文及正文图片，过滤推荐阅读和产品链接。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(8)

        # Check for paywall
        body_text = await page.evaluate("document.body.innerText")
        body_lower = body_text.lower()
        paywall = ("subscribe" in body_lower and "premium" in body_lower) or \
                  ("sign in" in body_lower and "read more" in body_lower) or \
                  ("members only" in body_lower) or \
                  ("unlock" in body_lower and "subscribe" in body_lower)
        if paywall:
            logger.info(f"[WE文章] 检测到 paywall，跳过: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "paywall", "content": ""}

        # Wine Enthusiast 文章内容区域 - 优先级从窄到宽
        article_sel = None
        for sel in [
            ".entry-content",           # WP 文章内容
            ".post-content",            # 通用文章内容
            "[class*=article-body]",    # 文章体
            "article .entry-content",   # article 内的 entry-content
            "article",                  # 整篇 article
            "main [class*=content]",    # main 内的 content
        ]:
            result = await page.evaluate(f"""
                () => {{
                    const el = document.querySelector('{sel}');
                    if (!el) return null;
                    return {{textLen: el.innerText.trim().length}};
                }}
            """)
            if result and result.get('textLen', 0) > 200:
                article_sel = sel
                logger.info(f"[WE文章] 选择器 '{sel}' 匹配, textLen={result['textLen']}")
                break

        if not article_sel:
            article_sel = "article"

        content = await extract_article_content(page, article_sel)
        if not content:
            content = (await page.evaluate("document.body.innerText")).strip()[:3000]

        # ── 后处理 ──
        raw_title = await page.title()
        title = re.sub(r'\s*[-|–—]\s*Wine\s*Enthusiast(\s*Magazine)?\s*$', '', raw_title, flags=re.IGNORECASE).strip()

        # 过滤垃圾行和 WE 特有的推荐阅读 teaser
        junk_patterns = [
            r'^©\s*20\d{2}.*$',
            r'^.*未经.*不得.*(复制|转载|分发).*$',
            r'^You May Also Like.*$',
            r'^Related (Articles|Stories).*$',
            r'^Recommended.*$',
            r'^Read our handy guide.*$',
            r'^Find Your Wine a Home.*$',
            r'^Our selection of.*$',
            r'^Shop (Now|Wine|All).*$',
            r'^Buy (Now|This).*$',
            r'^Subscribe.*$',
            r'^Get the latest.*$',
            r'^Follow us.*$',
            r'^Share this.*$',
            r'^Published (on|in).*$',
            r'^Last Updated:.*$',
            r'^Wine Enthusiast Recommends:.*$',          # WE 广告推荐
            r'^Wine Enthusiast recommends:.*$',            # WE 广告推荐小写
            r'^WE Recommends:.*$',                         # WE 广告推荐缩写
            r'^Editors.?\s*Choice:.*$',                    # 编辑精选
            r'^Best Buys?:.*$',                            # 最佳购买
            r'^From the Shop.*$',
            r'^More (from|by|in)\s+.*$',
            r'^Also (by|in)\s+.*$',
            # WE 推荐文章 teaser 特征
            r"^It's\s+\w+\s+time to shine\.?$",        # "It's [Grape]'s time to shine"
            r'^No longer a punchline,.*$',                # WE 特定句式
            r'^Why\s+\w+\s+\w+\s+is in its.*era.*$',    # "Why [Something] is in its [X] era"
            r"^There.{0,2}s a reason everyone loves.*$",       # WE 通用 teaser (处理弯引号)
            r'^Is\s+\w+\s+the\s+next\s+big\s+thing\?$', # "Is [X] the next big thing?"
        ]
        # 额外检查：短行（<100字符）以问号结尾且不含酒评分的 → 很可能是 teaser
        def is_teaser_line(line: str) -> bool:
            stripped = line.strip()
            if len(stripped) > 100:
                return False
            # 酒评行（包含 Points —）不是 teaser
            if re.search(r'\d{2}\s*Points\s*[—–-]', stripped):
                return False
            # 以问号结尾的短句（如 "Why...?" "Is...?"）
            if stripped.endswith('?') and len(stripped) < 80:
                return True
            # 包含 "time to shine" 的短句
            if 'time to shine' in stripped.lower() and len(stripped) < 80:
                return True
            return False
        lines = content.split('\n')
        filtered_lines = []
        for line in lines:
            skip = False
            for pat in junk_patterns:
                if re.match(pat, line.strip(), re.IGNORECASE):
                    skip = True
                    logger.info(f"[WE文章] 后处理过滤: {line[:80]}")
                    break
            if not skip and is_teaser_line(line):
                skip = True
                logger.info(f"[WE文章] teaser 过滤: {line[:80]}")
            if not skip:
                filtered_lines.append(line)
        content = '\n'.join(filtered_lines)

        logger.info(f"[WE文章] 标题: {title}, 内容长度: {len(content)}")

        return {
            "url": url,
            "title": title,
            "content": content,
            "paywall": paywall,
        }
    except Exception as e:
        logger.warning(f"[WE文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_we_article(req: WEArticleRequest) -> dict:
    """
    抓取单篇 Wine Enthusiast 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        result = await scrape_we_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("WE 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_we_articles_by_date(req: WEArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内所有 Wine Enthusiast 文章。
    days_back=1 表示昨天(today-1)，days_back=3 表示前3天内。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        # 计算目标日期（只用日期部分，避免时间不匹配）
        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))

        logger.info(f"[WE批量] 开始扫描，目标日期: {target_dates}")

        # 扫描首页获取文章列表（包含日期）
        articles = await scan_we_homepage(page, target_dates)
        logger.info(f"[WE批量] 首页收集到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        # 获取匹配文章的正文（复用单篇抓取逻辑）
        results = []
        for art in articles:
            try:
                result = await scrape_we_article(page, art["url"])
                results.append({
                    "url": art["url"],
                    "title": result.get("title", art["title"]),
                    "date": art["date"],
                    "content": result.get("content", ""),
                    "skipped": result.get("skipped", False),
                    "reason": result.get("reason", ""),
                })
                logger.info(f"[WE批量] 获取完成: {art['title'][:50]}")
                await asyncio.sleep(2)

            except Exception as e:
                logger.info(f"[WE批量] 获取正文失败: {art['url'][:60]} - {e}")
                continue

        return {
            "success": True,
            "count": len(results),
            "articles": results,
        }

    except Exception as e:
        logger.exception("WE 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
