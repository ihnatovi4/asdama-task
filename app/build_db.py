#!/usr/bin/env python3
"""build_db.py — сборка тестовой базы из выгрузки расширения/сниппета.

Вход:  JSON-дампы каналов сбора (schema «asdama-wb-dump», см. context/collection.md)
Выход: data/catalog.json (нормализованные карточки) + data/photos/ (фото с CDN WB)

Только stdlib: photo-CDN WB открыт и не требует ни заголовков, ни авторизации (D21).
Адрес фото строится из nmID: vol = nmID // 100000, part = nmID // 1000;
хост mns-basket-cdn-02.geobasket.net с follow-redirects доводит до правильного
basket-хоста одним запросом. Запуск: python -m app build-db [дампы...] (обёртка: scripts/build_db.py)
"""
import argparse
import concurrent.futures
import glob
import hashlib
import json
import os
import sys
import time
import urllib.request
from urllib.error import HTTPError, URLError

SCHEMA_CATALOG = "asdama-catalog"
VERSION = 1

CDN_BASE = "https://mns-basket-cdn-02.geobasket.net"
PHOTO_SUFFIX = "?picsUpdate=0"
PHOTO_SIZE = "big"  # 900x1200, исходник для индексации; c516x688/c246x328 для UI

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


# ---------------------------------------------------------------- загрузка дампов

def extract_products_from_dump(obj):
    """Достаёт сырые товары из дампа любого канала.

    Принимает: полный дамп со schema «asdama-wb-dump», голый массив товаров,
    объект с ключом products (как отдаёт каталог WB) или {"data": {"products": [...]}}.
    Возвращает список {id, raw, ts, src}. Политика дедупа — на уровне load_dumps.
    """
    if isinstance(obj, dict) and obj.get("schema") == "asdama-wb-dump" and isinstance(obj.get("products"), list):
        page_url = obj.get("pageUrl")
        items = []
        for p in obj["products"]:
            if isinstance(p, dict) and isinstance(p.get("id"), int):
                items.append({"id": p["id"], "raw": p.get("raw", p), "ts": p.get("capturedAt"), "src": p.get("pageUrl") or page_url})
        return items
    if isinstance(obj, list):
        items = []
        for p in obj:
            if isinstance(p, dict):
                pid = p.get("id") if isinstance(p.get("id"), int) else p.get("nmID")
                if isinstance(pid, int):
                    items.append({"id": pid, "raw": p, "ts": None, "src": None})
        return items
    if isinstance(obj, dict) and isinstance(obj.get("data"), dict) and isinstance(obj["data"].get("products"), list):
        return extract_products_from_dump({"products": obj["data"]["products"]})
    if isinstance(obj, dict) and isinstance(obj.get("products"), list):
        return extract_products_from_dump({"schema": "asdama-wb-dump", "products": [
            {"id": (p.get("id") if isinstance(p.get("id"), int) else p.get("nmID")), "raw": p}
            for p in obj["products"] if isinstance(p, dict)
        ]})
    return []


def iter_har_json(path):
    """HAR-файл (дамп сетевой активности DevTools) → пары (url, распарсенный JSON).

    Канал сбора наравне с расширением/сниппетом: открыть страницу, досмотреть
    каталог, «Save all as HAR»; здесь из дампа достаются только JSON-ответы
    с товарами, остальное игнорируется.
    """
    with open(path, "r", encoding="utf-8") as f:
        har = json.load(f)
    for entry in har.get("log", {}).get("entries", []):
        content = (entry.get("response") or {}).get("content") or {}
        body = content.get("text") or ""
        if not body:
            continue
        try:
            obj = json.loads(body)
        except (ValueError, TypeError):
            continue  # не JSON (css/js/картинки) — норм для HAR
        url = ((entry.get("request") or {}).get("url")) or ""
        yield url, obj


