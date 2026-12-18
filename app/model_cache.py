"""Кэши весов моделей — внутри work/, чтобы не засорять домашнюю папку (D48).

torch/open_clip/timm/rembg импортируются лениво, но пути кэшей читаются при их
первом импорте — поэтому модуль импортируется в начале app.embedder и
app.preprocess (до ленивых импортов внутри функций). Уже выставленные
пользователем переменные окружения не переопределяются.
"""
import os
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "work" / "models"

# HF-хаб (веса open_clip hf-hub:/timm) и xet-кэш загрузчика; rembg иначе
# скачивает u2net в ~/.u2net, HF по умолчанию — в ~/.cache/huggingface
_DEFAULTS = {
    "HF_HUB_CACHE": str(MODELS_DIR / "huggingface" / "hub"),
    "HF_XET_CACHE": str(MODELS_DIR / "huggingface" / "xet"),
    "U2NET_HOME": str(MODELS_DIR / "u2net"),
}
for _name, _value in _DEFAULTS.items():
    os.environ.setdefault(_name, _value)

# у open_clip (не-HF веса по тегу, напр. ViT-B-32) env-переменной нет —
# cache_dir передаётся в create_model_and_transforms явно
OPEN_CLIP_CACHE = str(MODELS_DIR / "open_clip")
