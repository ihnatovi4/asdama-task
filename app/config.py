"""Конфигурация: config.yaml + переопределения из окружения (PORT)."""
import json
import os

import yaml

DEFAULT_CONFIG_PATH = os.environ.get(
    "ASDAMA_CONFIG",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml"),
)


def load_config(path=None):
    """Читает config.yaml; переменная PORT переопределяет server.port (AGENTS.md)."""
    with open(path or DEFAULT_CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("server", {})
    port = os.environ.get("PORT")
    if port:
        cfg["server"]["port"] = int(port)
    cfg.setdefault("decision", {})
    cfg.setdefault("preprocess", {})
    cfg.setdefault("model", {})
    cfg.setdefault("collect", {})
    return cfg


def pipeline_hash(cfg):
    """Хэш конвейера (предобработка + модель): изменение параметров = другой хэш,
    индекс помечается устаревшим, кэш эмбеддингов не переиспользуется (D8/D13).

    preprocess.tta исключён: TTA размножает вью только на стороне ЗАПРОСА и
    не влияет на сохранённые эмбеддинги — переключение флага не должно
    помечать индекс устаревшим."""
    preprocess_cfg = {k: v for k, v in cfg.get("preprocess", {}).items() if k != "tta"}
    payload = json.dumps(
        {
            "preprocess": preprocess_cfg,
            "model": cfg.get("model", {}).get("name"),
        },
        sort_keys=True,
    )
    import hashlib

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
