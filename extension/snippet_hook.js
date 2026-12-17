/* snippet_hook.js — хук для devtools-сниппета (fallback-канал, D1).
 * Тот же перехват из collect_core.js, но товары копятся в памяти страницы;
 * выгрузка — __dumpProducts() (JSON сразу копируется в буфер обмена). */
(function () {
  'use strict';

  const CORE = window.WBCollect;
  const STORE = {}; // id → item (дедуп, политика «первый выигрыш»)
  let filterMode = 'asdama';

  function sink(url, json) {
    if (!CORE.accepts(json, url, filterMode)) return;
    const items = CORE.extractItems(json, window.location.href, Date.now());
    const added = CORE.mergeInto(STORE, items);
    if (added > 0) {
      console.info('[WB collector] +' + added + ', всего ' + Object.keys(STORE).length);
    }
  }

  if (!CORE.installCaptureHook(sink)) {
    console.warn('[WB collector] перехват уже установлен или среда не браузерная');
  }

  window.__productCount = function () {
    return Object.keys(STORE).length;
  };

  window.__dumpProducts = function () {
    const exp = CORE.buildExport(STORE, { source: 'snippet', pageUrl: window.location.href, filterMode });
    window.__wbLastExport = exp;
    if (typeof copy === 'function') {
      copy(JSON.stringify(exp, null, 2));
      console.info('[WB collector] JSON ' + exp.count + ' товаров скопирован в буфер обмена — вставьте в файл.');
    } else {
      console.info('[WB collector] скопируйте JSON вручную: copy(JSON.stringify(__wbLastExport))');
    }
    return exp;
  };

  window.__setFilter = function (mode) {
    if (mode === 'asdama' || mode === 'all') {
      filterMode = mode;
      console.info('[WB collector] filterMode = ' + mode);
    }
  };
})();
