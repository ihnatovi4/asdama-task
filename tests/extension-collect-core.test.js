/* Тесты чистой логики сбора (collect_core.js) — node:test, без npm (D9). */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const WBCollect = require('../extension/collect_core.js');

const product = (id, name = 'Игрушка', extra = {}) => ({ id, name, brand: 'ASDAMA 3D', ...extra });

test('shouldCapture: catalog.wb.ru, card.wb.ru, __internal и ОТНОСИТЕЛЬНЫЕ url', () => {
  assert.equal(WBCollect.shouldCapture('https://catalog.wb.ru/catalog/zdorove/v2/tags/asdama?appType=1'), true);
  assert.equal(WBCollect.shouldCapture('https://card.wb.ru/cards/v2/detail?nm=1215798991'), true);
  // факт с HAR-дампа 2026-12-17: поиск/каталог грузятся с домена страницы
  assert.equal(WBCollect.shouldCapture('https://www.wildberries.ru/__internal/u-search/exactmatch/ru/common/v18/search?query=асдама'), true);
  assert.equal(WBCollect.shouldCapture('https://www.wildberries.ru/__internal/catalog/menu/v12/api?id=131289'), true);
  // факт отладки 2026-12-18: страница вызывает fetch('/__internal/...') БЕЗ хоста —
  // наши скрипты живут только на WB, относительный путь это тот же origin
  assert.equal(WBCollect.shouldCapture('/__internal/u-search/exactmatch/ru/common/v18/search?query=асдама'), true);
  assert.equal(WBCollect.shouldCapture('//www.wildberries.ru/__internal/x'), true);
  assert.equal(WBCollect.shouldCapture('https://search.wb.ru/exactmatch/ru/common/v5/search?query=x'), false);
  assert.equal(WBCollect.shouldCapture('https://mns-basket-cdn-02.geobasket.net/vol12157/x/1.webp'), false);
  assert.equal(WBCollect.shouldCapture('https://a.wb.ru/metrics?x=1'), false);
  assert.equal(WBCollect.shouldCapture(''), false);
  assert.equal(WBCollect.shouldCapture(null), false);
});

test('shouldCapture принимает Request-объект с полем url', () => {
  assert.equal(WBCollect.shouldCapture({ url: 'https://catalog.wb.ru/v2?x=1' }), true);
  assert.equal(WBCollect.urlToString('https://a.b/c'), 'https://a.b/c');
  assert.equal(WBCollect.urlToString({ url: 'https://catalog.wb.ru/x' }), 'https://catalog.wb.ru/x');
  assert.equal(WBCollect.urlToString(undefined), '');
});

test('looksLikeCatalogJson: утиная проверка формы', () => {
  const good = { products: [product(1), product(2), product(3)] };
  assert.equal(WBCollect.looksLikeCatalogJson(good), true);
  assert.equal(WBCollect.looksLikeCatalogJson({ products: [] }), false);
  assert.equal(WBCollect.looksLikeCatalogJson({ products: [{ id: 'str', name: 'x' }] }), false);
  assert.equal(WBCollect.looksLikeCatalogJson({ products: [{ id: 1 }] }), false); // нет name
  assert.equal(WBCollect.looksLikeCatalogJson({ data: [] }), false);
  assert.equal(WBCollect.looksLikeCatalogJson(null), false);
  assert.equal(WBCollect.looksLikeCatalogJson('string'), false);
  // nmID вместо id тоже валиден
  assert.equal(WBCollect.looksLikeCatalogJson({ products: [{ nmID: 5, name: 'y' }] }), true);
});

test('isAsdama: URL с тегом (латиница/кириллица) или бренд/поставщик', () => {
  const foreign = { products: [product(1, 'x', { brand: 'ДругойБренд' })] };
  const asdamaBrand = { products: [product(1, 'x', { brand: 'ASDAMA 3D' })] };
  const asdamaSupplier = { products: [product(1, 'x', { brand: 'Zzz', supplierName: 'ASDAMA shop' })] };
  assert.equal(WBCollect.isAsdama('https://catalog.wb.ru/.../tags/asdama?x=1', foreign), true);
  // реальный запрос тега: query=асдама (кириллицей), латиницы в URL нет
  assert.equal(WBCollect.isAsdama('https://www.wildberries.ru/__internal/u-search/v18/search?query=%D0%B0%D1%81%D0%B4%D0%B0%D0%BC%D0%B0&x=1', foreign), false);
  assert.equal(WBCollect.isAsdama('https://www.wildberries.ru/__internal/u-search/v18/search?query=асдама&x=1', foreign), true);
  assert.equal(WBCollect.isAsdama('https://catalog.wb.ru/v2?x=1', asdamaBrand), true);
  assert.equal(WBCollect.isAsdama('https://catalog.wb.ru/v2?x=1', asdamaSupplier), true);
  assert.equal(WBCollect.isAsdama('https://catalog.wb.ru/v2?x=1', foreign), false);
});

