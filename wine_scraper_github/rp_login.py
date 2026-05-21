"""
Robert Parker 自动登录模块
"""

import asyncio
import os
import logging

logger = logging.getLogger(__name__)

SITE_CREDENTIALS = {
    "robertparker.com": {
        "login_url": "https://www.robertparker.com/login",
        "email": os.environ.get("RP_EMAIL", ""),
        "password": os.environ.get("RP_PASSWORD", ""),
        "logged_in_check": "a[href*='logout'], a[href*='account'], .user-menu, [class*='avatar']",
    }
}


async def ensure_rp_login(page) -> bool:
    """
    检查并确保 RP 登录状态。复用传入的 page，不创建新页面避免弹前台。
    """
    creds = SITE_CREDENTIALS["robertparker.com"]
    email = creds["email"]
    password = creds["password"]

    if not email or not password:
        logger.warning("[RP登录] 未配置账号密码，跳过登录")
        return False

    try:
        await page.goto("https://www.robertparker.com", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        login_btn = await page.query_selector(".btn-login-style, .btn-login-sidebar")
        if not login_btn:
            logger.info("[RP登录] 已是登录状态，无需重新登录")
            return True

        logger.info("[RP登录] 检测到未登录，开始自动登录...")

        # 关 Cookie 弹窗
        try:
            await page.evaluate("""
                const btn = document.querySelector('#didomi-notice-agree-button');
                if (btn) btn.click();
            """)
            await asyncio.sleep(1)
        except Exception:
            pass

        # 点登录按钮打开弹窗
        clicked = await page.evaluate("""
            () => {
                const btn = document.querySelector('.btn-login-style') ||
                            document.querySelector('[data-toggle="modal"]');
                if (btn) { btn.click(); return true; }
                return false;
            }
        """)
        if not clicked:
            return False
        await asyncio.sleep(3)

        # 输入邮箱
        await page.mouse.click(675, 205)
        await asyncio.sleep(0.5)
        await page.keyboard.type(email, delay=50)

        # 输入密码
        await page.mouse.click(675, 293)
        await asyncio.sleep(0.5)
        await page.keyboard.type(password, delay=50)
        await asyncio.sleep(0.5)

        # 点登录
        await page.mouse.click(675, 395)

        # 等待登录完成
        for i in range(15):
            await asyncio.sleep(1)
            login_btn_check = await page.query_selector(".btn-login-style")
            if not login_btn_check:
                return True

        return True

    except Exception as e:
        logger.error(f"[RP登录] 登录过程出错: {e}")
        return False
