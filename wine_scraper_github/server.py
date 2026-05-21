"""
Wine Scraper HTTP Service — 主入口
只负责路由挂载，业务逻辑在 wine_scraper / xhs_publisher 中
"""

import tempfile
import logging

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from wine_scraper import ScrapeRequest, GetHtmlRequest, do_scrape, do_get_html
from js_scraper import JsArticleRequest, JsArticlesByDateRequest, do_get_js_article, do_get_js_articles_by_date
from rp_scraper import RpArticleRequest, RpArticlesByDateRequest, do_get_rp_article, do_get_rp_articles_by_date
from decanter_scraper import DecanterArticleRequest, DecanterArticlesByDateRequest, do_get_decanter_article, do_get_decanter_articles_by_date
from jebdunnuck_scraper import JebDunnuckArticleRequest, JebDunnuckArticlesByDateRequest, do_get_jebdunnuck_article, do_get_jebdunnuck_articles_by_date
from vinous_scraper import VinousArticleRequest, VinousArticlesByDateRequest, do_get_vinous_article, do_get_vinous_articles_by_date
from winehog_scraper import WinehogArticleRequest, WinehogArticlesByDateRequest, do_get_winehog_article, do_get_winehog_articles_by_date
from wineindustryadvisor_scraper import WIA_XW_ArticlesByDateRequest, WIA_ZY_ArticlesByDateRequest, do_get_wia_xw_articles_by_date, do_get_wia_zy_articles_by_date
from wineindustryinsight_scraper import WII_ArticlesByDateRequest, do_get_wii_articles_by_date
from liv_ex_scraper import LivEx_ArticlesByDateRequest, do_get_livex_articles_by_date
from winebusiness_scraper import WineBusinessRequest, do_get_winebusiness_articles
from wine_intelligence_scraper import WI_ArticlesByDateRequest, WI_ArticleRequest, do_get_wi_articles_by_date, do_get_wi_article
from iwsr_scraper import IWSR_ArticlesByDateRequest, IWSR_ArticleRequest, do_get_iwsr_articles_by_date, do_get_iwsr_article
from wine_enthusiast_scraper import WEArticleRequest, WEArticlesByDateRequest, do_get_we_article, do_get_we_articles_by_date
from xhs_publisher import XhsPublishRequest, NoteStatsRequest, do_publish_xhs, do_get_note_stats, do_xhs_chaxun
from dy_publisher import do_get_dy_articles
from gzh_publisher import GzhPublishRequest, do_save_gzh_local, do_get_gzh_articles

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="Wine Scraper API", version="2.0.0")


# ─── WS 报价 ──────────────────────────────────────────────────────

