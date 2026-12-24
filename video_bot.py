import os
import random
import shutil
import asyncio
import logging
import tempfile
from weakref import WeakValueDictionary
from contextlib import ExitStack, asynccontextmanager
from urllib.parse import urlsplit
from instagram import instagram_media
from downloader import fetch_format, prepare_download
from formats import candidates
from bot_store import Store
from video_links import site_name, SITE_NAMES, URL_RE, first_supported_link
from dotenv import load_dotenv

import yt_dlp
from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputFile, InputMediaPhoto, InputMediaVideo, Update,
)
from telegram.constants import ChatAction
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
log = logging.getLogger("video_bot")
logging.getLogger("httpx").setLevel(logging.WARNING)

# --- Токен берём из переменной окружения, а не хардкодим в коде ---
load_dotenv()
TOKEN = os.environ.get("BOT_TOKEN")
BASE_DOWNLOAD_DIR = os.path.join(tempfile.gettempdir(), "video-bot")

# Bot API без локального сервера не даёт загружать файлы крупнее ~50 МБ
MAX_TELEGRAM_UPLOAD = 50 * 1024 * 1024

# Файл с куками (формат Netscape/cookies.txt) для сайтов, требующих авторизацию —
COOKIES_FILE = os.environ.get("YTDLP_COOKIES_FILE")
PROXY_URL = os.environ.get("BOT_PROXY_URL")
if PROXY_URL:
    # Instaloader создаёт собственные сессии requests.
    os.environ["HTTPS_PROXY"] = PROXY_URL.replace("socks5://", "socks5h://", 1)


def cookies_for(site):
    if site == "Instagram":
        return os.getenv("INSTAGRAM_COOKIES_FILE")
    if site == "YouTube":
        path = os.getenv("YOUTUBE_COOKIES_FILE")
        return path if path and os.path.isfile(path) else COOKIES_FILE
    return None

# Ограничиваем число одновременных загрузок, чтобы не положить сервер
MAX_CONCURRENT_DOWNLOADS = 3
download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)

# Слабые ссылки освобождают блокировку после последнего ожидающего запроса.
locks = WeakValueDictionary()


@asynccontextmanager
async def share_format(key):
    if key is None:
        yield
    else:
        lock = locks.setdefault(key, asyncio.Lock())
        async with lock:
            yield


async def _keep_chat_action_alive(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    """send_chat_action живёт в Telegram около 5 секунд — повторяем её,
    пока идёт скачивание (в т.ч. пока запрос стоит в очереди на семафоре)."""
    try:
        while True:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_VIDEO)
            await asyncio.sleep(4)
    except TelegramError as error:
        log.debug("Индикатор загрузки недоступен: %s", error)


async def deliver(url, message, context, ceiling, work_dir):
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Открыть оригинал", url=url)]])
    site = site_name(url)
    cookies = cookies_for(site)
    # yt-dlp может вернуть только видео из смешанной карусели.
    instagram_post = site == "Instagram" and "/p/" in urlsplit(url).path
    if not instagram_post:
        try:
            info, options = await prepare_download(url, work_dir, MAX_TELEGRAM_UPLOAD, PROXY_URL, cookies)
            formats = candidates(info, ceiling, MAX_TELEGRAM_UPLOAD)
            if formats:
                return await send_formats(url, message, context, info, options, formats, keyboard, site)
        except (yt_dlp.utils.DownloadError, ValueError):
            if site != "Instagram":
                raise
    if site == "Instagram":
        try:
            paths = await asyncio.to_thread(instagram_media, url, work_dir, cookies, MAX_TELEGRAM_UPLOAD, ceiling)
        except OverflowError:
            await message.reply_text("Файл Instagram слишком большой. Лимит фото — 10 МБ, видео — 50 МБ.")
            return False
        except Exception as error:
            log.warning("Instagram fallback: %s", type(error).__name__)
            await message.reply_text("Instagram не отдал публикацию. Проверьте доступ к публикации и авторизацию.")
            return False
        if not paths:
            await message.reply_text("В публикации нет доступных фото или видео.")
            return False
        await send_instagram(message, paths, keyboard, url)
        return True
    await message.reply_text(f"Нет подходящего формата до {ceiling}p в пределах 50 МБ.")
    return False


