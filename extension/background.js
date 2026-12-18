/* background.js — service worker: копит товары в chrome.storage (переживает засыпание),
 * бейдж = число уникальных товаров, экспорт/POST/настройки по запросам popup.
 * Своих запросов к WB не делает; POST — только на локальный адрес приёма (D11/D19).
 * 0.3.0 (D40): eval-набор — контекстное меню на фото отзыва, манифест URL +
 * артикулов, доставка на /ingest-eval (или файл-манифест). */
'use strict';

importScripts('collect_core.js');

const BADGE_COLOR = '#7c3aed';
const EVAL_MENU_ID = 'eval-add-photo';
const EVAL_BADGE_OK = '#1e8e3e';
const EVAL_BADGE_ERR = '#c0392b';

function badgeCount(n) {
  chrome.action.setBadgeText({ text: n > 0 ? String(n) : '' });
  chrome.action.setBadgeBackgroundColor({ color: BADGE_COLOR });
}

// Короткий отклик на добавление фото: зелёный ✓N / красный ! с возвратом бейджа.
function badgeFlash(text, color, ms) {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
  setTimeout(() => {
    chrome.storage.local.get('products', (st) => {
      badgeCount(Object.keys(st.products || {}).length);
    });
  }, ms || 1500);
}

// Пункт контекстного меню — единственный новый канал сбора (D40).
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create(
    { id: EVAL_MENU_ID, title: 'Добавить фото для проверки поиска', contexts: ['image'] },
    () => void chrome.runtime.lastError, // «duplicate id» при перезагрузке — не ошибка
  );
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== EVAL_MENU_ID || !info.srcUrl) return;
  const pageUrl = tab && tab.url ? tab.url : null;
  const nm = WBCollect.nmFromPageUrl(pageUrl);
  if (nm === null) {
    // ground truth (артикул) не распознан — фото без него в eval не берём
    badgeFlash('!', EVAL_BADGE_ERR);
    await chrome.storage.local.set({ lastEvalError: 'откройте страницу карточки товара — из её URL берётся артикул' });
    return;
  }
  const st = await chrome.storage.local.get('evalItems');
  const list = st.evalItems || [];
  const added = WBCollect.mergeEvalItems(list, [
    { url: WBCollect.fullSizeUrl(info.srcUrl), nm, ts: Date.now(), page: pageUrl },
  ]);
  await chrome.storage.local.set({ evalItems: list, lastEvalError: null });
  badgeFlash(added ? '✓' + list.length : '=', EVAL_BADGE_OK);
});

// Восстановить бейдж после пробуждения SW.
chrome.storage.local.get('products', (st) => {
  badgeCount(Object.keys(st.products || {}).length);
});

// Вкладка закрыта → убрать её из живых мостов.
chrome.tabs.onRemoved.addListener((tabId) => {
  chrome.storage.local.get('aliveTabs', (st) => {
    const tabs = st.aliveTabs || {};
    if (tabId in tabs) {
      delete tabs[tabId];
      chrome.storage.local.set({ aliveTabs: tabs });
    }
  });
});

async function getConfig() {
  const st = await chrome.storage.local.get(['filterMode', 'ingest', 'lastPageUrl', 'lastCaptureTs', 'products']);
  return {
    filterMode: st.filterMode || 'asdama',
    // в поле — только база сервера (0.3.4, просьба пользователя): пути
    // /ingest и /ingest-eval подставляются сами; хранить можно любой из
    // прежних вариантов — normalizeBase снесёт хвост
    ingest: WBCollect.normalizeBase(st.ingest) || 'http://127.0.0.1:8765',
    lastPageUrl: st.lastPageUrl || null,
    lastCaptureTs: st.lastCaptureTs || null,
    products: st.products || {},
  };
}

async function addProducts(items) {
  const st = await chrome.storage.local.get('products');
  const products = st.products || {};
  const added = WBCollect.mergeInto(products, items || []);
  const count = Object.keys(products).length;
  const patch = { products };
  const ts = (items || []).reduce((m, it) => (it && it.ts > m ? it.ts : m), 0);
  if (ts) patch.lastCaptureTs = ts;
  await chrome.storage.local.set(patch);
  badgeCount(count);
  return { added, count };
}

function normalizeIngest(u) {
  // в поле хранится ТОЛЬКО база сервера, без путей (0.3.4): пользователь
  // вставляет http://host:port — /ingest и /ingest-eval подставляются сами
  return WBCollect.normalizeBase(u);
}

