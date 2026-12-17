/* app.js — клиент веб-интерфейса: поиск со SSE-стадиями, настройки на лету,
 * вкладка индексации с прогрессом и отчётом фильтра мусора. */
'use strict';

const $ = (id) => document.getElementById(id);
const fmtPct = (v) => (v == null ? '—' : (v * 100).toFixed(1) + '%');
const escapeHtml = (s) => String(s || '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

const VERDICTS = {
  exact: '✅ Точное совпадение',
  ambiguous: '❓ Точный товар не определён',
  not_found: '🚫 Товар не найден в тестовой базе',
};

/* ================= вкладки ================= */

document.querySelectorAll('.tab').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b === btn));
    document.querySelectorAll('.tab-page').forEach((p) => { p.hidden = p.id !== 'tab-' + btn.dataset.tab; });
    if (btn.dataset.tab === 'db') refreshIndexTab();
    if (btn.dataset.tab === 'products') refreshProducts();
    if (btn.dataset.tab === 'settings') refreshConfig();
  });
});

/* ================= шапка и статистика ================= */

async function loadStats() {
  try {
    const s = await (await fetch('/api/stats')).json();
    const el = $('stats');
    if (!s.indexed) {
      el.innerHTML = 'индекс не построен — вкладка «Индексация»';
      return;
    }
    const model = String(s.model || '').replace('hf-hub:Marqo/', 'Marqo/');
    el.innerHTML = 'в индексе: <b>' + s.num_products + '</b> товаров · <b>' + s.num_photos +
      '</b> фото · модель <b>' + escapeHtml(model) + '</b>' +
      (s.stale ? ' · <span class="stale-mark">индекс устарел</span>' : '') +
      '<br>сборка индекса: ' + escapeHtml(s.builtAt || '—');
  } catch (e) {
    $('stats').textContent = 'статистика недоступна';
  }
}

/* ================= поиск (SSE-стадии) ================= */

let searchTimer = null;

function renderStage(ev) {
  const el = $('stages');
  el.hidden = false;
  let item = document.getElementById('stage-' + ev.stage);
  if (!item) {
    item = document.createElement('span');
    item.id = 'stage-' + ev.stage;
    if (el.textContent) el.appendChild(document.createTextNode(' → '));
    el.appendChild(item);
  }
  let text = ev.stage + ' ' + ev.ms + ' мс';
  if (ev.compared) text += ' (' + ev.compared.products + ' товаров, ' + ev.compared.rows + ' фото)';
  item.textContent = text;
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
  const matched = it.matched_photo_i
    ? ((it.photos || []).find((p) => p.i === it.matched_photo_i) || it.photos[0])
    : it.photos[0];
  const matchedLine = it.matched_photo_i
    ? 'совпало с фото №' + it.matched_photo_i
    : 'агрегация: прототип товара';
  const prepBlock = it.prepared_card_uri
    ? '<div class="prep-block"><img class="prep" src="' + it.prepared_card_uri + '" alt="подготовленное">' +
      '<span>так «видит» модель</span></div>'
    : '';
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
    prepBlock +
    '<div class="matched">' + matchedLine + '</div>' +
    '</div>';
  return div;
}

