# environment.md — окружение

## Машина разработки (она же целевая для демо)
- Intel x86_64, macOS 14.8.9.
- **brew НЕ установлен** — все инструкции, скрипты и README без brew (решение D5 в `../DECISIONS.md`).
- Системный `python3` = 3.9.6 (Command Line Tools), pip 21.2.4 (старый: современных опций вроде `--dry-run` нет).
- `git` 2.39.5 есть.
- **node v24.22.1 + npm установлены** (`/Users/macbook/tools/bin/node`) — тесты расширения на встроенном `node:test`.
- Браузеры: **Opera 141** (единственный Chromium в системе, целевой для расширения), Safari, Firefox. Chrome не установлен.

## Сеть (проверено 2026-12-17)
- PyPI: 200, GitHub: 200, huggingface.co: 200.
- Старые CDN-хосты HF (`cdn-lfs*.huggingface.co`) не резолвятся — **не мешает**: веса моделей качаются через Xet (`us.aws.cdn.hf.co`), проверено range-запросом к `model.safetensors` Marqo-B (206). Fallback: `hf-mirror.com` (200).
- В репо `Marqo/marqo-ecommerce-embeddings-B` ONNX-весов НЕТ — только safetensors/open_clip (см. D20 в `../DECISIONS.md`).

## Инструменты агента (для этого проекта)
- Скиллы: **portman** (порты для dev-сервера, D19), **browser-use:control-browser / web-gui-tester** (автоматическая GUI-проверка веб-интерфейса до демо), context-audit.
- Bash/curl — проверки CDN WB; pytest (в venv) + `node:test` — тесты; Playwright — опционально в venv (экспериментальный канал сбора, не ставить до надобности).

## Python на машине (обновлено 2026-12-17, поздняя ночь)
- **Рабочий Python 3.12.16 установлен через uv** (`~/.local/bin/uv`, standalone-сборка cpython-3.12.16-macos-x86_64, sudo не нужен); проектный venv — `.venv/` в корне (python 3.12.16 + requirements + torch==2.2.2 + open_clip-torch 3.3.0 + numpy 1.26.4 — **numpy обязательно <2**, torch 2.2.2 собран под NumPy 1.x).
- Старый dev-venv на 3.9 — `work/devvenv` (осуждается; оставлен до полной проверки .venv).
- Скачан и проверен (MD5) установщик `python-3.12.10-macos11.pkg` (`work/python312/`) — системная установка одной командой по желанию пользователя: `sudo installer -pkg ... -target /` (pkgutil-извлечение без sudo не взлетело: у фреймворка захардкоженный путь `/Library/Frameworks`, а `/Library/Frameworks` — только root).

