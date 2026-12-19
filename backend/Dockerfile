FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
RUN mkdir -p /app/certs /app/data

EXPOSE 8000

# 必须单 worker + lifespan on：防止多进程重复调度，并确保生产配置校验失败时启动立即非零退出
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--lifespan", "on"]
