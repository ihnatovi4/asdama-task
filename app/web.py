"""Веб-интерфейс (FastAPI): одна страница, светлый минимализм (D4).

Функционал (context/web-ui.md): поиск с SSE-стадиями, вердикт + уверенность,
карточки с оригиналом и подготовленным фото (D7), счётчики базы, настройки
порогов на лету (+ сохранение в config.yaml), вкладка индексации с прогрессом
и отчётом фильтра мусора, /ingest — адрес приёма дампа расширения (D11/D19).
"""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager

import yaml
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import DEFAULT_CONFIG_PATH, load_config
from .service import SearchService

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def create_app(cfg=None, service=None, config_path=None, base_cmd=None):
    cfg = cfg or load_config()
    svc = service or SearchService(cfg)
    data_dir = svc.data_dir
    raw_dir = os.path.join(data_dir, "raw")
    config_path = config_path or DEFAULT_CONFIG_PATH

    @asynccontextmanager
    async def lifespan(app):
        # прогрев: модель и индекс грузятся при старте, чтобы первый запрос не висел
        try:
            svc.load_index()
        except Exception:
            pass  # индекса ещё нет — UI покажет подсказку
        yield

    app = FastAPI(title="ASDAMA search", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    photos_dir = os.path.join(data_dir, "photos")
    if os.path.isdir(photos_dir):
        app.mount("/photos", StaticFiles(directory=photos_dir), name="photos")

    @app.get("/", response_class=HTMLResponse)
    def index_page():
        with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
            return HTMLResponse(f.read())

    @app.get("/api/stats")
    def stats():
        return svc.stats()

    @app.get("/api/products")
    def products(q: str = ""):
        """Список товаров каталога для вкладки «Товары»: фильтр по названию
        И артикулу одним запросом (подстрока, без учёта регистра)."""
        catalog_products = svc.catalog["products"] if svc.catalog else []
        ql = (q or "").strip().lower()
        items = []
        for p in catalog_products:
            if ql and ql not in p["name"].lower() and ql not in str(p["id"]):
                continue
            photos = p.get("photos", [])
            items.append({
                "id": p["id"],
                "name": p["name"],
                "brand": p.get("brand"),
                "wb_url": p.get("wb_url"),
                "photos_count": len(photos),
                "thumb": "/" + photos[0]["file"] if photos else None,
            })
        return {"total": len(items), "total_all": len(catalog_products), "products": items[:300]}

    @app.post("/api/search")
    def search(file: UploadFile = File(...), decorate: bool = True):
        """decorate=0 (D53) — CLI-путь: без data-URI карточек (каждый — полный
        конвейер с rembg на лету), которые CLI всё равно не показывает."""
        if not svc.ready():
            raise HTTPException(503, "Индекс не построен — запустите «python -m app index» или вкладку «Индексация»")
        data = file.file.read()
        if not data:
            raise HTTPException(400, "Пустой файл")
        res = svc.search_bytes(data)
        if decorate:
            res = _decorate_result(res, svc)
        return res

    @app.post("/api/search-multi")
    def search_multi(files: list[UploadFile] = File(...), decorate: bool = True):
        """Мульти-запрос: несколько фото одного объекта → объединение улик
        (скор товара = max по всем парам «фото запроса × фото карточки»)."""
        if not svc.ready():
            raise HTTPException(503, "Индекс не построен — запустите «python -m app index» или вкладку «База данных»")
        datas = [f.file.read() for f in files[:4]]
        datas = [d for d in datas if d]
        if not datas:
            raise HTTPException(400, "Пустые файлы")
        res = svc.search_multi_bytes(datas)
        if decorate:
            res = _decorate_result(res, svc)
        return res

    @app.post("/api/search-stream")
    def search_stream(file: UploadFile = File(...)):
        """SSE-стрим стадий конвейера (web-ui п.4): приём → предобработка →
        эмбеддинг → сравнение → решение → результат. Сравнение честное:
        один проход по N товарам с таймингом."""
        if not svc.ready():
            raise HTTPException(503, "Индекс не построен — запустите «python -m app index» или вкладку «Индексация»")
        data = file.file.read()
        if not data:
            raise HTTPException(400, "Пустой файл")

        def sse():
            for ev in svc.search_stream(data):
                if ev["type"] == "result":
                    ev["result"] = _decorate_result(ev["result"], svc)
                yield "data: %s\n\n" % json.dumps(ev, ensure_ascii=False)
            yield "data: %s\n\n" % json.dumps({"type": "done"})

        return StreamingResponse(sse(), media_type="text/event-stream")

    # ---------- настройки на лету (web-ui п.2) ----------

    @app.get("/api/config")
    def get_config():
        # ключ наружу не отдаём никогда — только маска (D38)
        from .llm import LlmArbiter, mask_key, managed_key_path
        arb = LlmArbiter(svc.cfg.get("llm") or {})
        return {
            "decision": svc.cfg.get("decision"),
            "preprocess": svc.cfg.get("preprocess"),
            "model": (svc.meta or {}).get("model") or svc.cfg.get("model", {}).get("name"),
            "stale": svc.stale() if svc.meta else False,
            "llm": {
                **(svc.cfg.get("llm") or {}),
                "api_key_masked": mask_key(arb.api_key),
                "api_key_set": bool(arb.api_key),
                "api_key_source": ("env" if arb.api_key and os.environ.get(
                    (svc.cfg.get("llm") or {}).get("api_key_env") or "ASDAMA_LLM_API_KEY")
                    else ("file: llm.key" if os.path.exists(managed_key_path())
                          else ("file: " + str((svc.cfg.get("llm") or {}).get("api_key_file"))
                                if (svc.cfg.get("llm") or {}).get("api_key_file") else "—"))),
                "available": arb.available(),
            },
        }

    @app.post("/api/fetch-image")
    def fetch_image(body: dict):
        """Фото по ссылке (например, фото покупателя из отзыва WB) → base64.
        Скачивает сервер: у CDN нет CORS-заголовков, из браузера не вытащить.
        Ограничения — в app/fetch_image.py (общий код с /ingest-eval, D40)."""
        import base64 as _b64
        import hashlib as _hashlib

        from . import fetch_image as _fi

        url = str((body or {}).get("url") or "").strip()
        if not url:
            raise HTTPException(400, "пустой url")
        try:
            data, ctype, ext = _fi.download_image(url)
        except _fi.DownloadError as e:
            raise HTTPException(502, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        fname = "url-%s%s" % (_hashlib.sha256(data).hexdigest()[:12], ext)
        return {"ok": True, "filename": fname,
                "data_uri": "data:%s;base64,%s" % (ctype, _b64.b64encode(data).decode("ascii"))}

    @app.post("/api/llm/check")
    def llm_check():
        """Кнопка «Проверить» в настройках: короткий реальный вызов провайдера."""
        from .llm import LlmArbiter
        return LlmArbiter(svc.cfg.get("llm") or {}).ping()

    @app.post("/api/base/clear")
    def clear_base():
        """«Очистить базу данных»: catalog.json + фото + индекс + кэш эмбеддингов.
        Дампы расширения в data/raw/ не трогаем — базу можно собрать заново.
        Во время сборки/индексации запрещено."""
        if base_state["running"] or index_state["running"]:
            raise HTTPException(409, "идёт сборка базы или индексация — дождитесь завершения")
        import shutil
        removed = []
        for name in ("photos", "index", "cache"):
            p = os.path.join(data_dir, name)
            if os.path.isdir(p):
                shutil.rmtree(p)
                removed.append(name)
        catalog_file = os.path.join(data_dir, "catalog.json")
        if os.path.exists(catalog_file):
            os.remove(catalog_file)
            removed.append("catalog.json")
        svc.reset()
        with base_lock:
            base_state.update({"running": False, "log": [], "startedAt": None,
                               "finishedAt": None, "error": None, "index_started": False})
        return {"ok": True, "removed": removed}

    @app.post("/api/config")
    def set_config(body: dict):
        """Применяет настройки на лету: пороги — сразу, без переиндексации;
        предобработка — с предупреждением (индекс становится устаревшим, D3)."""
        changed = []
        decision = body.get("decision") or {}
        for key in ("t_exact", "t_match", "margin", "variant_gap", "suspicious_floor"):
            if key in decision:
                try:
                    svc.cfg.setdefault("decision", {})[key] = float(decision[key])
                    changed.append("decision.%s" % key)
                except (TypeError, ValueError):
                    raise HTTPException(400, "%s должно быть числом" % key)
        if "top_k" in decision:
            try:
                svc.cfg.setdefault("decision", {})["top_k"] = max(1, min(3, int(decision["top_k"])))
                changed.append("decision.top_k")
            except (TypeError, ValueError):
                raise HTTPException(400, "top_k должно быть целым числом")
        llm = body.get("llm") or {}
        # ключ — особый случай: в cfg и config.yaml не попадает никогда,
        # пишется в управляемый файл llm.key (вне git); замаскированное
        # значение обратно присылать бессмысленно — игнорируем
        raw_key = str(llm.get("api_key") or "").strip()
        if raw_key and "•" not in raw_key and "*" not in raw_key:
            from .llm import save_managed_key
            save_managed_key(raw_key)
            changed.append("llm.api_key")
        for key in ("enabled",):
            if key in llm:
                svc.cfg.setdefault("llm", {})[key] = bool(llm[key])
                changed.append("llm.%s" % key)
        for key in ("model", "api_url", "api_key_env", "api_key_file"):
            if key in llm:
                svc.cfg.setdefault("llm", {})[key] = str(llm[key])
                changed.append("llm.%s" % key)
        if "thinking" in llm:  # уровень рассуждений (D45) — раньше не сохранялся
            val = str(llm["thinking"] or "default")
            if val not in ("default", "low", "off"):
                raise HTTPException(400, "thinking: допустимо default, low, off")
            svc.cfg.setdefault("llm", {})["thinking"] = val
            changed.append("llm.thinking")
        for key in ("min_confidence", "timeout_s"):
            if key in llm:
                try:
                    svc.cfg.setdefault("llm", {})[key] = int(llm[key])
                    changed.append("llm.%s" % key)
                except (TypeError, ValueError):
                    raise HTTPException(400, "%s должно быть целым числом" % key)
        preprocess = body.get("preprocess") or {}
        for key in ("input_size", "rembg", "rembg_model"):
            if key in preprocess:
                val = preprocess[key]
                if key == "input_size":
                    val = max(64, min(512, int(val)))
                elif key == "rembg":
                    val = bool(val)
                svc.cfg.setdefault("preprocess", {})[key] = val
                changed.append("preprocess.%s" % key)
        return {"ok": True, "changed": changed, "stale": svc.stale() if svc.meta else False}

    @app.post("/api/config/save")
    def save_config():
        """Персистентность «Применить»: decision/preprocess/model/llm — в
        config.yaml (server/collect не трогаем: порт из окружения в файл не
        попадает). Вызывается автоматически кнопками «Применить и сохранить»."""
        current = {}
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                current = yaml.safe_load(f) or {}
        for section in ("decision", "preprocess", "model", "llm"):
            if svc.cfg.get(section):
                current[section] = svc.cfg[section]
        with open(config_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(current, f, allow_unicode=True, sort_keys=False)
        return {"ok": True, "saved": config_path}

    # ---------- индексация и сбор базы (web-ui п.6) ----------

    index_state = {
        "running": False, "done": 0, "total": 0, "label": "",
        "eta_sec": None, "startedAt": None, "finishedAt": None,
        "error": None, "report": None,
    }
    index_lock = threading.Lock()

    # сбор базы = subprocess обёртки scripts/build_db.py (код в app/build_db.py,
    # та же логика, что `python -m app build-db`); переопределяется в тестах (base_cmd)
    if base_cmd is None:
        base_cmd = [
            sys.executable,
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "build_db.py"),
            "--out", os.path.join(data_dir, "catalog.json"),
            "--photos-dir", os.path.join(data_dir, "photos"),
            "--workers", str(int(cfg.get("collect", {}).get("workers", 8))),
        ]

    base_state = {
        "running": False, "log": [], "startedAt": None, "finishedAt": None,
        "error": None, "auto_reindex": True, "index_started": False,
    }
    base_lock = threading.Lock()

    def _start_index_job():
        with index_lock:
            if index_state["running"]:
                return {"ok": False, "error": "индексация уже выполняется"}
            index_state.update({
                "running": True, "done": 0, "total": 0, "label": "старт…",
                "eta_sec": None, "startedAt": time.time(), "finishedAt": None,
                "error": None, "report": None,
            })
        threading.Thread(target=_index_worker, daemon=True).start()
        return {"ok": True}

    def _index_progress(done, total, label):
        with index_lock:
            index_state["done"] = done
            index_state["total"] = total
            index_state["label"] = label
            elapsed = time.time() - (index_state["startedAt"] or time.time())
            index_state["eta_sec"] = round((elapsed / done) * (total - done)) if done else None

    def _index_worker():
        try:
            meta = svc.build_index(progress=_index_progress)
            with index_lock:
                index_state["report"] = meta.get("garbage", {})
        except Exception as e:  # сообщение уйдёт в UI
            with index_lock:
                index_state["error"] = str(e)
        finally:
            with index_lock:
                index_state["running"] = False
                index_state["finishedAt"] = time.time()

    def _base_worker(auto_reindex):
        try:
            proc = subprocess.Popen(
                base_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1)
            for line in proc.stdout:
                line = line.rstrip("\n")
                with base_lock:
                    base_state["log"].append(line)
                    base_state["log"] = base_state["log"][-60:]
                    m = re.search(r"фото: (\d+)/(\d+)", line)
                    if m:
                        base_state["done"], base_state["total"] = int(m.group(1)), int(m.group(2))
            rc = proc.wait()
            with base_lock:
                base_state["error"] = None if rc == 0 else "build_db завершился с кодом %d (см. лог)" % rc
        except Exception as e:
            with base_lock:
                base_state["error"] = str(e)
        finally:
            with base_lock:
                base_state["running"] = False
                base_state["finishedAt"] = time.time()
        if not base_state["error"] and auto_reindex:
            with base_lock:
                base_state["index_started"] = True
            _start_index_job()

    @app.post("/api/base/start")
    def base_start():
        with base_lock:
            if base_state["running"] or index_state["running"]:
                return {"ok": False, "error": "сборка уже выполняется"}
            base_state.update({
                "running": True, "log": ["запуск: " + " ".join(base_cmd)],
                "startedAt": time.time(), "finishedAt": None,
                "error": None, "auto_reindex": True, "index_started": False,
                "done": 0, "total": 0,
            })
        threading.Thread(target=_base_worker, daemon=True, args=(True,)).start()
        return {"ok": True}

    @app.get("/api/base/status")
    def base_status():
        with base_lock:
            st = dict(base_state)
        with index_lock:
            st["index_running"] = index_state["running"]
        return st

    @app.post("/api/index/start")
    def index_start():
        return _start_index_job()

    @app.get("/api/index/status")
    def index_status():
        with index_lock:
            st = dict(index_state)
        # отчёт фильтра мусора: свежий из этой сессии либо сохранённый в index.json
        st["report"] = st.get("report") or (svc.meta.get("garbage") if svc.meta else None)
        st["stats"] = svc.stats()
        st["stale"] = svc.stale() if svc.meta else False
        return st

    @app.post("/ingest")
    async def ingest(request: Request):
        """Приём дампа от расширения (POST из service worker) — D11."""
        try:
            dump = await request.json()
        except Exception:
            raise HTTPException(400, "Ожидался JSON")
        if not isinstance(dump, dict) or dump.get("schema") != "asdama-wb-dump":
            raise HTTPException(400, "Неизвестная схема дампа (ожидалась asdama-wb-dump)")
        products = dump.get("products")
        if not isinstance(products, list) or not products:
            raise HTTPException(400, "В дампе нет товаров")
        os.makedirs(raw_dir, exist_ok=True)
        name = "ingest-%s.json" % time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(raw_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dump, f, ensure_ascii=False, indent=2)
        ids = {p.get("id") for p in products}
        return {"ok": True, "saved": len(ids), "file": name}

    @app.post("/ingest-eval")
    async def ingest_eval(request: Request):
        """Приём eval-манифеста расширения (D40): список {url, nm} → скачивание
        полных картинок в eval/photos/<артикул>-<N>. Фото «не из базы» для
        оценки качества; в базу и индекс не попадают (D6)."""
        from . import eval_ingest

        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(400, "Ожидался JSON")
        try:
            summary = eval_ingest.ingest_manifest(payload, log=lambda m: None)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, **summary}

    # статика (css/js) — после маршрутов, чтобы не перекрыть API
    from fastapi.staticfiles import StaticFiles as _StaticFiles

    app.mount("/", _StaticFiles(directory=STATIC_DIR, html=True), name="static")

    return app


def _decorate_result(res, svc):
    """Карточки результата: ссылка на оригинал + подготовленное фото (D7)."""
    for it in res.get("items", []):
        it["prepared_card_uri"] = svc.product_prepared_uri(it["product_id"], it["matched_photo_i"])
        it["photo_url"] = "/" + it["file"] if it.get("file") else None
    return res


# ---------- жизненный цикл экземпляров (serve/stop, D52) ----------

_PS_SERVE_RE = re.compile(r"(?:^|[\s/])python[0-9.]*\s+-m\s+app\s+serve(?:\s|$)")


def _alive(pid):
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "pid="],
                             capture_output=True, text=True)
    except OSError:
        return False
    return bool(out.stdout.strip())


