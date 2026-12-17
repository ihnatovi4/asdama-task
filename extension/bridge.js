/* bridge.js — изолированный мир: мост между хуком (MAIN world) и service worker.
 * Хук не видит chrome API, SW не видит страницу — этот файл переводит между ними. */
(function () {
  'use strict';

  if (window.__wbBridge) return;
  window.__wbBridge = true;

  // Диагностика (D31): сообщить SW, что на этой вкладке расширение активно
  // (иначе «0 товаров» не отличить от «контент-скрипты не внедрились»).
  try {
    chrome.runtime.sendMessage({ type: 'wb-alive' });
  } catch (e) {}

  // Стартовая конфигурация из service worker → в MAIN world + пинг хука.
  try {
    chrome.runtime.sendMessage({ type: 'wb-get-state' }, (state) => {
      if (chrome.runtime.lastError || !state) return;
      window.postMessage({ source: 'wb-collect-bridge', filterMode: state.filterMode, ping: true }, '*');
    });
  } catch (e) {}

  window.addEventListener('message', (e) => {
    if (e.source !== window) return;
    const d = e.data;
    if (!d || d.source !== 'wb-collect-hook') return;
    if (d.pong && d.hookInstalled) {
      try { chrome.runtime.sendMessage({ type: 'wb-hook-pong' }); } catch (err) {}
      return;
    }
    if (!Array.isArray(d.items)) return;
    try {
      chrome.runtime.sendMessage({ type: 'wb-products', items: d.items });
    } catch (err) {}
  });

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === 'wb-config' && typeof msg.filterMode === 'string') {
      window.postMessage({ source: 'wb-collect-bridge', filterMode: msg.filterMode }, '*');
    }
  });
})();
