# Sandbox cho Code Mode. Build: docker build -t bt-tuan7-sandbox:latest codemode
# TODO(người 4): pin version, thêm user không phải root, kiểm tra không có network tools thừa.
FROM python:3.13-slim
COPY runtime/tools.py /opt/runtime/tools.py
ENV PYTHONPATH=/opt/runtime PYTHONDONTWRITEBYTECODE=1
WORKDIR /work
