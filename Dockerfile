# The hosted demo. See docs/hosting.md. Build it for Intel (linux/amd64), as
# Fly does: hdbscan has no prebuilt package for Linux on ARM.
FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --only-binary=:all: --no-binary=langdetect -r requirements.txt

COPY app.py .
COPY beatbook beatbook
COPY static static

RUN useradd --create-home --uid 1000 app && mkdir /data && chown app:app /data

# NUMBA_CACHE_DIR: clustering compiles itself on first use; kept on the
# volume, that happens once and not after every restart.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEMO_MODE=1 \
    DATA_DIR=/data \
    NUMBA_CACHE_DIR=/data/.cache/numba

EXPOSE 8080

# A mounted volume belongs to root, so hand it over and then stop being root.
# One process only: the queue of books lives in its memory.
CMD ["sh", "-c", "chown app:app /data && exec setpriv --reuid=app --regid=app --init-groups env HOME=/home/app uvicorn app:app --host 0.0.0.0 --port 8080 --no-access-log"]
