# 文章采集 Skills

> 当用户说"抓取外网文章"时，调用此 Skill

## 通用流程

### Step 1: 分析目标网页

用 Playwright 或 WebFetch 访问目标网址，分析：
- 文章列表的 HTML 结构（用 JS 提取 `document.querySelectorAll` 找 article/post/div.item 等容器）
- 时间标识的 CSS 选择器（优先 `<time datetime="...">` 属性，其次 class 含 date/posted/entry-date 的元素）
- 文章链接的提取方式（找 `<a href>`）

### Step 2: 确定采集源

一个网站可能有多个栏目（如 news/、articles/），每条生产线应该用**独立的接口**，分开请求不同的 URL 路径。

### Step 3: 写 Scraper 模块

参考 `wineindustryadvisor_scraper.py` 的模式：

```
文件命名：{site}_scraper.py
类命名：{SITE}_{CATEGORY}_ArticlesByDateRequest
函数命名：do_get_{site}_{category}_articles_by_date
```

核心结构：
```python
# ─── 请求模型 ─────────────────────────────────────────────────────
class {SITE}_{CAT}_ArticlesByDateRequest(BaseModel):
    days_back: int = 1  # 默认昨天
    timeout: int = 60

# ─── 日期解析 ─────────────────────────────────────────────────────
def parse_{site}_date(date_str: str, year_hint: int) -> datetime | None:
    # 支持 ISO 格式、人类可读格式（"April 14, 2026"）、URL 嵌入格式

# ─── 页面扫描 ─────────────────────────────────────────────────────
async def scan_{site}_page(page, url: str, target_dates: list[datetime]) -> list[dict]:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await asyncio.sleep(5)
    # JS 提取所有文章卡片，过滤日期匹配
    # 返回 [{"url": ..., "title": ..., "date": "YYYY-MM-DD"}]

# ─── 单篇抓取 ─────────────────────────────────────────────────────
async def scrape_{site}_article(page, url: str) -> dict:
    # 访问文章页，用 extract_article_content() 提取图文
    # 返回 {"url": ..., "title": ..., "content": "...", "paywall": false}

# ─── 对外接口 ─────────────────────────────────────────────────────
async def do_get_{site}_{cat}_articles_by_date(req: {SITE}_{CAT}_ArticlesByDateRequest) -> dict:
    # 连接 Edge(port=9222) → 计算目标日期 → 扫描页面 → 逐篇抓取 → 返回结果
```

### Step 4: 注册到 server.py

```python
# 导入
from {site}_scraper import {SITE}_{CAT}_ArticlesByDateRequest, do_get_{site}_{cat}_articles_by_date

# 路由
@app.post("/get_{site}_{cat}_articles_by_date")
async def get_{site}_{cat}_articles_by_date(req: {SITE}_{CAT}_ArticlesByDateRequest):
    result = await do_get_{site}_{cat}_articles_by_date(req)
    return JSONResponse(content=result)
```

### Step 5: 更新 CLAUDE.md

在 API 表格里新增一行：
```
| POST | `/get_{site}_{cat}_articles_by_date` | {SiteName} {Category} — 按日期批量抓取 {url} |
```

## 返回内容格式（统一）

```json
{
  "success": true,
  "count": 2,
  "articles": [
    {
      "url": "https://target-site.com/path/article-title/",
      "title": "文章标题（截取200字符）",
      "date": "2026-04-15",
      "content": "图片：https://...\n正文：文章内容...",
      "paywall": false
    }
  ]
}
```

**content 格式**：图文交替，`图片：` + URL 换行 `正文：` + 文本，参考 `edge_connector.py:extract_article_content()`。

## 日期过滤逻辑

- 默认 `days_back=1` 即昨天（today-1）
- 目标日期集合：`{today - timedelta(days=i) for i in range(1, days_back+1)}`
- 匹配方式：`dt.date() in target_dates`
- 优先用 `<time datetime="...">` 的 ISO 属性，比页面文本更可靠

## 无登录 vs 需要登录

| 类型 | 处理方式 |
|------|---------|
| 无登录 | 直接抓，skip paywall 检测即可 |
| 需要登录 | 参考 `jebdunnuck_scraper.py:ensure_jd_login()` 的模式，先检查登录状态，必要时自动登录 |

## 关键文件参考

- `edge_connector.py` — `connect_edge()`, `new_stealth_page()`, `extract_article_content()`
- `wineindustryadvisor_scraper.py` — 无登录网站的标准模式（xw/zy 双接口）
- `jebdunnuck_scraper.py` — 需要登录网站的参考模式
- `server.py` — 路由注册位置
- `CLAUDE.md` — API 文档更新位置