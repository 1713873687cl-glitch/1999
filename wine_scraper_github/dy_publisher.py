"""
抖音创作者数据查询模块
功能：查询抖音作品数据
"""

import asyncio
import logging

from pydantic import BaseModel

from edge_connector import connect_edge

logger = logging.getLogger(__name__)


# ─── 请求模型 ──────────────────────────────────────────────────────

class DyArticleRequest(BaseModel):
    url: str = ""
    timeout: int = 60


# ─── 工具函数 ──────────────────────────────────────────────────────

async def _get_dy_page(browser):
    """获取抖音创作者页面"""
    for ctx in browser.contexts:
        for pg in ctx.pages:
            if "creator.douyin.com" in pg.url:
                return ctx, pg, False

    logger.warning("[DY] 未找到抖音 Tab，在已有 context 中新建")
    target_ctx = max(browser.contexts, key=lambda c: len(c.pages), default=browser.contexts[0])
    new_pg = await target_ctx.new_page()
    return target_ctx, new_pg, True


# ─── 抖音数据查询 ─────────────────────────────────────────────────

async def do_get_dy_articles() -> dict:
    """
    查询抖音创作者后台的所有作品数据。
    返回：标题、时间、播放、点赞、评论、分享、收藏、弹幕
    """
    p, browser = await connect_edge(port=9333)
    context, page, is_new = await _get_dy_page(browser)
    await page.set_viewport_size({"width": 1440, "height": 900})

    try:
        logger.info("[DY] 导航到作品管理页面...")
        await page.goto("https://creator.douyin.com/creator-micro/content/manage?enter_from=publish", wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(5)  # 等待页面完全加载

        # 尝试滚动加载更多
        for _ in range(3):
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await asyncio.sleep(1)

        results = await page.evaluate("""
            () => {
                const notes = [];

                // 查找作品项 - 尝试多种选择器
                const selectors = [
                    '[class*="video-item"]',
                    '[class*="video-card"]',
                    '[class*="content-item"]',
                    '.video-item',
                    '.card'
                ];

                let items = [];
                for (const sel of selectors) {
                    const found = document.querySelectorAll(sel);
                    if (found.length > 0) {
                        items = Array.from(found);
                        break;
                    }
                }

                // 如果找不到，尝试查找包含作品信息的元素
                if (items.length === 0) {
                    // 查找包含"播放"、"点赞"等关键词的元素容器
                    const allDivs = document.querySelectorAll('div[class]');
                    for (const div of allDivs) {
                        const text = div.innerText || '';
                        if (text.includes('播放') && text.includes('点赞') && text.includes('评论')) {
                            items.push(div);
                            break;
                        }
                    }
                }

                // 从页面整体提取数据（更可靠）
                const fullText = document.body.innerText;
                const lines = fullText.split('\\n');

                let currentNote = null;
                let title = '', time = '', status = '';

                for (let i = 0; i < lines.length; i++) {
                    const line = lines[i].trim();

                    // 检测标题行（包含#标签或较长的描述）
                    if (line.includes('#') || (line.length > 5 && line.length < 200 && !line.includes('播放') && !line.includes('点赞') && !line.includes('评论') && !line.includes('分享') && !line.includes('收藏') && !line.includes('作品') && !line.includes('管理') && !line.includes('审核') && !line.includes('发布'))) {
                        if (line.includes('#')) {
                            title = line;
                        }
                    }

                    // 检测发布时间
                    if (line.includes('年') && line.includes('月') && line.includes('日')) {
                        time = line;
                    }

                    // 检测作品状态
                    if (line === '已发布' || line === '审核中' || line === '未通过') {
                        status = line;
                    }

                    // 检测统计数据 - 当出现"播放"时读取后面的数字
                    if (line === '播放' && title) {
                        let views = 0, likes = 0, comments = 0, shares = 0, collects = 0, danmus = 0;

                        // 向后查找数字
                        for (let j = i + 1; j < Math.min(i + 20, lines.length); j++) {
                            const nextLine = lines[j].trim();
                            const numMatch = nextLine.match(/^\\d+$/);
                            if (numMatch) {
                                const num = parseInt(numMatch[0]);
                                if (views === 0 && j > i && j <= i + 2) views = num;
                                else if (likes === 0 && j > i + 2) likes = num;
                                else if (comments === 0 && j > i + 4) comments = num;
                                else if (shares === 0 && j > i + 6) shares = num;
                                else if (collects === 0 && j > i + 8) collects = num;
                                else if (danmus === 0 && j > i + 10) danmus = num;
                            }
                            // 遇到新的"播放"或"作品"时停止
                            if ((nextLine === '播放' || nextLine.includes('作品')) && j > i + 5) break;
                        }

                        if (title) {
                            notes.push({
                                title: title,
                                time: time,
                                status: status,
                                views: views,
                                likes: likes,
                                comments: comments,
                                shares: shares,
                                collects: collects,
                                danmus: danmus,
                            });
                            title = '';
                            time = '';
                            status = '';
                        }
                    }
                }

                // 备用方案：直接从DOM提取
                if (notes.length === 0) {
                    // 查找包含数字统计的区域
                    const text = document.body.innerText;
                    const parts = text.split('已发布').filter(p => p.trim());

                    for (const part of parts) {
                        const lines = part.split('\\n').filter(l => l.trim());
                        let title = '', time = '', views = 0, likes = 0, comments = 0, shares = 0, collects = 0, danmus = 0;

                        for (const line of lines) {
                            // 标题（包含#或较长）
                            if ((line.includes('#') || line.length > 10) && !line.match(/^\\d+$/)) {
                                if (!title) title = line;
                            }
                            // 时间
                            if (line.includes('年') && line.includes('月') && line.includes('日')) {
                                time = line;
                            }
                        }

                        // 提取数字
                        const nums = part.match(/\\d+/g) || [];
                        // 根据上下文过滤合理的数字
                        for (let i = 0; i < nums.length; i++) {
                            const num = parseInt(nums[i]);
                            if (num > 0 && num < 100000000) {
                                if (views === 0 && i < 3) views = num;
                                else if (likes === 0 && i >= 2) likes = num;
                                else if (comments === 0 && i >= 4) comments = num;
                                else if (shares === 0 && i >= 6) shares = num;
                                else if (collects === 0 && i >= 8) collects = num;
                                else if (danmus === 0 && i >= 10) danmus = num;
                            }
                        }

                        if (title) {
                            notes.push({
                                title: title,
                                time: time,
                                status: '已发布',
                                views: views,
                                likes: likes,
                                comments: comments,
                                shares: shares,
                                collects: collects,
                                danmus: danmus,
                            });
                        }
                    }
                }

                return notes;
            }
        """)

        logger.info(f"[DY] 共找到 {len(results)} 个作品")
        return {"ok": True, "count": len(results), "notes": results}

    except Exception as e:
        logger.exception("[DY] 查询过程异常")
        return {"ok": False, "error": str(e)}
    finally:
        if is_new:
            await page.close()
        await p.stop()