async def send_instagram(message, paths, keyboard, url):
    if len(paths) == 1:
        if paths[0].suffix == ".mp4":
            await upload(message, paths[0], keyboard)
        else:
            await message.reply_photo(paths[0], do_quote=False, reply_markup=keyboard, write_timeout=120)
        return

    while paths:
        # Telegram принимает 2–10 вложений. Для 11 элементов делим на 9 + 2.
        size = 9 if len(paths) == 11 else 10
        batch, paths = paths[:size], paths[size:]
        with ExitStack() as stack:
            album = []
            for path in batch:
                stream = stack.enter_context(path.open("rb"))
                media = InputFile(stream, attach=True, read_file_handle=False)
                caption = None if album else url
                if path.suffix == ".mp4":
                    album.append(InputMediaVideo(media, caption=caption, supports_streaming=True))
                else:
                    album.append(InputMediaPhoto(media, caption=caption))
            await message.reply_media_group(album, do_quote=False, write_timeout=240, read_timeout=120)


async def upload(message, path, keyboard):
    with open(path, "rb") as video:
        return await message.reply_video(
            video, do_quote=False, supports_streaming=True, reply_markup=keyboard,
            write_timeout=120, read_timeout=120,
        )


async def send_formats(url, message, context, info, options, formats, keyboard, site):
    store = context.bot_data["store"]
    attempts = formats[:1]
    if site == "YouTube":
        # Сначала по одному варианту каждого разрешения, затем альтернативные кодеки.
        by_height = {}
        for fmt in formats:
            by_height.setdefault(fmt["height"], fmt)
        attempts = list(by_height.values())
        attempts.extend(fmt for fmt in formats if fmt is not by_height[fmt["height"]])
    attempts = attempts[:5]
    for fmt in attempts:
        try:
            if await send_format(url, message, context, info, options, fmt, keyboard, store):
                return True
        except yt_dlp.utils.DownloadError:
            if fmt is attempts[-1]:
                raise
            continue
        if site == "Instagram":
            raise ValueError("Instagram format unavailable")
    fmt = attempts[-1]
    lower = [f["height"] for f in formats if 0 < (f.get("height") or 0)
             < (fmt.get("height") or 0) and f["height"] <= 480]
    retry = None
    if lower and message.from_user:
        height = max(lower)
        retry = InlineKeyboardMarkup([[InlineKeyboardButton(
            f"Попробовать {height}p", callback_data=f"retry:{message.from_user.id}:{height}"
        )]])
    await message.reply_text("Видео не удалось скачать в пределах 50 МБ.",
                             reply_to_message_id=message.message_id, reply_markup=retry)
    return False



async def send_format(url, message, context, info, options, fmt, keyboard, store):
    source = f"{info['extractor_key']}:{info['id']}"
    key = None
    if ("cookiefile" not in options and info.get("availability") == "public"
            and not info.get("is_live")):
        key = (context.bot.id, source, fmt["format_id"])
    async with share_format(key):
        cached = store.file_id(key) if key else None
        if cached:
            try:
                await message.reply_video(cached, do_quote=False, reply_markup=keyboard)
                return True
            except BadRequest as error:
                if "file identifier" not in str(error).lower() and "file_id" not in str(error).lower():
                    raise
                store.forget(key)
        path = await asyncio.to_thread(fetch_format, url, options, fmt)
        if path is None or os.path.getsize(path) > MAX_TELEGRAM_UPLOAD:
            if path:
                os.remove(path)
            return False
        sent = await upload(message, path, keyboard)
        if key and sent.video:
            store.save(key, sent.video.file_id)
        return True


async def download_and_send(url, message, context, ceiling):
    keepalive = asyncio.create_task(_keep_chat_action_alive(context, message.chat_id))
    try:
        async with download_semaphore:
            with tempfile.TemporaryDirectory(dir=BASE_DOWNLOAD_DIR) as work_dir:
                sent = await deliver(url, message, context, ceiling, work_dir)
        if sent and message.text:
            group = message.chat.type in ("group", "supergroup")
            keep = context.bot_data["store"].preference(context.bot.id, message.chat_id, "keep", 0)
            if not group or (not keep and message.text.strip() == url):
                try:
                    await message.delete()
                except TelegramError as error:
                    log.warning("Не удалось удалить сообщение: %s", error)
    except yt_dlp.utils.DownloadError as error:
        if "there is no video in this post" in str(error).lower():
            await message.reply_text("В этой публикации не найдено видео.")
        else:
            await message.reply_text("Не удалось скачать видео. Проверьте доступность ссылки.")
    except ValueError:
        await message.reply_text("Не удалось скачать видео. Проверьте доступность ссылки.")
    except Exception:
        log.exception("Ошибка обработки видео")
        await message.reply_text("Не удалось отправить видео. Попробуйте позже.")
    finally:
        keepalive.cancel()
        await asyncio.gather(keepalive, return_exceptions=True)


