FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --chmod=0644 requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=0644 accounts.py catalog.py clustering.py demo_price.py esci_rank.py gemini.py import_sqlite.py listing_answers.py listing_photo.py merrec_hint.py recommend.py schema.sql server.py stock_search.py storage.py training.json ./
COPY --chmod=0644 ranking/rank-model.json ranking/LICENSE ranking/NOTICE ./ranking/
COPY --chmod=0644 demo-types.json ./
ENV WAN_RELATED_SEARCH_INVENTORY=/app/demo-types.json WAN_ESCI_RANK_MODEL=/app/ranking/rank-model.json
USER 10001
CMD ["sh", "-c", "exec uvicorn server:app --host 0.0.0.0 --port \"${PORT:-8080}\""]
