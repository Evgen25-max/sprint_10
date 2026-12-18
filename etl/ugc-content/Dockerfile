FROM python:3.12-slim
WORKDIR /opt/app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/app/src

RUN groupadd -r web && useradd -r -g web web

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=web:web src/ ./src/
COPY --chown=web:web alembic/ ./alembic/
COPY --chown=web:web alembic.ini .
COPY --chown=web:web wait-for-postgres.py .

RUN mkdir -p /opt/app/src/logs && chown -R web:web /opt/app

USER web
WORKDIR /opt/app/src
EXPOSE 8004
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8004"]
