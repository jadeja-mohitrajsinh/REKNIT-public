FROM python:3.12-slim
COPY requirements.txt /pins.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --no-deps -q -r /pins.txt && python -m pip check
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && apt-get -o Acquire::Retries=1 update && apt-get install -qq -y --no-install-recommends libportaudio2 libsndfile1 libgomp1 ffmpeg && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp PYTHONPATH=/work/src PYTHONDONTWRITEBYTECODE=1 GRADIO_ANALYTICS_ENABLED=False ENABLE_UI=true HF_HUB_OFFLINE=1
WORKDIR /work
USER 65534:65534
