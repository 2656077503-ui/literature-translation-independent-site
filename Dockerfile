FROM python:3.14-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    TRANSLATION_BIND_HOST=0.0.0.0 \
    TRANSLATION_TEST_PORT=9000 \
    TRANSLATION_MAX_FILE_MB=5 \
    TRANSLATION_MAX_PAGES=20 \
    TRANSLATION_MAX_RESPONSE_MB=5

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
    fonts-noto-cjk libgomp1 libgl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt
COPY server.py translation_cards.py input_normalizer.py babeldoc_worker.py figure_localizer.py translation_qa.py ./
COPY dist ./dist

EXPOSE 9000
CMD ["python", "server.py"]
