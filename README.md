# Wine Scraper — 葡萄酒行业资讯本地抓取系统

一套运行在本地 Docker 环境中的葡萄酒资讯抓取服务，覆盖 **16 个国际葡萄酒媒体**，通过 FastAPI 暴露 HTTP 接口供 n8n 工作流定时调用，实现从抓取、反扒、清洗到多渠道分发的全链路自动化。

## 架构概览

```
┌─────────────────────────────────────────────────────────────────┐
│                        n8n 工作流                               │
│  定时触发 → 调用 API → 接收 JSON → 格式化为文章 → 推送发布         │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTP POST
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                   FastAPI (server.py)                            │
│   /get_*_articles_by_date  — 按日期批量抓取                      │
│   /get_*_article           — 抓取单篇文章正文                    │
│   /publish_xhs             — 发布到小红书                         │
│   /publish_gzh             — 保存公众号素材                       │
└──────────────────────────┬──────────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│              Playwright → Edge CDP (edge_connector.py)           │
│   Stealth JS 注入 │ 反检测 │ 人类行为模拟 │ CAPTCHA 自动处理      │
└─────────────────────────────────────────────────────────────────┘
```

## 覆盖媒体（16 个）

### 付费媒体（需登录凭据）
| 媒体 | 模块 | 说明 |
|------|------|------|
| Robert Parker / Wine Advocate | `rp_scraper.py` | 评分文章 + 产区报告 |
| James Suckling | `js_scraper.py` | 评分文章 |
| Decanter | `decanter_scraper.py` | 行业新闻 |
| Jeb Dunnuck | `jebdunnuck_scraper.py` | 评分文章 |
| Vinous | `vinous_scraper.py` | 品鉴笔记 + 评分 |
| Winehog | `winehog_scraper.py` | 勃艮第深度报道 |

### 公开媒体（RSS / Atom / 公开页面）
| 媒体 | 模块 | 抓取方式 |
|------|------|----------|
| Wine-Searcher | `wine_scraper.py` | 浏览器自动化 + CAPTCHA 处理 |
| Wine Industry Advisor | `wineindustryadvisor_scraper.py` | 公开页面解析 |
| Wine Industry Insight | `wineindustryinsight_scraper.py` | 每日新闻聚合页 |
| Liv-ex Blog | `liv_ex_scraper.py` | WordPress RSS |
| Wine Business | `winebusiness_scraper.py` | 公开页面 |
| Wine Intelligence | `wine_intelligence_scraper.py` | Atom 订阅源 |
| IWSR Insight | `iwsr_scraper.py` | RSS 订阅源 |
| Wine Enthusiast | `wine_enthusiast_scraper.py` | 公开页面 |

### 分发渠道
| 渠道 | 模块 | 说明 |
|------|------|------|
| 小红书 | `xhs_publisher.py` | 创作者平台发布 + 数据查询 |
| 微信公众号 | `gzh_publisher.py` | 素材解析 + 本地保存 |
| 抖音 | `dy_publisher.py` | 创作者数据查询 |

## 核心逻辑：抓取流程

### 1. 按日期批量抓取（每日定时任务的主入口）

```
n8n 调用 /get_rp_articles_by_date?days_back=1
  → 浏览器访问首页文章列表
  → 逐个匹配文章日期
  → 对匹配的文章逐个抓取正文
  → 返回 [{标题, 正文, 日期, URL, 图片}, ...]
```

每次抓取复用同一个浏览器会话（含登录态），避免重复登录触发风控。

### 2. 登录态管理

对于付费媒体，每个 scraper 的 `ensure_*_login()` 函数：
- 先访问网站首页检查登录状态
- 若未登录，通过 CDP 协议操控 Edge 浏览器自动填写表单
- 凭据从环境变量读取，不写入代码
- 整个容器运行期间保持登录态

### 3. 正文抽取

`edge_connector.py:extract_article_content()` 统一处理正文抽取：
- 移除 `<script>`、`<style>`、`<iframe>` 等干扰元素
- 保留 `<img>` 标签（含 src 和 alt），供下游 n8n 重新上传图片
- 输出结构化 JSON：`{title, body_html, text, images}`

