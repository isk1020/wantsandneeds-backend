FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY accounts.py catalog.py clustering.py gemini.py import_sqlite.py listing_photo.py recommend.py schema.sql server.py storage.py training.json ./
USER 10001
CMD ["sh", "-c", "exec uvicorn server:app --host 0.0.0.0 --port \"${PORT:-8080}\""]
