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
# скачивает u2net в ~/.u2net, HF по умолчанию — в ~/.cache/huggingface.
# TRANSFORMERS_VERBOSITY=error: transformers v5 (её тянет open_clip-torch своим
# зависимостью; в рантайме не используется) при каждом импорте предупреждает о
# несовместимости с torch 2.2.2 (последний для Intel Mac, D27) — чистый шум
_DEFAULTS = {
    "HF_HUB_CACHE": str(MODELS_DIR / "huggingface" / "hub"),
    "HF_XET_CACHE": str(MODELS_DIR / "huggingface" / "xet"),
    "U2NET_HOME": str(MODELS_DIR / "u2net"),
    "TRANSFORMERS_VERBOSITY": "error",
}
for _name, _value in _DEFAULTS.items():
    os.environ.setdefault(_name, _value)

# у open_clip (не-HF веса по тегу, напр. ViT-B-32) env-переменной нет —
# cache_dir передаётся в create_model_and_transforms явно
OPEN_CLIP_CACHE = str(MODELS_DIR / "open_clip")


def set_hf_offline_if_cached(repo_id, cache_dir=None):
    """HF_HUB_OFFLINE=1, если снапшот repo_id уже в локальном кэше (D49):
    hf_hub тогда не ходит в сеть за ревизией — поиск работает офлайн, без
    предупреждения «unauthenticated requests» на каждый запуск. Первый запуск
    новой модели идёт онлайн (скачивание в кэш), последующие — из кэша.
    Вызывать до первого импорта open_clip/timm: hf_hub читает env при импорте.
    Переменная, заданная пользователем (напр. HF_HUB_OFFLINE=0 — форсировать
    проверку обновлений), не переопределяется."""
    if os.environ.get("HF_HUB_OFFLINE") is not None:
        return
    base = Path(cache_dir) if cache_dir else Path(_DEFAULTS["HF_HUB_CACHE"])
    repo_dir = "models--" + repo_id.removeprefix("hf-hub:").replace("/", "--")
    snapshots = base / repo_dir / "snapshots"
    if snapshots.is_dir() and any(snapshots.iterdir()):
        os.environ["HF_HUB_OFFLINE"] = "1"
