"""Приём eval-набора живых фото из отзывов (D40): манифест расширения
{url, nm} → скачивание полных картинок в eval/photos/<nm>-<N>.<ext>.

Ground truth — артикул в имени файла (D6): жёсткое требование ТЗ — фото eval
НЕ попадают в базу и индекс, поэтому пишем только в eval/photos, отдельный
каталог от data/. Дедуп: по sha256 содержимого (то же фото у двух URL не
дублируется); имя-счётчик продолжается за уже лежащими файлами артикула.
"""
import hashlib
import os
import re

EVAL_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "eval", "photos")

MAX_ITEMS = 300
NM_RE = re.compile(r"^\d{6,}$")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def existing_shas(eval_dir):
    """sha256 всех уже лежащих фото (дедуп против повторного приёма)."""
    shas = set()
    if os.path.isdir(eval_dir):
        for f in os.listdir(eval_dir):
            p = os.path.join(eval_dir, f)
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    shas.add(_sha(fh.read()))
    return shas


def next_counter(eval_dir, nm):
    """Продолжить нумерацию артикула: <nm>-1.webp … → следующий номер."""
    mx = 0
    if os.path.isdir(eval_dir):
        for f in os.listdir(eval_dir):
            m = re.match(r"^%s-(\d+)\." % nm, f)
            if m:
                mx = max(mx, int(m.group(1)))
    return mx + 1


def parse_manifest(payload):
    """JSON манифеста расширения → список {url, nm}. Строгий разбор: мусор
    отбрасывается с сообщением, а не валит весь приём."""
    if not isinstance(payload, dict):
        raise ValueError("ожидался JSON-объект")
    schema = payload.get("schema")
    if schema not in (None, "asdama-eval-manifest"):
        raise ValueError("неизвестная схема манифеста (ожидалась asdama-eval-manifest)")
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("в манифесте нет фото")
    if len(items) > MAX_ITEMS:
        raise ValueError("слишком много фото за раз (максимум %d)" % MAX_ITEMS)
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "").strip()
        nm = it.get("nm")
        if not url or not isinstance(nm, int) or not NM_RE.match(str(nm)):
            continue
        out.append({"url": url, "nm": nm})
    if not out:
        raise ValueError("нет валидных записей (нужны url и числовой артикул nm)")
    return out


def save_eval_items(items, eval_dir, downloader=None, log=print):
    """Скачать и сохранить фото. items — [{url, nm}]; downloader(url) ->
    (bytes, ctype, ext) — подменяется в тестах. Возвращает сводку:
    {saved, duplicates, errors: [{url, error}], files: [...]}."""
    from . import fetch_image as fi

    downloader = downloader or fi.download_image
    os.makedirs(eval_dir, exist_ok=True)
    shas = existing_shas(eval_dir)
    saved = duplicates = 0
    errors, files = [], []
    for it in items:
        url, nm = it["url"], it["nm"]
        try:
            data, _ctype, ext = downloader(url)
        except fi.DownloadError as e:
            errors.append({"url": url, "error": str(e)})
            continue
        except ValueError as e:
            errors.append({"url": url, "error": str(e)})
            continue
        sha = _sha(data)
        if sha in shas:
            duplicates += 1
            continue
        n = next_counter(eval_dir, nm)
        fname = "%d-%d%s" % (nm, n, ext)
        with open(os.path.join(eval_dir, fname), "wb") as f:
            f.write(data)
        shas.add(sha)
        files.append(fname)
        saved += 1
        log("  сохранено %s (%d КБ)" % (fname, len(data) // 1024))
    return {"saved": saved, "duplicates": duplicates,
            "errors": errors, "files": files}


def ingest_manifest(payload, eval_dir=None, downloader=None, log=print):
    """Манифест (dict) → сводка приёма. Единая точка для /ingest-eval и CLI.
    eval_dir=None → модульный EVAL_DIR (можно переопределить в тестах)."""
    items = parse_manifest(payload)
    log("фото в манифесте: %d" % len(items))
    return save_eval_items(items, eval_dir or EVAL_DIR, downloader=downloader, log=log)