function buildExportFrom(products, filterMode, pageUrl) {
  return WBCollect.buildExport(products, { source: 'extension', pageUrl, filterMode });
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    if (!msg || typeof msg.type !== 'string') return sendResponse({ ok: false, error: 'bad message' });
    try {
      switch (msg.type) {
        case 'wb-alive': {
          // мост жив на этой вкладке → расширение внедрилось; URL запоминаем сразу
          const st = await chrome.storage.local.get(['aliveTabs', 'lastPageUrl']);
          const tabs = st.aliveTabs || {};
          if (sender.tab) tabs[sender.tab.id] = Date.now();
          const patch = { aliveTabs: tabs };
          const url = sender && sender.tab ? sender.tab.url : null;
          if (url && !st.lastPageUrl) patch.lastPageUrl = url;
          await chrome.storage.local.set(patch);
          sendResponse({ ok: true, aliveCount: Object.keys(tabs).length });
          break;
        }
        case 'wb-hook-pong': {
          // хук MAIN world подтвердил установку на этой вкладке (D31)
          const st = await chrome.storage.local.get('aliveTabs');
          const tabs = st.aliveTabs || {};
          if (sender.tab) tabs[sender.tab.id] = Date.now();
          await chrome.storage.local.set({ aliveTabs: tabs, hookPong: Date.now() });
          sendResponse({ ok: true });
          break;
        }
        case 'wb-products': {
          const r = await addProducts(msg.items);
          const url = sender && sender.tab ? sender.tab.url : null;
          if (url) await chrome.storage.local.set({ lastPageUrl: url });
          sendResponse({ ok: true, ...r });
          break;
        }
        case 'wb-get-state': {
          const cfg = await getConfig();
          const st2 = await chrome.storage.local.get(['aliveTabs', 'hookPong']);
          sendResponse({
            ok: true,
            count: Object.keys(cfg.products).length,
            filterMode: cfg.filterMode,
            ingest: cfg.ingest,
            lastPageUrl: cfg.lastPageUrl,
            lastCaptureTs: cfg.lastCaptureTs,
            aliveTabs: Object.keys(st2.aliveTabs || {}).length,
            hookPong: st2.hookPong || null,
          });
          break;
        }
        case 'wb-set-config': {
          const patch = {};
          if (typeof msg.filterMode === 'string') patch.filterMode = msg.filterMode;
          if (typeof msg.ingest === 'string' && msg.ingest.trim()) patch.ingest = normalizeIngest(msg.ingest);
          if (Object.keys(patch).length) await chrome.storage.local.set(patch);
          if (patch.filterMode) {
            const tabs = await chrome.tabs.query({ url: ['https://www.wildberries.ru/*', 'https://wildberries.ru/*', 'https://www.wb.ru/*', 'https://wb.ru/*'] });
            for (const t of tabs) {
              chrome.tabs.sendMessage(t.id, { type: 'wb-config', filterMode: patch.filterMode }).catch(() => {});
            }
          }
          sendResponse({ ok: true });
          break;
        }
        case 'wb-export': {
          const cfg = await getConfig();
          sendResponse({ ok: true, export: buildExportFrom(cfg.products, cfg.filterMode, cfg.lastPageUrl) });
          break;
        }
        case 'wb-clear': {
          await chrome.storage.local.remove(['products', 'lastCaptureTs', 'lastPageUrl']);
          badgeCount(0);
          sendResponse({ ok: true });
          break;
        }
        case 'wb-post': {
          const cfg = await getConfig();
          const exportObj = buildExportFrom(cfg.products, cfg.filterMode, cfg.lastPageUrl);
          if (Object.keys(cfg.products).length === 0) {
            sendResponse({ ok: false, error: 'База пуста — нечего отправлять' });
            break;
          }
          // путь приёма каталога подставляется от базы (0.3.4)
          const target = (WBCollect.normalizeBase(cfg.ingest) || 'http://127.0.0.1:8765') + '/ingest';
          try {
            const res = await fetch(target, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(exportObj),
            });
            sendResponse({ ok: res.ok, status: res.status, target });
          } catch (e) {
            sendResponse({ ok: false, error: String((e && e.message) || e) + ' → ' + target });
          }
          break;
        }
        case 'wb-eval-state': {
          const st = await chrome.storage.local.get(['evalItems', 'lastEvalError']);
          const list = st.evalItems || [];
          sendResponse({
            ok: true,
            count: list.length,
            products: new Set(list.map((it) => it.nm)).size,
            lastError: st.lastEvalError || null,
          });
          break;
        }
        case 'wb-eval-export': {
          const st = await chrome.storage.local.get('evalItems');
          const list = st.evalItems || [];
          if (!list.length) {
            sendResponse({ ok: false, error: 'фото ещё не собраны' });
            break;
          }
          sendResponse({ ok: true, export: WBCollect.buildEvalExport(list, { source: 'extension' }) });
          break;
        }
        case 'wb-eval-post': {
          const st = await chrome.storage.local.get(['evalItems', 'ingest']);
          const list = st.evalItems || [];
          if (!list.length) {
            sendResponse({ ok: false, error: 'фото ещё не собраны — правый клик на фото отзыва' });
            break;
          }
          // тот же адрес сервера, путь приёма фото подставляется от базы
          const base = WBCollect.normalizeBase(st.ingest) || 'http://127.0.0.1:8765';
          const target = base + '/ingest-eval';
          const body = WBCollect.buildEvalExport(list, { source: 'extension' });
          try {
            const res = await fetch(target, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(body),
            });
            const data = res.ok ? await res.json().catch(() => ({})) : {};
            sendResponse({ ok: res.ok, status: res.status, target, ...data });
          } catch (e) {
            sendResponse({ ok: false, error: String((e && e.message) || e) + ' → ' + target });
          }
          break;
        }
        case 'wb-eval-clear': {
          await chrome.storage.local.remove(['evalItems', 'lastEvalError']);
          sendResponse({ ok: true });
          break;
        }
        default:
          sendResponse({ ok: false, error: 'unknown type' });
      }
    } catch (e) {
      sendResponse({ ok: false, error: String((e && e.message) || e) });
    }
  })();
  return true; // асинхронный sendResponse
});
