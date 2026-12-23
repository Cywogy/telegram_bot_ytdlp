# Telegram Video Bot

Отправьте ссылку в тексте или подписи к медиа. Бот скачает первое поддерживаемое видео и отправит его отдельным сообщением с кнопкой «Открыть оригинал». Поддерживаются YouTube, TikTok, Instagram, Twitter/X, VK, Facebook, Reddit и Vimeo.

По умолчанию бот выбирает качество до 720p по короткой стороне. Лимит файла — 50 МиБ. Если готовый файл оказался больше и доступен меньший формат, бот предложит повторить загрузку.

## Запуск

Нужны Docker и Docker Compose. Выполняйте команды из каталога с `docker-compose.yaml`. На действующем сервере это `/opt/docker/yt-dlp/`.

1. Создайте `.env` рядом с Compose-файлом и укажите токен, полученный у [@BotFather](https://t.me/BotFather).

   ```dotenv
   BOT_TOKEN=ваш_токен
   # BOT_PROXY_URL=socks5://user:password@proxy.example.org:1080
   ```

   Если нужен прокси, раскомментируйте вторую строку и подставьте свой адрес. Прокси используется для Telegram и загрузок через yt-dlp. Поддерживаются SOCKS5 и HTTP с CONNECT.

2. На Linux подготовьте каталоги для пользователя контейнера и запустите бота.

   ```bash
   chmod 600 .env
   sudo install -d -m 700 -o 10001 -g 10001 volumes/data volumes/tmp volumes/config
   docker compose up -d --build
   ```

3. Отправьте боту `/ping`, затем ссылку на видео. Так вы проверите и связь с Telegram, и загрузку с внешнего сайта.

## Команды в Telegram

| Команда | Действие |
|---|---|
| `/start`, `/help` | Показать справку |
| `/ping` | Проверить, что бот отвечает |
| `/quality` | Показать личную настройку качества |
| `/quality 480`, `/quality auto` | Выбрать предел 480p или вернуть 720p |
| `/keeplinks` | Показать настройку текущей группы |
| `/keeplinks on`, `/keeplinks off` | Сохранять все исходные сообщения или удалять одиночную ссылку после успешной отправки. Настройку меняет администратор группы |

## Данные и cookies

Данные бота находятся в `./volumes/` рядом с Compose-файлом.

| Путь | Назначение |
|---|---|
| `data/video-bot.sqlite3` | Настройки и Telegram file_id для повторной отправки публичных видео |
| `tmp/` | Временные файлы загрузок. Бот очищает папку запроса после обработки |
| `config/youtube_cookies.txt` | Cookies YouTube. Если файл отсутствует, используется прежний `config/cookies.txt` |
| `config/instagram_cookies.txt` | Cookies Instagram для yt-dlp и Instaloader |

Экспортируйте cookies нужного сайта в формате Netscape. Например, для Instagram выполните `sudo install -m 600 -o 10001 -g 10001 instagram_cookies.txt volumes/config/instagram_cookies.txt`. Бот прочитает файл при следующем запросе. Учитывайте, что пользователи бота смогут запрашивать видео, доступные этому аккаунту.

Для YouTube бот проверяет до пяти вариантов в пределах выбранного качества. Если yt-dlp не получил видео Instagram, Instaloader пробует скачать первый ролик публикации. Без файла cookies доступна попытка загрузки публичных публикаций.

## Обслуживание

```bash
docker compose ps                  # состояние контейнера
docker compose logs --tail=50 -f bot # последние записи и новые события
docker compose up -d               # применить изменения в .env
docker compose up -d --build       # обновить после изменения кода или Dockerfile
docker compose stop bot            # остановить бота
```