## 反爬对抗方案

### 核心策略：用真浏览器伪装真人

整个系统不发送任何 HTTP 请求库的请求。所有流量走真实的 **Microsoft Edge 浏览器**，通过 Playwright 的 CDP（Chrome DevTools Protocol）远程连接操控。

**为什么是 Edge？**
- Cloudflare 等 WAF 对 Chrome headless 已有成熟的检测指纹库
- Edge 作为消费级浏览器，其 CDP 端口不在常规扫描范围内
- 带上正常用户配置文件（cookies、历史记录），行为更像日常用户

### 反检测注入（`edge_connector.py:STEALTH_JS`）

每个新页面在加载前注入以下反检测代码：

```javascript
// 1. 隐藏 webdriver 标记
navigator.webdriver → undefined

// 2. 删除 Chrome 自动化痕迹
delete window['cdc_*']  // Playwright 注入的隐藏属性

// 3. 伪造浏览器插件列表
navigator.plugins → [Chrome PDF Plugin, Chrome PDF Viewer, Native Client]

// 4. 伪造 chrome 对象
window.chrome = { app: {isInstalled: false}, runtime: {} }
```

### CAPTCHA 自动处理（`wine_scraper.py`）

Wine-Searcher 使用 Cloudflare + PerimeterX 双层防护，触发验证时系统自动处理：

**验证页检测** — `is_challenge_page()`
```python
# 检测 20+ 个验证信号
CHALLENGE_SIGNALS = [
    "just a moment", "ddos protection",
    "cf-turnstile", "px-captcha", "perimeterx",
    "press-and-hold", "按住以确认", ...
]
```

**Press & Hold（按住验证）自动破解** — `handle_press_and_hold()`
```
1. 定位 #px-captcha 元素
2. 人类化鼠标轨迹 (贝塞尔曲线 + 随机抖动) 移动到按钮
3. 按下鼠标左键
4. 保持按压 10-15 秒（期间模拟手部微颤：高斯噪声 + 随机漂移）
5. 随机间隔变速（模拟人类注意力不集中）
6. 松开鼠标
7. 等待验证通过
```

整个过程用二次贝塞尔曲线 + 随机步长模拟鼠标轨迹，按压期间加入高斯分布的微小抖动，避免 WAF 的行为分析检测到机械操作。

### 隐私保护

- Edge 窗口自动最小化（`_minimize_edge()`），避免浏览器弹窗干扰
- 复用已有标签页而非创建新窗口（`new_stealth_page()`），减少桌面闪烁
- 所有操作可后台静默运行

## 与 n8n 的协作模式

### n8n 角色：编排层

```
┌──────────────────────────────────────────────────────────┐
│                    n8n 工作流示例                         │
│                                                          │
│  Cron 触发器 (每天 8:00)                                  │
│       │                                                  │
│       ▼                                                  │
│  HTTP Request → POST /get_rp_articles_by_date             │
│       │         {days_back: 1}                            │
│       ▼                                                  │
│  Loop Over Items → 逐篇处理每篇文章                        │
│       │                                                  │
│       ├── AI 节点 → 翻译 / 摘要生成                        │
│       ├── HTTP Request → 下载图片                          │
│       ├── HTTP Request → POST /publish_gzh → 保存公众号素材  │
│       └── HTTP Request → POST /publish_xhs → 发布小红书     │
│                                                          │
└──────────────────────────────────────────────────────────┘
```

### 为什么用 n8n 而不是写在 Python 里？

1. **可视化编排**：抓取→过滤→AI处理→分发，流程清晰
2. **灵活调整**：增减分发渠道、修改定时策略不需要改代码重启容器
3. **错误重试**：n8n 自带重试机制，单篇文章失败不影响整个批次
4. **人工干预**：可在 n8n 界面暂停某条数据、手动重新处理

### API 设计原则

- **统一返回格式**：所有 `/get_*_articles_by_date` 返回 `[{title, body_html, text, date, url, images}, ...]`
- **按日期过滤在 n8n 侧**：API 返回 `days_back` 天内的所有文章，n8n 根据 `date` 字段做精确筛选
- **幂等性**：相同参数多次调用返回相同结果，n8n 可以安全重试

