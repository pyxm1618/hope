FROM docker.io/library/python:3.11-slim@sha256:d53230baf257e695b3d3096b8bfe47bb24ebde171eb74b9d3c5164cf017849cf

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk && rm -rf /var/lib/apt/lists/*

COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY app ./app
COPY migrations ./migrations
RUN groupadd --gid 10001 hope && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin hope
USER 10001:10001

ENV PORT=8000 HOPE_SKIP_DOTENV=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["python", "-m", "app.hope.release", "check"]
