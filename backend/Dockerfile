FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY migrations ./migrations
RUN groupadd --gid 10001 hope && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin hope
USER 10001:10001

ENV PORT=8000 HOPE_SKIP_DOTENV=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["python", "-m", "app.hope.release", "check"]
