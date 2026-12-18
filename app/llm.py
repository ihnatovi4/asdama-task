"""LLM-арбитр (D37): визуальная проверка кандидатов после эмбеддинг-ранжирования.

Идея пользователя: найденные похожие фото отдать внешней LLM для точного
определения товара. Замер на живом eval (work/llm_experiment.py): strict
13% → 40% при неизменном top-3.

Контракт (важно для ТЗ «названия только из каталога»): LLM ничего не
генерирует — только выбирает одного из кандидатов или «none». Имя товара
всегда подставляется сервисом по артикулу.

Провайдер — любой OpenAI-совместимый (OpenRouter, ollama, …): POST /chat/
completions с картинками в base64. Ядро остаётся офлайн: при llm.enabled=false
или отсутствии ключа арбитр недоступен, поиск работает как раньше.
"""
import base64
import io
import json
import os
import re

import httpx
from PIL import Image

API_URL_DEFAULT = "https://openrouter.ai/api/v1/chat/completions"

# управляемый файл ключа (вне git, .gitignore): пишется из веба и CLI
MANAGED_KEY_FILE = "llm.key"


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def managed_key_path():
    return os.path.join(_repo_root(), MANAGED_KEY_FILE)


def save_managed_key(key):
    """Ключ из веба/CLI → в управляемый файл (в git не попадает)."""
    with open(managed_key_path(), "w", encoding="utf-8") as f:
        f.write(key.strip())


def mask_key(key):
    """Ключ → «sk-••••••••ab12»: все символы звёздочками/точками, виден хвост."""
    if not key:
        return ""
    tail = key[-4:] if len(key) > 8 else ""
    return "•" * (len(key) - len(tail)) + tail

PROMPT = """Ты помогаешь найти карточку игрушки на Wildberries по фото из отзыва.
Первое изображение — ФОТО ЗАПРОСА (фото покупателя). Дальше — КАНДИДАТЫ 1..{n}
из каталога (по одному фото на кандидата).

Задача: определить, какая карточка показывает ТОТ ЖЕ САМЫЙ объект, что и на фото
запроса: совпадают тип игрушки, цвет, форма, детали. Расцветка — ключевой признак.
Если ни один кандидат не показывает тот же объект — ответь "none".
Не придумывай объекты: выбирай только из кандидатов или "none".

Ответ строго в JSON без пояснений:
{{"answer": "none" или номер кандидата "1".."n", "confidence": 0-100, "reason": "до 200 символов"}}"""


def jpeg_b64_parts(img_bytes, max_side=448):
    """Байты фото (или путь к файлу) → (base64, media_type) JPEG с прижатием."""
    if isinstance(img_bytes, str):
        img = Image.open(img_bytes)
    else:
        img = Image.open(io.BytesIO(img_bytes))
    img = img.convert("RGB")
    w, h = img.size
    scale = max_side / max(w, h)
    if scale < 1:
        img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode("ascii"), "image/jpeg"


def jpeg_b64(img_bytes, max_side=448):
    """Байты фото (или путь к файлу) → JPEG data-URI (OpenAI-формат)."""
    b64, mt = jpeg_b64_parts(img_bytes, max_side)
    return "data:%s;base64,%s" % (mt, b64)


def parse_reply(text):
    """Ответ модели → {answer: 1..n|None, confidence: int, reason: str} или None.

    Терпим к ```json-ограждениям и reasoning-моделям, у которых JSON внутри
    рассуждений (content пустой), — берём последний блок {...} с "answer".
    """
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1].strip().lstrip("json").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        blocks = re.findall(r"\{[^{}]*\"answer\"[^{}]*\}", text, re.S)
        if not blocks:
            return None
        try:
            data = json.loads(blocks[-1])
        except json.JSONDecodeError:
            return None
    try:
        conf = int(data.get("confidence", 0))
    except (TypeError, ValueError):
        conf = 0
    return {"raw_answer": str(data.get("answer", "none")).strip().lower(),
            "confidence": max(0, min(100, conf)),
            "reason": str(data.get("reason", ""))[:200]}


