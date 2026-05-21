"""
小红书发布 + 数据查询模块
功能：/publish_xhs  /get_note_stats  /xhs_chaxun
"""

import asyncio
import os
import shutil
import urllib.request as _urllib_req
import logging
from datetime import date

from pydantic import BaseModel

from edge_connector import connect_edge, get_page

logger = logging.getLogger(__name__)


# ─── 请求模型 ──────────────────────────────────────────────────────

class XhsPublishRequest(BaseModel):
    images: list[str]
    content: str
    title: str = ""


class NoteStatsRequest(BaseModel):
    note_id: str


# ─── 工具函数 ──────────────────────────────────────────────────────

def _xhs_extract_title(content: str, max_len: int = 30) -> str:
    for line in content.splitlines():
        line = line.strip()
        if line:
            return line[:max_len]
    return ""


def _download_images_to_tmp(urls: list[str], tmp_dir: str) -> list[str]:
    paths = []
    for i, url in enumerate(urls):
        url = url.strip().strip("_")
        local = os.path.join(tmp_dir, f"xhs_img_{i:02d}.jpeg")
        
        # 新增：支持base64格式
        if url.startswith("data:image"):
            import base64
            header, data = url.split(",", 1)
            with open(local, "wb") as f:
                f.write(base64.b64decode(data))
        else:
            req = _urllib_req.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with _urllib_req.urlopen(req, timeout=30) as r:
                with open(local, "wb") as f:
                    f.write(r.read())
        
        paths.append(local)
    return paths