def load_dumps(paths):
    """Сливает несколько дампов (файлы JSON или .har) с дедупом по id.

    Возвращает (map, [файлы]).
    """
    products = {}
    files = []
    for path in paths:
        if path.lower().endswith(".har"):
            items = []
            for url, obj in iter_har_json(path):
                for it in extract_products_from_dump(obj):
                    it["src"] = it["src"] or url
                    items.append(it)
            print(f"  {os.path.basename(path)} (har): {len(items)} товаров из всех ответов")
        else:
            with open(path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            items = extract_products_from_dump(obj)
            print(f"  {os.path.basename(path)}: {len(items)} товаров")
        added = 0
        for it in items:
            if it["id"] not in products:
                products[it["id"]] = it
                added += 1
        files.append(os.path.basename(path))
        print(f"    новых из файла: {added}, всего уникальных: {len(products)}")
    return products, files


# ---------------------------------------------------------------- нормализация

def _looks_like_product(raw):
    """Отличаем товарную карточку от прочих записей с числовым id и названием
    (например, узлы меню каталога из __internal/catalog/menu, замечено на
    реальном дампе 2026-12-17). У товара есть бренд, pics или entity=product."""
    if not isinstance(raw, dict):
        return False
    if "nodes" in raw or "childrenOnly" in raw:
        return False
    return bool(raw.get("brand")) or isinstance(raw.get("pics"), int) or raw.get("entity") == "product"


def normalize_products(products):
    """Сырьё → нормализованные карточки. Название берём из каталога как есть (ТЗ).

    Бракуем товары без числового id, без непустого названия и не-товары (узлы меню).
    """
    out = []
    skipped = 0
    for pid in sorted(products):
        it = products[pid]
        raw = it["raw"] or {}
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip() or not _looks_like_product(raw):
            skipped += 1
            continue
        out.append({
            "id": pid,
            "name": name.strip(),
            "brand": raw.get("brand") or None,
            "wb_url": f"https://www.wildberries.ru/catalog/{pid}/detail.aspx",
            "pics": raw.get("pics") if isinstance(raw.get("pics"), int) else None,
        })
    return out, skipped


# ---------------------------------------------------------------- фото

def photo_urls(product_id, count, size=PHOTO_SIZE):
    vol = product_id // 100000
    part = product_id // 1000
    return [
        f"{CDN_BASE}/vol{vol}/part{part}/{product_id}/images/{size}/{i}.webp{PHOTO_SUFFIX}"
        for i in range(1, count + 1)
    ]


def webp_dimensions(data):
    """Габариты (w, h) из заголовка WebP; None, если формат нераспознан."""
    try:
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return None
        fourcc = data[12:16]
        if fourcc == b"VP8 ":  # lossy: 3 байта frame tag + start code 9D 01 2A + dims
            if data[23:26] != b"\x9d\x01\x2a":
                return None
            w = data[26] | (data[27] & 0x3F) << 8
            h = data[28] | (data[29] & 0x3F) << 8
            return w, h
        if fourcc == b"VP8L":  # lossless: упакованные 14-битные размеры
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        return None
    except (IndexError, ValueError):
        return None


# CDN отвечает 200 с картинкой-заглушкой вместо 404 (замечено 2026-12-17:
# 600x510 и 360x480 при разных хэшах байтов). Реальные фото big — 900x1200.
PLACEHOLDER_MAX_SIDE = 700


def is_placeholder(data):
    dims = webp_dimensions(data)
    if dims is None:
        return False
    return max(dims) < PLACEHOLDER_MAX_SIDE


def fetch_bytes(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_one(product_id, i):
    """Скачивает фото i. Возвращает (url, bytes) или None, если фото нет.

    Заглушка CDN (HTTP 200, мелкая картинка) считается «фото нет».
    """
    url = photo_urls(product_id, i)[-1]
    try:
        data = fetch_bytes(url)
        if is_placeholder(data):
            return None
        return url, data
    except HTTPError as e:
        if e.code in (403, 404):
            return None
        raise
    except URLError:
        return None


def photo_path(photos_dir, product_id, i):
    return os.path.join(photos_dir, str(product_id), f"big_{i}.webp")


def download_product_photos(product, photos_dir, images_per_product, probe_max):
    """Скачивает все фото товара (инкрементально: существующие файлы не трогаем).

    Число фото: из поля pics, если есть; иначе пробинг i=1..probe_max до первого
    отсутствия. Возвращает нормализованный список фото [{i, file, url, sha256, bytes}].
    """
    pid = product["id"]
    n_known = product.get("pics")
    limit = max(1, min(images_per_product, probe_max))
    downloaded = []
    for i in range(1, (n_known or probe_max) + 1):
        if n_known is None and i > probe_max:
            break
        dest = photo_path(photos_dir, pid, i)
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            with open(dest, "rb") as f:
                data = f.read()
            if is_placeholder(data):  # защититься от заглушек, сохранённых ранее
                os.remove(dest)
            else:
                downloaded.append((i, dest, data))
                continue
        res = download_one(pid, i)
        if res is None:
            break  # фото с этим номером нет — дальше не пробуем
        url, data = res
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        downloaded.append((i, dest, data))
        if n_known is not None and i >= n_known:
            break
        if len(downloaded) >= images_per_product:
            break
    photos = []
    for i, dest, data in downloaded:
        photos.append({
            "i": i,
            "file": os.path.relpath(dest, os.path.dirname(photos_dir)),
            "url": photo_urls(pid, i)[-1],
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        })
    return photos


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Сборка тестовой базы ASDAMA из дампов WB")
    ap.add_argument("dumps", nargs="*", help="JSON-дампы (по умолчанию data/raw/*.json)")
    ap.add_argument("--out", default="data/catalog.json", help="выходной catalog.json")
    ap.add_argument("--photos-dir", default="data/photos", help="каталог для фото")
    ap.add_argument("--images-per-product", type=int, default=6)
    ap.add_argument("--probe-max", type=int, default=8)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args(argv)

    paths = args.dumps or sorted(glob.glob(os.path.join(os.path.dirname(args.out) or "data", "raw", "*.json")))
    if not paths:
        print("Нет дампов. Сохраните выгрузку расширения в data/raw/ и повторите.", file=sys.stderr)
        return 2

    print(f"Дампы: {len(paths)}")
    products, files = load_dumps(paths)
    if not products:
        print("В дамнах нет товаров.", file=sys.stderr)
        return 2

    normalized, skipped = normalize_products(products)
    print(f"Товаров: {len(normalized)} (брак без названия: {skipped})")
    brands = {}
    for p in normalized:
        brands[p["brand"] or "?"] = brands.get(p["brand"] or "?", 0) + 1
    print(f"Бренды: {brands}")

    t0 = time.time()
    catalog = {"schema": SCHEMA_CATALOG, "version": VERSION, "builtAt": None, "sourceDumps": files, "products": []}

    def work(p):
        photos = download_product_photos(p, args.photos_dir, args.images_per_product, args.probe_max)
        return {**p, "photos": photos}

    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(work, p): p for p in normalized}
        for fut in concurrent.futures.as_completed(futures):
            catalog["products"].append(fut.result())
            done += 1
            if done % 10 == 0 or done == len(normalized):
                print(f"  фото: {done}/{len(normalized)} товаров, {time.time() - t0:.0f} c")

    catalog["products"].sort(key=lambda p: p["id"])
    catalog["builtAt"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False, indent=2)

    total_photos = sum(len(p["photos"]) for p in catalog["products"])
    empty = sum(1 for p in catalog["products"] if not p["photos"])
    print(f"Готово: {len(catalog['products'])} товаров, {total_photos} фото за {time.time() - t0:.0f} c")
    print(f"Товаров без фото: {empty}")
    print(f"База: {args.out}, фото: {args.photos_dir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