class LlmArbiter:
    """Реальный арбитр: OpenAI-совместимый HTTP-провайдер с vision."""

    def __init__(self, llm_cfg):
        self.cfg = llm_cfg or {}
        self.enabled = bool(self.cfg.get("enabled"))
        self.model = self.cfg.get("model", "")
        self.api_url = self.cfg.get("api_url") or API_URL_DEFAULT
        self.min_confidence = int(self.cfg.get("min_confidence", 60))
        self.timeout_s = float(self.cfg.get("timeout_s", 60))
        self.api_key = self._read_key()
        self.name = self.model or "llm"

    def _read_key(self):
        """Приоритет ключа (D38): переменная окружения → управляемый файл
        llm.key (пишется из веба/CLI) → файл из llm.api_key_file."""
        key = os.environ.get(self.cfg.get("api_key_env") or "ASDAMA_LLM_API_KEY")
        if key:
            return key.strip()
        if os.path.exists(managed_key_path()):
            return open(managed_key_path(), encoding="utf-8").read().strip()
        key_file = self.cfg.get("api_key_file")
        if key_file:
            path = os.path.join(_repo_root(), key_file)
            if os.path.exists(path):
                return open(path, encoding="utf-8").read().strip()
        return None

    def available(self):
        """Готов ли арбитр: включён, есть модель и ключ."""
        return bool(self.enabled and self.model and self.api_key)

    @property
    def anthropic_mode(self):
        """True — адрес Anthropic Messages API (напр. z.ai …/api/anthropic…):
        другой формат запроса/ответа и заголовок x-api-key вместо Bearer.
        Определяется по пути — настройка провайдера остаётся одним полем URL."""
        return "/anthropic" in self.api_url

    def _thinking_param(self):
        """Уровень рассуждений (D45, как в zcode): llm.thinking = default/low/off.
        default — параметр не шлём (поведение модели как есть); low — короткий
        бюджет; off — выключить. Замер z.ai 2026-12-18: ~10 с → 2.3 с → 1.0 с
        (thinking-модель может немного подумать даже «выключенной» — это норма)."""
        level = (self.cfg.get("thinking") or "default").lower()
        if level == "off":
            return {"type": "disabled"}
        if level == "low":
            budget = int(self.cfg.get("thinking_budget", 1024))
            return {"type": "enabled", "budget_tokens": budget}
        return None

    def ping(self):
        """«Проверить» в настройках: короткий реальный вызов без картинок —
        проверяет ключ, модель и сеть. Возвращает {ok, model?, latency_ms?, error?}."""
        if not self.available():
            return {"ok": False, "error": "арбитр выключен или ключ не задан"}
        import time
        t0 = time.time()
        if self.anthropic_mode:
            # запас по токенам: thinking-модели тратят их на рассуждения до текста
            body = {"model": self.model, "max_tokens": 512,
                    "messages": [{"role": "user", "content": "ping"}]}
            th = self._thinking_param()
            if th:
                body["thinking"] = th
            headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                       "Content-Type": "application/json"}
        else:
            body = {"model": self.model, "temperature": 0, "max_tokens": 5,
                    "messages": [{"role": "user", "content": "ping"}]}
            headers = {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"}
        try:
            r = httpx.post(self.api_url, headers=headers, json=body, timeout=self.timeout_s)
            r.raise_for_status()
            data = r.json()
            if data.get("error"):
                return {"ok": False, "error": str(data["error"])[:200]}
            if self.anthropic_mode:
                text = self._anthropic_text(data)
                if not text:
                    return {"ok": False, "error": "нет текста в ответе (Anthropic): " + str(data)[:140]}
            elif "choices" not in data:
                # ловим неверный эндпоинт: HTTP 200, но ответ не в формате /chat/completions
                return {"ok": False, "error": "ответ не в формате OpenAI (нет choices) — "
                        "нужен адрес …/chat/completions; ответ провайдера: " + str(data)[:140]}
            return {"ok": True, "model": self.model,
                    "latency_ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    @staticmethod
    def _anthropic_text(data):
        """Текст ответа Anthropic Messages: content — список блоков; текст дают
        только блоки type='text' (есть ещё thinking/инструменты)."""
        parts = []
        for b in data.get("content", []) if isinstance(data.get("content"), list) else []:
            if isinstance(b, dict) and b.get("type") == "text":
                parts.append(b.get("text") or "")
        return "".join(parts)

    def arbitrate(self, query_images, candidates):
        """query_images — до 3 байтовых фото запроса; candidates — список
        {product_id, path} (по одному «сработавшему» фото на карточку).
        Возвращает {answer: 1..n|None, confidence, reason} или None при сбое —
        вызывающий код тогда просто оставляет эмбеддинг-вердикт.
        Форматы: OpenAI /chat/completions и Anthropic Messages (auto по URL, D42)."""
        if not self.available() or not candidates or not query_images:
            return None
        n = len(candidates)
        prompt = PROMPT.format(n=n)
        if self.anthropic_mode:
            blocks = [{"type": "text", "text": prompt}]
            for img in query_images[:3]:
                b64, mt = jpeg_b64_parts(img)
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
            for i, c in enumerate(candidates, 1):
                blocks.append({"type": "text", "text": "КАНДИДАТ %d:" % i})
                b64, mt = jpeg_b64_parts(c["path"])
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}})
            body = {"model": self.model, "max_tokens": 2000,
                    "messages": [{"role": "user", "content": blocks}]}
            th = self._thinking_param()
            if th:
                body["thinking"] = th
            headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                       "Content-Type": "application/json"}
        else:
            content = [{"type": "text", "text": prompt}]
            for img in query_images[:3]:
                content.append({"type": "image_url", "image_url": {"url": jpeg_b64(img)}})
            for i, c in enumerate(candidates, 1):
                content.append({"type": "text", "text": "КАНДИДАТ %d:" % i})
                content.append({"type": "image_url", "image_url": {"url": jpeg_b64(c["path"])}})
            body = {"model": self.model, "temperature": 0, "max_tokens": 1200,
                    "messages": [{"role": "user", "content": content}]}
            headers = {"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"}
        try:
            r = httpx.post(self.api_url, headers=headers, json=body, timeout=self.timeout_s)
            r.raise_for_status()
            data = r.json()
            if data.get("error"):
                raise ValueError(str(data["error"])[:200])
            if self.anthropic_mode:
                reply = parse_reply(self._anthropic_text(data))
            else:
                msg = data["choices"][0]["message"]
                reply = parse_reply((msg.get("content") or "") + "\n" + (msg.get("reasoning") or ""))
        except Exception as e:  # сеть/таймаут/формат — фолбэк без LLM (D37)
            print("[llm] арбитраж не удался: %s" % e, flush=True)
            return None
        if not reply:
            return None
        raw = reply["raw_answer"]
        idx = None
        for i in range(1, n + 1):
            if raw == str(i) or raw in ("кандидат %d" % i, "%d" % i):
                idx = i
                break
        conf = reply["confidence"]
        if conf < self.min_confidence:
            return {"answer": None, "confidence": conf, "reason": reply["reason"],
                    "applied": "low_confidence"}
        return {"answer": idx, "confidence": conf, "reason": reply["reason"],
                "applied": "none" if idx is None else "candidate"}