async function doSearch(files) {
  const list = Array.from(files).slice(0, 4);
  if (!list.length) return;
  const multi = list.length > 1;
  $('progress').hidden = false;
  $('stages').hidden = !multi ? true : false;
  $('stages').textContent = multi ? 'мульти-запрос: ' + multi + ' фото (стадии: обработка каждого + решение)' : '';
  $('verdict').hidden = true;
  $('results').innerHTML = '';
  // блок «ваш запрос»: исходные фото сразу, подготовленные — после ответа конвейера (D7)
  const qp = $('queryPreview');
  qp.hidden = false;
  const origRow = $('qOrigRow');
  origRow.innerHTML = '';
  list.forEach((f) => {
    const img = document.createElement('img');
    img.src = URL.createObjectURL(f);
    img.alt = 'исходное';
    origRow.appendChild(img);
  });
  const prepRow = $('qPrepRow');
  prepRow.innerHTML = '<span class="meta">обработка…</span>';
  const t0 = performance.now();
  searchTimer = setInterval(() => {
    $('timer').textContent = ((performance.now() - t0) / 1000).toFixed(1) + ' c';
  }, 100);
  try {
    let res;
    if (!multi) {
      // одиночный запрос — SSE-стадии как раньше
      const fd = new FormData();
      fd.append('file', list[0], list[0].name || 'query.png');
      const resp = await fetch('/api/search-stream', { method: 'POST', body: fd });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || 'HTTP ' + resp.status);
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          if (!chunk.startsWith('data: ')) continue;
          const ev = JSON.parse(chunk.slice(6));
          if (ev.type === 'stage') renderStage(ev);
          else if (ev.type === 'result') res = ev.result;
        }
      }
    } else {
      const fd = new FormData();
      list.forEach((f) => fd.append('files', f, f.name || 'query.png'));
      const resp = await fetch('/api/search-multi', { method: 'POST', body: fd });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || 'HTTP ' + resp.status);
      }
      res = await resp.json();
      $('stages').textContent = res.stages.map((s) => s.stage + ' ' + s.ms + ' мс').join(' → ');
    }
    prepRow.innerHTML = '';
    const views = res.prepared_query_all || [];
    if (views.length > 1) {
      const tag = document.createElement('span');
      tag.className = 'meta';
      tag.textContent = 'вью: ' + views.length + (res.tta ? ' (TTA)' : '');
      prepRow.appendChild(tag);
    }
    views.forEach((uri) => {
      const img = document.createElement('img');
      img.src = uri;
      img.alt = 'подготовленное';
      prepRow.appendChild(img);
    });
    renderVerdict(res);
    renderResults(res);
  } catch (e) {
    $('results').innerHTML = '<div class="err-msg">Ошибка: ' + escapeHtml(e.message) + '</div>';
  } finally {
    clearInterval(searchTimer);
    $('progress').hidden = true;
  }
}

function renderResults(res) {
  const results = $('results');
  res.items.forEach((it) => results.appendChild(resultCard(it)));
}

function setupUpload() {
  const dz = $('dropzone');
  const input = $('fileInput');
  dz.addEventListener('click', () => input.click());
  input.addEventListener('change', () => input.files.length && doSearch(input.files));
  ['dragenter', 'dragover'].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault();
    dz.classList.add('drag');
  }));
  ['dragleave', 'drop'].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault();
    dz.classList.remove('drag');
  }));
  dz.addEventListener('drop', (e) => {
    if (e.dataTransfer.files.length) doSearch(e.dataTransfer.files);
  });
}

/* ================= настройки (web-ui п.2) ================= */

async function refreshConfig() {
  const c = await (await fetch('/api/config')).json();
  $('cfg_t_exact').value = (c.decision.t_exact ?? 0.9).toFixed(2);
  $('cfg_t_match').value = (c.decision.t_match ?? 0.75).toFixed(2);
  $('cfg_margin').value = (c.decision.margin ?? 0.02).toFixed(2);
  $('cfg_top_k').value = c.decision.top_k ?? 3;
  $('cfg_input_size').value = c.preprocess.input_size ?? 224;
  $('cfg_rembg').checked = !!c.preprocess.rembg;
  $('prepWarn').hidden = !c.stale;
}

