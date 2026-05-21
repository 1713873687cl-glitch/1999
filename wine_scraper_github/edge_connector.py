"""
共用模块：Edge CDP 连接
"""

import urllib.request
import json
import logging
import socket

from playwright.async_api import async_playwright

logger = logging.getLogger(__name__)


# ─── 反检测 JS 注入脚本 ──────────────────────────────────────────
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
(() => {
    const props = Object.getOwnPropertyNames(window);
    for (const p of props) {
        if (/^cdc_[a-z0-9]+_(Array|Promise|Symbol|Object|Function)$/i.test(p)) {
            try { delete window[p]; } catch(e) {}
        }
    }
})();
Object.defineProperty(navigator, 'plugins', {
    get: () => {
        const makePlugin = (name, filename, desc) => {
            const p = Object.create(Plugin.prototype);
            Object.defineProperties(p, {
                name:        {value: name},
                filename:    {value: filename},
                description: {value: desc},
                length:      {value: 1},
            });
            return p;
        };
        return [
            makePlugin('Chrome PDF Plugin',  'internal-pdf-viewer', 'Portable Document Format'),
            makePlugin('Chrome PDF Viewer',  'mhjfbmdgcfjbbpaeojofohoefgiehjai', ''),
            makePlugin('Native Client',      'internal-nacl-plugin', ''),
        ];
    }
});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
if (!window.chrome) {
    window.chrome = {
        app: {isInstalled: false},
        runtime: {},
    };
}
"""


async def connect_edge(port: int = 9222):
    """
    连接本机 Edge 浏览器，返回 (playwright_instance, browser)。
    调用方负责调用 await p.stop() 释放。
    """
    p = await async_playwright().start()
    # 解析 host.docker.internal 为 IP，否则 Chrome 131+ 会拒绝非 IP/非 localhost 的 Host 头
    host_ip = socket.gethostbyname("host.docker.internal")
    req_obj = urllib.request.Request(
        f"http://host.docker.internal:{port}/json/version",
        headers={"Host": "localhost"},
    )
    with urllib.request.urlopen(req_obj) as resp:
        info = json.loads(resp.read())

    ws_url = info["webSocketDebuggerUrl"].replace(
        "ws://localhost", f"ws://{host_ip}:{port}"
    )
    browser = await p.chromium.connect_over_cdp(ws_url)
    return p, browser


async def get_page(browser, url_contains: str = None):
    """
    从已有 browser 中找到匹配的 tab，找不到就新建一个。
    返回 (context, page, is_new)。
    """
    for ctx in browser.contexts:
        for pg in ctx.pages:
            if url_contains and url_contains in pg.url:
                return ctx, pg, False

    target_ctx = max(
        browser.contexts, key=lambda c: len(c.pages), default=browser.contexts[0]
    )
    new_pg = await target_ctx.new_page()
    return target_ctx, new_pg, True


async def extract_article_content(page, article_sel: str = "article") -> str:
    """
    提取文章图文内容，按 DOM 顺序交替排列。
    支持 srcset、data-src 等懒加载图片。
    返回格式：图片：xxx\n正文：xxx
    """
    js_code = r"""
