# ContentFetch server image: the Streamlit app and the background worker (same image).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HOME=/data HF_HOME=/data/hf \
    CONTENTFETCH_CONFIG=/data/config.yaml CONTENTFETCH_ENV=/data/.env \
    CONTENTFETCH_SEARXNG_URL=http://searxng:8080

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
# CPU-only PyTorch (the default Linux build carries ~2 GB of CUDA a VPS can't use), then the
# locked dependencies with local embeddings and PDF support.
RUN uv export --frozen --no-dev --no-hashes --no-emit-project --extra embeddings --extra pdf \
        > /tmp/requirements.txt \
    && uv pip install --system --no-cache torch --index-url https://download.pytorch.org/whl/cpu \
    && uv pip install --system --no-cache -r /tmp/requirements.txt

COPY . .
RUN uv pip install --system --no-cache --no-deps -e . && chmod +x deploy/entrypoint.sh

VOLUME /data
EXPOSE 8501
ENTRYPOINT ["deploy/entrypoint.sh"]
CMD ["app"]
