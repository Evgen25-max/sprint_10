# Один образ — четыре процесса (api / worker / bridge / relay) + миграции.
FROM python:3.12-slim

WORKDIR /opt/app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/app

RUN groupadd -r web && useradd -r -g web web

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc liblz4-dev && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


COPY --chown=web:web . .

RUN mkdir -p /opt/app/logs && chown -R web:web /opt/app

USER web
EXPOSE 8005 9105

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8005"]