(articleSel) => {
    const root = document.querySelector(articleSel) || document.body;

    const skipClasses = ['sidebar','nav','menu','footer','header','ad ','social','share','comment','related','promo','banner','popup','modal','cookie','tracking','advert','navigation','nav-item','breadcrumb','pagination','widget','masthead','branding','site-header','site-footer','card-container','card-block-container','wine-list','ad-unit','paywall','related-articles','article-tag','slice-container','van-image-figure','inline-layout','wine__','card__','newsletter-signup','subscribe-form','social-share','cookie-banner','popup-overlay','modal-overlay','paywall-overlay','paywall-js','breadcrumb','nav-primary','nav-secondary','site-nav','menu-nav','mega-menu','menu-dropdown','subscribe-banner','subscribe-cta','cta-button','btn-subscribe','popup-newsletter','popup-subscribe','popup-wrapper','modal-wrapper','overlay-wrapper','newsletter-overlay','subscribe-overlay','popup-container','modal-container','popup-backdrop','modal-backdrop','overlay-backdrop','newsletter-popup','subscribe-popup','popup-dialog','modal-dialog','overlay-dialog','newsletter-form','newsletter-form__','author-bio','author__','byline','author-name','publish-date','article-meta','article-info','article-category','article-tag','share-buttons','share-icon','social-icon','copy-link','font-ui-heading','font-ui-','hawk-root','slice-author-bio','font-ui-body','font-ui-subheading','article__header','article__footer','article__nav','article__breadcrumb','article__meta-info','you-may-also','related-content','recommendation','article-footer','related-posts','also-like','more-articles','recirculation','article-recirc','recirc','recycle','article__related','sister-articles','archive','archives','more-from','more-by','also-by','previous-articles','author-articles','author-archive','more-articles-by','articles-by-author','related-posts-list','related-articles-list','taxonomy-post_tag','term-link','term-listing','more-in','more-on-tap','category-link','category-listing','topic-tag','tag-listing','taxonomy','post-tag','post-categories','entry-categories','entry-tags','entry-footer','post-footer','article-footer','footer-entry','footer-post','footer-article'];

    const shouldSkip = (el) => {
        try {
            const cn = el.className;
            if (!cn || typeof cn !== 'string') return false;
            const c = cn.toLowerCase();
            if (skipClasses.some(s => c.includes(s))) return true;
            // check ancestor chain
            let parent = el.parentElement;
            while (parent) {
                const pc = (parent.className && typeof parent.className === 'string') ? parent.className.toLowerCase() : '';
                if (pc && skipClasses.some(s => pc.includes(s))) return true;
                parent = parent.parentElement;
            }
            return false;
        } catch(e) { return false; }
    };

    const skipImgPatterns = ['data:image','logo','avatar','icon','/_next/placeholder','author','editor','contributor','staff','profile','byline','gravatar','cms.futurecdn.net/mos/','_cover','/includes/','placeholder','spacer','1x1','pixel.gif','blank.gif','/content/image/publicationissuecovers/','/channelheaders/','/furniture/facebook/','/i/pix/','dailymail.png'];
	    // 图片 URL 归一化：去掉 WordPress 尺寸后缀 (-WIDTHxHEIGHT) 用于去重比对
	    const normalizeImgUrl = (url) => {
	        if (!url) return url;
	        return url.replace(/-\d+x\d+(?=\.[a-z]{3,4}(\?|$))/i, '');
	    };
    // 额外过滤不完整的图片 URL（Cloudinary 占位符等）
    const isBrokenImgUrl = (url) => {
        if (!url) return true;
        // Cloudinary 占位符：/f_auto、/w_1000 等后面没有实际文件路径
        if (url.includes('cloudinary.com') || url.includes('res.cloudinary.com')) {
            const parts = url.split('/upload/');
            if (parts.length === 2) {
                const after = parts[1];
                // 只有转换参数没有实际文件路径
                if (/^[a-z]_[a-z]+(,[a-z]_[a-z]+)*$/.test(after) || after.length < 10) return true;
            }
        }
        return false;
    };
    const shouldSkipImg = (url) => {
        if (!url) return true;
        // 先检查不完整URL
        if (isBrokenImgUrl(url)) return true;
        const u = url.toLowerCase();
        return skipImgPatterns.some(p => u.includes(p));
    };

    // ── 文本内容过滤：跳过版权声明、推荐阅读、订阅引导等垃圾内容 ──
    const skipTextPatterns = [
        '© 20', '©20', 'all rights reserved', 'copyright',
        '未经', '不得复制', '不得转载', '侵权', '版权', '复制或重新分发',
        '您可能也喜欢', '你可能也喜欢', 'you may also like', 'you might also like',
        'related articles', 'recommended for you', 'related stories',
        'subscribe to', 'sign up for our', 'subscribe now', 'newsletter',
        'get the latest', 'stay up to date', 'join our mailing',
        'click to subscribe', 'subscribe and get', 'free newsletter',
        'follow us on', 'share this article', 'share this story',
        'was this article helpful', 'rate this article',
        'comments (', 'leave a comment', 'read more from',
        'originally published', 'this article first appeared',
        'disclaimer:', 'disclosure:', 'affiliate link',
        'advertisement', 'sponsored content',
        'more from', 'also by', 'more by', 'previous articles',
        'archive:', 'articles archive', 'author archive',
        'also in', 'more on vinous',
        'show all the wines', 'sorted by score', 'sorted by vintage',
        'producers in this article', 'wines in this article',
        'related wines', 'related producers', 'related people',
        'other articles by', 'more articles by',
        'wine enthusiast recommends', 'we recommend',
        'editors choice', 'staff picks', 'top picks',
        'best buys', 'wine deals', 'special offers',
        // 作者署名短文本，不应出现在正文中
        'founder & wine critic', 'senior editor & wine critic',
        'contributing editor', 'associate editor', 'managing editor',
    ];
    const shouldSkipText = (text) => {
        if (!text) return false;
        const t = text.toLowerCase();
        for (const pat of skipTextPatterns) {
            if (t.includes(pat)) return true;
        }
        return false;
    };

    // 先提取 og:image 作为主图
    const ogImage = document.querySelector('meta[property="og:image"]');
    const ogImgUrl = ogImage ? ogImage.getAttribute('content') : '';

    const seenImgs = new Set();
    const seenNormalized = new Set();
    const tryAddImg = (url) => {
        if (!url || seenImgs.has(url)) return false;
        const norm = normalizeImgUrl(url);
        if (seenNormalized.has(norm)) return false;
        seenImgs.add(url);
        seenNormalized.add(norm);
        return true;
    };
    const seenTexts = new Set();
    const parts = [];
    let lastWasImg = false;
    let stopped = false;

    const addText = (text) => {
        // 文本级去重：防止同一段落出现在 DOM 多个位置（桌面版/移动版/SEO层）被重复提取
        const key = text.slice(0, 120).replace(/\s+/g, '');
        if (key.length < 15 || seenTexts.has(key)) return false;
        seenTexts.add(key);
        parts.push((lastWasImg ? '正文：' : '') + text);
        lastWasImg = false;
        return true;
    };

    // 检测到以下标题文本时，停止收集后续文本（但图片继续）
    const stopSignalPatterns = [
        'you may also like', 'you might also like', '您可能也喜欢',
        'more from', 'also by', 'more by', 'more on',
        'related articles', 'related stories', 'recommended',
        'previous articles', 'articles archive', 'also in',
        'about the author', 'author bio',
        'más de', 'más artículos', 'otros artículos',
        'más del autor', 'más sobre', 'también podría', 'también podrías',
        'también te puede', 'también le puede',
        'artículos relacionados', 'recomendados',
        'show all the wines', 'producers in this article',
        'might also enjoy', 'may also enjoy',
        'find your wine a home', 'from the shop',
        'read our handy guide', 'shop now', 'buy now',
        'shop wine', 'shop all', 'our selection of',
        'more in', 'more on', 'explore more',
        'wine enthusiast recommends', 'we recommend',
        'editors choice', 'staff picks', 'top picks',
        'best buys', 'wine deals', 'special offers',
    ];
    const isStopSignal = (text) => {
        if (!text) return false;
        const t = text.toLowerCase();
        return stopSignalPatterns.some(p => t.includes(p));
    };

    // 如果有 og:image 且未被过滤，作为文章主图放在最前面
    if (ogImgUrl && !shouldSkipImg(ogImgUrl) && tryAddImg(ogImgUrl)) {
        parts.push('图片：' + ogImgUrl);
        lastWasImg = true;
    }

    // Pre-find the first wp-block-separator <hr> — article end marker.
    // Everything after the first separator is ads/related content.
    let stopAfterNode = null;
    const allSepHRs = root.querySelectorAll('hr.wp-block-separator');
    if (allSepHRs.length > 0) {
        stopAfterNode = allSepHRs[0];
    }

    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let node;
    while ((node = walker.nextNode())) {
        // 必须在 shouldSkip 之前检查 HR stop 信号（HR 的祖先可能包含 footer 等 skipClass）
        if (stopAfterNode && node === stopAfterNode) {
            stopped = true;
            continue;
        }

        if (stopped) continue;

        // 跳过不可见元素（隐藏的 SEO 文本层、移动端备用 DOM 等会重复正文）
        const nodeStyle = node.getAttribute('style') || '';
        if (nodeStyle.includes('display:none') || nodeStyle.includes('display: none')) continue;
        if (node.hasAttribute('hidden') || node.getAttribute('aria-hidden') === 'true') continue;
        // 检查祖先链上的隐藏样式（如被 hidden/aria-hidden 的父容器包裹）
        let ancestorHidden = false;
        let anc = node.parentElement;
        while (anc && anc !== root) {
            const as = anc.getAttribute('style') || '';
            if (as.includes('display:none') || as.includes('display: none')) { ancestorHidden = true; break; }
            if (anc.hasAttribute('hidden') || anc.getAttribute('aria-hidden') === 'true') { ancestorHidden = true; break; }
            anc = anc.parentElement;
        }
        if (ancestorHidden) continue;

        if (shouldSkip(node)) continue;
        const tag = node.tagName.toUpperCase();
        if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'IFRAME' || tag === 'FORM') continue;

        if (tag === 'PICTURE') {
            // 处理 PICTURE 元素，只取一张最优图
            let bestUrl = '';
            let bestWidth = 0;
            // 从所有 source 的 srcset 中挑最大宽度的
            const sources = node.querySelectorAll('source');
            for (const src of sources) {
                const ss = src.srcset || '';
                if (ss) {
                    const candidates = ss.split(',').map(p => {
                        const parts = p.trim().split(' ');
                        const u = parts[0];
                        const w = parseInt(parts[1]) || 0;
                        return { url: u, width: w };
                    }).filter(c => c.url && !shouldSkipImg(c.url));
                    for (const c of candidates) {
                        if (c.width > bestWidth) { bestWidth = c.width; bestUrl = c.url; }
                        else if (!bestUrl && c.url) { bestUrl = c.url; }
                    }
                }
            }
            // fallback: picture 内的 img
            if (!bestUrl) {
                const picImg = node.querySelector('img');
                if (picImg) {
                    const ss = picImg.srcset || '';
                    if (ss) {
                        const candidates = ss.split(',').map(p => {
                            const parts = p.trim().split(' ');
                            const u = parts[0];
                            const w = parseInt(parts[1]) || 0;
                            return { url: u, width: w };
                        }).filter(c => c.url && !shouldSkipImg(c.url));
                        for (const c of candidates) {
                            if (c.width > bestWidth) { bestWidth = c.width; bestUrl = c.url; }
                            else if (!bestUrl && c.url) { bestUrl = c.url; }
                        }
                    }
                    if (!bestUrl) {
                        const src = picImg.src || '';
                        if (src && !shouldSkipImg(src)) bestUrl = src;
                    }
                }
            }
            if (bestUrl && tryAddImg(bestUrl)) {
                parts.push('图片：' + bestUrl);
                lastWasImg = true;
            }
        } else if (tag === 'IMG') {
            let url = '';
            const srcset = node.srcset || '';
            if (srcset) {
                const candidates = srcset.split(',').map(p => {
                    const parts = p.trim().split(' ');
                    const u = parts[0];
                    const w = parseInt(parts[1]) || 0;
                    return { url: u, width: w };
                }).filter(c => c.url && !shouldSkipImg(c.url));
                let best = '';
                let bestW = 0;
                for (const c of candidates) {
                    if (c.url.includes('/_next/image')) {
                        try {
                            const params = new URLSearchParams(c.url.split('?')[1]);
                            const orig = params.get('url');
                            if (orig && !shouldSkipImg(orig)) { best = window.location.origin + c.url; bestW = c.width; }
                        } catch(e) {}
                    } else if ((c.url.startsWith('http://') || c.url.startsWith('https://')) && !seenImgs.has(c.url) && !seenNormalized.has(normalizeImgUrl(c.url))) {
                        if (c.width > bestW) { bestW = c.width; best = c.url; }
                        else if (!best) { best = c.url; bestW = c.width; }
                    }
                }
                if (best) { url = best; }
            }
            if (!url) {
                let src = node.src || '';
                // 懒加载：src 为空或占位符时，尝试 data-src / data-lazy-src / data-original
                if (!src || src.startsWith('data:') || /placeholder|1x1|spacer|blank/i.test(src)) {
                    src = node.getAttribute('data-src') || node.getAttribute('data-lazy-src') ||
                          node.getAttribute('data-original') || node.getAttribute('data-srcset') || src;
                }
                if (src && !shouldSkipImg(src)) {
                    if (src.includes('/_next/image?url=')) {
                        try {
                            const params = new URLSearchParams(src.split('?')[1]);
                            const orig = params.get('url');
                            if (orig) { url = window.location.origin + src; } else { url = src; }
                        } catch(e) { url = src; }
                    } else { url = src; }
                }
            }
            if (tryAddImg(url)) { parts.push('图片：' + url); lastWasImg = true; }
        } else if (tag === 'FIGURE') {
            // 跳过已有 <picture> 父元素的 img，避免和 PICTURE 处理重复
            const imgs = node.querySelectorAll('img');
            for (const img of imgs) {
                if (img.closest('picture')) continue;  // PICTURE handler 已处理
                let url = '';
                const srcset = img.srcset || '';
                if (srcset) {
                    const candidates = srcset.split(',').map(p => {
                        const parts = p.trim().split(' ');
                        const u = parts[0];
                        const w = parseInt(parts[1]) || 0;
                        return { url: u, width: w };
                    }).filter(c => c.url && !shouldSkipImg(c.url));
                    let best = '';
                    let bestW = 0;
                    for (const c of candidates) {
                        if (c.url.includes('/_next/image')) {
                            try {
                                const params = new URLSearchParams(c.url.split('?')[1]);
                                const orig = params.get('url');
                                if (orig && !shouldSkipImg(orig)) { best = window.location.origin + c.url; bestW = c.width; }
                            } catch(e) {}
                        } else if ((c.url.startsWith('http://') || c.url.startsWith('https://')) && !seenImgs.has(c.url) && !seenNormalized.has(normalizeImgUrl(c.url))) {
                            if (c.width > bestW) { bestW = c.width; best = c.url; }
                            else if (!best) { best = c.url; bestW = c.width; }
                        }
                    }
                    if (best) { url = best; }
                }
                if (!url) {
                    let src = img.src || '';
                    if (!src || src.startsWith('data:') || /placeholder|1x1|spacer|blank/i.test(src)) {
                        src = img.getAttribute('data-src') || img.getAttribute('data-lazy-src') ||
                              img.getAttribute('data-original') || img.getAttribute('data-srcset') || src;
                    }
                    if (src && !shouldSkipImg(src)) {
                        if (src.includes('/_next/image?url=')) {
                            try {
                                const params = new URLSearchParams(src.split('?')[1]);
                                const orig = params.get('url');
                                if (orig) { url = window.location.origin + src; } else { url = src; }
                            } catch(e) { url = src; }
                        } else { url = src; }
                    }
                }
                if (tryAddImg(url)) { parts.push('图片：' + url); lastWasImg = true; }
            }
            const fc = node.querySelector('figcaption');
            if (fc) { const t = fc.innerText.trim().replace(/\s+/g, ' '); if (t.length > 5 && !shouldSkipText(t)) addText(t); }
        } else if (['P','H1','H2','H3','H4','H5','H6','BLOCKQUOTE','LI'].includes(tag)) {
            if (stopped) continue;
            const clone = node.cloneNode(true);
            clone.querySelectorAll('script,style').forEach(e => e.remove());
            const t = clone.innerText.trim().replace(/\s+/g, ' ');
            // 检测停止信号（仅在标题标签上）
            if (['H2','H3','H4'].includes(tag) && isStopSignal(t)) {
                stopped = true;
                continue;
            }
            if (t.length > 20 && !shouldSkipText(t)) { addText(t); }
        } else if (tag === 'DIV') {
            if (stopped) continue;
            // 先取原始文本，再清架子，避免大段文章内容 DIV 被误杀
            const origText = node.innerText.trim().replace(/\s+/g, ' ');
            const clone = node.cloneNode(true);
            clone.querySelectorAll('script,style,iframe,form').forEach(e => e.remove());
            const t = clone.innerText.trim().replace(/\s+/g, ' ');
            const useText = t.length > 20 ? t : origText;
            if (useText.length > 50 && !shouldSkipText(useText)) {
                // 短文本（<200字符）检测停止信号
                if (useText.length < 200 && isStopSignal(useText)) {
                    stopped = true;
                    continue;
                }
                // 如果 div 内部还包含其他文本块元素，交给子元素单独处理，避免父 div 的 innerText 与子元素重复
                const hasTextChildren = node.querySelector('p, h1, h2, h3, h4, h5, h6, blockquote, li, div, figure');
                const hasImg = node.querySelector('img');
                if (!hasTextChildren || hasImg) { addText(useText); }
            }
        }
    }

    return parts.join('\n');
}
"""
    content = await page.evaluate(f"({js_code})('{article_sel}')")
    return _deduplicate_content(content or "")


def _deduplicate_content(content: str) -> str:
    """Python 层后处理去重：基于文本包含关系去重（短文本是长文本前缀 → 跳过）"""
    lines = content.split("\n")
    seen_texts = []  # [(normalized_full_text, original_line)]
    seen_imgs = set()
    result = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.startswith("图片："):
            url = stripped[3:]
            if url not in seen_imgs:
                seen_imgs.add(url)
                result.append(stripped)
        else:
            text = stripped[3:] if stripped.startswith("正文：") else stripped
            if len(text) < 15:
                continue
            norm = text.replace(" ", "").replace("\t", "").replace("\n", "")

            is_dup = False
            for existing in seen_texts:
                # 短文本是长文本的前缀 → 重复
                if len(norm) < len(existing) and existing.startswith(norm):
                    is_dup = True
                    break
                # 长文本包含短文本 → 用长文本替换短文本
                if len(norm) >= len(existing) and norm.startswith(existing):
                    seen_texts.remove(existing)
                    # 从 result 中移除对应的旧行
                    for j in range(len(result) - 1, -1, -1):
                        r = result[j]
                        rt = r[3:] if r.startswith("正文：") else r
                        if rt.replace(" ", "").replace("\t", "").replace("\n", "") == existing:
                            result.pop(j)
                            break
                    break

            if not is_dup:
                seen_texts.append(norm)
                result.append(stripped)

    return "\n".join(result)


async def new_stealth_page(context):
    """
    复用已有的空 Tab（about:blank / 新标签页），避免创建新 Tab 导致 Edge 弹前台。
    只有在没有空 Tab 时才创建新页面。
    """
    # 查找已有的空闲 Tab
    for pg in context.pages:
        url = pg.url
        if url in ("about:blank", "") or "newtab" in url or "ntp.msn.com" in url:
            await pg.add_init_script(STEALTH_JS)
            await pg.set_viewport_size({"width": 1366, "height": 768})
            return pg

    # 没有空 Tab，创建一个（后备方案，创建后立即隐藏不激活）
    page = await context.new_page()
    await page.add_init_script(STEALTH_JS)
    await page.set_viewport_size({"width": 1366, "height": 768})
    # 静默处理：创建后强制隐藏窗口，不弹到前台
    try:
        await page.evaluate(
            "() => { window.blur(); if (document.activeElement) document.activeElement.blur(); }"
        )
    except Exception:
        pass
    return page