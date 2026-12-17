/* hook_main.js — MAIN world (ставится document_start, до скриптов страницы).
 * Перехватчик из collect_core.js; совпавший JSON уходит через window.postMessage
 * в bridge.js (изолированный мир). Фильтр «только ASDAMA» доставляет bridge. */
(function () {
  'use strict';

  const CORE = window.WBCollect;
  let filterMode = 'asdama'; // дефолт; точное значение доставит bridge после загрузки

  window.addEventListener('message', (e) => {
    if (e.source !== window) return;
    const d = e.data;
    if (d && d.source === 'wb-collect-bridge' && typeof d.filterMode === 'string') {
      filterMode = d.filterMode;
    }
  });

  function sink(url, json) {
    if (!CORE.accepts(json, url, filterMode)) return;
    const items = CORE.extractItems(json, window.location.href, Date.now());
    if (items.length) {
      window.postMessage({ source: 'wb-collect-hook', items }, '*');
    }
  }

  CORE.installCaptureHook(sink);
})();
