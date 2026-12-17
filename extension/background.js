/* background.js — service worker: копит товары в chrome.storage (переживает засыпание),
 * бейдж = число уникальных товаров, экспорт/POST/настройки по запросам popup.
 * Своих запросов к WB не делает; POST — только на локальный адрес приёма (D11/D19). */
'use strict';

importScripts('collect_core.js');

const BADGE_COLOR = '#7c3aed';

function badgeCount(n) {
  chrome.action.setBadgeText({ text: n > 0 ? String(n) : '' });
  chrome.action.setBadgeBackgroundColor({ color: BADGE_COLOR });
}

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
    ingest: st.ingest || 'http://127.0.0.1:8765/ingest',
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
  // UX-фикс (D31): адрес без пути /ingest или с лишним «/» — частая ошибка
  // при ручном вводе; приводим к каноническому виду.
  u = String(u || '').trim().replace(/\/+$/, '');
  if (u && !/\/ingest$/.test(u)) u += '/ingest';
  return u;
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
          const target = normalizeIngest(cfg.ingest);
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
        default:
          sendResponse({ ok: false, error: 'unknown type' });
      }
    } catch (e) {
      sendResponse({ ok: false, error: String((e && e.message) || e) });
    }
  })();
  return true; // асинхронный sendResponse
});
