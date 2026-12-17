# DuesDost in one container: the web app (Python) and the unofficial WhatsApp sender (Node.js, prototype/waweb).
# The app starts the sender and stops it with itself; the sender listens on 127.0.0.1 only, so nothing outside
# the container can reach it. Render builds this (render.yaml at the top of the repository). To try it yourself:
#   docker build -t duesdost prototype
#   docker run --rm -p 10000:10000 --env-file prototype/.env duesdost

# ---- the sender's packages ----
FROM node:22-bookworm-slim AS sender
WORKDIR /sender
COPY waweb/package.json waweb/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

# ---- the app ----
FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=10000 \
    # the free plan has 512 MB for both programs: keep the sender's memory in check
    NODE_OPTIONS=--max-old-space-size=192
# Node.js itself, the same build the packages were installed with
COPY --from=sender /usr/local/bin/node /usr/local/bin/node
RUN useradd --create-home --uid 10001 duesdost
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY --chown=duesdost:duesdost . .
COPY --chown=duesdost:duesdost --from=sender /sender/node_modules waweb/node_modules
USER duesdost
EXPOSE 10000
# Migrations run on start (app/db.py). One worker: the scheduler and the sender must exist once.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"$PORT\" --proxy-headers --forwarded-allow-ips '*'"]
