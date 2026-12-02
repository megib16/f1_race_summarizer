FROM python:3.11-slim

WORKDIR /app/backend
ENV APP_ENV=production PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MPLCONFIGDIR=/app/cache/matplotlib

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/*.py ./
COPY backend/migrations/ ./migrations/

RUN groupadd --system app && useradd --system --gid app app \
    && mkdir -p /app/cache /app/data && chown app:app /app/cache /app/data
USER app

EXPOSE 8000

CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--limit-concurrency", "64", "--timeout-keep-alive", "5", "--backlog", "128", "--no-server-header"]
