"""Подключаемые эмбеддеры (D2/D18). Векторы L2-нормализованные →
косинусная близость = скалярное произведение.

Реальные модели (torch/open_clip/timm) импортируются лениво — их нет
на «чистой машине» без установки, а тесты идут на детерминированном stub.
"""
import hashlib

import numpy as np

from .model_cache import OPEN_CLIP_CACHE, set_hf_offline_if_cached

# имя в config.yaml → репозиторий/идентификатор модели (финальный выбор — после eval, день 2)
MODEL_REPOS = {
    "marqo-ecommerce-embeddings-B": "hf-hub:Marqo/marqo-ecommerce-embeddings-B",
    "dinov2-vits14": "vit_small_patch14_dinov2.lvd142m",
    "clip-vit-b32": "ViT-B-32",
}


class Embedder:
    name = "base"
    dim = None

    def embed_batch(self, images):
        raise NotImplementedError

    def embed(self, image):
        return self.embed_batch([image])[0]


class StubEmbedder(Embedder):
    """Детерминированная заглушка вместо нейросети (AGENTS.md «Качество»).

    Вектор = L2-нормированный гауссов шум, сид = sha256 пикселей изображения:
    то же изображение → тот же вектор, разные → разные. Только для тестов/API.
    """

    def __init__(self, dim=128):
        self.dim = int(dim)
        self.name = "stub"

    def embed_batch(self, images):
        out = np.empty((len(images), self.dim), dtype=np.float32)
        for i, img in enumerate(images):
            seed = hashlib.sha256(np.asarray(img, dtype=np.uint8).tobytes()).digest()
            rng = np.random.default_rng(int.from_bytes(seed[:8], "little"))
            v = rng.standard_normal(self.dim).astype(np.float32)
            v /= np.linalg.norm(v) + 1e-12
            out[i] = v
        return out


class OpenClipEmbedder(Embedder):
    """open_clip + torch (Marqo-ecommerce-B / CLIP). Предобработка уже сделана
    нашим конвейером — от модели берём только mean/std нормализации."""

    def __init__(self, repo, device="cpu"):
        # офлайн при закэшированных весах (D49) — до импорта open_clip:
        # hf_hub фиксирует env при первом импорте
        set_hf_offline_if_cached(repo, OPEN_CLIP_CACHE)
        import torch
        import open_clip
        from torchvision.transforms import Normalize

        self._torch = torch
        self.name = repo
        self.model, _, preprocess = open_clip.create_model_and_transforms(
            repo, device=device, cache_dir=OPEN_CLIP_CACHE
        )
        self.model.eval()
        mean = std = None
        for t in getattr(preprocess, "transforms", []):
            if isinstance(t, Normalize):
                mean, std = t.mean, t.std
                break
        if mean is None:
            raise RuntimeError("не нашёл mean/std нормализации у модели %s" % repo)
        self.mean = np.asarray(mean, dtype=np.float32).reshape(1, 1, 3)
        self.std = np.asarray(std, dtype=np.float32).reshape(1, 1, 3)
        self.device = device
        with torch.no_grad():
            probe = torch.zeros(1, 3, 8, 8)
            try:
                dim = self.model.encode_image(probe).shape[-1]
            except Exception:  # вход 8×8 может не подойти ViT — берём штатный размер
                probe = torch.zeros(1, 3, 224, 224)
                dim = self.model.encode_image(probe).shape[-1]
        self.dim = int(dim)

    def embed_batch(self, images):
        torch = self._torch
        arrs = []
        for img in images:
            a = np.asarray(img, dtype=np.float32) / 255.0
            a = (a - self.mean) / self.std
            arrs.append(a.transpose(2, 0, 1))
        x = torch.from_numpy(np.stack(arrs)).to(self.device)
        with torch.no_grad():
            feats = self.model.encode_image(x)
            feats = feats / feats.norm(dim=-1, keepdim=True)
        return feats.cpu().numpy().astype(np.float32)


class TimmEmbedder(Embedder):
    """timm + torch (DINOv2). Аналогично: только нормализация от модели.

    img_size — размер входа конвейера (224): DINOv2 у timm штатно 518,
    поэтому модель создаётся с интерполяцией pos-embeddings под наш размер,
    иначе все модели бенчмарка должны были бы работать на разных конвейерах.
    """

    def __init__(self, model_id, device="cpu", img_size=None):
        # офлайн при закэшированных весах (D49) — до импорта timm (веса timm
        # лежат в HF-кэше, репозиторий «timm/<модель>»)
        set_hf_offline_if_cached("timm/" + model_id)
        import torch
        import timm
        from timm.data import resolve_model_data_config

        self._torch = torch
        self.name = model_id
        kwargs = {"num_classes": 0}
        if img_size:
            kwargs["img_size"] = int(img_size)
        try:
            self.model = timm.create_model(model_id, pretrained=True, **kwargs).eval().to(device)
        except TypeError:  # архитектура не принимает img_size
            self.model = timm.create_model(model_id, pretrained=True, num_classes=0).eval().to(device)
        cfg = resolve_model_data_config(self.model)
        self.mean = np.asarray(cfg["mean"], dtype=np.float32).reshape(1, 1, 3)
        self.std = np.asarray(cfg["std"], dtype=np.float32).reshape(1, 1, 3)
        # фактический вход задаёт наш конвейер; timm-дефолт не трогаем
        self.input_size = int(img_size) if img_size else int(cfg["input_size"][-1])
        self.device = device
        self.dim = int(self.model.embed_dim)

    def embed_batch(self, images):
        torch = self._torch
        arrs = []
        for img in images:
            a = np.asarray(img, dtype=np.float32) / 255.0
            a = (a - self.mean) / self.std
            arrs.append(a.transpose(2, 0, 1))
        x = torch.from_numpy(np.stack(arrs)).to(self.device)
        with torch.no_grad():
            feats = self.model(x)
            feats = feats / feats.norm(dim=-1, keepdim=True)
        return feats.cpu().numpy().astype(np.float32)


def get_embedder(cfg, stub=False):
    """Фабрика эмбеддера. stub=True или model.name='stub' → детерминированная заглушка."""
    name = (cfg.get("model") or {}).get("name", "stub")
    input_size = int((cfg.get("preprocess") or {}).get("input_size", 224))
    if stub or name == "stub":
        return StubEmbedder()
    if name in MODEL_REPOS:
        if "dinov2" in name:
            return TimmEmbedder(MODEL_REPOS[name], img_size=input_size)
        return OpenClipEmbedder(MODEL_REPOS[name])
    # неизвестное имя трактуем как hf-hub идентификатор open_clip
    return OpenClipEmbedder(name if "/" in name else "hf-hub:" + name)
