"""Единый конвейер предобработки (D13) — одинаковый для фото карточек и запроса:

EXIF-поворот → декод → [rembg, флаг] → автокроп по содержимому
→ letterbox-квадрат с паддингом (пропорции не искажать)

Выход конвейера — «подготовленная картинка» (D7): то, что «видит» модель.
"""
import io

import numpy as np
from PIL import Image, ImageOps

# rembg импортируется лениво — тяжёлая зависимость, нужна только при включённом флаге
_rembg_session = {}


def load_image(data):
    """Байты → RGB PIL-изображение с учётом EXIF-поворота."""
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)
    return img.convert("RGB")


def remove_background(img, model_name="u2net"):
    """Удаление фона через rembg (модель в конфиге; u2net — дефолт)."""
    from rembg import new_session, remove

    if model_name not in _rembg_session:
        _rembg_session[model_name] = new_session(model_name)
    return remove(img, session=_rembg_session[model_name])


def autocrop(img, tolerance=12):
    """Обрезка однородной рамки. Для RGBA-изображения кроп по альфе,
    для RGB — по отличию пикселей от медианы цвета рамки."""
    if img.mode == "RGBA":
        alpha = np.asarray(img)[:, :, 3]
        ys, xs = np.where(alpha > 8)
    else:
        arr = np.asarray(img).astype(np.int16)
        h, w, _ = arr.shape
        border = np.concatenate(
            [arr[0].reshape(-1, 3), arr[-1].reshape(-1, 3), arr[:, 0].reshape(-1, 3), arr[:, -1].reshape(-1, 3)]
        )
        bg = np.median(border, axis=0)
        diff = np.abs(arr - bg).sum(axis=2)
        ys, xs = np.where(diff > tolerance)
    if len(ys) == 0 or len(xs) == 0:
        return img
    box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    # не «съедать» картинку целиком: разумная нижняя граница размера
    if (box[2] - box[0]) < 8 or (box[3] - box[1]) < 8:
        return img
    return img.crop(box)


def border_color(img):
    """Медианный цвет рамки — цвет паддинга при letterbox (не искажает фон фото)."""
    arr = np.asarray(img.convert("RGB")).astype(np.uint8)
    border = np.concatenate(
        [arr[0].reshape(-1, 3), arr[-1].reshape(-1, 3), arr[:, 0].reshape(-1, 3), arr[:, -1].reshape(-1, 3)]
    )
    return tuple(int(v) for v in np.median(border, axis=0))


def letterbox(img, size, pad_color):
    """Квадрат size×size: сохранить пропорции, паддинг по краям."""
    w, h = img.size
    scale = size / max(w, h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    resized = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGB", (size, size), tuple(int(c) for c in pad_color))
    canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2))
    return canvas


def preprocess(data, cfg):
    """Байты фото → «подготовленная картинка» (PIL RGB, квадрат input_size).

    cfg — секция preprocess из конфига. Данные для UI — сам PIL-объект.
    crop_top — срез верхней доли кадра: у инфографик WB текст живёт сверху,
    срез снижает его вес в эмбеддинге (замер на живой базе, D30).
    """
    img = load_image(data)
    cut = float(cfg.get("crop_top", 0) or 0)
    if cut > 0:
        w, h = img.size
        img = img.crop((0, int(h * cut), w, h))
    if cfg.get("rembg"):
        img = remove_background(img, cfg.get("rembg_model", "u2net"))
        img = img.convert("RGB")
    img = autocrop(img)
    pad = border_color(img)
    size = int(cfg.get("input_size", 224))
    return letterbox(img, size, pad)


# TTA-аугментации запроса (D32): объект в живых отзывах бывает чуть повёрнут —
# замер 2026-12-18 на живой базе: strict 13% → 30%, top-3 43% → 50%.
TTA_AUGS = (
    ("flip", lambda im: im.transpose(Image.FLIP_LEFT_RIGHT)),
    ("rot+8", lambda im: im.rotate(8, expand=True, fillcolor=(255, 255, 255))),
    ("rot-8", lambda im: im.rotate(-8, expand=True, fillcolor=(255, 255, 255))),
    ("rot+15", lambda im: im.rotate(15, expand=True, fillcolor=(255, 255, 255))),
    ("rot-15", lambda im: im.rotate(-15, expand=True, fillcolor=(255, 255, 255))),
)


def query_views(data, cfg):
    """TTA-вью запроса (только сторона поиска, индекс не затрагивает): флип и
    малые повороты на ИСХОДНОМ фото — предобработка каждой вью выполняется
    заново (границы объекта ищутся после трансформации). Оригинал добавляет
    вызывающий код: возвращает None при выключенном tta, иначе 5 PNG-вью."""
    if not cfg.get("tta"):
        return None
    img = load_image(data)
    out = []
    for _, aug in TTA_AUGS:
        buf = io.BytesIO()
        aug(img).save(buf, format="PNG")
        out.append(buf.getvalue())
    return out
