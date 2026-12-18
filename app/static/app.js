/* app.js — клиент веб-интерфейса: поиск со SSE-стадиями, настройки на лету,
 * вкладка индексации с прогрессом и отчётом фильтра мусора. */
'use strict';

const $ = (id) => document.getElementById(id);
const fmtPct = (v) => (v == null ? '—' : (v * 100).toFixed(1) + '%');
const escapeHtml = (s) => String(s || '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

// иконки вердиктов — тонкие SVG в цвет статуса (контурные, в стиле интерфейса)
const VERDICT_ICONS = {
  exact: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M8.5 12.5l2.5 2.5 5-5.5"/></svg>',
  ambiguous: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.6 9.3a2.5 2.5 0 1 1 3.6 2.3c-.8.4-1.2 1-1.2 1.9M12 16.7v.01"/></svg>',
  not_found: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/></svg>',
};
const VERDICTS = {
  exact: 'Точное совпадение',
  ambiguous: 'Точный товар не определён',
  not_found: 'Товар не найден в тестовой базе',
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

// даты на сайте: «18 дек 08:18» в минском времени; год — только если не текущий
const SITE_TZ = 'Europe/Minsk';

function fmtDate(iso) {
  if (!iso) return '—';
  // сервер даёт офсет в форме %z («+0300») — для Date нужен «+03:00»
  const norm = String(iso).replace(/([+-]\d{2})(\d{2})$/, '$1:$2');
  const d = new Date(norm);
  if (isNaN(d.getTime())) return String(iso);
  const fmt = (opts) => new Intl.DateTimeFormat('ru', { timeZone: SITE_TZ, ...opts }).format(d);
  const year = fmt({ year: 'numeric' });
  const nowYear = new Intl.DateTimeFormat('ru', { timeZone: SITE_TZ, year: 'numeric' }).format(new Date());
  const mon = fmt({ month: 'short' }).replace('.', '');
  const hm = fmt({ hour: '2-digit', minute: '2-digit' });
  return fmt({ day: 'numeric' }) + ' ' + mon + ' ' + hm + (year !== nowYear ? ' ' + year : '');
}

async function loadStats() {
  try {
    const s = await (await fetch('/api/stats')).json();
    const el = $('stats');
    if (!s.indexed) {
      el.innerHTML = 'индекс не построен — вкладка «База данных»';
      return;
    }
    el.innerHTML = 'каталог: <b>' + s.num_products + '</b> товаров · <b>' + s.num_photos +
      '</b> фото · ' + escapeHtml(fmtDate(s.base_built)) +
      (s.stale ? ' · <span class="stale-mark">индекс устарел</span>' : '');
  } catch (e) {
    $('stats').textContent = 'статистика недоступна';
  }
}

/* ================= поиск (SSE-стадии) ================= */

let searchTimer = null;

function stageChip(stage, ms) {
  // сервер отдаёт накопленное время от старта запроса; длительность этапа
  // считаем как разность с предыдущим (updateStageTimes)
  const chip = document.createElement('span');
  chip.className = 'stage-chip';
  chip.innerHTML = '<span class="stage-name"></span><b></b>';
  chip.querySelector('.stage-name').textContent = stage;
  chip.dataset.ms = ms;
  return chip;
}

function appendStage(el, chip) {
  // «итого» всегда последним: новый чип и стрелку вставляем перед ним
  const total = el.querySelector('.stage-total');
  if (total) {
    el.insertBefore(chip, total);
    const sep = document.createElement('span');
    sep.className = 'stage-sep';
    sep.textContent = '→';
    el.insertBefore(sep, total);
  } else {
    if (el.children.length) {
      const sep = document.createElement('span');
      sep.className = 'stage-sep';
      sep.textContent = '→';
      el.appendChild(sep);
    }
    el.appendChild(chip);
  }
  updateStageTimes(el);
}

function fmtSec(ms) {
  // секунды с точностью до сотых, без незначащих нулей: 0.74 с, 2.7 с, 0 с
  return parseFloat((Math.round(ms) / 1000).toFixed(2)) + ' с';
}

function updateStageTimes(el) {
  // длительность этапа = накопленное время этапа минус предыдущее; в конце — «итого»
  const chips = el.querySelectorAll('.stage-chip:not(.stage-total)');
  let prev = 0;
  chips.forEach((chip) => {
    const ms = parseFloat(chip.dataset.ms);
    chip.querySelector('b').textContent = fmtSec(Math.max(0, ms - prev));
    prev = ms;
  });
  if (!chips.length) return;
  let total = el.querySelector('.stage-total');
  if (!total) {
    const sep = document.createElement('span');
    sep.className = 'stage-sep';
    sep.textContent = '→';
    el.appendChild(sep);
    total = document.createElement('span');
    total.className = 'stage-chip stage-total';
    total.innerHTML = '<span class="stage-name">итого</span><b></b>';
    el.appendChild(total);
  }
  total.querySelector('b').textContent = fmtSec(prev);
}

function renderStage(ev) {
  const el = $('stages');
  el.hidden = false;
  const chip = stageChip(ev.stage, ev.ms);
  chip.id = 'stage-' + ev.stage;
  const old = document.getElementById('stage-' + ev.stage);
  if (old) el.replaceChild(chip, old);
  else appendStage(el, chip);
  updateStageTimes(el);
}

function renderVerdict(res) {
  const el = $('verdict');
  el.hidden = false;
  el.className = 'verdict ' + res.verdict;
  // пилюля в заголовке — уверенность проверки LLM; сходство не дублируем (оно в
  // карточке товара); без LLM остаётся только пояснение «не найден» (ниже порога)
  let pill = '';
  if (res.llm) {
    pill = '<span class="conf-pill">уверенность ' + res.llm.confidence + '%</span>';
  } else if (res.verdict === 'not_found' && res.best_score != null) {
    pill = '<span class="conf-pill">лучшее сходство ' + fmtPct(res.best_score) + ' — ниже порога</span>';
  }
  let llmRow = '';
  if (res.llm) {
    // «подтверждено» не пишем — это и так видно по вердикту «Точное совпадение»;
    // оставляем только случаи, где статус что-то добавляет
    const what = res.llm.applied === 'none' ? '— совпадений не найдено' :
      (res.llm.applied === 'low_confidence' ? '— не уверена, оставлен результат порогов' : '');
    llmRow = '<div class="verdict-llm">' +
      '<span class="llm-tag">проверка LLM</span><b>' + escapeHtml(res.llm.model) + '</b>' +
      (what ? ' ' + what : '') +
      (res.llm.reason ? '<div class="llm-reason">«' + escapeHtml(res.llm.reason) + '»</div>' : '') +
      '</div>';
  }
  el.innerHTML = '<div class="verdict-main"><span class="verdict-icon">' + VERDICT_ICONS[res.verdict] +
    '</span>' + VERDICTS[res.verdict] + pill + '</div>' + llmRow;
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

/* поиск по ссылке: фото покупателя из отзыва WB или любого публичного URL.
   Скачивает сервер (у CDN нет CORS), дальше — обычный конвейер doSearch. */
$('fetchUrlBtn').addEventListener('click', async () => {
  const url = $('imgUrl').value.trim();
  if (!url) return;
  const btn = $('fetchUrlBtn');
  btn.disabled = true;
  $('urlStatus').textContent = 'скачиваю фото по ссылке…';
  try {
    const r = await fetch('/api/fetch-image', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: url }),
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.detail || 'HTTP ' + r.status);
    const blob = await (await fetch(j.data_uri)).blob();
    $('urlStatus').textContent = '';
    $('imgUrl').value = '';
    doSearch([new File([blob], j.filename, { type: blob.type })]);
  } catch (e) {
    $('urlStatus').textContent = 'ошибка: ' + e.message;
  } finally {
    btn.disabled = false;
  }
});

$('imgUrl').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') $('fetchUrlBtn').click();
});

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
      const st = $('stages');
      st.textContent = '';
      res.stages.forEach((s) => appendStage(st, stageChip(s.stage, s.ms)));
    }
    prepRow.innerHTML = '';
    (res.prepared_query_all || []).forEach((uri) => {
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
  // D44: невыбранные LLM кандидаты — вторичной секцией под основными карточками
  // (причина решения уже видна в строке вердикта, в заголовок не дублируем)
  if (res.llm && res.llm_others && res.llm_others.length) {
    const head = document.createElement('div');
    head.className = 'others-head';
    head.textContent = 'Отклонены проверкой LLM';
    results.appendChild(head);
    res.llm_others.forEach((it) => results.appendChild(resultCard(it)));
  }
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
  $('cfg_variant_gap').value = (c.decision.variant_gap ?? 0).toFixed(2);
  $('cfg_input_size').value = c.preprocess.input_size ?? 224;
  $('cfg_rembg').checked = !!c.preprocess.rembg;
  $('prepWarn').hidden = !c.stale;
  const ll = c.llm || {};
  $('cfg_llm_enabled').checked = !!ll.enabled;
  $('cfg_llm_model').value = ll.model || '';
  $('cfg_llm_url').value = ll.api_url || '';
  $('cfg_llm_minconf').value = ll.min_confidence ?? 60;
  $('cfg_llm_timeout').value = ll.timeout_s ?? 60;
  $('cfg_llm_thinking').value = ll.thinking || 'default';
  $('cfg_llm_key').value = '';  // ключ не возвращаем никогда — только маска
  $('cfg_llm_key').placeholder = ll.api_key_masked ? 'задан: ' + ll.api_key_masked : 'не задан';
}

const llmFromUi = () => ({
  enabled: $('cfg_llm_enabled').checked,
  model: $('cfg_llm_model').value.trim(),
  api_url: $('cfg_llm_url').value.trim(),
  min_confidence: parseInt($('cfg_llm_minconf').value, 10),
  timeout_s: parseInt($('cfg_llm_timeout').value, 10),
  thinking: $('cfg_llm_thinking').value,
});

$('applyLlm').addEventListener('click', async () => {
  const payload = llmFromUi();
  const key = $('cfg_llm_key').value.trim();
  if (key) payload.api_key = key;  // пустое/замаскированное значение сервер игнорирует
  const r = await applyAndSave({ llm: payload }, 'llmStatus');
  if (r) {
    $('cfg_llm_key').value = '';
    refreshConfig();
  }
});

$('checkLlm').addEventListener('click', async () => {
  $('llmStatus').textContent = 'проверка доступности модели…';
  try {
    const r = await (await fetch('/api/llm/check', { method: 'POST' })).json();
    $('llmStatus').textContent = r.ok
      ? '✓ модель отвечает: ' + r.model + ' (' + r.latency_ms + ' мс)'
      : '✗ недоступна: ' + (r.error || '?');
  } catch (e) {
    $('llmStatus').textContent = 'ошибка проверки: ' + e;
  }
});

async function postConfig(body, statusEl) {
  const r = await (await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
  if (!r.ok) { $(statusEl).textContent = 'ошибка: ' + (r.detail || '?'); return null; }
  $(statusEl).textContent = 'применено: ' + r.changed.join(', ');
  $('prepWarn').hidden = !r.stale;
  loadStats();
  return r;
}

const decisionFromUi = () => ({
  t_exact: parseFloat($('cfg_t_exact').value),
  t_match: parseFloat($('cfg_t_match').value),
  margin: parseFloat($('cfg_margin').value),
  top_k: parseInt($('cfg_top_k').value, 10),
  variant_gap: parseFloat($('cfg_variant_gap').value),
});

/* Применить = применить И сохранить в config.yaml (одна кнопка на действие,
 * отдельной «Сохранить по умолчанию» нет — пожелание пользователя 2026-12-18). */
async function applyAndSave(body, statusEl) {
  const r = await postConfig(body, statusEl);
  if (!r) return null;
  const s = await (await fetch('/api/config/save', { method: 'POST' })).json();
  $(statusEl).textContent = s.ok
    ? 'применено и сохранено в config.yaml: ' + r.changed.join(', ')
    : 'применено, но НЕ сохранено (ошибка записи config.yaml)';
  return r;
}

$('applyCfg').addEventListener('click', () => applyAndSave({
  decision: decisionFromUi(),
}, 'cfgStatus'));

$('applyPrep').addEventListener('click', () => applyAndSave({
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
  // адрес сервера для расширения = origin этой страницы, без путей (0.3.4:
  // в popup вставляется только база — /ingest и /ingest-eval подставляются
  // сами); совпадает с тем, что сервер печатает при старте
  $('ingestAddr').textContent = location.origin;
  if (s.indexed) {
    const model = String(s.model || '').replace('hf-hub:Marqo/', 'Marqo/');
    el.innerHTML = 'в индексе: <b>' + s.num_products + '</b> товаров · <b>' + s.num_photos + '</b> фото · dim ' +
      s.dim + ' · модель <b>' + escapeHtml(model) + '</b><br>сборка: ' + escapeHtml(fmtDate(s.builtAt)) +
      ' · каталог: ' + s.catalog_products + ' товаров';
  } else {
    el.innerHTML = 'индекс не построен';
  }
  $('staleWarn').hidden = !st.stale;
  const busy = !!st.running || !!b.running;
  $('reindexBtn').disabled = busy;
  $('clearBaseBtn').disabled = busy;
  $('indexProgress').hidden = !st.running;
  if (st.running) {
    $('indexProgressText').textContent = st.done + '/' + st.total + (st.eta_sec != null ? ' · ETA ' + st.eta_sec + ' c — ' + st.label : '');
  }
  if (st.error) { $('indexError').textContent = 'Ошибка: ' + st.error; $('indexError').hidden = false; }
  else $('indexError').hidden = true;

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
  // фото скрыты под спойлер: их слишком много, счётчики и так видны (D36)
  const spoiler = (title, list, labelFn) =>
    '<details class="spoiler"><summary>' + title + ' — показать фото (' + list.length + ')</summary>' +
    '<div class="thumbs">' + list.slice(0, 60).map((x) => thumb(x, labelFn(x))).join('') + '</div>' +
    (list.length > 60 ? '<div class="meta">…и ещё ' + (list.length - 60) + '</div>' : '') +
    '</details>';
  if (excluded.length) {
    html += '<h4>Исключённые из индекса</h4>' +
      spoiler('Шаблоны и дубли', excluded, (x) => x.reason);
  }
  if (suspicious.length) {
    html += '<h4>Подозрительные (пометка, не исключены)</h4>' +
      spoiler('Похожие на чужие товары', suspicious, (x) => 'sim ' + x.max_sim.toFixed(2));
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

$('clearBaseBtn').addEventListener('click', async () => {
  if (!confirm('Удалить базу целиком: catalog.json, фото, индекс и кэш эмбеддингов? Дампы в data/raw/ останутся.')) return;
  let r;
  try {
    r = await (await fetch('/api/base/clear', { method: 'POST' })).json();
  } catch (e) {
    r = { ok: false, detail: 'сервер недоступен' };
  }
  if (!r.ok) { $('indexError').textContent = 'Ошибка: ' + (r.detail || 'не удалось очистить'); $('indexError').hidden = false; return; }
  $('indexError').hidden = true;
  $('garbageSection').hidden = true;
  garbageKey = null;
  loadStats();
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
