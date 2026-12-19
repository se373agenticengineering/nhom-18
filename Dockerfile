# Image cho app Business Ops Agent (FastAPI + uvicorn).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Cài Tesseract OCR (tiếng Việt + tiếng Anh) cho bước đọc ảnh hoá đơn UC-04.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-vie \
    && rm -rf /var/lib/apt/lists/*

# Cài phụ thuộc trước để tận dụng cache khi chỉ sửa mã nguồn.
COPY pyproject.toml ./
COPY src ./src
RUN pip install --upgrade pip && pip install -e ".[cloud]"

# Dữ liệu, script khởi tạo và cấu hình (không chứa .env, traces, audit, var: xem .dockerignore).
COPY config ./config
COPY data ./data
COPY scripts ./scripts
COPY web ./web
COPY agents ./agents
COPY skills ./skills
COPY mcp_servers ./mcp_servers

RUN mkdir -p /app/var /app/audit /app/traces
EXPOSE 8000
# Sau Caddy (TLS ở proxy): tin X-Forwarded-Proto để so Origin đúng https. Cổng 8000 chỉ mở trong mạng compose.
CMD ["sh", "-c", "python -m scripts.docker_init && exec uvicorn opsagent.api.app:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*'"]
