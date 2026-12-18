/* popup.js — панель управления сбором: счётчик, статус, настройки, экспорт. */
'use strict';

function setStatus(text, cls) {
  const el = document.getElementById('status');
  el.textContent = text;
  el.className = cls || '';
}

function fmtTs(ts) {
  if (!ts) return '—';
  return new Date(ts).toLocaleTimeString();
}

async function refresh() {
  const state = await chrome.runtime.sendMessage({ type: 'wb-get-state' });
  if (!state || !state.ok) return setStatus('нет связи с background', 'err');
  document.getElementById('count').textContent = String(state.count);
  const hook = document.getElementById('hookStatus');
  const alive = (state.aliveTabs || 0) > 0;
  if (alive && state.hookPong) {
    hook.textContent = '✓ перехват активен — листайте каталог, счётчик вырастет';
  } else if (alive) {
    hook.textContent = '⚠ мост жив, но хук не отвечает — перезагрузите страницу (F5)';
  } else {
    hook.textContent = '✗ перехват НЕ активен: обновите расширение (↻) и страницу (F5)';
  }
  document.getElementById('lastPage').textContent = state.lastPageUrl || 'страница ещё не открыта';
  document.getElementById('lastCapture').textContent = 'последний ответ: ' + fmtTs(state.lastCaptureTs);
  document.getElementById('onlyAsdama').checked = state.filterMode !== 'all';
  if (document.activeElement !== document.getElementById('ingest')) {
    document.getElementById('ingest').value = state.ingest;
  }
  const ev = await chrome.runtime.sendMessage({ type: 'wb-eval-state' });
  if (ev && ev.ok) {
    document.getElementById('evalCounts').textContent =
      ev.count + ' фото · ' + ev.products + ' товаров';
    document.getElementById('evalError').textContent = ev.lastError || '';
  }
}

/* Автосохранение настроек без кнопки «Сохранить» (0.2.3): адрес — при выходе
   из поля, фильтр «только ASDAMA» — при переключении; перед отправкой адрес
   дополнительно сохраняется сам (см. postBtn). */
document.getElementById('ingest').addEventListener('change', async (e) => {
  await chrome.runtime.sendMessage({ type: 'wb-set-config', ingest: e.target.value });
  setStatus('адрес сохранён', 'ok');
  refresh();
});

document.getElementById('onlyAsdama').addEventListener('change', async (e) => {
  await chrome.runtime.sendMessage({
    type: 'wb-set-config',
    filterMode: e.target.checked ? 'asdama' : 'all',
  });
  setStatus('настройки сохранены', 'ok');
  refresh();
});

document.getElementById('fileBtn').addEventListener('click', async () => {
  const res = await chrome.runtime.sendMessage({ type: 'wb-export' });
  if (!res || !res.ok) return setStatus('ошибка экспорта', 'err');
  if (!res.export.count) return setStatus('база пуста — сначала полистайте каталог', 'err');
  const blob = new Blob([JSON.stringify(res.export, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const stamp = new Date().toISOString().replace(/[:T]/g, '-').slice(0, 19);
  chrome.downloads.download({ url, filename: `wb-asdama-dump-${stamp}.json`, saveAs: true }, () => {
    setStatus('файл сохраняется', 'ok');
  });
});

document.getElementById('postBtn').addEventListener('click', async () => {
  const btn = document.getElementById('postBtn');
  btn.disabled = true;
  setStatus('отправка…');
  // UX-фикс (D31): сохраняем адрес из поля ПЕРЕД отправкой — раньше
  // использовался последний сохранённый, и «Failed to fetch» сбивал с толку
  await chrome.runtime.sendMessage({
    type: 'wb-set-config',
    ingest: document.getElementById('ingest').value,
  });
  const res = await chrome.runtime.sendMessage({ type: 'wb-post' });
  btn.disabled = false;
  if (res && res.ok) setStatus('отправлено, сервер ответил ' + res.status, 'ok');
  else setStatus('ошибка: ' + ((res && (res.error || 'HTTP ' + res.status)) || 'нет ответа'), 'err');
});

document.getElementById('clearBtn').addEventListener('click', async () => {
  await chrome.runtime.sendMessage({ type: 'wb-clear' });
  setStatus('накопленное очищено', 'ok');
  refresh();
});

/* ---- фото для проверки поиска (D40): фото из отзывов, отправка на /ingest-eval ---- */

document.getElementById('evalPostBtn').addEventListener('click', async () => {
  const btn = document.getElementById('evalPostBtn');
  btn.disabled = true;
  setStatus('отправка фото…');
  await chrome.runtime.sendMessage({
    type: 'wb-set-config',
    ingest: document.getElementById('ingest').value, // адрес тот же, путь подставит background
  });
  const res = await chrome.runtime.sendMessage({ type: 'wb-eval-post' });
  btn.disabled = false;
  if (res && res.ok) {
    const saved = typeof res.saved === 'number' ? res.saved : '?';
    const dup = typeof res.duplicates === 'number' ? (' · дублей ' + res.duplicates) : '';
    const err = res.errors && res.errors.length ? (' · не скачалось: ' + res.errors.length) : '';
    setStatus('сервер сохранил ' + saved + ' фото' + dup + err + ' → eval/photos/', 'ok');
    // всё скачалось — список больше не нужен (фото уже в eval/photos)
    if (!err) {
      await chrome.runtime.sendMessage({ type: 'wb-eval-clear' });
      setStatus('сервер сохранил ' + saved + ' фото' + dup + ' → eval/photos/. Список очищен.', 'ok');
    }
  } else if (res && (res.status === 405 || res.status === 404)) {
    setStatus('сервер не знает адрес приёма фото — перезапустите приложение (python -m app serve)', 'err');
  } else {
    setStatus('ошибка: ' + ((res && (res.error || 'HTTP ' + res.status)) || 'нет ответа'), 'err');
  }
  refresh();
});

document.getElementById('evalFileBtn').addEventListener('click', async () => {
  const res = await chrome.runtime.sendMessage({ type: 'wb-eval-export' });
  if (!res || !res.ok) return setStatus(res && res.error ? res.error : 'ошибка экспорта', 'err');
  const blob = new Blob([JSON.stringify(res.export, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const stamp = new Date().toISOString().replace(/[:T]/g, '-').slice(0, 19);
  chrome.downloads.download({ url, filename: `wb-asdama-eval-manifest-${stamp}.json`, saveAs: true }, () => {
    setStatus('файл сохраняется — затем в папке проекта: python -m app ingest-eval <файл>', 'ok');
  });
});

document.getElementById('evalClearBtn').addEventListener('click', async () => {
  await chrome.runtime.sendMessage({ type: 'wb-eval-clear' });
  setStatus('собранные фото очищены', 'ok');
  refresh();
});

refresh();