async def retry_download(update, context):
    query = update.callback_query
    _, owner, height = query.data.split(":")
    if query.from_user.id != int(owner):
        await query.answer("Повтор доступен автору сообщения.")
        return
    original = getattr(query.message, "reply_to_message", None)
    url = first_supported_link(original.text or original.caption or "") if original else None
    if not url:
        await query.answer("Пришлите исходную ссылку ещё раз.")
        return
    if not original.from_user or original.from_user.id != query.from_user.id or not 1 <= int(height) <= 480:
        await query.answer("Повтор недоступен.")
        return
    await query.answer()
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except BadRequest:
        return
    await download_and_send(url, original, context, int(height))


async def quality(update, context):
    user = update.effective_user.id
    store = context.bot_data["store"]
    choices = {"auto": 720, "480": 480}
    if len(context.args) == 1 and context.args[0] in choices:
        store.set_preference(context.bot.id, user, "quality", choices[context.args[0]])
    current = store.preference(context.bot.id, user, "quality", 720)
    await update.message.reply_text(f"Ваш предел — {current}p. Выбор: /quality auto или /quality 480.")


async def keep_links(update, context):
    message = update.message
    if message.chat.type not in ("group", "supergroup"):
        await message.reply_text("Эта настройка доступна в группе.")
        return
    store = context.bot_data["store"]
    if context.args in (["on"], ["off"]):
        member = await context.bot.get_chat_member(message.chat_id, update.effective_user.id)
        if member.status not in ("administrator", "creator"):
            await message.reply_text("Изменить настройку может администратор.")
            return
        store.set_preference(context.bot.id, message.chat_id, "keep", int(context.args == ["on"]))
    keep = store.preference(context.bot.id, message.chat_id, "keep", 0)
    mode = "все исходные сообщения" if keep else "сообщения с комментарием и медиа"
    await message.reply_text(f"Сохраняются {mode}. Настройка: /keeplinks on или /keeplinks off.")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if not message:
        return
    text = message.text or message.caption or ""
    url = first_supported_link(text)
    if url:
        owner = update.effective_user.id if update.effective_user else 0
        ceiling = context.bot_data["store"].preference(context.bot.id, owner, "quality", 720)
        await download_and_send(url, message, context, ceiling)
    elif update.effective_chat.type == "private":
        if URL_RE.search(text):
            await message.reply_text(f"⚠️ Сайт не поддерживается. Доступны {SITE_NAMES}.")
        elif message.text:
            await message.reply_text("📎 Отправьте ссылку на видео")


async def ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    reply = random.choice((
        "🏓 Понг! Отбил пакет крышкой от сервера.",
        "🤖 Жив! Притворялся калькулятором, пока ты не написал.",
        "📼 На связи! Перемотал кассету и жду ссылку.",
    ))
    if update.callback_query:
        await update.callback_query.answer(reply)
    else:
        await update.effective_message.reply_text(reply)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📎 Пришлите ссылку в тексте или подписи к медиа. "
        "Если ссылок несколько, я скачаю первое поддерживаемое видео.\n\n"
        f"Доступны {SITE_NAMES}. Лимит файла — 50 МБ.\n/quality — качество, /keeplinks — исходные сообщения группы."
        "\n/ping — проверить, что бот на связи.",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🏓 Проверить бота", callback_data="ping")
        ]]),
    )


async def on_startup(app: Application):
    # чистим временную папку от файлов, оставшихся после предыдущего запуска/краша
    shutil.rmtree(BASE_DOWNLOAD_DIR, ignore_errors=True)
    os.makedirs(BASE_DOWNLOAD_DIR, exist_ok=True)
    app.bot_data["store"] = Store(os.environ.get("VIDEO_BOT_DB", "video-bot.sqlite3"))


def main():
    if not TOKEN:
        raise RuntimeError("Задайте BOT_TOKEN в окружении или .env")
    builder = (
        Application.builder()
        .token(TOKEN)
        .concurrent_updates(8)
        .post_init(on_startup)
    )
    if PROXY_URL:
        builder.proxy(PROXY_URL).get_updates_proxy(PROXY_URL)
    application = builder.build()
    application.add_handler(CommandHandler(["start", "help"], start))
    application.add_handler(CommandHandler("ping", ping))
    application.add_handler(CallbackQueryHandler(ping, pattern=r"^ping$"))
    application.add_handler(CommandHandler("quality", quality))
    application.add_handler(CommandHandler("keeplinks", keep_links))
    application.add_handler(CallbackQueryHandler(retry_download, pattern=r"^retry:\d+:\d+$"))
    application.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, handle_message))
    print("🤖 Бот запущен!")
    application.run_polling()


if __name__ == "__main__":
    main()
