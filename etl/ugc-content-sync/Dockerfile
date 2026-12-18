# каталог: etl/ugc-content-sync/Dockerfile
FROM python:3.12-slim

WORKDIR /opt/app
RUN groupadd -r web && useradd -r -g web web

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=web:web src/ ./src/
WORKDIR /opt/app/src
USER web

CMD ["python", "main.py"]