"""Веб-интерфейс (FastAPI): одна страница, светлый минимализм (D4).

Базовый функционал (context/web-ui.md): поиск, вердикт + уверенность, карточки
с оригиналом и подготовленным фото (D7), счётчики базы, спиннер.
Плюс /ingest — адрес приёма дампа расширения (D11/D19).
Полный функционал (настройки на лету, SSE-стадии, вкладка индексации) — этап 5.
"""
import json
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .config import load_config
from .service import SearchService

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def create_app(cfg=None, service=None):
    cfg = cfg or load_config()
    svc = service or SearchService(cfg)
    data_dir = svc.data_dir
    raw_dir = os.path.join(data_dir, "raw")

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

    @app.post("/api/search")
    def search(file: UploadFile = File(...)):
        if not svc.ready():
            raise HTTPException(503, "Индекс не построен — запустите «python -m app index» или вкладку «Индексация»")
        data = file.file.read()
        if not data:
            raise HTTPException(400, "Пустой файл")
        res = svc.search_bytes(data)
        for it in res["items"]:
            # «подготовленное» фото карточки вычисляем на лету для 1–3 результатов (D7)
            it["prepared_card_uri"] = svc.product_prepared_uri(it["product_id"], it["matched_photo_i"])
            it["photo_url"] = "/" + it["file"] if it.get("file") else None
        return res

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

    # статика (css/js) — после маршрутов, чтобы не перекрыть API
    from fastapi.staticfiles import StaticFiles as _StaticFiles

    app.mount("/", _StaticFiles(directory=STATIC_DIR, html=True), name="static")

    return app


def run(cfg=None, stub=False):
    import uvicorn

    cfg = cfg or load_config()
    host = cfg.get("server", {}).get("host", "127.0.0.1")
    port = int(cfg.get("server", {}).get("port", 8765))
    app = create_app(cfg, SearchService(cfg, stub=stub))
    print("Веб-интерфейс:            http://%s:%d/" % (host, port))
    print("Адрес приёма расширения:  http://%s:%d/ingest  (вставьте в popup расширения)" % (host, port))
    uvicorn.run(app, host=host, port=port, log_level="warning")