class StubArbiter:
    """Детерминированная заглушка для тестов (как StubEmbedder): ответ задаётся
    в конфиге llm.stub_answer ("1".."n"|"none") и llm.stub_confidence.
    Активна только когда llm-секция явно включена — старые тесты без llm
    в конфиге продолжают работать как раньше."""

    def __init__(self, llm_cfg):
        self.cfg = llm_cfg or {}
        self.min_confidence = int(self.cfg.get("min_confidence", 60))
        self.name = "stub-llm"
        self.enabled = bool(self.cfg.get("enabled"))
        self.api_key = "stub"

    def available(self):
        return self.enabled

    def arbitrate(self, query_images, candidates):
        raw = str(self.cfg.get("stub_answer", "1")).lower()
        n = len(candidates)
        idx = None
        for i in range(1, n + 1):
            if raw == str(i):
                idx = i
                break
        conf = int(self.cfg.get("stub_confidence", 100))
        if conf < self.min_confidence:
            return {"answer": None, "confidence": conf, "reason": "stub",
                    "applied": "low_confidence"}
        return {"answer": idx, "confidence": conf, "reason": "stub",
                "applied": "none" if idx is None else "candidate"}


def get_arbiter(cfg, stub=False):
    llm_cfg = cfg.get("llm") or {}
    if stub or llm_cfg.get("stub"):
        return StubArbiter(llm_cfg)
    return LlmArbiter(llm_cfg)
