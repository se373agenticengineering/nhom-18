# Sandbox cho Code Mode. Build: docker build -t bt-tuan7-sandbox:latest codemode
# Tag pin cố định (không dùng :latest/:3.13) để image tái lập được. Không cài thêm gói nào: slim không có curl/wget.
FROM python:3.13.5-slim-bookworm

# User không phải root (uid/gid 1000, khớp `--user 1000:1000` khi chạy), không home, không shell.
RUN groupadd --gid 1000 sandbox \
 && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin sandbox

# Chỉ copy helper SDK; log và code của model được mount read-only lúc chạy.
COPY runtime/tools.py /opt/runtime/tools.py
ENV PYTHONPATH=/opt/runtime PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /work
USER 1000:1000