async function postConfig(body, statusEl) {
  const r = await (await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
  if (!r.ok) { $(statusEl).textContent = 'ошибка: ' + (r.detail || '?'); return null; }
  $(statusEl).textContent = 'применено: ' + r.changed.join(', ');
  $('prepWarn').hidden = !r.stale;
  loadStats();
  return r;
}

$('applyCfg').addEventListener('click', () => postConfig({
  decision: {
    t_exact: parseFloat($('cfg_t_exact').value),
    t_match: parseFloat($('cfg_t_match').value),
    margin: parseFloat($('cfg_margin').value),
    top_k: parseInt($('cfg_top_k').value, 10),
  },
}, 'cfgStatus'));

$('saveCfg').addEventListener('click', async () => {
  const r = await postConfig({
    decision: {
      t_exact: parseFloat($('cfg_t_exact').value),
      t_match: parseFloat($('cfg_t_match').value),
      margin: parseFloat($('cfg_margin').value),
      top_k: parseInt($('cfg_top_k').value, 10),
    },
  }, 'cfgStatus');
  if (r) {
    const s = await (await fetch('/api/config/save', { method: 'POST' })).json();
    $('cfgStatus').textContent = s.ok ? 'сохранено в config.yaml по умолчанию' : 'ошибка сохранения';
  }
});

$('applyPrep').addEventListener('click', () => postConfig({
  preprocess: {
    input_size: parseInt($('cfg_input_size').value, 10),
    rembg: $('cfg_rembg').checked,
  },
}, 'prepStatus'));

/* ================= индексация (web-ui п.6) ================= */

// единый опрос обеих фаз (база → индекс): баг 2026-12-18 — во время базовой
// фазы опроса не было, и спиннер застывал до перезагрузки страницы
let adminPoll = null;
let garbageKey = null;

async function refreshIndexTab() {
  const [st, b] = await Promise.all([
    (await fetch('/api/index/status')).json(),
    (await fetch('/api/base/status')).json(),
  ]);
  refreshBaseTab(b);
  const s = st.stats || {};
  const el = $('indexStats');
  // адрес приёма расширения = origin этой страницы + /ingest (совпадает с тем,
  // что сервер печатает при старте; копится кнопкой «Копировать»)
  const ingestUrl = location.origin + '/ingest';
  $('ingestAddr').textContent = ingestUrl;
  if (s.indexed) {
    const model = String(s.model || '').replace('hf-hub:Marqo/', 'Marqo/');
    el.innerHTML = 'в индексе: <b>' + s.num_products + '</b> товаров · <b>' + s.num_photos + '</b> фото · dim ' +
      s.dim + ' · модель <b>' + escapeHtml(model) + '</b><br>сборка: ' + escapeHtml(s.builtAt || '—') +
      ' · каталог: ' + s.catalog_products + ' товаров';
  } else {
    el.innerHTML = 'индекс не построен';
  }
  $('staleWarn').hidden = !st.stale;
  $('reindexBtn').disabled = !!st.running || !!b.running;
  $('indexProgress').hidden = !st.running;
  if (st.running) {
    $('indexProgressText').textContent = st.done + '/' + st.total + (st.eta_sec != null ? ' · ETA ' + st.eta_sec + ' c — ' + st.label : '');
  }
  if (st.error) { $('indexError').textContent = 'Ошибка: ' + st.error; $('indexError').hidden = false; }
  else $('indexError').hidden = true;

  const busy = !!st.running || !!b.running;
  if (busy) {
    if (!adminPoll) adminPoll = setInterval(refreshIndexTab, 700);
  } else if (adminPoll) {
    clearInterval(adminPoll);
    adminPoll = null;
    loadStats();
  }

  // отчёт фильтра мусора показываем только когда он реально есть
  // (свежий из сессии или сохранённый в index.json)
  const report = st.report;
  const key = report ? (report.excluded || []).length + ':' + (report.suspicious || []).length : null;
  if (report && key !== garbageKey) {
    $('garbageSection').hidden = false;
    renderGarbageReport(report);
    garbageKey = key;
  }
}

function thumb(entry, label) {
  const url = '/' + entry.file;
  return '<figure class="thumb">' +
    '<img src="' + url + '" loading="lazy" alt="">' +
    '<figcaption>' + label + '<br>товар ' + entry.product_id + ' · фото №' + entry.photo_i + '</figcaption>' +
    '</figure>';
}

function renderGarbageReport(report) {
  const el = $('garbageReport');
  const excluded = report.excluded || [];
  const suspicious = report.suspicious || [];
  let html = '<div class="meta">исключено шаблонов/дублей: <b>' + excluded.length +
    '</b> · подозрительных (остались в индексе с пометкой): <b>' + suspicious.length + '</b></div>';
  if (excluded.length) {
    html += '<h4>Исключённые из индекса</h4><div class="thumbs">' +
      excluded.slice(0, 60).map((x) => thumb(x, x.reason)).join('') + '</div>';
    if (excluded.length > 60) html += '<div class="meta">…и ещё ' + (excluded.length - 60) + '</div>';
  }
  if (suspicious.length) {
    html += '<h4>Подозрительные (пометка, не исключены)</h4><div class="thumbs">' +
      suspicious.slice(0, 60).map((x) => thumb(x, 'sim ' + x.max_sim.toFixed(2))).join('') + '</div>';
  }
  el.innerHTML = html;
}

/* ================= товары: таблица с поиском ================= */

let productTimer = null;

$('productSearch').addEventListener('input', () => {
  clearTimeout(productTimer);
  productTimer = setTimeout(refreshProducts, 250);
});

async function refreshProducts() {
  const q = $('productSearch').value.trim();
  let r;
  try {
    r = await (await fetch('/api/products?q=' + encodeURIComponent(q))).json();
    if (typeof r.total !== 'number') throw new Error('bad response');
  } catch (e) {
    $('productCount').textContent = 'ошибка загрузки списка';
    return;
  }
  $('productCount').textContent = 'найдено: ' + r.total + ' из ' + r.total_all;
  const body = $('productsBody');
  if (!r.products.length) {
    body.innerHTML = '<tr><td colspan="6" class="meta">ничего не найдено</td></tr>';
    return;
  }
  body.innerHTML = r.products.map((p) =>
    '<tr>' +
    '<td>' + (p.thumb ? '<img class="row-thumb" src="' + p.thumb + '" loading="lazy" alt="">' : '—') + '</td>' +
    '<td class="mono">' + p.id + '</td>' +
    '<td>' + escapeHtml(p.name) + '</td>' +
    '<td>' + escapeHtml(p.brand || '—') + '</td>' +
    '<td>' + p.photos_count + '</td>' +
    '<td><a href="' + p.wb_url + '" target="_blank" rel="noopener">WB ↗</a></td>' +
    '</tr>'
  ).join('');
}

/* ================= сбор базы из дампов (build_db) ================= */

let baseLogShown = false;

function refreshBaseTab(b) {
  $('buildBaseBtn').disabled = !!b.running;
  $('baseProgress').hidden = !b.running;
  const log = $('baseLog');
  if (b.running || (b.log || []).length) {
    if (!baseLogShown && (b.log || []).length) { log.hidden = false; baseLogShown = true; }
    log.textContent = (b.log || []).join('\n');
    if (b.running) {
      log.scrollTop = log.scrollHeight;
      $('baseProgressText').textContent = b.total
        ? 'база: ' + b.done + '/' + b.total + ' товаров'
        : 'сборка базы…';
    } else if (baseLogShown) {
      if (b.error) log.textContent += '\n❌ ' + b.error;
      else log.textContent += '\n✓ база готова' + (b.index_started ? ' → переиндексация запущена' : '');
    }
  }
}

$('buildBaseBtn').addEventListener('click', async () => {
  const r = await (await fetch('/api/base/start', { method: 'POST' })).json();
  if (!r.ok) { $('indexError').textContent = r.error || 'не удалось запустить'; $('indexError').hidden = false; return; }
  $('indexError').hidden = true;
  baseLogShown = false;
  refreshIndexTab();
});

$('reindexBtn').addEventListener('click', async () => {
  const r = await (await fetch('/api/index/start', { method: 'POST' })).json();
  if (!r.ok) { $('indexError').textContent = r.error || 'не удалось запустить'; $('indexError').hidden = false; return; }
  $('garbageReport').textContent = 'индексация выполняется…';
  refreshIndexTab();
});

$('copyIngest').addEventListener('click', async () => {
  const url = $('ingestAddr').textContent;
  try {
    await navigator.clipboard.writeText(url);
    $('ingestSaved').textContent = 'адрес скопирован: ' + url;
  } catch (e) {
    // clipboard может быть недоступен без https — выделение как fallback
    const range = document.createRange();
    range.selectNodeContents($('ingestAddr'));
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    $('ingestSaved').textContent = 'адрес выделен — скопируйте Ctrl/Cmd+C';
  }
});

setupUpload();
loadStats();