async def do_save_xhs_local(req: XhsPublishRequest, tmp_dir: str) -> dict:
    """保存小红书发布内容到本地文件夹，不上传到平台"""
    today = date.today().strftime("%Y-%m-%d")
    base_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "小红书发布")
    date_dir = os.path.join(base_dir, today)
    os.makedirs(date_dir, exist_ok=True)

    # 下载图片到临时目录
    local_images = _download_images_to_tmp(req.images, tmp_dir)

    # 重命名图片为顺序文件名
    saved_images = []
    for i, src in enumerate(local_images):
        ext = os.path.splitext(src)[1] or ".jpeg"
        dst = os.path.join(date_dir, f"图片_{i+1:02d}{ext}")
        shutil.move(src, dst)
        saved_images.append(os.path.basename(dst))

    # 写入笔记内容文件
    title = req.title or _xhs_extract_title(req.content)
    note_file = os.path.join(date_dir, "笔记.md")
    with open(note_file, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n")
        f.write(req.content)
        if saved_images:
            f.write(f"\n\n# 图片\n")
            for img in saved_images:
                f.write(f"- {img}\n")

    logger.info(f"[XHS] 已保存到 {date_dir}")
    return {
        "ok": True,
        "saved": True,
        "date": today,
        "folder": date_dir,
        "images": saved_images,
        "title": title,
        "note_file": os.path.basename(note_file),
    }



async def _get_xhs_page(browser):
    for ctx in browser.contexts:
        for pg in ctx.pages:
            if "creator.xiaohongshu.com" in pg.url:
                return ctx, pg, False
    for ctx in browser.contexts:
        for pg in ctx.pages:
            if "xiaohongshu.com" in pg.url:
                return ctx, pg, False

    logger.warning("[XHS] 未找到小红书 Tab，在已有 context 中新建")
    target_ctx = max(browser.contexts, key=lambda c: len(c.pages), default=browser.contexts[0])
    new_pg = await target_ctx.new_page()
    return target_ctx, new_pg, True


# ─── 发布接口 ─────────────────────────────────────────────────────

async def do_publish_xhs(req: XhsPublishRequest, tmp_dir: str) -> dict:
    return await do_save_xhs_local(req, tmp_dir)


# ─── 笔记数据查询 ─────────────────────────────────────────────────

async def do_get_note_stats(req: NoteStatsRequest) -> dict:
    p, browser = await connect_edge(port=9333)
    context, page, is_new = await _get_xhs_page(browser)
    await page.set_viewport_size({"width": 1440, "height": 900})

    try:
        mgmt_url = "https://creator.xiaohongshu.com/creator/note"
        await page.goto(mgmt_url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

        stats_data = None

        try:
            api_response = await page.evaluate("""
                async () => {
                    const resp = await fetch(
                        'https://creator.xiaohongshu.com/api/galaxy/creator/note/user/posted?num=10&cursor=&note_type=0',
                        {credentials: 'include'}
                    );
                    return await resp.json();
                }
            """)
            notes = (api_response.get("data") or {}).get("notes") or []
            for note in notes:
                nid = note.get("note_id") or note.get("id") or ""
                if req.note_id in nid or nid in req.note_id:
                    interact = note.get("interact_info") or note.get("stats") or {}
                    stats_data = {
                        "note_id": req.note_id,
                        "views": interact.get("view_count") or interact.get("views") or 0,
                        "likes": interact.get("liked_count") or interact.get("likes") or 0,
                        "comments": interact.get("comment_count") or interact.get("comments") or 0,
                        "collects": interact.get("collected_count") or interact.get("collects") or 0,
                        "shares": interact.get("share_count") or interact.get("shares") or 0,
                    }
                    break
        except Exception as e:
            logger.warning(f"[STATS] API方式失败: {e}")

        if stats_data:
            return {"ok": True, **stats_data}
        else:
            return {"ok": False, "error": f"未找到笔记 {req.note_id} 的数据"}

    except Exception as e:
        logger.exception("[STATS] 抓取异常")
        return {"ok": False, "error": str(e)}
    finally:
        if is_new:
            await page.close()
        await p.stop()


async def do_xhs_chaxun() -> dict:
    p, browser = await connect_edge(port=9333)
    context, page, is_new = await _get_xhs_page(browser)
    await page.set_viewport_size({"width": 1440, "height": 900})

    try:
        logger.info("[CHAXUN] 导航到笔记管理页面...")
        await page.goto("https://creator.xiaohongshu.com/new/note-manager", wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(5)  # 等待页面完全加载

        # 尝试滚动加载更多笔记
        for _ in range(3):
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(1)

        results = await page.evaluate("""
            () => {
                const notes = [];
                // 查找所有笔记卡片 .note
                const elements = document.querySelectorAll('.note');
                elements.forEach(el => {
                    try {
                        // 获取 note-id（从 note-info 属性或 data-impression 中提取）
                        let noteId = '';
                        const noteInfo = el.getAttribute('note-info');
                        if (noteInfo) {
                            try {
                                const parsed = JSON.parse(noteInfo);
                                noteId = parsed.noteId || parsed.note_id || '';
                            } catch(e) {}
                        }
                        // 备用：从 impression 属性提取
                        if (!noteId) {
                            const impression = el.getAttribute('data-impression') || '';
                            const match = impression.match(/"noteId"\\s*:\\s*"([^"]+)"/);
                            if (match) noteId = match[1];
                        }

                        // 获取笔记链接中的 ID
                        const linkEl = el.querySelector('a[href*="detail"]');
                        if (linkEl && !noteId) {
                            const href = linkEl.href || linkEl.getAttribute('href') || '';
                            const hrefMatch = href.match(/\\/detail\\/([^/?]+)/);
                            if (hrefMatch) noteId = hrefMatch[1];
                        }

                        // 从 innerText 解析数据
                        // 格式: "02:00\\n标题\\n发布于 YYYY年MM月DD日 HH:MM\\n浏览\\n评论\\n点赞\\n收藏\\n转发"
                        const fullText = el.innerText;
                        const lines = fullText.split('\\n').filter(l => l.trim());

                        let title = '';
                        let time = '';
                        let views = 0, comments = 0, likes = 0, collects = 0, shares = 0;

                        // 找到包含"发布于"的行来提取时间，同时标题在时间之前
                        for (let i = 0; i < lines.length; i++) {
                            const line = lines[i];
                            if (line.includes('发布于')) {
                                time = line.replace('发布于', '').trim();
                            } else if (line.includes('年') && line.includes('月') && line.length > 6) {
                                // 这是时间行（如 "2026年04月14日 15:44"）
                                time = line.trim();
                            } else if (!title && line.length > 2 && line.length < 100 && !/^\\d+$/.test(line)) {
                                // 跳过时间格式的行（HH:MM）
                                if (/^\\d{1,2}:\\d{2}$/.test(line.trim())) continue;
                                // 这可能是标题
                                title = line.trim();
                            }
                        }

                        // 提取数字数据 - 只取末尾的5个（浏览、评论、点赞、收藏、转发）
                        // 因为前面可能有日期数字
                        const allNumbers = [];
                        for (const line of lines) {
                            const trimmed = line.trim();
                            if (/^\\d+$/.test(trimmed)) {
                                const num = parseInt(trimmed);
                                // 数字应该在合理范围内（浏览量 > 100, 评论/点赞/收藏/转发可以 < 100）
                                if (num > 0 && num < 100000000) {
                                    allNumbers.push(num);
                                }
                            }
                        }

                        // 取末尾的5个数字（浏览、评论、点赞、收藏、转发）
                        if (allNumbers.length >= 5) {
                            const stats = allNumbers.slice(-5);
                            views = stats[0];
                            comments = stats[1];
                            likes = stats[2];
                            collects = stats[3];
                            shares = stats[4];
                        } else if (allNumbers.length >= 4) {
                            const stats = allNumbers.slice(-4);
                            views = stats[0];
                            comments = stats[1];
                            likes = stats[2];
                            collects = stats[3];
                        }

                        if (title) {
                            notes.push({
                                title: title,
                                time: time,
                                note_id: noteId,
                                views: views,
                                comments: comments,
                                likes: likes,
                                collects: collects,
                                shares: shares,
                            });
                        }
                    } catch(e) { console.error('抓取单条笔记失败', e); }
                });
                return notes;
            }
        """)

        logger.info(f"[CHAXUN] 共找到 {len(results)} 篇笔记")
        return {"ok": True, "count": len(results), "notes": results}

    except Exception as e:
        logger.exception("[CHAXUN] 查询过程异常")
        return {"ok": False, "error": str(e)}
    finally:
        if is_new:
            await page.close()
        await p.stop()
