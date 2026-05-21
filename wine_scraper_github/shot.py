import asyncio, urllib.request, json
from playwright.async_api import async_playwright

async def shot():
    async with async_playwright() as p:
        req = urllib.request.Request('http://host.docker.internal:9222/json/version', headers={'Host':'localhost'})
        info = json.loads(urllib.request.urlopen(req).read())
        ws = info['webSocketDebuggerUrl'].replace('ws://localhost','ws://host.docker.internal:9222')
        browser = await p.chromium.connect_over_cdp(ws)
        page = await browser.contexts[0].new_page()
        await page.goto('https://www.robertparker.com', wait_until='domcontentloaded')
        await asyncio.sleep(2)
        await page.evaluate("const b=document.querySelector('#didomi-notice-agree-button');if(b){b.click()}")
        await asyncio.sleep(1)
        await page.evaluate("const b=document.querySelector('.btn-login-style');if(b){b.click()}")
        await asyncio.sleep(2)
        await page.screenshot(path='/tmp/rp_login.png')
        print('截图完成')
        await page.close()

asyncio.run(shot())
