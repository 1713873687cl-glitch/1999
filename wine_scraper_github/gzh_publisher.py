"""
公众号发布模块
功能：/publish_gzh  — 解析文章内容，下载图片到本地，生成带位置标记的内容
      /gzh_chaxun   — 查询公众号已发布文章数据
"""

import asyncio
import os
import re
import shutil
import urllib.request as _urllib_req
import logging
from datetime import date

from pydantic import BaseModel

from edge_connector import connect_edge

logger = logging.getLogger(__name__)


# ─── 请求模型 ──────────────────────────────────────────────────────

class GzhPublishRequest(BaseModel):
    # 上游传入的文章内容，格式如：
    # {"最终文章": "# 标题\n正文![图片1](url)\n![图片2](url)"}
    最终文章: str


# ─── 工具函数 ──────────────────────────────────────────────────────

def _extract_title(content: str, max_len: int = 30) -> str:
    """从文章第一行提取标题（去除 # 标记），跳过纯图片行"""
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        # 跳过纯图片标签行
        if re.match(r'^!\[.*\]\(.*\)$', line):
            continue
        # 去除 markdown 标题标记
        if line.startswith("# "):
            line = line[2:]
        return line[:max_len]
    return ""


def _parse_content_images(content: str) -> list[tuple[str, str]]:
    """
    解析文章内容中的图片标签，返回按出现顺序排列的 [(position_label, url), ...]
    例如：![图片1](https://...) -> ('[位置1]', 'https://...')
    保留原始顺序，相同 URL 不重复下载
    """
    pattern = r'!\[([^\]]*)\]\(([^)]+)\)'
    matches = re.findall(pattern, content)
    seen = set()
    result = []
    for alt, url in matches:
        url = url.strip()
        if url in seen:
            continue
        seen.add(url)
        result.append((alt, url))
    return result


def _download_image(url: str, dest_path: str) -> bool:
    """下载单张图片到目标路径，支持 base64 和 URL"""
    try:
        url = url.strip()
        if url.startswith("data:image"):
            import base64
            header, data = url.split(",", 1)
            with open(dest_path, "wb") as f:
                f.write(base64.b64decode(data))
        else:
            req = _urllib_req.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with _urllib_req.urlopen(req, timeout=30) as r:
                with open(dest_path, "wb") as f:
                    f.write(r.read())
        return True
    except Exception as e:
        logger.warning(f"[GZH] 图片下载失败: {url} -> {e}")
        return False


def _get_ext(url: str) -> str:
    """从 URL 推断文件扩展名"""
    url = url.lower()
    for ext in [".jpg", ".jpeg", ".png", ".gif", ".webp"]:
        if ext in url:
            return ext
    return ".jpg"


# ─── 核心逻辑 ──────────────────────────────────────────────────────

async def do_save_gzh_local(req: GzhPublishRequest, tmp_dir: str) -> dict:
    """
    保存公众号文章到本地：
    - 图片下载到 公众号发布/{date}/图片_{顺序:02d}.{ext}
    - 内容中图片标签替换为 【图片_{顺序:02d}.{ext}】，前面加上 [插入图片{顺序}]
    - 保存为 内容.md
    """
    content = req.最终文章
    today = date.today().strftime("%Y-%m-%d")

    base_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "公众号发布"
    )
    date_dir = os.path.join(base_dir, today)
    os.makedirs(date_dir, exist_ok=True)

    # 解析文章中的图片（按出现顺序）
    image_list = _parse_content_images(content)
    logger.info(f"[GZH] 文章含 {len(image_list)} 张图片")

    # 下载图片，按顺序命名
    saved_map = {}  # url -> local_filename
    for idx, (alt, url) in enumerate(image_list, start=1):
        ext = _get_ext(url)
        local_name = f"图片_{idx:02d}{ext}"
        local_path = os.path.join(date_dir, local_name)

        ok = _download_image(url, local_path)
        if ok:
            saved_map[url] = local_name
            logger.info(f"[GZH] 图片 {idx}: {local_name}")
        else:
            saved_map[url] = None

    # 替换内容中的图片标签
    # 规则：每个 ![图片n](url) 替换为 [插入图片{n}]【local_filename】
    # 由于同一 URL 在文章中可能多次出现（同一张图被引用），按原位置顺序替换
    def replace_image_tag(match):
        alt = match.group(1)  # e.g. "图片1" or "图片_01" or ""
        url = match.group(2).strip()

        # 找这是第几个出现的 URL（按出现顺序）
        # 构建按顺序的 url 列表用于匹配
        url_order = {}
        for a, u in image_list:
            if u not in url_order:
                url_order[u] = len(url_order) + 1
        order = url_order.get(url, 0)

        local_name = saved_map.get(url)
        if local_name:
            return f"[插入图片{order}]【{local_name}】"
        else:
            return match.group(0)  # 保留原标签

    new_content = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', replace_image_tag, content)

    # 写入内容文件
    title = _extract_title(content)
    content_file = os.path.join(date_dir, "内容.md")
    with open(content_file, "w", encoding="utf-8") as f:
        f.write(f"{title}\n\n")
        f.write(new_content)

    saved_images = [v for v in saved_map.values() if v]
    logger.info(f"[GZH] 已保存到 {date_dir}，共 {len(saved_images)} 张图")

    return {
        "ok": True,
        "saved": True,
        "date": today,
        "folder": date_dir,
        "images_count": len(saved_images),
        "content_file": os.path.basename(content_file),
        "title": title,
    }


