FROM mcr.microsoft.com/playwright/python:v1.44.0-jammy
WORKDIR /app
COPY requirements.txt .
RUN rm -f /etc/pip.conf ~/.pip/pip.conf ~/.config/pip/pip.conf 2>/dev/null; pip install --no-cache-dir fastapi "uvicorn[standard]" playwright pydantic beautifulsoup4 feedparser
COPY edge_connector.py rp_login.py wine_scraper.py xhs_publisher.py gzh_publisher.py js_scraper.py rp_scraper.py decanter_scraper.py jebdunnuck_scraper.py vinous_scraper.py winehog_scraper.py wineindustryadvisor_scraper.py wineindustryinsight_scraper.py liv_ex_scraper.py winebusiness_scraper.py wine_intelligence_scraper.py iwsr_scraper.py wine_enthusiast_scraper.py dy_publisher.py server.py ./
EXPOSE 8000
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
