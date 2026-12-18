"""Скачивание изображения по URL — общий код двух потребителей:
/api/fetch-image (поиск по ссылке, D39) и /ingest-eval + CLI ingest-eval
(eval-набор из отзывов, D40). Ограничения: http/https, не внутренние адреса,
≤10 МБ, только изображения; расширение файла — по content-type либо сигнатуре
(CDN не всегда отдаёт заголовок).
"""
import re
from urllib.parse import urlparse

import httpx

MAX_BYTES = 10 * 1024 * 1024
EXT_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_SIGNATURES = [
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"RIFF", "image/webp"),  # проверка RIFF....WEBP отдельно
    (b"GIF", "image/gif"),
]


def check_url(url):
    """Валидация ссылки. ValueError с сообщением — эндпоинт отдаёт как 400."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        raise ValueError("поддерживаются только http/https ссылки")
    if (host in ("localhost", "0.0.0.0") or host.endswith(".local")
            or host.startswith(("127.", "10.", "192.168.", "169.254."))
            or re.match(r"^172\.(1[6-9]|2\d|3[01])\.", host)):
        raise ValueError("внутренние адреса не скачиваются")
    return url


def sniff_type(data, ctype):
    """content-type по заголовку, при его отсутствии — по сигнатуре."""
    ctype = (ctype or "").split(";")[0].strip().lower()
    if ctype:
        if not ctype.startswith("image/"):
            raise ValueError("по ссылке не изображение (%s)" % ctype)
        return ctype
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    raise ValueError("не похоже на изображение")


def download_image(url, timeout=15):
    """URL → (байты, content-type, расширение). ValueError — валидация/не
    изображение; DownloadError — сеть/HTTP."""
    check_url(url)
    try:
        r = httpx.get(url, timeout=timeout, follow_redirects=True)
        r.raise_for_status()
    except ValueError:
        raise
    except Exception as e:
        raise DownloadError("не удалось скачать: %s" % str(e)[:120])
    data = r.content
    if len(data) > MAX_BYTES:
        raise ValueError("фото больше 10 МБ")
    ctype = sniff_type(data, r.headers.get("content-type"))
    return data, ctype, EXT_BY_TYPE.get(ctype, ".jpg")


class DownloadError(Exception):
    """Сетевой сбой (эндпоинт маппит на 502)."""
