/* app.js — клиент веб-интерфейса: статистика, загрузка фото, рендер вердикта. */
'use strict';

const $ = (id) => document.getElementById(id);
const fmtPct = (v) => (v * 100).toFixed(1) + '%';

const VERDICTS = {
  exact: '✅ Точное совпадение',
  ambiguous: '❓ Точный товар не определён',
  not_found: '🚫 Товар не найден в тестовой базе',
};

async function loadStats() {
  try {
    const s = await (await fetch('/api/stats')).json();
    const el = $('stats');
    if (!s.indexed) {
      el.innerHTML = 'индекс не построен — <b>python -m app index</b>';
      return;
    }
    let html = 'в индексе: <b>' + s.num_products + '</b> товаров · <b>' + s.num_photos +
      '</b> фото · модель <b>' + s.model + '</b><br>сборка индекса: ' + (s.builtAt || '—');
    if (s.stale) {
      el.innerHTML = html + '<br><span class="warn-inline">индекс устарел — пересоберите</span>';
      const warn = document.createElement('div');
      warn.className = 'warn-msg';
      warn.textContent = 'Параметры модели/предобработки изменились после сборки индекса — нужна переиндексация.';
      $('uploadZone').after(warn);
    } else {
      el.innerHTML = html;
    }
  } catch (e) {
    $('stats').textContent = 'статистика недоступна';
  }
}

function renderStages(res) {
  const el = $('stages');
  el.hidden = false;
  el.textContent = 'Стадии: ' + res.stages.map((s) => s.stage + ' ' + s.ms + ' мс').join(' → ') +
    ' · сравнено с ' + res.compared.products + ' товарами (' + res.compared.rows + ' фото) за ' +
    res.compared.ms + ' мс';
}

function renderVerdict(res) {
  const el = $('verdict');
  el.hidden = false;
  el.className = 'verdict ' + res.verdict;
  const conf = res.verdict === 'not_found'
    ? 'лучшее сходство ' + fmtPct(res.best_score) + ' — ниже порога'
    : 'уверенность ' + fmtPct(res.best_score);
  el.innerHTML = VERDICTS[res.verdict] + ' <span class="conf">(' + conf + ')</span>';
}

function resultCard(it) {
  const matched = (it.photos || []).find((p) => p.i === it.matched_photo_i) || it.photos[0];
  const div = document.createElement('div');
  div.className = 'card result-card';
  div.innerHTML =
    '<img class="orig" src="/' + matched.file + '" alt="оригинал">' +
    '<div class="result-info">' +
    '<div class="result-name">' + escapeHtml(it.name) + '</div>' +
    '<div class="result-meta">артикул <b>' + it.product_id + '</b> · ' +
    '<a href="' + it.wb_url + '" target="_blank" rel="noopener">открыть на Wildberries ↗</a></div>' +
    '<div class="conf-bar"><div style="width:' + it.confidence_pct + '%"></div></div>' +
    '<div class="conf-label">сходство ' + fmtPct(it.score) + '</div>' +
    '<div class="prep-block">' +
    '<img class="prep" src="' + it.prepared_card_uri + '" alt="подготовленное">' +
    '<span>так «видит» модель</span></div>' +
    '<div class="matched">совпало с фото №' + it.matched_photo_i + '</div>' +
    '</div>';
  return div;
}

function escapeHtml(s) {
  return String(s || '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

async function doSearch(file) {
  $('progress').hidden = false;
  $('stages').hidden = true;
  $('verdict').hidden = true;
  $('results').innerHTML = '';
  const t0 = performance.now();
  const timer = setInterval(() => {
    $('timer').textContent = ((performance.now() - t0) / 1000).toFixed(1) + ' c';
  }, 100);
  try {
    const fd = new FormData();
    fd.append('file', file, file.name || 'query.png');
    const resp = await fetch('/api/search', { method: 'POST', body: fd });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || 'HTTP ' + resp.status);
    }
    const res = await resp.json();
    renderStages(res);
    renderVerdict(res);
    const results = $('results');
    res.items.forEach((it) => results.appendChild(resultCard(it)));
    if (res.index_stale) {
      const warn = document.createElement('div');
      warn.className = 'warn-msg';
      warn.textContent = 'Внимание: индекс устарел (конфиг изменился после сборки).';
      results.before(warn);
    }
  } catch (e) {
    $('results').innerHTML = '<div class="err-msg">Ошибка: ' + escapeHtml(e.message) + '</div>';
  } finally {
    clearInterval(timer);
    $('progress').hidden = true;
  }
}

function setupUpload() {
  const dz = $('dropzone');
  const input = $('fileInput');
  dz.addEventListener('click', () => input.click());
  input.addEventListener('change', () => input.files[0] && doSearch(input.files[0]));
  ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault();
    dz.classList.add('drag');
  }));
  ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault();
    dz.classList.remove('drag');
  }));
  dz.addEventListener('drop', (e) => {
    const f = e.dataTransfer.files[0];
    if (f) doSearch(f);
  });
}

setupUpload();
loadStats();
