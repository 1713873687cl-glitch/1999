"""
Vinous 文章抓取模块
支持：
- 按日期范围自动扫描首页文章
- 抓取单篇文章正文（含图片）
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

class VinousArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


class VinousArticlesByDateRequest(BaseModel):
    """按日期范围抓取所有匹配文章"""
    days_back: int = 1
    timeout: int = 60


# ─── 登录凭证 ─────────────────────────────────────────────────────

VINOUS_CREDENTIALS = {
    "login_url": "https://www.vinous.com/account/login",
    "email": os.environ.get("VINOUS_EMAIL", ""),
    "password": os.environ.get("VINOUS_PASSWORD", ""),
}


# ─── 登录 ─────────────────────────────────────────────────────────

async def ensure_vinous_login(page) -> bool:
    """
    检查并确保 Vinous 登录状态。
    """
    creds = VINOUS_CREDENTIALS
    email = creds["email"]
    password = creds["password"]

    if not email or not password:
        logger.warning("[Vinous登录] 未配置账号密码，跳过登录")
        return False

    try:
        await page.goto("https://www.vinous.com", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        # 关 cookie 弹窗
        try:
            all_btns = await page.query_selector_all("button")
            for b in all_btns:
                t = await b.inner_text()
                if "Accept" in t or "agree" in t.lower():
                    await b.click()
                    logger.info("[Vinous登录] 已关闭 cookie 弹窗")
                    break
        except Exception:
            pass
        await asyncio.sleep(2)

        # 检查是否已登录（找 Sign In / 登录 链接）
        signin_link = None
        all_links = await page.query_selector_all("a[href*='/users/sign_in']")
        logger.info(f"[Vinous登录] 找到 {len(all_links)} 个登录链接")
        for link in all_links:
            t = await link.inner_text()
            logger.info(f"[Vinous登录] 链接文本: '{t}', href: {await link.get_attribute('href')}")
            # 优先选择有可见文本的"Sign In"链接，空的可能只是图标按钮
            if t.strip() and ("sign in" in t.lower() or "登录" in t):
                signin_link = link
                logger.info(f"[Vinous登录] 选择有文本的登录链接: '{t}'")
                break
        # 兜底：没有可见文本时选第一个
        if not signin_link and all_links:
            signin_link = all_links[0]
            logger.info(f"[Vinous登录] 兜底选择第一个登录链接")

        if not signin_link:
            logger.info("[Vinous登录] 已是登录状态（无登录链接）")
            return True

        logger.info("[Vinous登录] 检测到未登录，开始自动登录...")
        await signin_link.click()
        # 等待跳转到登录页面
        await page.wait_for_url("**/users/sign_in**", timeout=20000)
        await asyncio.sleep(3)

        # 在登录页填入账号密码（逐字输入，模拟真人）
        email_input = None
        for sel in ["input[type='email']", "input[name='email']", "input[id='email']"]:
            try:
                el = await page.query_selector(sel)
                if el:
                    email_input = el
                    break
            except Exception:
                continue

        if not email_input:
            logger.warning("[Vinous登录] 未找到邮箱输入框")
            return False

        logger.info("[Vinous登录] 逐字填入账号...")
        await email_input.click()
        await asyncio.sleep(0.3)
        await page.keyboard.type(email, delay=100)
        await asyncio.sleep(1)
        # 检查邮箱框值
        email_val = await email_input.evaluate("el => el.value")
        logger.info(f"[Vinous登录] 邮箱值: {email_val[:10]}...")

        # 找密码输入框并提交
        password_input = None
        for sel in ["input[type='password']", "input[name='password']", "input[id='password']"]:
            try:
                el = await page.query_selector(sel)
                if el:
                    password_input = el
                    break
            except Exception:
                continue

        if password_input:
            logger.info("[Vinous登录] 逐字填入密码...")
            await password_input.click()
            await asyncio.sleep(0.3)
            await page.keyboard.type(password, delay=100)
            await asyncio.sleep(1)
            # 检查密码框值
            pw_val = await password_input.evaluate("el => el.value")
            logger.info(f"[Vinous登录] 密码值长度: {len(pw_val)}")

            # 直接找登录按钮点击（按钮是 type="button" 不是 submit）
            logger.info("[Vinous登录] 找登录按钮...")
            submit_btn = None
            try:
                # 按钮文字是 "Sign in"（不是 submit 类型）
                for sel in [
                    "button:has-text('Sign in')",
                    "button.bg-red",
                    "button[type='button'].bg-red",
                    "form button:first-of-type",
                ]:
                    try:
                        el = await page.query_selector(sel)
                        if el:
                            submit_btn = el
                            logger.info(f"[Vinous登录] 找到按钮: {sel}")
                            break
                    except Exception:
                        continue
            except Exception as e:
                logger.warning(f"[Vinous登录] 查找按钮异常: {e}")

            if submit_btn:
                await submit_btn.click()
                await asyncio.sleep(2)
                # 检查是否跳转
                url_after = page.url
                logger.info(f"[Vinous登录] 点击后 URL: {url_after}")
                # 如果还在 sign_in，尝试用 JS 直接触发表单提交
                if "sign_in" in url_after:
                    logger.info("[Vinous登录] 点击后未跳转，用 JS 提交...")
                    await page.evaluate("""
                        () => {
                            // 找到表单并手动触发提交
                            const forms = document.querySelectorAll('form');
                            for (const f of forms) {
                                const emailVal = f.querySelector('input[type=email], input[name*=email]');
                                const pwVal = f.querySelector('input[type=password], input[name*=password]');
                                if (emailVal && pwVal && emailVal.value && pwVal.value) {
                                    console.log('找到表单，提交...');
                                    f.submit();
                                    return;
                                }
                            }
                            // 找登录按钮点击
                            const btns = document.querySelectorAll('button');
                            for (const b of btns) {
                                if (b.textContent.trim().toLowerCase().includes('sign in')) {
                                    console.log('点击Sign in按钮');
                                    b.click();
                                    return;
                                }
                            }
                        }
                    """)
                    await asyncio.sleep(8)
                    logger.info(f"[Vinous登录] JS提交后 URL: {page.url}")
            else:
                # 兜底：用键盘 Ctrl+Enter
                logger.warning("[Vinous登录] 找不到按钮，用 Ctrl+Enter 提交...")
                await page.keyboard.press("Control+Enter")
                await asyncio.sleep(5)

        # 验证登录结果 - 回到首页确认无登录链接（不区分大小写）
        await page.goto("https://www.vinous.com", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(5)
        still_logged_out = await page.query_selector("a[href*='/users/sign_in']")
        if still_logged_out:
            # 登录失败，检查错误原因
            error_text = await page.evaluate("""
                () => {
                    const errEls = document.querySelectorAll('[class*="error"], [class*="alert"], [class*="notice"], [class*="message"]');
                    for (const el of errEls) {
                        const txt = el.innerText.trim();
                        if (txt && txt.length < 200) return txt;
                    }
                    return '';
                }
            """)
            if error_text:
                logger.warning(f"[Vinous登录] 登录错误提示: {error_text}")
            else:
                logger.warning("[Vinous登录] 登录失败，仍有登录链接")
            return False
        logger.info("[Vinous登录] 登录成功")
        return True

    except Exception as e:
        logger.error(f"[Vinous登录] 登录过程出错: {e}")
        return False


# ─── 解析日期 ─────────────────────────────────────────────────────

def parse_vinous_date(date_str: str, year_hint: int) -> datetime | None:
    """
    解析 Vinous 文章日期字符串，返回 datetime。
    支持格式如：April 14, 2026 / Apr 14, 2026 / 14 April 2026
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

    # 清理换行
    date_str_clean = date_str.replace('\n', ' ').strip()

    # 处理 "Month DD, YYYY" / "Month DD YYYY" / "DD Month YYYY" 格式
    for fmt in (
        "%B %d, %Y",
        "%b %d, %Y",
        "%d %B %Y",
        "%d %b %Y",
        "%B %d %Y",
        "%b %d %Y",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(date_str_clean, fmt)
            if dt.year == 1900:
                dt = dt.replace(year=year_hint)
            return dt
        except ValueError:
            pass

    # 兜底正则提取
    m = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2}),?\s+(\d{4})", date_str_clean)
    if m:
        try:
            dt = datetime.strptime(f"{m.group(1)} {m.group(2)}, {m.group(3)}", "%b %d, %Y")
            return dt
        except ValueError:
            pass

    return None