@app.post("/scrape")
async def scrape(req: ScrapeRequest):
    try:
        result = await do_scrape(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("scrape 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_html")
async def get_html(req: GetHtmlRequest):
    try:
        result = await do_get_html(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_html 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── 小红书 ──────────────────────────────────────────────────────

@app.post("/publish_xhs")
async def publish_xhs(req: XhsPublishRequest):
    with tempfile.TemporaryDirectory() as tmp_dir:
        result = await do_publish_xhs(req, tmp_dir)
    return JSONResponse(content=result)


@app.post("/get_note_stats")
async def get_note_stats(req: NoteStatsRequest):
    result = await do_get_note_stats(req)
    return JSONResponse(content=result)


@app.get("/xhs_chaxun")
async def xhs_chaxun():
    result = await do_xhs_chaxun()
    return JSONResponse(content=result)


# ─── 公众号 ──────────────────────────────────────────────────────

@app.post("/publish_gzh")
async def publish_gzh(req: GzhPublishRequest):
    with tempfile.TemporaryDirectory() as tmp_dir:
        result = await do_save_gzh_local(req, tmp_dir)
    return JSONResponse(content=result)


# ─── 健康检查 ─────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"service": "Wine Scraper", "version": "2.0.0", "docs": "/docs"}


# ─── Robert Parker 文章 ────────────────────────────────────────────

@app.post("/get_rp_article")
async def get_rp_article(req: RpArticleRequest):
    try:
        result = await do_get_rp_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_rp_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_rp_articles_by_date")
async def get_rp_articles_by_date(req: RpArticlesByDateRequest):
    try:
        result = await do_get_rp_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_rp_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── James Suckling 文章 ──────────────────────────────────────────

@app.post("/get_js_article")
async def get_js_article(req: JsArticleRequest):
    try:
        result = await do_get_js_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_js_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_js_articles_by_date")
async def get_js_articles_by_date(req: JsArticlesByDateRequest):
    try:
        result = await do_get_js_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_js_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Decanter 文章 ────────────────────────────────────────────────

@app.post("/get_decanter_article")
async def get_decanter_article(req: DecanterArticleRequest):
    try:
        result = await do_get_decanter_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_decanter_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_decanter_articles_by_date")
async def get_decanter_articles_by_date(req: DecanterArticlesByDateRequest):
    try:
        result = await do_get_decanter_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_decanter_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── JebDunnuck 文章 ──────────────────────────────────────────────

@app.post("/get_jebdunnuck_article")
async def get_jebdunnuck_article(req: JebDunnuckArticleRequest):
    try:
        result = await do_get_jebdunnuck_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_jebdunnuck_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_jebdunnuck_articles_by_date")
async def get_jebdunnuck_articles_by_date(req: JebDunnuckArticlesByDateRequest):
    try:
        result = await do_get_jebdunnuck_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_jebdunnuck_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Vinous 文章 ──────────────────────────────────────────────

@app.post("/get_vinous_article")
async def get_vinous_article(req: VinousArticleRequest):
    try:
        result = await do_get_vinous_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_vinous_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_vinous_articles_by_date")
async def get_vinous_articles_by_date(req: VinousArticlesByDateRequest):
    try:
        result = await do_get_vinous_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_vinous_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Winehog 文章 ──────────────────────────────────────────────

@app.post("/get_winehog_article")
async def get_winehog_article(req: WinehogArticleRequest):
    try:
        result = await do_get_winehog_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_winehog_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_winehog_articles_by_date")
async def get_winehog_articles_by_date(req: WinehogArticlesByDateRequest):
    try:
        result = await do_get_winehog_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_winehog_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Wine Industry Advisor 新闻(xw) ────────────────────────────────────

@app.post("/get_wia_xw_articles_by_date")
async def get_wia_xw_articles_by_date(req: WIA_XW_ArticlesByDateRequest):
    try:
        result = await do_get_wia_xw_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_wia_xw_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Wine Industry Advisor 专业(zy) ────────────────────────────────────

@app.post("/get_wia_zy_articles_by_date")
async def get_wia_zy_articles_by_date(req: WIA_ZY_ArticlesByDateRequest):
    try:
        result = await do_get_wia_zy_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_wia_zy_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Wine Industry Insight 新闻（每日聚合） ─────────────────────────────

@app.post("/get_wii_articles_by_date")
async def get_wii_articles_by_date(req: WII_ArticlesByDateRequest):
    try:
        result = await do_get_wii_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_wii_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Liv-ex Blog ─────────────────────────────────────────────────

@app.post("/get_livex_articles_by_date")
async def get_livex_articles_by_date(req: LivEx_ArticlesByDateRequest):
    try:
        result = await do_get_livex_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_livex_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── 抖音作品查询 ──────────────────────────────────────────────

@app.get("/dy_chaxun")
async def dy_chaxun():
    try:
        result = await do_get_dy_articles()
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("dy_chaxun 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── 公众号查询 ──────────────────────────────────────────────

@app.get("/gzh_chaxun")
async def gzh_chaxun():
    try:
        result = await do_get_gzh_articles()
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("gzh_chaxun 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Wine Business ──────────────────────────────────────────────

@app.post("/get_winebusiness_articles")
async def get_winebusiness_articles(req: WineBusinessRequest):
    try:
        result = await do_get_winebusiness_articles(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_winebusiness_articles 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Wine Intelligence ───────────────────────────────────────────

@app.post("/get_wi_articles_by_date")
async def get_wi_articles_by_date(req: WI_ArticlesByDateRequest):
    try:
        result = await do_get_wi_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_wi_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_wi_article")
async def get_wi_article(req: WI_ArticleRequest):
    try:
        result = await do_get_wi_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_wi_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── Wine Enthusiast ─────────────────────────────────────────────────

@app.post("/get_we_article")
async def get_we_article(req: WEArticleRequest):
    try:
        result = await do_get_we_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_we_article 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_we_articles_by_date")
async def get_we_articles_by_date(req: WEArticlesByDateRequest):
    try:
        result = await do_get_we_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_we_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


# ─── IWSR Insight ─────────────────────────────────────────────────
@app.post("/get_iwsr_articles_by_date")
async def get_iwsr_articles_by_date(req: IWSR_ArticlesByDateRequest):
    try:
        result = await do_get_iwsr_articles_by_date(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_iwsr_articles_by_date 异常")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/get_iwsr_article")
async def get_iwsr_article(req: IWSR_ArticleRequest):
    try:
        result = await do_get_iwsr_article(req)
        return JSONResponse(content=result)
    except Exception as e:
        logger.exception("get_iwsr_article 异常")
        raise HTTPException(status_code=500, detail=str(e))