## Wildberries (наблюдения от 2026-12-17)
- Прямой curl страницы каталога `wildberries.ru/catalog/zdorove/ozdorovlenie/tags/asdama`: **HTTP 498** (антибот).
- Search API (`search.wb.ru/exactmatch/...`): пустой ответ «голым» запросом, **403 с браузерным UA** из Python.
- **Реальные эндпоинты каталога (факт HAR-дампа от 2026-12-17)**: страница WB грузит товары со **своего же домена** через `www.wildberries.ru/__internal/u-search/exactmatch/ru/common/v18/search` (товары в корневом `products`, у каждого `id/brand/name/pics/entity`; запрос тега — `query=асдама`, **кириллицей**) и `__internal/catalog/menu/v12/api` (дерево категорий, узлы имеют числовой id+name — не товары!). `catalog.wb.ru` в трафике не появился вовсе. Следствия: перехват расширения обязан включать `wildberries.ru/__internal/` (сделано в collect_core.js); `build_db.py` бракует узлы меню по отсутствию brand/pics/entity (`_looks_like_product`).
- `card.wb.ru` из Python с браузерным UA: **403** — полные JSON карточек только пассивно через расширение («быстрый просмотр», D12).
- **Фото-CDN ПРОВЕРЕН — открыт, без антибота** (200 из curl без заголовков):
  - Формула: `vol = nmID // 100000`, `part = nmID // 1000` (подтверждена на живых товарах ASDAMA + форум WB API dev.wildberries.ru).
  - Хосты: `basket-{NN}.wbbasket.ru` живы (NN до ~60, примеры 43/58); рабочий путь через прокси-кластер `mns-basket-cdn-{02..06}.geobasket.net`: любой cdn-хост с redirect-переходом **всегда** доводит до правильного basket-хоста (проверено `-L`, один запрос решает vol→basket).
  - Адрес: `https://mns-basket-cdn-02.geobasket.net/vol{V}/part{P}/{nm}/images/big/{i}.webp?picsUpdate=0` + follow redirects.
  - Размеры (прямо 200): `big` = 900×1200 (исходник для индексации), `c516x688` (карточка в UI), `c246x328` (миниатюры); прочие каталоги 307.
  - **Внимание: на отсутствующее фото CDN отвечает 200 с картинкой-заглушкой** (мелкая, замечены 600×510 и 360×480, байты меняются между запросами), а не 404. Пробинг i=1..N проверяет габариты WebP: «мелкая» (макс. сторона < 700) = фото нет. Реализовано в `app/build_db.py::is_placeholder`.
  - Старый `basket-range.json` (`static-basket-01.wbbasket.ru/vol0/data/...`) — **404, мёртв**; маппинг vol→basket не нужен при follow-redirects.
- Реальные nmID ASDAMA для тестов: 1215798991, 2273134916, 1177174245, 971962951, 1241382877, 2226335350, 431769723.

## Кэши весов моделей (D48, 2026-12-18)
- Все веса — внутри репо в `work/models/` (вне git): `huggingface/hub` + `huggingface/xet` (1.2 ГБ, перенесены из `~/.cache/huggingface`; Marqo-B, DINOv2 vits14/base, SigLIP), `u2net/` (rembg — скачается при первом включении удаления фона), `open_clip/` (не-HF веса по тегу, напр. ViT-B-32).
- Пути задаёт `app/model_cache.py` (env: `HF_HUB_CACHE`, `HF_XET_CACHE`, `U2NET_HOME` через `setdefault`; open_clip — `cache_dir`-параметр); пользовательские env не переопределяются.
- В `~/.cache` из проектного осталось только: `uv` (общий кэш пакетов uv, используется и другими проектами — не переносили). Служебный `.agent_harnesses.json` в `~/.cache/huggingface` — ZCode, не наш.
- ~~Нюанс: `HF_HUB_OFFLINE=1` с этим кэшем не работает~~ — опровергнуто живым прогоном (D49): офлайн работает, см. ниже.
- Предупреждения при каждом запуске (D49, 2026-12-18): `open_clip-torch 3.3.0` тянет transformers 5.x как обязательную зависимость, та требует torch ≥ 2.6 (на Intel Mac потолок 2.2.2 — D27; transformers в рантайме не используется) — шум гасится `TRANSFORMERS_VERBOSITY=error` из `app/model_cache.py`. Повторные запуски — офлайн из кэша: `set_hf_offline_if_cached` ставит `HF_HUB_OFFLINE=1` при закэшированном снапшоте (до импорта open_clip/timm); форсировать онлайн — `HF_HUB_OFFLINE=0`.

## Внешний репозиторий GitHub (2026-12-18)
- Remote: `git@github.com:ihnatovi4/asdama-task.git` (private). Вся история запушена (86 коммитов, голова = актуальный `main`).
- Пуш — через выделенный ключ `~/.ssh/github_ed25519` (`Host github.com` в `~/.ssh/config`, IdentitiesOnly). Ключ добавлен как **deploy-ключ репо asdama-task с write-доступом** (приветствие `Hi ihnatovi4/asdama-task!`) — другие репо он не пушит; личный `id_ed25519` занят deploy-ключом репо `debug`.

## Проверка «чистой машины»
- README прогонять на свежем venv перед сдачей (правило в `../AGENTS.md`, раздел «Качество»).
