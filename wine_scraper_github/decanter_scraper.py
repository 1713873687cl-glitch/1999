"""
Decanter 文章抓取模块
支持：
- 扫描首页指定区块文章
- 逐个进入文章检查日期
- 抓取符合日期要求的文章正文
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

class DecanterArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class DecanterArticlesByDateRequest(BaseModel):
    """按日期范围抓取 Decanter 文章"""
    days_back: int = 1  # 默认抓取昨天(today-1)的文章
    timeout: int = 60


# ─── 登录凭证 ─────────────────────────────────────────────────────

DECANTER_CREDENTIALS = {
    "login_url": "https://www.decanter.com/login",
    "email": os.environ.get("DECANTER_EMAIL", ""),
    "password": os.environ.get("DECANTER_PASSWORD", ""),
}


# ─── 登录 ─────────────────────────────────────────────────────────

async def ensure_decanter_login(page) -> bool:
    """
    检查并确保 Decanter 登录状态。
    """
    creds = DECANTER_CREDENTIALS
    email = creds["email"]
    password = creds["password"]

    if not email or not password:
        logger.warning("[Decanter登录] 未配置账号密码，跳过登录")
        return False

    try:
        await page.goto("https://www.decanter.com", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        # 关 cookie 弹窗
        try:
            all_btns = await page.query_selector_all("button")
            for b in all_btns:
                t = await b.inner_text()
                if "Accept" in t or "agree" in t.lower():
                    await b.click()
                    logger.info("[Decanter登录] 已关闭 cookie 弹窗")
                    break
        except Exception:
            pass
        await asyncio.sleep(2)

        # 检查是否已登录（找登录按钮）
        login_btn = None
        all_buttons = await page.query_selector_all("button, a")
        for b in all_buttons:
            t = await b.inner_text()
            if "Sign In" in t or "Log In" in t:
                login_btn = b
                break

        if not login_btn:
            logger.info("[Decanter登录] 已是登录状态，无需重新登录")
            return True

        logger.info("[Decanter登录] 检测到未登录，开始自动登录...")
        await login_btn.click()
        await asyncio.sleep(3)

        # 输入用户名密码
        await page.fill('input[type="email"], input[name="email"], input[id*="email"]', email)
        await asyncio.sleep(1)
        await page.fill('input[type="password"], input[name="password"], input[id*="password"]', password)
        await asyncio.sleep(1)

        # 点击登录
        submit_btn = await page.query_selector('button[type="submit"], input[type="submit"]')
        if submit_btn:
            await submit_btn.click()
        else:
            await page.keyboard.press("Enter")

        logger.info("[Decanter登录] 登录已提交，等待...")
        await asyncio.sleep(8)

        # 验证登录结果
        current_url = page.url
        if "/login" not in current_url:
            logger.info("[Decanter登录] 登录成功")
            return True
        else:
            logger.warning("[Decanter登录] 仍在登录页，登录可能未成功")
            return False

    except Exception as e:
        logger.error(f"[Decanter登录] 登录过程出错: {e}")
        return False


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_decanter_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 Decanter 文章日期字符串，返回 datetime。
    支持格式如：April 7, 2026 / Apr 7, 2026 / 7 April 2026 / 2026-04-05T14:56:55Z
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
    for fmt in (
        "%B %d, %Y",    # April 7, 2026
        "%b %d, %Y",    # Apr 7, 2026
        "%d %B %Y",      # 7 April 2026
        "%d %b %Y",      # 7 Apr 2026
        "%Y-%m-%d",      # 2026-04-07
    ):
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt
        except ValueError:
            pass
    return None


# ─── 首页文章扫描 ─────────────────────────────────────────────────

async def scan_decanter_homepage(page, target_dates: list[datetime]) -> list[dict]:
    """
    扫描 Decanter 首页 first-widget-left-part 区域，先收集所有文章URL和标题，
    再逐个访问检查日期。
    """
    await page.goto("https://www.decanter.com", wait_until="domcontentloaded", timeout=60000)
    await asyncio.sleep(8)  # 等待动态内容加载

    # 关 cookie 弹窗
    try:
        all_btns = await page.query_selector_all("button")
        for b in all_btns:
            t = await b.inner_text()
            if "Accept" in t or "agree" in t.lower():
                await b.click()
                break
        await asyncio.sleep(2)
    except Exception:
        pass

    # 先收集所有文章链接和标题（用JavaScript避免元素句柄问题）
    article_list = await page.evaluate("""
        () => {
            var widget = document.querySelector('#first-widget-left-part');
            if (!widget) return [];
            var links = widget.querySelectorAll('a.wdn-listv2-item-link');
            var results = [];
            for (var i = 0; i < links.length; i++) {
                var link = links[i];
                var href = link.getAttribute('href');
                if (!href || href.indexOf('/page') !== -1) continue;
                var titleEl = link.querySelector('h2, h3');
                var title = titleEl ? titleEl.innerText.trim() : 'Article ' + (i + 1);
                results.push({
                    href: href,
                    title: title
                });
            }
            return results;
        }
    """)
    logger.info(f"[Decanter扫描] 在 first-widget-left-part 中找到 {len(article_list)} 个链接")

    results = []
    today = datetime.now().date()
    oldest_target = min(target_dates) if target_dates else (today - timedelta(days=1))

    for i, article in enumerate(article_list):
        try:
            href = article['href']
            title = article['title']
            full_url = href if href.startswith("http") else f"https://www.decanter.com{href}"
            logger.info(f"[Decanter扫描] 第{i+1}篇: {title[:40]}")

            # 直接访问文章页面
            await page.goto(full_url, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(3)

            # 用 JavaScript 提取日期
            date_info = await page.evaluate("""
                () => {
                    var el = document.querySelector('time') || document.querySelector('[class*=date]') || document.querySelector('.published') || document.querySelector('.post-date');
                    if (!el) return {text: '', datetime: ''};
                    return {
                        text: el.innerText?.trim() || '',
                        datetime: el.getAttribute('datetime') || ''
                    };
                }
            """)
            date_str = date_info.get('datetime') or date_info.get('text', '')
            logger.info(f"[Decanter扫描] 第{i+1}篇日期: '{date_str}'")

            dt = parse_decanter_date(date_str, datetime.now().year)
            if not dt:
                logger.info(f"[Decanter扫描] 第{i+1}篇日期解析失败，跳过")
                continue

            dt_date = dt.date()
            logger.info(f"[Decanter扫描] 第{i+1}篇解析后日期: {dt_date}")

            # 如果日期早于目标，停止扫描
            if dt_date < oldest_target:
                logger.info(f"[Decanter扫描] 第{i+1}篇日期 {dt_date} 早于目标，停止")
                break

            # 日期匹配，获取正文（图文交替格式）
            if dt_date in target_dates:
                # 先检查 paywall
                body_text = await page.evaluate("document.body.innerText") or ""
                body_lower = body_text.lower()
                is_paywall = ("sign in" in body_lower and "read more" in body_lower) or \
                             ("sign in to continue" in body_lower) or \
                             ("create an account" in body_lower and "unlock" in body_lower) or \
                             ("members only" in body_lower) or \
                             (("unlock" in body_lower or "subscribe" in body_lower) and "premium" in body_lower and len(body_text) < 5000)
                if is_paywall:
                    logger.info(f"[Decanter扫描] 第{i+1}篇 paywall（无查询权限），跳过")
                    results.append({
                        "url": full_url,
                        "title": title[:200],
                        "date": dt.strftime("%Y-%m-%d"),
                        "content": "",
                        "skipped": True,
                        "reason": "无查询权限",
                    })
                    # 返回首页继续下一篇
                    await page.goto("https://www.decanter.com", wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(2)
                    continue

                article_sel = None
                for sel in ["[class*=article__body]", "[class*=article-body]", "[class*=entry-content]", "[class*=post-content]", "article", "main", "[class*=content]", "[class*=prose]"]:
                    el = await page.query_selector(sel)
                    if el:
                        article_sel = sel
                        break
                if not article_sel:
                    article_sel = "body"

                content = await extract_article_content(page, article_sel)
                if not content:
                    content = (await page.evaluate("document.body.innerText")).strip()[:3000]

                results.append({
                    "url": full_url,
                    "title": title[:200],
                    "date": dt.strftime("%Y-%m-%d"),
                    "content": content,
                })
                logger.info(f"[Decanter扫描] 匹配: {title[:50]} | {dt_date}")

            # 返回首页继续下一篇
            await page.goto("https://www.decanter.com", wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(2)

        except Exception as e:
            logger.info(f"[Decanter扫描] 第{i+1}篇处理失败: {e}")
            # 确保回到首页
            try:
                if "decanter.com" not in page.url:
                    await page.goto("https://www.decanter.com", wait_until="domcontentloaded", timeout=30000)
                    await asyncio.sleep(3)
            except Exception:
                pass
            continue

    logger.info(f"[Decanter扫描] 首页共收集 {len(results)} 篇文章")
    return results


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_decanter_article(page, url: str) -> dict:
    """
    抓取单篇 Decanter 文章正文（图文交替格式）。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(5)

        body_text = await page.evaluate("document.body.innerText")
        body_lower = body_text.lower()
        # More specific paywall detection - look for actual gating language, not just mention of subscribe
        paywall = ("sign in" in body_lower and "read more" in body_lower) or \
                  ("sign in to continue" in body_lower) or \
                  ("create an account" in body_lower and "unlock" in body_lower) or \
                  ("members only" in body_lower) or \
                  (("unlock" in body_lower or "subscribe" in body_lower) and "premium" in body_lower and len(body_text) < 5000)
        if paywall:
            logger.info(f"[Decanter文章] 检测到 paywall（无查询权限），跳过: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "无查询权限", "content": ""}

        article_sel = None
        for sel in ["[class*=article__body]", "[class*=article-body]", "[class*=entry-content]", "[class*=post-content]", "[class*=article-content]", "article", "main", "[class*=content]", "[class*=prose]"]:
            el = await page.query_selector(sel)
            if el:
                article_sel = sel
                break
        if not article_sel:
            article_sel = "body"

        content = await extract_article_content(page, article_sel)

        date_str = ""
        date_el = await page.query_selector("time, [class*=date], [class*=time], .published, .post-date")
        if date_el:
            date_str = (await date_el.inner_text()).strip()
            if hasattr(date_el, 'get_attribute'):
                datetime_attr = await date_el.get_attribute("datetime")
                if datetime_attr:
                    date_str = datetime_attr

        dt = parse_decanter_date(date_str, datetime.now().year)

        raw_title = await page.title()
        # 去掉 " | Decanter" 后缀
        clean_title = re.sub(r'\s*\|\s*Decanter\s*$', '', raw_title).strip()

        return {
            "url": url,
            "title": clean_title,
            "date": dt.strftime("%Y-%m-%d") if dt else None,
            "content": content,
        }
    except Exception as e:
        logger.warning(f"[Decanter文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_decanter_article(req: DecanterArticleRequest) -> dict:
    """
    抓取单篇 Decanter 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_decanter_login(page)
        result = await scrape_decanter_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("Decanter 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_decanter_articles_by_date(req: DecanterArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内 Decanter 文章。
    days_back=1 表示昨天(today-1)，days_back=3 表示前3天内。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_decanter_login(page)

        # 计算目标日期
        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))

        logger.info(f"[Decanter批量] 开始扫描，目标日期: {target_dates}")

        # 扫描首页获取文章列表
        articles = await scan_decanter_homepage(page, target_dates)
        logger.info(f"[Decanter批量] 首页收集到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        return {
            "success": True,
            "count": len(articles),
            "articles": articles,
        }

    except Exception as e:
        logger.exception("Decanter 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()