# ─── 首页文章扫描 ─────────────────────────────────────────────────

async def scan_vinous_articles(page, target_dates: list[datetime]) -> list[dict]:
    """
    扫描 Vinous 首页，收集目标日期内的所有文章。
    Vinous 是客户端渲染，文章通过 JS 动态加载。
    如果首页找不到，尝试 /articles Feed 页面。
    """
    # Vinous 首页不显示文章列表，直接去 /articles Feed 页面
    await page.goto("https://www.vinous.com/articles", wait_until="domcontentloaded", timeout=45000)
    await asyncio.sleep(8)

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

    year_hint = datetime.now().year

    # 滚动页面多次触发懒加载，Vinous 会无限滚动加载更多文章
    for i in range(15):
        try:
            await page.evaluate("window.scrollBy(0, 1200)")
            await asyncio.sleep(2)
        except Exception:
            pass

    # /articles 页面的文章没有直接链接，需要点击每个文章获取 URL
    # 每次点击前重新查询文章元素（go_back 后 DOM 会重建）
    article_info = await page.evaluate("""
        () => {
            const arts = document.querySelectorAll('article');
            return Array.from(arts).map((art) => {
                const timeEl = art.querySelector('time');
                const text = art.innerText || '';
                const lines = text.split('\\n').filter(l => l.trim());
                return {
                    title: lines[0] || '',
                    dateText: timeEl ? (timeEl.getAttribute('datetime') || timeEl.innerText.trim()) : '',
                    author: lines.length > 1 ? lines[1] : ''
                };
            });
        }
    """)
    total_arts = len(article_info)
    logger.info(f"[Vinous扫描] /articles Feed 找到 {total_arts} 个文章")

    # 先用日期过滤文章，只点击日期匹配的文章获取 URL
    filtered_info = []
    for i, info in enumerate(article_info):
        dt = parse_vinous_date(info['dateText'], year_hint)
        if dt and dt.date() in target_dates:
            filtered_info.append((i, info))
            logger.info(f"[Vinous扫描] 预匹配: {info['title'][:40]} | {dt.strftime('%Y-%m-%d')}")

    logger.info(f"[Vinous扫描] 预匹配到 {len(filtered_info)} 篇，开始获取 URL")

    articles_data = []
    for idx, info in filtered_info:
        try:
            # 重新访问 /articles 页面
            await page.goto("https://www.vinous.com/articles", wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(5)

            # 用日期定位匹配的文章（避免索引顺序不稳定的问题）
            target_dt = info['dateText']  # datetime 属性如 "2026-04-09"
            target_dt_prefix = target_dt[:7]  # 年月部分
            matched = await page.evaluate(f"""
                () => {{
                    const arts = document.querySelectorAll('article');
                    for (const art of arts) {{
                        const timeEl = art.querySelector('time');
                        if (!timeEl) continue;
                        const dt = timeEl.getAttribute('datetime') || timeEl.innerText.trim();
                        if (dt === '{target_dt}') {{
                            art.scrollIntoViewIfNeeded();
                            art.click();
                            return true;
                        }}
                    }}
                    // 如果精确匹配找不到，尝试模糊匹配（只比较年月）
                    for (const art of arts) {{
                        const timeEl = art.querySelector('time');
                        if (!timeEl) continue;
                        const dt = timeEl.getAttribute('datetime') || timeEl.innerText.trim();
                        if (dt.startsWith('{target_dt_prefix}')) {{
                            art.scrollIntoViewIfNeeded();
                            art.click();
                            return true;
                        }}
                    }}
                    return false;
                }}
            """)
            await asyncio.sleep(2)
            url = page.url
            if matched and '/articles/' in url and url != "https://www.vinous.com/articles":
                articles_data.append({
                    'title': info['title'],
                    'dateText': info['dateText'],
                    'author': info['author'],
                    'url': url,
                })
                logger.info(f"[Vinous扫描] 获取URL: {info['title'][:40]} -> {url}")
            else:
                logger.warning(f"[Vinous扫描] 未找到匹配文章: {info['title'][:40]}")
        except Exception as e:
            logger.warning(f"[Vinous扫描] 获取 URL 失败: {e}")

    logger.info(f"[Vinous扫描] 成功获取 {len(articles_data)} 个文章 URL")

    results = []
    seen_urls = set()

    for art in articles_data:
        try:
            href = art["url"]
            title = art["title"]
            date_str = art["dateText"]

            if not href or href in seen_urls:
                continue
            seen_urls.add(href)

            logger.info(f"[Vinous扫描] 文章: {title[:40]} | 日期原始: '{date_str}'")
            dt = parse_vinous_date(date_str, year_hint)
            if dt:
                logger.info(f"[Vinous扫描] 解析后: {dt}")
            else:
                logger.info(f"[Vinous扫描] 无法解析日期，跳过")

            if dt and dt.date() in target_dates:
                results.append({
                    "url": href,
                    "title": title[:200],
                    "date": dt.strftime("%Y-%m-%d"),
                })
                logger.info(f"[Vinous扫描] 匹配: {title[:60]} | {dt.strftime('%Y-%m-%d')}")
        except Exception as e:
            logger.debug(f"[Vinous扫描] 解析失败: {e}")
            continue

    return results


# ─── 抓取单篇文章 ─────────────────────────────────────────────────

async def scrape_vinous_article(page, url: str) -> dict:
    """
    抓取单篇 Vinous 文章正文（图文交替格式）。
    只保留标题、主图、正文及正文图片，过滤版权声明和推荐阅读。
    """
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(5)

        body_text = await page.evaluate("document.body.innerText")
        body_lower = body_text.lower()
        paywall = ("subscribe" in body_lower and "premium" in body_lower) or \
                  ("sign in" in body_lower and "read more" in body_lower) or \
                  ("members only" in body_lower) or \
                  ("unlock" in body_lower and "subscribe" in body_lower)
        if paywall:
            logger.info(f"[Vinous文章] 检测到 paywall，跳过: {url}")
            return {"url": url, "title": await page.title(), "skipped": True, "reason": "paywall", "content": ""}

        # Vinous 使用 .article-body 作为主内容区，优先用最窄的选择器
        article_sel = None
        for sel in [
            ".article-body > div",          # 最精确：文章正文容器
            ".article-body",                 # 文章体（可能含页脚）
            ".article-body [class*=body]",   # body 子容器
            "[class*=article-body] [class*=content]",  # 内容子区
            "[class*=article-body]",
            ".post-content",
            "article.article",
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
                logger.info(f"[Vinous文章] 选择器 '{sel}' 匹配, textLen={result['textLen']}")
                break

        # 兜底：用 article 但排除明显非正文区域
        if not article_sel:
            article_sel = "article"

        content = await extract_article_content(page, article_sel)
        if not content:
            # 回退到 body 但截断
            content = (await page.evaluate("document.body.innerText")).strip()[:3000]

        # ── 后处理：清理标题和内容 ──
        raw_title = await page.title()
        title = re.sub(r'\s*[-|–—]\s*Vinous\s*$', '', raw_title, flags=re.IGNORECASE).strip()

        # 再次过滤内容中的垃圾行
        junk_patterns = [
            r'^©\s*20\d{2}.*$',                    # 版权声明行
            r'^.*未经.*不得.*(复制|转载|分发).*$',    # 版权中文
            r'^您可能也喜欢.*$',                      # 推荐阅读标题
            r'^You May Also Like.*$',               # 推荐阅读英文
            r'^Related (Articles|Stories).*$',       # 相关文章
            r'^Recommended.*$',                      # 推荐
            r'^Subscribe.*$',                        # 订阅引导
            r'^Get the latest.*$',                   # 获取最新
            r'^Follow us.*$',                        # 关注我们
            r'^Share this.*$',                       # 分享
            r'^Originally published.*$',             # 原始发表
            r'^This article first appeared.*$',     # 文章首次发表
            r'^More (from|by|in)\s+.*$',            # More from/by/in xxx
            r'^Also (by|in)\s+.*$',                 # Also by/in xxx
            r'^\d{4}\s*The\s+Best\s+New\s+.*$',    # Vinous 归档索引条目
            r'^\d{4}\s*[A-Z][a-z].*\(\w{3}\s+\d{4}\)$',  # 年份+标题+(月份 年份) 归档格式
            r'^Previous Articles.*$',                # 往期文章标题
            r'^Articles Archive.*$',                 # 文章归档
            r'^Show all the wines.*$',               # 显示全部酒款
            r'^Producers in this Article.*$',        # 文章中酒庄
            r'^Wines in this Article.*$',            # 文章中酒款
            r'^Related (Wines|Producers|People).*$', # 相关酒款/酒庄
            r'^Sorted by (score|vintage).*$',        # 按评分/年份排序
            r'^Other articles by.*$',                # 作者其他文章
            r'^.*,\s*(enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\s+\d{4}$',  # 西班牙语归档条目
            r'^También\s+(Podrías|Podría|Te|Le)\s+.*$',  # 西班牙语推荐阅读
            r'^También podría.*$',                        # 西班牙语推荐
            r'^Te puede interesar.*$',                    # 你可能感兴趣
        ]
        lines = content.split('\n')
        filtered_lines = []
        for line in lines:
            skip = False
            for pat in junk_patterns:
                if re.match(pat, line.strip(), re.IGNORECASE):
                    skip = True
                    logger.info(f"[Vinous文章] 后处理过滤: {line[:80]}")
                    break
            if not skip:
                filtered_lines.append(line)
        content = '\n'.join(filtered_lines)

        logger.info(f"[Vinous文章] 标题: {title}, 内容长度: {len(content)}")

        return {
            "url": url,
            "title": title,
            "content": content,
            "paywall": paywall,
        }
    except Exception as e:
        logger.warning(f"[Vinous文章] 抓取失败 {url}: {e}")
        return {"url": url, "error": str(e)}


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_vinous_article(req: VinousArticleRequest) -> dict:
    """
    抓取单篇 Vinous 文章正文内容。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_vinous_login(page)
        result = await scrape_vinous_article(page, req.url)
        return {"success": True, **result}
    except Exception as e:
        logger.exception("Vinous 文章抓取异常")
        return {"success": False, "url": req.url, "error": str(e)}
    finally:
        await page.close()
        await p.stop()


async def do_get_vinous_articles_by_date(req: VinousArticlesByDateRequest) -> dict:
    """
    抓取指定日期范围内所有 Vinous 文章。
    days_back=1 表示昨天(today-1)，days_back=3 表示前3天内。
    """
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        await ensure_vinous_login(page)

        # 计算目标日期（只用日期部分）
        today = datetime.now().date()
        target_dates = set()
        for i in range(1, req.days_back + 1):
            target_dates.add(today - timedelta(days=i))

        logger.info(f"[Vinous批量] 开始扫描，目标日期: {target_dates}")

        # 扫描首页获取文章列表
        articles = await scan_vinous_articles(page, target_dates)
        logger.info(f"[Vinous批量] 扫描到 {len(articles)} 篇匹配文章")

        if not articles:
            return {"success": True, "count": 0, "articles": [], "message": "未找到匹配日期的文章"}

        # 逐个抓取文章正文
        results = []
        for art in articles:
            logger.info(f"[Vinous批量] 抓取: {art['title'][:60]}")
            content = await scrape_vinous_article(page, art["url"])
            results.append({**art, **content})
            await asyncio.sleep(2)

        return {
            "success": True,
            "count": len(results),
            "articles": results,
        }

    except Exception as e:
        logger.exception("Vinous 批量文章抓取异常")
        return {"success": False, "error": str(e)}
    finally:
        await page.close()
        await p.stop()