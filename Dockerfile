FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    DATA_DIR=/app/data

WORKDIR /app

# 先装依赖，利用层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝应用代码与前端资源
COPY review_core.py scheduler.py store.py server.py ./
COPY templates ./templates
COPY static ./static

RUN mkdir -p /app/data

EXPOSE 8000

# 容器内直接运行 Flask 复核服务（threaded）
CMD ["python", "server.py"]