# ─── 公众号数据查询 ─────────────────────────────────────────────────

async def do_get_gzh_articles() -> dict:
    """
    查询公众号已发布文章数据。
    使用 Edge 浏览器（端口 9333）中已登录的公众号页面。
    点击「发表记录」标签，从该页面抓取数据，并过滤已删除文章。
    返回：标题、时间、阅读数、点赞数、评论数、转发数、收藏数
    """
    p, browser = await connect_edge(port=9333)
    context = browser.contexts[0]

    # 找一个已打开公众号页面的 tab
    page = None
    for pg in context.pages:
        url = pg.url
        if "mp.weixin.qq.com" in url:
            page = pg
            break

    # 如果没有已打开的公众号页面，则新建一个访问首页
    if not page:
        page = await context.new_page()
        await page.set_viewport_size({"width": 1440, "height": 900})
        await page.goto("https://mp.weixin.qq.com/cgi-bin/home?t=home/index&lang=zh_CN", wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(5)

    try:
        logger.info("[GZH] 等待页面加载完成...")

        # 检查是否登录
        body_text = await page.evaluate("document.body.innerText")
        if "请重新登录" in body_text or "登录超时" in body_text:
            logger.warning("[GZH] 公众号需要登录，请在 Edge 中先登录 https://mp.weixin.qq.com")
            return {
                "ok": False,
                "error": "公众号需要登录，请在 Edge 浏览器中先登录 https://mp.weixin.qq.com",
                "need_login": True
            }

        # 提取发表记录的完整 URL（href 是相对路径，需拼接）
        logger.info("[GZH] 获取发表记录 URL...")
        publish_url = await page.evaluate("""
            () => {
                const link = document.querySelector('#menu_10126');
                if (!link) return null;
                const href = link.getAttribute('href');
                // 相对路径需要拼接
                if (href.startsWith('/')) {
                    return 'https://mp.weixin.qq.com' + href;
                }
                return href;
            }
        """)
        logger.info(f"[GZH] 发表记录链接: {publish_url}")

        if not publish_url:
            return {"ok": False, "error": "未找到发表记录链接"}

        # 通过 window.location 跳转（SPA 需要这样）
        logger.info(f"[GZH] 跳转到发表记录页面...")
        await page.evaluate(f"window.location.href = '{publish_url}'")
        await asyncio.sleep(5)

        logger.info(f"[GZH] 当前页面: {page.url}")

        # 抓取当前页数据 - 基于 DOM 结构逐个文章提取
        results = await page.evaluate("""
            () => {
                const notes = [];
                // 每个文章块是一个 .weui-desktop-block，内部含 publish_content
                const blocks = document.querySelectorAll('.weui-desktop-block');

                blocks.forEach(block => {
                    // 查找文章主体 - appmsg 容器
                    const appmsg = block.querySelector('.weui-desktop-mass-appmsg');
                    if (!appmsg) return;

                    // 检查是否已删除（weui-desktop-mass-media_del 类）
                    const isDeleted = appmsg.classList.contains('weui-desktop-mass-media_del');
                    if (isDeleted) return;  // 跳过已删除文章

                    // 检查是否已发表（只有已发表的才有数据）
                    const statusEl = block.querySelector('.weui-desktop-mass__status_text');
                    const statusText = statusEl ? statusEl.innerText : '';
                    if (!statusText.includes('已发表')) return;

                    // 提取时间
                    const timeEl = block.querySelector('.weui-desktop-mass__time');
                    const time = timeEl ? timeEl.innerText.trim() : '';

                    // 提取标题
                    const titleEl = appmsg.querySelector('.weui-desktop-mass-appmsg__title');
                    const title = titleEl ? titleEl.innerText.trim() : '';
                    if (!title) return;

                    // 提取数据 - 在 appmsg__data-list 下
                    const dataList = appmsg.querySelector('.weui-desktop-mass-media__data-list');
                    const dataItems = dataList ? dataList.querySelectorAll('.weui-desktop-mass-media__data') : [];

                    // 数据顺序：阅读、点赞、分享、推荐、评论、划线
                    const reads = dataItems[0] ? parseInt(dataItems[0].innerText) || 0 : 0;
                    const likes = dataItems[1] ? parseInt(dataItems[1].innerText) || 0 : 0;
                    const shares = dataItems[2] ? parseInt(dataItems[2].innerText) || 0 : 0;
                    const haokan = dataItems[3] ? parseInt(dataItems[3].innerText) || 0 : 0;  // 推荐
                    const comments = dataItems[4] ? parseInt(dataItems[4].innerText) || 0 : 0;  // 评论
                    const underline = dataItems[5] ? parseInt(dataItems[5].innerText) || 0 : 0;  // 划线

                    notes.push({
                        title: title,
                        time: time,
                        reads: reads,
                        likes: likes,
                        shares: shares,
                        collects: haokan,  // 推荐人数映射到收藏
                        comments: comments,
                        underline: underline
                    });
                });

                return notes;
            }
        """)

        logger.info(f"[GZH] 共找到 {len(results)} 篇")
        return {"ok": True, "count": len(results), "notes": results}

    except Exception as e:
        logger.exception("[GZH] 查询过程异常")
        return {"ok": False, "error": str(e)}
    finally:
        await p.stop()