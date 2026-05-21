# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Wine scraping HTTP service that scrapes pricing from Wine-Searcher and publishes content to Xiaohongshu (小红书). Runs as a FastAPI service with Playwright/Edge for browser automation.

## Architecture

```
server.py          — FastAPI entry, routes only
wine_scraper.py    — Wine-Searcher scraping + challenge/CAPTCHA handling
xhs_publisher.py   — Xiaohongshu publishing + stats queries
edge_connector.py  — Shared Edge CDP connection + stealth JS injection
rp_login.py        — Robert Parker auto-login
rp_scraper.py      — Robert Parker article scraper
js_scraper.py      — James Suckling article scraper
decanter_scraper.py — Decanter article scraper
jebdunnuck_scraper.py — JebDunnuck article scraper
vinous_scraper.py  — Vinous article scraper
vinehog_scraper.py — Winehog article scraper
wineindustryadvisor_scraper.py — Wine Industry Advisor article scraper (无需登录，xw=news/ zy=articles/)
wineindustryinsight_scraper.py — Wine Industry Insight 每日新闻聚合 scraper
liv_ex_scraper.py — Liv-ex Blog WordPress RSS scraper
wine_intelligence_scraper.py — Wine Intelligence 文章 scraper (通过 Atom 订阅源抓取)
iwsr_scraper.py — IWSR Insight 文章 scraper (通过 RSS 订阅源抓取)
wine_enthusiast_scraper.py — Wine Enthusiast 文章 scraper (The Latest Serving 区块)
```

## Running

**Local development** (requires Edge with remote debugging):
```bash
uvicorn server:app --reload --port 8000
```

**Docker**:
```bash
docker-compose up --build
```

**Edge must be running** with remote debugging on the respective ports:
- Port 9222 — Wine-Searcher scraping
- Port 9333 — Xiaohongshu operations

Start Edge: `start_edge.bat` or `start_edge_xhs.bat`

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/scrape` | Scrape wine price from Wine-Searcher |
| POST | `/get_html` | Get raw HTML from any URL |
| POST | `/publish_xhs` | Publish note to Xiaohongshu |
| POST | `/get_note_stats` | Get stats for a Xiaohongshu note |
| GET | `/xhs_chaxun` | List all Xiaohongshu notes |
| GET | `/health` | Health check |
| POST | `/get_rp_article` | Robert Parker — 抓取单篇文章 |
| POST | `/get_rp_articles_by_date` | Robert Parker — 按日期批量抓取 |
| POST | `/get_js_article` | James Suckling — 抓取单篇文章 |
| POST | `/get_js_articles_by_date` | James Suckling — 按日期批量抓取 |
| POST | `/get_decanter_article` | Decanter — 抓取单篇文章 |
| POST | `/get_decanter_articles_by_date` | Decanter — 按日期批量抓取 |
| POST | `/get_jebdunnuck_article` | JebDunnuck — 抓取单篇文章 |
| POST | `/get_jebdunnuck_articles_by_date` | JebDunnuck — 按日期批量抓取 |
| POST | `/get_vinous_article` | Vinous — 抓取单篇文章 |
| POST | `/get_vinous_articles_by_date` | Vinous — 按日期批量抓取 |
| POST | `/get_winehog_article` | Winehog — 抓取单篇文章 |
| POST | `/get_winehog_articles_by_date` | Winehog — 按日期批量抓取 |
| POST | `/get_wia_xw_articles_by_date` | Wine Industry Advisor 新闻(xw) — 按日期批量抓取 news/ |
| POST | `/get_wia_zy_articles_by_date` | Wine Industry Advisor 专业(zy) — 按日期批量抓取 articles/ |
| POST | `/get_wii_articles_by_date` | Wine Industry Insight — 按日期批量抓取每日新闻聚合 |
| POST | `/get_livex_articles_by_date` | Liv-ex Blog — 按日期批量抓取 WordPress RSS 博客文章 |
| POST | `/get_wi_articles_by_date` | Wine Intelligence — 通过 Atom 订阅源按日期批量抓取博客文章 |
| POST | `/get_iwsr_articles_by_date` | IWSR Insight — 通过 RSS 订阅源按日期批量抓取文章 |
| POST | `/get_iwsr_article` | IWSR Insight — 抓取单篇文章 |
| POST | `/get_we_article` | Wine Enthusiast — 抓取单篇文章 |
| POST | `/get_we_articles_by_date` | Wine Enthusiast — 按日期批量抓取 The Latest Serving 区块文章 |
| POST | `/get_we_article` | Wine Enthusiast — 抓取单篇文章 |
| POST | `/get_we_articles_by_date` | Wine Enthusiast — 按日期批量抓取 The Latest Serving 区块文章 |

## Key Technical Details

- **Browser automation**: Playwright connects to local Edge via CDP (`host.docker.internal` for Docker)
- **Anti-detection**: Stealth JS injected via `edge_connector.py:STEALTH_JS` removes webdriver signals
- **CAPTCHA handling**: `wine_scraper.py` handles Cloudflare/PerimeterX challenges including press-and-hold human simulation
- **Stealth page reuse**: `new_stealth_page()` reuses existing blank tabs instead of creating new ones to avoid Edge tab flash
- **XHS publishing**: Requires Edge to already be logged into Xiaohongshu at `creator.xiaohongshu.com`

## Environment Variables

| Variable | Description |
|----------|-------------|
| `RP_EMAIL` | Robert Parker account email |
| `RP_PASSWORD` | Robert Parker account password |

## Testing

`test_scrape.py` — Direct test script that runs scraping logic locally without starting the server.
