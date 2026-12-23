import asyncio
import os
import shutil

import yt_dlp


def inspect_video(url, options):
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info or info.get("_type") in ("playlist", "multi_video"):
        raise ValueError("Требуется ссылка на отдельное видео")
    return info


def fetch_format(url, options, fmt):
    with yt_dlp.YoutubeDL(dict(options, format=fmt["format_id"])) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
    if os.path.isfile(path):
        return path
    return None


async def prepare_download(url, work_dir, limit, proxy_url, cookies_file):
    options = dict(quiet=True, no_warnings=True, cachedir=False, noplaylist=True, playlistend=1,
                   socket_timeout=30, js_runtimes={"node": {}},
                   max_filesize=limit,
                   outtmpl=os.path.join(work_dir, "%(id)s.%(format_id)s.%(ext)s"),
                   restrictfilenames=True)
    if proxy_url:
        options["proxy"] = proxy_url
    try:
        info = await asyncio.to_thread(inspect_video, url, options)
    except yt_dlp.utils.DownloadError:
        if not cookies_file or not os.path.isfile(cookies_file):
            raise
        # У каждого загрузчика своя копия изменяемого cookie jar.
        options["cookiefile"] = shutil.copyfile(cookies_file, os.path.join(work_dir, "cookies.txt"))
        info = await asyncio.to_thread(inspect_video, url, options)
    return info, options
