import json
import re
import subprocess
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from urllib.parse import urlsplit

import instaloader
import requests


def instagram_media(url, work_dir, cookies_file, limit, ceiling):
    """Скачать все вложения в порядке публикации."""
    match = re.fullmatch(r"/(?:[\w.]+/)?(?:p|reels?|tv)/([\w-]+)/?", urlsplit(url).path)
    if not match:
        raise ValueError("Unsupported Instagram link")

    with instaloader.Instaloader(quiet=True, iphone_support=False, max_connection_attempts=1,
                                   request_timeout=20) as loader:
        if cookies_file and Path(cookies_file).is_file():
            jar = MozillaCookieJar(cookies_file)
            jar.load(ignore_discard=True)
            cookies = {c.name: c.value for c in jar
                       if c.domain.lstrip(".") in ("instagram.com", "www.instagram.com")}
            if cookies.get("sessionid"):
                loader.load_session("instagram", cookies)
        post = instaloader.Post.from_shortcode(loader.context, match[1])
        if post.typename == "GraphSidecar":
            items = [
                (node.is_video, node.video_url if node.is_video else node.display_url)
                for node in post.get_sidecar_nodes()
            ]
            if len(items) != post.mediacount:
                raise ValueError("Incomplete Instagram carousel")
        else:
            items = [(post.is_video, post.video_url if post.is_video else post.url)]

    paths = []
    for index, (is_video, media) in enumerate(items):
        if not media:
            raise ValueError("Missing Instagram attachment")
        extension = "mp4" if is_video else "jpg"
        path = Path(work_dir) / f"instagram-{index}.{extension}"
        download_media(media, path, limit if is_video else 10 * 1024 * 1024)
        paths.append(prepare_video(path, limit, ceiling) if is_video else path)
    return paths


def download_media(media, path, limit):
    parsed = urlsplit(media)
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith((".cdninstagram.com", ".fbcdn.net", ".instagram.com")):
        raise ValueError("Unexpected Instagram CDN")

    with requests.get(media, stream=True, timeout=30, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Instagram CDN unavailable")
        with path.open("wb") as target:
            for chunk in response.iter_content(65536):
                if target.tell() + len(chunk) > limit:
                    raise OverflowError
                target.write(chunk)


def prepare_video(path, limit, ceiling):
    probe = subprocess.check_output([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
        "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", path
    ], timeout=15)
    streams = json.loads(probe)["streams"]
    if not streams:
        raise ValueError("No video stream")
    if min(streams[0]["width"], streams[0]["height"]) <= ceiling:
        return path
    scaled = path.with_suffix(".scaled.mp4")
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-f", "mov", "-i", path,
        "-vf", f"scale=if(gt(iw\\,ih)\\,-2\\,{ceiling}):if(gt(iw\\,ih)\\,{ceiling}\\,-2)",
        "-threads", "2", "-preset", "veryfast", "-c:v", "libx264", "-c:a", "aac",
        "-movflags", "+faststart", scaled
    ], check=True, timeout=120)
    if scaled.stat().st_size > limit:
        raise OverflowError
    return scaled
