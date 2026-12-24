FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONFIG_PATH=/app/config.yaml
ARG APP_VERSION=0.0.0.0
ENV APP_VERSION=${APP_VERSION}

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 appuser

COPY app ./app
COPY config.yaml ./config.yaml
RUN mkdir -p /app/logs /app/data && chown -R appuser:appuser /app

USER appuser
EXPOSE 9123
CMD ["uvicorn", "app.main:create_application", "--factory", "--host", "0.0.0.0", "--port", "9123", "--no-access-log"]
