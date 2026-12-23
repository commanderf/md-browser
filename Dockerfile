FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MDB_ROOT=/data/git \
    MDB_CONFIG=/config/config.json \
    MDB_CACHE_DIR=/cache

RUN pip install --no-cache-dir "markdown==3.4.1" \
    && useradd --uid 1000 --create-home --shell /usr/sbin/nologin mdb \
    && mkdir -p /app /config /cache /data/git \
    && chown -R mdb:mdb /app /config /cache

WORKDIR /app

COPY md_browser.py /app/md_browser.py
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh \
    && python3 -m py_compile /app/md_browser.py

USER mdb

EXPOSE 8101

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["serve", "--bind", "0.0.0.0", "--port", "8101"]
