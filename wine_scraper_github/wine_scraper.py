"""
WS（Wine-Searcher）报价抓取模块
功能：/scrape  /get_html  +  验证页面自动处理
"""

import asyncio
import random
import logging
import time

from pydantic import BaseModel
from playwright.async_api import TimeoutError as PWTimeout

from edge_connector import connect_edge, new_stealth_page
from rp_login import ensure_rp_login

logger = logging.getLogger(__name__)


# ─── 请求模型 ──────────────────────────────────────────────────────

class ScrapeRequest(BaseModel):
    url: str
    currency: str = "EUR"
    timeout: int = 60


class GetHtmlRequest(BaseModel):
    url: str
    wait_seconds: int = 5
    selector: str = None
    timeout: int = 60


# ─── 验证页检测 ───────────────────────────────────────────────────

CHALLENGE_TITLE_SIGNALS = [
    "just a moment", "checking your browser", "please wait",
    "ddos protection", "verify you are human", "i am not a robot",
    "enable javascript and cookies",
]

CHALLENGE_BODY_SIGNALS = [
    "cf-turnstile", "__cf_chl", "challenge-form",
    "px-captcha", "perimeterx", "press-and-hold", "pressandhold",
    "按住以确认", "press and hold", "hold to confirm", "human verification",
]


async def is_challenge_page(page) -> bool:
    try:
        title = (await page.title()).lower()
        if any(sig in title for sig in CHALLENGE_TITLE_SIGNALS):
            return True
        body = await page.evaluate("() => document.body?.innerText?.slice(0, 5000) || ''")
        body = body.lower()
        if any(sig in body for sig in CHALLENGE_BODY_SIGNALS):
            return True
        btn = await page.query_selector("[class*='press'], [id*='press'], button[class*='hold']")
        if btn:
            return True
        return False
    except Exception:
        return False


# ─── 等待页面加载完成 ─────────────────────────────────────────────

async def wait_for_real_content(page, timeout: int = 45) -> str:
    """
    等待页面从加载动画切换到真实内容。
    返回状态: "challenge" / "content" / "timeout"
    """
    start = time.time()
    while time.time() - start < timeout:
        if await is_challenge_page(page):
            return "challenge"

        has_content = await page.evaluate("""
            () => {
                if (document.querySelector('.price, .price-text, [class*="price"]')) return true;
                if (document.querySelector('.search-results, .product-card, .product-listing')) return true;
                const main = document.querySelector('main, article, #main, .main-content');
                if (main && main.innerText.length > 200) return true;
                if (document.body.innerText.length > 500) return true;
                if (document.querySelector('table tbody tr')) return true;
                return false;
            }
        """)
        if has_content:
            return "content"

        await asyncio.sleep(1)

    return "timeout"


# ─── 最小化 Edge ──────────────────────────────────────────────────

