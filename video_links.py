import re
from urllib.parse import urlsplit


SUPPORTED_SITES = {
    "YouTube": ("youtube.com", "youtu.be"),
    "TikTok": ("tiktok.com",),
    "Instagram": ("instagram.com",),
    "Twitter/X": ("twitter.com", "x.com"),
    "VK": ("vk.com",),
    "Facebook": ("facebook.com", "fb.watch"),
    "Reddit": ("reddit.com",),
    "Vimeo": ("vimeo.com",),
}
SITE_NAMES = ", ".join(SUPPORTED_SITES)
URL_RE = re.compile(r"""https?://[^\s<>"«»]+""", re.IGNORECASE)


def site_name(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or parts.username is not None:
            return None
        if not host or parts.port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    for name, domains in SUPPORTED_SITES.items():
        if any(host == domain or host.endswith("." + domain) for domain in domains):
            return name
    return None


def first_supported_link(text: str):
    for match in URL_RE.finditer(text):
        url = match.group().rstrip(".,!?'")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        if site_name(url):
            return url
    return None