test('accepts: фильтр режимов asdama/all', () => {
  const foreign = { products: [product(1, 'x', { brand: 'Другой' })] };
  const asdama = { products: [product(1)] };
  assert.equal(WBCollect.accepts(asdama, 'https://catalog.wb.ru/x', 'asdama'), true);
  assert.equal(WBCollect.accepts(foreign, 'https://catalog.wb.ru/x', 'asdama'), false);
  assert.equal(WBCollect.accepts(foreign, 'https://catalog.wb.ru/x', 'all'), true);
  assert.equal(WBCollect.accepts(null, 'https://catalog.wb.ru/x', 'all'), false); // не каталог
});

test('extractItems: nmID приоритетнее id, мусор отбрасывается', () => {
  const json = {
    products: [
      { id: 11, nmID: 1215798991, name: 'a' },
      { id: 12, name: 'b' },
      { nmID: 13, name: 'c' },
      { name: 'no id' },
      { id: 'string', name: 'd' },
    ],
  };
  const items = WBCollect.extractItems(json, 'https://www.wildberries.ru/...', 12345);
  assert.deepEqual(items.map((i) => i.id), [1215798991, 12, 13]);
  assert.equal(items[0].ts, 12345);
  assert.equal(items[0].src, 'https://www.wildberries.ru/...');
  assert.equal(items[0].raw.name, 'a');
});

test('mergeInto: дедуп по id, «первый выигрыш»', () => {
  const map = {};
  const first = WBCollect.mergeInto(map, [{ id: 1, raw: { name: 'first' } }, { id: 2, raw: { name: 'two' } }]);
  const second = WBCollect.mergeInto(map, [{ id: 2, raw: { name: 'dup' } }, { id: 3, raw: { name: 'three' } }]);
  assert.equal(first, 2);
  assert.equal(second, 1); // только id=3 новый
  assert.equal(map[2].raw.name, 'two'); // дубль не перезаписал (первый выигрыш)
  assert.equal(Object.keys(map).length, 3);
});

test('buildExport: форма дампа и удобные поля', () => {
  const map = {};
  WBCollect.mergeInto(map, [{ id: 1215798991, ts: 1700000000000, src: 'https://www.wildberries.ru/catalog/...', raw: product(1215798991, 'Doors дорс roblox', { pics: 5 }) }]);
  const exp = WBCollect.buildExport(map, { source: 'test', pageUrl: 'https://www.wildberries.ru/x', filterMode: 'asdama' });
  assert.equal(exp.schema, 'asdama-wb-dump');
  assert.equal(exp.version, 1);
  assert.equal(exp.source, 'test');
  assert.equal(exp.filterMode, 'asdama');
  assert.equal(exp.count, 1);
  assert.equal(exp.products[0].id, 1215798991);
  assert.equal(exp.products[0].name, 'Doors дорс roblox');
  assert.equal(exp.products[0].brand, 'ASDAMA 3D');
  assert.equal(exp.products[0].pics, 5);
  assert.equal(typeof exp.exportedAt, 'string');
  assert.ok(!isNaN(Date.parse(exp.exportedAt)));
  // raw сохранён целиком (нормализация в build_db.py)
  assert.equal(exp.products[0].raw.id, 1215798991);
});

test('installCaptureHook: отказ вне браузерной среды', () => {
  // в node нет window — установщик не должен падать
  assert.equal(WBCollect.installCaptureHook(() => {}), false);
});

/* ---- eval-набор (D40): артикул из URL, превью→полная, манифест ---- */

test('nmFromPageUrl: карточка, страница отзывов, /product; теги и поиск — нет', () => {
  assert.equal(WBCollect.nmFromPageUrl('https://www.wildberries.ru/catalog/1241395435/detail.aspx?size=1'), 1241395435);
  // страница отзывов: /catalog/<id>/feedbacks (баг-репорт пользователя 2026-12-18)
  assert.equal(WBCollect.nmFromPageUrl('https://www.wildberries.ru/catalog/1241395435/feedbacks?imtId=2705894046&size=1825970818'), 1241395435);
  assert.equal(WBCollect.nmFromPageUrl('https://www.wildberries.ru/product/1241395435'), 1241395435);
  // сегмент тега не числовой; поиск — короткий id «0»
  assert.equal(WBCollect.nmFromPageUrl('https://www.wildberries.ru/catalog/zdorove/v2/tags/asdama'), null);
  assert.equal(WBCollect.nmFromPageUrl('https://www.wildberries.ru/catalog/0/search.aspx?search=x'), null);
  assert.equal(WBCollect.nmFromPageUrl('https://www.wildberries.ru/'), null);
  assert.equal(WBCollect.nmFromPageUrl(null), null);
});