## 部署

### 前置条件
- Docker & Docker Compose
- Microsoft Edge 浏览器（开启远程调试端口 9222、9333）

### 快速启动

```bash
# 1. 配置环境变量
cp .env.example .env
# 编辑 .env 填入各网站的登录凭据

# 2. 启动 Edge 调试端口
start_edge.bat    # 端口 9222（WS 报价）
start_edge_xhs.bat  # 端口 9333（小红书）

# 3. 启动服务
docker compose up -d --build

# 4. 验证
curl http://localhost:8000/health
```

### 环境变量

所有登录凭据通过 `.env` 文件注入容器：

| 变量 | 对应网站 |
|------|----------|
| `RP_EMAIL` / `RP_PASSWORD` | Robert Parker |
| `JS_EMAIL` / `JS_PASSWORD` | James Suckling |
| `DECANTER_EMAIL` / `DECANTER_PASSWORD` | Decanter |
| `JD_EMAIL` / `JD_PASSWORD` | Jeb Dunnuck |
| `VINOUS_EMAIL` / `VINOUS_PASSWORD` | Vinous |
| `WINEHOG_EMAIL` / `WINEHOG_PASSWORD` | Winehog |

## API 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查 |
| POST | `/scrape` | Wine-Searcher 报价抓取 |
| POST | `/get_html` | 抓取任意 URL 的 HTML |
| POST | `/get_rp_article` | Robert Parker 单篇文章 |
| POST | `/get_rp_articles_by_date` | Robert Parker 按日期批量抓取 |
| POST | `/get_js_article` | James Suckling 单篇文章 |
| POST | `/get_js_articles_by_date` | James Suckling 按日期批量抓取 |
| POST | `/get_decanter_article` | Decanter 单篇文章 |
| POST | `/get_decanter_articles_by_date` | Decanter 按日期批量抓取 |
| POST | `/get_jebdunnuck_article` | Jeb Dunnuck 单篇文章 |
| POST | `/get_jebdunnuck_articles_by_date` | Jeb Dunnuck 按日期批量抓取 |
| POST | `/get_vinous_article` | Vinous 单篇文章 |
| POST | `/get_vinous_articles_by_date` | Vinous 按日期批量抓取 |
| POST | `/get_winehog_article` | Winehog 单篇文章 |
| POST | `/get_winehog_articles_by_date` | Winehog 按日期批量抓取 |
| POST | `/get_wia_xw_articles_by_date` | WIA 新闻版 按日期批量抓取 |
| POST | `/get_wia_zy_articles_by_date` | WIA 专业版 按日期批量抓取 |
| POST | `/get_wii_articles_by_date` | Wine Industry Insight 按日期批量抓取 |
| POST | `/get_livex_articles_by_date` | Liv-ex Blog 按日期批量抓取 |
| POST | `/get_wi_articles_by_date` | Wine Intelligence 按日期批量抓取 |
| POST | `/get_wi_article` | Wine Intelligence 单篇文章 |
| POST | `/get_iwsr_articles_by_date` | IWSR 按日期批量抓取 |
| POST | `/get_iwsr_article` | IWSR 单篇文章 |
| POST | `/get_we_article` | Wine Enthusiast 单篇文章 |
| POST | `/get_we_articles_by_date` | Wine Enthusiast 按日期批量抓取 |
| POST | `/publish_xhs` | 发布到小红书创作者平台 |
| POST | `/get_note_stats` | 查询小红书笔记数据 |
| GET | `/xhs_chaxun` | 列出所有小红书笔记 |
| POST | `/publish_gzh` | 解析文章并保存公众号素材到本地 |
| GET | `/gzh_chaxun` | 查询公众号已发布文章数据 |
| POST | `/get_dy_articles` | 查询抖音创作者数据 |

## 技术栈

- **Python 3** + FastAPI + Uvicorn
- **Playwright** (CDP 模式连接本地 Edge)
- **BeautifulSoup4** + **feedparser** (HTML/RSS 解析)
- **Docker** (mcr.microsoft.com/playwright/python 镜像)
- **n8n** (工作流编排)