def _children_of(pids):
    """Живые дочерние процессы (напр. build_db при сборке базы) — без них
    остановленный serve оставил бы осиротевшую сборку."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid="],
                         capture_output=True, text=True).stdout
    kids = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit() and int(parts[1]) in pids:
            kids.append(int(parts[0]))
    return kids


def find_instances(exclude_pid=None):
    """Запущенные экземпляры веб-сервера: [(pid, порт или None)].

    Процессы ищутся по cmdline «python -m app serve» (ps); порт — фактический
    слушающий сокет (lsof), None — если ещё не открылся (прогрев). Свой процесс
    исключается всегда (у самой команды serve cmdline совпадает с шаблоном)."""
    pids = []
    out = subprocess.run(["ps", "-axo", "pid=,command="],
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        line = line.strip()
        pid, _, cmd = line.partition(" ")
        if not pid.isdigit() or int(pid) in (exclude_pid, os.getpid()):
            continue
        if _PS_SERVE_RE.search(cmd):
            pids.append(int(pid))
    instances = []
    for pid in pids:
        port = None
        lsof = subprocess.run(
            ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-a", "-p", str(pid)],
            capture_output=True, text=True).stdout
        m = re.search(r":(\d+)\s+\(LISTEN\)", lsof)
        if m:
            port = int(m.group(1))
        instances.append((pid, port))
    return instances


def stop_instances(timeout=5.0):
    """Остановить все экземпляры вместе с их дочерними процессами: SIGTERM
    (uvicorn и build_db завершаются корректно), кто не вышел за timeout —
    SIGKILL. Возвращает остановленные serve-экземпляры [(pid, порт или None)]
    — те же кортежи, что find_instances()."""
    victims = find_instances()
    if not victims:
        return []
    pids = [pid for pid, _port in victims] + _children_of({pid for pid, _port in victims})
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline and any(_alive(pid) for pid in pids):
        time.sleep(0.2)
    for pid in pids:
        if _alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    return victims


def run(cfg=None, stub=False):
    import uvicorn

    cfg = cfg or load_config()
    host = cfg.get("server", {}).get("host", "127.0.0.1")
    port = int(cfg.get("server", {}).get("port", 8765))
    app = create_app(cfg, SearchService(cfg, stub=stub))
    print("Веб-интерфейс: http://%s:%d/" % (host, port))
    uvicorn.run(app, host=host, port=port, log_level="warning")
