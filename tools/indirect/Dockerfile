FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m pip install --no-cache-dir --only-binary=:all: packaging==26.0 mypy==2.5.0 pyupcheck==0.30.1 uv==0.8.22
WORKDIR /tmp