test('fullSizeUrl: превью ms/sm/ls/md/xs → fs, полная и чужие URL — как есть', () => {
  const base = 'https://mns-feedback-uuid-06-cdn-04.geobasket.net/d1900c3f-b527-4579-a52a-b87e1636b85f';
  assert.equal(WBCollect.fullSizeUrl(base + '/ms.webp'), base + '/fs.webp');
  assert.equal(WBCollect.fullSizeUrl(base + '/SM.JPG'), base + '/fs.JPG');
  assert.equal(WBCollect.fullSizeUrl(base + '/ls.png?x=1'), base + '/fs.png');
  assert.equal(WBCollect.fullSizeUrl(base + '/fs.webp'), base + '/fs.webp');
  // размерные токены фото карточек (c516x688, big, 448x...) не трогаем
  assert.equal(WBCollect.fullSizeUrl('https://mns-basket-cdn-02.geobasket.net/vol1/part1/1/images/c516x688.webp'),
               'https://mns-basket-cdn-02.geobasket.net/vol1/part1/1/images/c516x688.webp');
  assert.equal(WBCollect.fullSizeUrl('https://x.example/photo.webp'), 'https://x.example/photo.webp');
  assert.equal(WBCollect.fullSizeUrl(''), '');
});

test('mergeEvalItems: дедуп по url, требует числовой nm, возвращает добавленное', () => {
  const list = [];
  let added = WBCollect.mergeEvalItems(list, [
    { url: 'https://a/fs.webp', nm: 1241395435, ts: 100 },
    { url: 'https://b/fs.webp', nm: 1241395435, ts: 101 },
  ]);
  assert.equal(added, 2);
  // тот же url — не добавится
  added = WBCollect.mergeEvalItems(list, [{ url: 'https://a/fs.webp', nm: 1241395435 }]);
  assert.equal(added, 0);
  // без числового артикула / пустой url — отбрасывается
  added = WBCollect.mergeEvalItems(list, [
    { url: 'https://c/fs.webp', nm: 'str' },
    { url: '', nm: 1 },
    { url: 'https://d/fs.webp' },
  ]);
  assert.equal(added, 0);
  assert.equal(list.length, 2);
  assert.deepEqual(list[0], { url: 'https://a/fs.webp', nm: 1241395435, ts: 100, page: null });
});

test('buildEvalExport: схема манифеста и состав items', () => {
  const list = [{ url: 'https://a/fs.webp', nm: 123456789, ts: 42, page: 'https://wb.ru/catalog/123456789/detail.aspx' }];
  const ex = WBCollect.buildEvalExport(list, { source: 'extension' });
  assert.equal(ex.schema, 'asdama-eval-manifest');
  assert.equal(ex.version, 1);
  assert.equal(ex.count, 1);
  assert.deepEqual(ex.items, [{ url: 'https://a/fs.webp', nm: 123456789, ts: 42, page: 'https://wb.ru/catalog/123456789/detail.aspx' }]);
});

test('normalizeBase: сносит хвосты /ingest и /ingest-eval в любом сочетании', () => {
  // ловушка 405 (2026-12-18): в поле вставили …/ingest-eval, дописался /ingest
  assert.equal(WBCollect.normalizeBase('http://127.0.0.1:8765/ingest'), 'http://127.0.0.1:8765');
  assert.equal(WBCollect.normalizeBase('http://127.0.0.1:8765/ingest-eval'), 'http://127.0.0.1:8765');
  // уже задвоенный хвост (результат старой нормализации) — сносится целиком
  assert.equal(WBCollect.normalizeBase('http://127.0.0.1:8765/ingest-eval/ingest'), 'http://127.0.0.1:8765');
  assert.equal(WBCollect.normalizeBase('http://127.0.0.1:8765/ingest/ingest-eval'), 'http://127.0.0.1:8765');
  assert.equal(WBCollect.normalizeBase('http://127.0.0.1:8765'), 'http://127.0.0.1:8765');
  assert.equal(WBCollect.normalizeBase('http://127.0.0.1:8765/'), 'http://127.0.0.1:8765');
  assert.equal(WBCollect.normalizeBase(''), '');
  assert.equal(WBCollect.normalizeBase(null), '');
});
