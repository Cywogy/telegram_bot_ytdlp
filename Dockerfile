FROM node:22-bookworm-slim AS javascript
FROM python:3.13-slim

COPY --from=javascript /usr/local/bin/node /usr/local/bin/node

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIDEO_BOT_DB=/data/video-bot.sqlite3

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir 'python-telegram-bot[socks]==22.8' 'yt-dlp[default]==2026.10.26' python-dotenv==1.2.4 instaloader==4.16.1 'requests[socks]'

RUN useradd --uid 10001 --create-home bot \
    && install -d -o bot -g bot /data
WORKDIR /app
COPY video_bot.py downloader.py instagram.py bot_store.py formats.py video_links.py ./
USER bot
CMD ["python", "video_bot.py"]
