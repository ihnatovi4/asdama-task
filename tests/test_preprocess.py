# -*- coding: utf-8 -*-
"""Тесты предобработки: автокроп, letterbox, EXIF, детерминизм конвейера."""
import io

import numpy as np
from PIL import Image

from app import preprocess


def png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_load_image_exif_transpose():
    img = Image.new("RGB", (40, 20), (255, 0, 0))
    exif = Image.Exif()
    exif[274] = 6  # orientation: повернуть на 90°
    img.save(buf := io.BytesIO(), format="JPEG", exif=exif)
    loaded = preprocess.load_image(buf.getvalue())
    assert loaded.size == (20, 40)


def test_autocrop_rgb_border():
    # белая рамка 10px вокруг красного центра
    img = Image.new("RGB", (60, 60), (255, 255, 255))
    img.paste(Image.new("RGB", (30, 30), (200, 30, 30)), (15, 15))
    cropped = preprocess.autocrop(img)
    assert cropped.size == (30, 30)


def test_autocrop_rgba_by_alpha():
    img = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    img.paste(Image.new("RGBA", (20, 40), (10, 20, 30, 255)), (10, 5))
    cropped = preprocess.autocrop(img)
    assert cropped.size == (20, 40)


def test_autocrop_noop_on_full_content():
    img = Image.new("RGB", (40, 40), (10, 10, 250))
    assert preprocess.autocrop(img).size == (40, 40)


def test_letterbox_keeps_aspect_and_pads():
    pad = (200, 100, 0)
    # горизонтальный кейс: 100x300 → контент 75x224, поля слева/справа
    out = preprocess.letterbox(Image.new("RGB", (100, 300), (50, 50, 50)), 224, pad)
    arr = np.asarray(out)
    assert out.size == (224, 224)
    row = arr[112]
    assert (row[:30] == np.array(pad)).all()      # поле слева
    assert (row[190:] == np.array(pad)).all()     # поле справа
    assert (row[105:118] == np.array([50, 50, 50])).all()  # контент в центре
    # вертикальный кейс: 300x100 → контент 224x75, поля сверху/снизу
    out2 = preprocess.letterbox(Image.new("RGB", (300, 100), (50, 50, 50)), 224, pad)
    arr2 = np.asarray(out2)
    assert (arr2[10, 112] == np.array(pad)).all()
    assert (arr2[112, 112] == np.array([50, 50, 50])).all()


def test_preprocess_pipeline_shape_and_determinism():
    img = Image.new("RGB", (100, 200), (10, 200, 10))
    img.paste(Image.new("RGB", (60, 120), (200, 10, 10)), (20, 40))
    data = png(img)
    p1 = preprocess.preprocess(data, {"input_size": 224})
    p2 = preprocess.preprocess(data, {"input_size": 224})
    assert p1.size == (224, 224)
    assert np.asarray(p1).tobytes() == np.asarray(p2).tobytes()  # детерминизм — важно для stub-эмбеддера


def test_query_views_tta_off():
    img = Image.new("RGB", (40, 20), (255, 255, 255))
    img.paste(Image.new("RGB", (20, 20), (200, 30, 30)), (0, 0))
    data = png(img)
    assert preprocess.query_views(data, {}) is None
    assert preprocess.query_views(data, {"tta": False}) is None


def test_query_views_tta_on_five_views():
    img = Image.new("RGB", (40, 20), (255, 255, 255))
    img.paste(Image.new("RGB", (20, 20), (200, 30, 30)), (0, 0))
    data = png(img)
    views = preprocess.query_views(data, {"tta": True})
    assert len(views) == 5  # флип + повороты ±8/±15; оригинал добавляет вызывающий код
    loaded = [Image.open(io.BytesIO(v)) for v in views]
    assert loaded[0].size == (40, 20)   # флип — размер исходного
    assert loaded[2].size != (40, 20)   # поворот с expand — холст больше
    assert len(set(views)) == 5         # все вью различимы
