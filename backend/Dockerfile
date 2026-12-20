FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY migrations ./migrations
RUN mkdir -p /app/data /app/certs/platform_certs

ENV PORT=8000
EXPOSE 8000

CMD ["uvicorn", "app.hope.server:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--log-config", "app/hope/http-logging.json"]
