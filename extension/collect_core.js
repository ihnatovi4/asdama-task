/* collect_core.js — чистая логика сбора, без Chrome API:
 * совпадение URL, утиная проверка формы JSON, фильтр asdama, дедуп по nmID,
 * сборка экспорта, установка перехватчика fetch/XHR.
 * Один исходник для трёх потребителей: MAIN world расширения, devtools-сниппета
 * и тестов node:test (см. D9 в ../DECISIONS.md, дизайн в context/extension.md). */
(function (root) {
  'use strict';

  // Пассивный перехват только этих хостов: ответы, которые страница WB сама грузит.
  // Факт с реального дампа 2026-12-17: каталог и поиск WB грузятся со своего же
  // домена через /__internal/ (u-search/exactmatch, catalog/menu) — catalog.wb.ru
  // остаётся для старых потоков, card.wb.ru — «быстрый просмотр» (D12).
  const CAPTURE_HOSTS = /catalog\.wb\.ru|card\.wb\.ru|wildberries\.ru\/__internal\//;

  function urlToString(arg) {
    if (typeof arg === 'string') return arg;
    if (arg && typeof arg.url === 'string') return arg.url;
    return '';
  }

  function shouldCapture(url) {
    const u = urlToString(url);
    if (!u) return false;
    // Относительный URL: наши скрипты живут только на страницах WB,
    // а фронтенд вызывает fetch('/__internal/...') без хоста (факт отладки:
    // абсолютные пути в HAR резолвятся, в момент вызова — нет).
    if (u.startsWith('/')) return true;
    return CAPTURE_HOSTS.test(u);
  }

  // Устойчивая к смене версий API проверка: объект с массивом products,
  // элементы которого выглядят как товар (числовой id/nmID + строковое название).
  function looksLikeCatalogJson(json) {
    if (!json || typeof json !== 'object') return false;
    const products = json.products;
    if (!Array.isArray(products) || products.length === 0) return false;
    const probe = products.slice(0, 3);
    return probe.every((p) => {
      if (!p || typeof p !== 'object') return false;
      const hasId = typeof p.id === 'number' || typeof p.nmID === 'number';
      return hasId && typeof p.name === 'string';
    });
  }

  // Фильтр «только ASDAMA»: либо страница-источник сама тег asdama (латиницей
  // или кириллицей — реальный запрос тега: query=асдама), либо в выдаче есть
  // бренд/поставщик с этим словом (бренд на WB: «ASDAMA 3D»).
  function isAsdama(url, json) {
    const u = String(url || '').toLowerCase();
    if (u.includes('asdama') || u.includes('асдама')) return true;
    const products = json && Array.isArray(json.products) ? json.products : [];
    return products.some((p) => {
      if (!p || typeof p !== 'object') return false;
      const brand = String(p.brand || '').toLowerCase();
      const supplier = String(p.supplierName || p.supplier || '').toLowerCase();
      return brand.includes('asdama') || supplier.includes('asdama');
    });
  }

  function accepts(json, url, filterMode) {
    if (!looksLikeCatalogJson(json)) return false;
    if (filterMode === 'all') return true;
    return isAsdama(url, json);
  }

  function extractItems(json, src, ts) {
    const products = json && Array.isArray(json.products) ? json.products : [];
    const items = [];
    for (const p of products) {
      const id = typeof p.nmID === 'number' ? p.nmID : typeof p.id === 'number' ? p.id : null;
      if (id === null) continue;
      items.push({ id, raw: p, ts, src });
    }
    return items;
  }

  // Дедуп: политика «первый выигрыш». Возвращает число добавленных.
  function mergeInto(map, items) {
    let added = 0;
    for (const it of items) {
      if (!Object.prototype.hasOwnProperty.call(map, it.id)) {
        map[it.id] = it;
        added += 1;
      }
    }
    return added;
  }

  // Экспорт: сырьё как есть (raw) + удобные поля для быстрой ручной сверки.
  function buildExport(map, meta) {
    const products = Object.values(map).map((it) => ({
      id: it.id,
      name: (it.raw && it.raw.name) || null,
      brand: (it.raw && it.raw.brand) || null,
      pics: it.raw && typeof it.raw.pics === 'number' ? it.raw.pics : null,
      capturedAt: it.ts || null,
      pageUrl: it.src || null,
      raw: it.raw,
    }));
    return {
      schema: 'asdama-wb-dump',
      version: 1,
      exportedAt: new Date().toISOString(),
      source: meta.source,
      pageUrl: meta.pageUrl || null,
      filterMode: meta.filterMode,
      count: products.length,
      products,
    };
  }

  // ---------------------------------------------------------------- eval-набор
  // Сбор живых фото из отзывов (ground truth = артикул из URL карточки).
  // D40: пункт контекстного меню на фото; доставка — манифест URL, скачивает
  // наше приложение (/ingest-eval или CLI ingest-eval). Фото в base не попадают.

  // nmID из URL карточки: /catalog/<id>/detail.aspx (карточка),
  // /catalog/<id>/feedbacks (страница отзывов — факт 2026-12-18) или /product/<id>.
  // Берём число сразу после /catalog/ — сегменты тегов (/catalog/zdorove/…)
  // и поиск (/catalog/0/search.aspx) не числовые/короткие и не совпадут.
  function nmFromPageUrl(url) {
    const m = String(url || '').match(/\/catalog\/(\d{6,})(?:\/|$)|\/product\/(\d{6,})/);
    if (!m) return null;
    return Number(m[1] || m[2]);
  }

  // База адреса приёма: снести хвосты '/ingest' и '/ingest-eval' (в любом
  // порядке и сочетании — пользователь мог вставить любой из двух адресов
  // сервера или уже задвоенный хвост), вернуть базу без пути.
  // Ловушка 405 (2026-12-18): в поле вставили «…/ingest-eval», нормализатор
  // дописал «/ingest» → задвоенный путь; сносим суффиксы циклом.
  function normalizeBase(u) {
    u = String(u || '').trim().replace(/\/+$/, '');
    let prev;
    do {
      prev = u;
      u = u.replace(/\/(ingest-eval|ingest)$/, '').replace(/\/+$/, '');
    } while (u !== prev);
    return u;
  }

  // Превью → полная картинка того же фото: на CDN отзывов превью — короткий
  // суффикс имени (ms.webp ≈ 5 КБ), полная — fs.webp (факт 2026-12-18: 4.9 vs
  // 46.5 КБ на одном UUID-пути). Суффикс меняем только у известной «размерной»
  // пары букв перед расширением; уже fs/неизвестные имена — как есть.
  function fullSizeUrl(url) {
    const u = String(url || '');
    return u.replace(/\/(?:ms|sm|ls|md|xs)\.(webp|jpe?g|png)(?:[?#].*)?$/i, '/fs.$1');
  }

  // Дедуп по URL, «первый выигрыш» (как mergeInto). Возвращает число добавленных.
  function mergeEvalItems(list, items) {
    let added = 0;
    const seen = new Set(list.map((it) => it.url));
    for (const it of items || []) {
      if (!it || typeof it.url !== 'string' || !it.url || seen.has(it.url)) continue;
      if (typeof it.nm !== 'number') continue;
      seen.add(it.url);
      list.push({ url: it.url, nm: it.nm, ts: it.ts || Date.now(), page: it.page || null });
      added += 1;
    }
    return added;
  }

  // Манифест для приложения: список URL + артикулов. Файлы качает сервер/CLI.
  function buildEvalExport(list, meta) {
    return {
      schema: 'asdama-eval-manifest',
      version: 1,
      exportedAt: new Date().toISOString(),
      source: meta.source || 'extension',
      count: list.length,
      items: list.map((it) => ({ url: it.url, nm: it.nm, ts: it.ts || null, page: it.page || null })),
    };
  }

  // Ставит обёртки fetch/XHR в MAIN world. Своих запросов не делает ни одного —
  // только клонирует ответы, которые страница сама запросила.
  function installCaptureHook(sink) {
    if (typeof window === 'undefined' || typeof window.fetch !== 'function' || !window.XMLHttpRequest) return false;
    if (window.__wbCollectHooked) return false;
    window.__wbCollectHooked = true;

    const origFetch = window.fetch;
    window.fetch = function (input) {
      const url = urlToString(input);
      const promise = origFetch.apply(this, arguments);
      if (shouldCapture(url)) {
        promise
          .then((res) => {
            try {
              res.clone()
                .json()
                .then((j) => {
                  try { sink(url, j); } catch (e) {}
                })
                .catch(() => {});
            } catch (e) {}
          })
          .catch(() => {});
      }
      return promise;
    };

    const XHR = window.XMLHttpRequest;
    const origOpen = XHR.prototype.open;
    const origSend = XHR.prototype.send;
    XHR.prototype.open = function (method, url) {
      this.__wbUrl = String(url || '');
      return origOpen.apply(this, arguments);
    };
    XHR.prototype.send = function () {
      const xhr = this;
      if (shouldCapture(xhr.__wbUrl)) {
        xhr.addEventListener('load', () => {
          try {
            let j = null;
            if (xhr.responseType === 'json') j = xhr.response;
            else if (xhr.responseType === '' || xhr.responseType === 'text') j = JSON.parse(xhr.responseText);
            if (j) sink(xhr.__wbUrl, j);
          } catch (e) {}
        });
      }
      return origSend.apply(this, arguments);
    };
    return true;
  }

  const api = {
    urlToString,
    shouldCapture,
    looksLikeCatalogJson,
    isAsdama,
    accepts,
    extractItems,
    mergeInto,
    buildExport,
    installCaptureHook,
    nmFromPageUrl,
    fullSizeUrl,
    normalizeBase,
    mergeEvalItems,
    buildEvalExport,
  };
  root.WBCollect = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