async def _minimize_edge():
    try:
        import subprocess
        subprocess.Popen(
            ["powershell", "-Command",
             "Get-Process msedge | Where-Object {$_.MainWindowHandle -ne 0} | "
             "ForEach-Object { Add-Type -Name W -Namespace U -MemberDefinition "
             "'[DllImport(\"user32.dll\")]public static extern bool ShowWindow(IntPtr h,int c);'; "
             "[U.W]::ShowWindow($_.MainWindowHandle, 2) }"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


# ─── Press & Hold 模拟 ────────────────────────────────────────────

async def _human_move_to(page, target_x, target_y, steps_range=(5, 12)):
    start_x = target_x + random.uniform(-200, 200)
    start_y = target_y + random.uniform(-150, 150)
    steps = random.randint(*steps_range)

    for i in range(steps + 1):
        t = i / steps
        ease = t * t * (3 - 2 * t)
        cp1_x = start_x + (target_x - start_x) * 0.3 + random.uniform(-40, 40)
        cp1_y = start_y + (target_y - start_y) * 0.1 + random.uniform(-30, 30)
        cp2_x = start_x + (target_x - start_x) * 0.7 + random.uniform(-30, 30)
        cp2_y = start_y + (target_y - start_y) * 0.9 + random.uniform(-20, 20)

        u = 1 - ease
        x = u * u * start_x + 2 * u * ease * cp1_x + ease * ease * cp2_x + random.uniform(-1.5, 1.5)
        y = u * u * start_y + 2 * u * ease * cp1_y + ease * ease * cp2_y + random.uniform(-1.0, 1.0)

        await page.mouse.move(x, y)
        speed_factor = 1.0 - abs(2 * t - 1)
        delay = random.uniform(0.015, 0.06) * (1.5 - speed_factor * 0.8)
        await asyncio.sleep(delay)


async def handle_press_and_hold(page) -> bool:
    try:
        await asyncio.sleep(random.uniform(1.5, 3.0))

        box = await page.evaluate("""
            () => {
                const d = document.querySelector('#px-captcha');
                if (!d) return null;
                const b = d.getBoundingClientRect();
                return {x: b.x, y: b.y, w: b.width, h: b.height};
            }
        """)
        if not box:
            logger.warning("未找到 #px-captcha 元素")
            return False

        cx = box["x"] + box["w"] / 2 + random.uniform(-5, 5)
        cy = box["y"] + box["h"] * 0.65 + random.uniform(-3, 3)

        for _ in range(random.randint(2, 5)):
            await page.mouse.move(random.uniform(100, 800), random.uniform(100, 500))
            await asyncio.sleep(random.uniform(0.1, 0.4))

        await _human_move_to(page, cx, cy, steps_range=(8, 15))

        for _ in range(random.randint(1, 3)):
            await page.mouse.move(cx + random.uniform(-2, 2), cy + random.uniform(-1.5, 1.5))
            await asyncio.sleep(random.uniform(0.08, 0.25))
        await asyncio.sleep(random.uniform(0.3, 0.8))

        await page.mouse.down()

        hold_seconds = random.uniform(10, 15)
        logger.info(f"开始按压，目标时长: {hold_seconds:.1f}s")
        elapsed = 0
        drift_x = 0
        drift_y = 0

        while elapsed < hold_seconds:
            dx = random.gauss(0, 0.4)
            dy = random.gauss(0, 0.3)
            if random.random() < 0.03:
                drift_x += random.uniform(-1.5, 1.5)
                drift_y += random.uniform(-1.0, 1.0)
                drift_x *= 0.85
                drift_y *= 0.85

            await page.mouse.move(cx + dx + drift_x, cy + dy + drift_y)

            interval = random.uniform(0.05, 0.30)
            if random.random() < 0.05:
                interval = random.uniform(0.4, 0.8)
            await asyncio.sleep(interval)
            elapsed += interval

        await asyncio.sleep(random.uniform(0.05, 0.15))
        await page.mouse.up()
        await asyncio.sleep(random.uniform(3.0, 6.0))
        logger.info(f"Press & Hold 完成（按压 {hold_seconds:.1f}s）")
        return True

    except Exception as e:
        logger.warning(f"press-and-hold 处理失败: {e}")
        return False


# ─── 验证处理主循环 ──────────────────────────────────────────────

async def handle_challenge(page, max_wait: int = 60) -> bool:
    logger.info("检测到验证页面，开始自动处理...")
    deadline = time.time() + max_wait

    while time.time() < deadline:
        try:
            body = await page.evaluate("() => document.body?.innerText?.slice(0, 5000) || ''")
            body_lower = body.lower()
            if any(sig in body_lower for sig in ["按住", "press and hold", "hold to confirm", "human verification"]):
                result = await handle_press_and_hold(page)
                if result:
                    await asyncio.sleep(5)
                    if not await is_challenge_page(page):
                        return True
                    logger.info("验证仍在，再试一次 Press & Hold...")
                    await asyncio.sleep(2)
        except Exception:
            pass

        try:
            for frame in page.frames:
                if "challenges.cloudflare.com" in frame.url or "turnstile" in frame.url:
                    cb = await frame.query_selector("input[type='checkbox']")
                    if cb:
                        await cb.click()
                        await asyncio.sleep(3)
        except Exception:
            pass

        await asyncio.sleep(2)
        if not await is_challenge_page(page):
            return True

    return False


async def wait_through_challenges(page, max_retries: int = 5) -> bool:
    for attempt in range(max_retries):
        if not await is_challenge_page(page):
            return True
        logger.info(f"验证重试 {attempt + 1}/{max_retries}")
        passed = await handle_challenge(page)
        if passed:
            return True
        if attempt < max_retries - 1:
            await page.reload(wait_until="domcontentloaded")
            await asyncio.sleep(random.uniform(3, 6))
    return False


# ─── 价格提取 ─────────────────────────────────────────────────────

def extract_price_js() -> str:
    return """
        () => {
            const el = document.querySelector('.price.text-nowrap');
            if (!el) return null;
            const currency = el.querySelector('.small') ? el.querySelector('.small').innerText.trim() : '';
            const amount = el.querySelector('.font-light-bold') ? el.querySelector('.font-light-bold').innerText.trim() : '';
            if (currency && amount) return currency + ' ' + amount;
            return el.innerText.replace(/\\s+/g, ' ').trim();
        }
    """


async def try_get_price(page) -> str | None:
    try:
        price = await page.evaluate(extract_price_js())
        if price and price.strip():
            return price.strip()
    except Exception:
        pass
    return None


async def close_popups(page, timeout: int = 4000):
    try:
        save_btn = await page.wait_for_selector('.js-save-location-choice', timeout=timeout)
        new_loc = await page.query_selector('[data-option="new"]')
        if new_loc:
            await new_loc.click()
            await asyncio.sleep(0.5)
        remember = await page.query_selector('input[name="remember-choice"]')
        if remember:
            if not await remember.is_checked():
                await remember.click()
        await save_btn.click()
        await asyncio.sleep(2)
    except PWTimeout:
        pass
    try:
        cookie_btn = await page.wait_for_selector('.cookie-accept', timeout=2000)
        await cookie_btn.click()
        await asyncio.sleep(1)
    except PWTimeout:
        pass


# ─── 对外接口 ─────────────────────────────────────────────────────

async def do_get_html(req: GetHtmlRequest) -> dict:
    from bs4 import BeautifulSoup

    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        if "robertparker.com" in req.url:
            await ensure_rp_login(page)

        await page.goto(req.url, wait_until="domcontentloaded", timeout=req.timeout * 1000)

        # 等待真实内容加载（不是加载动画）
        status = await wait_for_real_content(page, timeout=req.timeout)

        if status == "challenge":
            passed = await wait_through_challenges(page)
            if not passed:
                return {"success": False, "url": req.url, "html": None, "error": "验证页面未能通过"}
            await wait_for_real_content(page, timeout=20)
        elif status == "timeout":
            logger.warning("等待真实内容超时，返回当前页面内容")

        # 导航后最小化
        await _minimize_edge()

        if req.selector:
            raw_text = await page.evaluate(f"""
                () => {{
                    const el = document.querySelector('{req.selector}');
                    return el ? el.innerHTML : document.body.innerHTML;
                }}
            """)
        else:
            raw_text = await page.evaluate("() => document.body.innerHTML")
        final_url = page.url

    finally:
        await page.close()
        await p.stop()

    soup = BeautifulSoup(raw_text, 'html.parser')

    for img in soup.find_all('img'):
        src = img.get('src') or img.get('data-src') or ''
        alt = img.get('alt', '')
        if src:
            img.replace_with(f'[IMG: {alt} | {src}]')
        else:
            img.decompose()

    for tag in soup(['script', 'style', 'nav', 'footer', 'iframe',
                     'noscript', 'svg', 'video', 'audio', 'head']):
        tag.decompose()

    if req.selector:
        content = str(soup)
    else:
        main_content = (
            soup.find('main') or soup.find('article') or
            soup.find(class_='content') or soup.find(id='content') or
            soup.find(class_='post') or soup.body
        )
        content = str(main_content) if main_content else str(soup)

    content = content.encode('utf-8', errors='replace').decode('utf-8')

    if len(content) > 50000:
        content = content[:50000]

    return {"success": True, "url": final_url, "html": content, "length": len(content)}


async def do_scrape(req: ScrapeRequest) -> dict:
    p, browser = await connect_edge(port=9222)
    context = browser.contexts[0]
    page = await new_stealth_page(context)

    try:
        base_url = req.url.split('?')[0]
        target_url = f"{base_url}?Xtax_mode=e&Xcurrencycode={req.currency}"

        await asyncio.sleep(random.uniform(0.5, 2.0))
        await page.goto(target_url, wait_until="domcontentloaded", timeout=req.timeout * 1000)

        # 等待真实内容加载
        status = await wait_for_real_content(page, timeout=req.timeout)

        if status == "challenge":
            passed = await wait_through_challenges(page)
            if not passed:
                return {"success": False, "url": page.url, "currency": req.currency, "avg_price": None, "error": "验证页面未能通过"}
            await wait_for_real_content(page, timeout=20)
        elif status == "timeout":
            logger.warning("等待真实内容超时")

        # 导航后最小化
        await _minimize_edge()

        # 等待价格出现
        avg_price = None
        max_wait = 30
        start_time = time.time()

        while time.time() - start_time < max_wait:
            avg_price = await try_get_price(page)
            if avg_price:
                break

            if await is_challenge_page(page):
                logger.info("抓取价格时检测到验证页面，尝试自动通过...")
                passed = await wait_through_challenges(page)
                if not passed:
                    logger.warning("验证页面未能通过，放弃抓取。")
                    break
                else:
                    logger.info("验证页面已通过，继续等待价格加载...")
                    start_time = time.time()
                    continue

            await asyncio.sleep(1)

        return {
            "success": True,
            "url": page.url,
            "currency": req.currency,
            "avg_price": avg_price,
        }

    finally:
        await page.close()
        await p.stop()


