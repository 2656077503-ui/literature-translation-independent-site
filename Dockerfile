FROM ccr.ccs.tencentyun.com/lit-translation/web@sha256:57fd64dba99c9c750f58d88ec7c3720f0c9d5b3fb0971ff10bd063a1291f5403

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

WORKDIR /app
RUN python -c "import babeldoc, fitz, PIL, numpy"
COPY server.py translation_cards.py input_normalizer.py babeldoc_worker.py figure_localizer.py translation_qa.py ./
COPY dist ./dist

EXPOSE 9000
CMD ["sh", "-c", "mkdir -p /tmp/.cache && cp -a /app/babeldoc-assets/. /tmp/.cache/ && exec python server.py"]
