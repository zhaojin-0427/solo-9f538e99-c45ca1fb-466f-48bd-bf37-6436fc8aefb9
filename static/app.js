/* 课件明暗切换复核台 —— 前端逻辑（原生 JS，无外部依赖） */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

let state = null;
let queryTime = null;          // 当前点查时刻（成片 ms）
let queryData = null;           // 最近一次 /api/query 结果
let dragId = null;
/* ---------------- 工具 ---------------- */

function esc(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtMs(ms) {
  return `${Number(ms).toLocaleString('zh-CN')} ms`;
}

function fmtAxis(ms) {
  const v = Math.round(ms);
  if (v >= 1000) {
    const s = (v / 1000).toFixed(2).replace(/\.?0+$/, '').replace(/\.$/, '');
    return `${s}s`;
  }
  return `${v}ms`;
}

function stateChip(states) {
  return `<span class="state-chip ${esc(states)}">${states === 'bright' ? '亮' : '暗'}</span>`;
}

function changeHtml(sw) {
  return `${stateChip(sw.from_state)} <span aria-hidden="true">→</span> ${stateChip(sw.to_state)}`;
}

let toastTimer = null;
function toast(message, type = 'info') {
  let wrap = $('#toast');
  const item = document.createElement('div');
  item.className = `toast-item ${type === 'error' ? 'error' : type === 'success' ? 'success' : ''}`;
  item.textContent = message;
  wrap.appendChild(item);
  setTimeout(() => { item.style.opacity = '0'; item.style.transition = 'opacity .25s'; }, 3200);
  setTimeout(() => item.remove(), 3600);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
    body: options.body !== undefined ? options.body : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* 非 JSON */ }
  if (!res.ok) {
    throw new Error((data && data.error) || `请求失败（HTTP ${res.status}）`);
  }
  return data;
}

/* ---------------- 本地密集窗口计算（与 review_core 同口径，用于时间线实时红圈） ---------------- */

function liveDenseIds(timeline) {
  const count = (state && state.constants && state.constants.dense_count) || 4;
  const spanMs = (state && state.constants && state.constants.dense_span_ms) || 1000;
  const ordered = [...timeline.switches].sort((a, b) => a.time_ms - b.time_ms);
  const ids = new Set();
  const groups = [];
  for (let i = 0; i + count <= ordered.length; i++) {
    const group = ordered.slice(i, i + count);
    const span = group[group.length - 1].time_ms - group[0].time_ms;
    if (span < spanMs) {
      groups.push(group);
      group.forEach(s => ids.add(s.id));
    }
  }
  return { ids, groups };
}

/* ---------------- 数据加载 ---------------- */

async function loadState() {
  state = await api('/api/state');
  renderAll();
}

/* ---------------- 总渲染 ---------------- */

function renderAll() {
  renderStatus();
  renderSegments();
  renderTimeline();
  renderReview();
  renderTables();
  renderSchedule();
  if (queryTime !== null) {
    runQuery(queryTime, { silent: true });
  }
}

function renderStatus() {
  const badge = $('#statusBadge');
  const passBtn = $('#btnPass');
  const v = state.version;
  badge.className = 'badge';
  if (state.passed) {
    badge.classList.add('badge-passed');
    badge.textContent = `✓ 已通过 · 剪法 v${v}`;
  } else if (state.status === 'warnings') {
    badge.classList.add('badge-warnings');
    badge.textContent = `预警 ${state.review.warning_count} 组 · v${v}`;
  } else if (state.status === 'clean') {
    badge.classList.add('badge-clean');
    badge.textContent = `复核无预警 · v${v}（待标记通过）`;
  } else if (state.review) {
    badge.classList.add('badge-stale');
    badge.textContent = `剪口已改 · 复核结果过期`;
  } else {
    badge.classList.add('badge-dirty');
    badge.textContent = `未完成全片复核 · v${v}`;
  }

  const eligible = state.review_fresh && state.review && state.review.warning_count === 0 && !state.passed;
  passBtn.disabled = !eligible;
  passBtn.textContent = state.passed ? '✓ 已标记通过' : '标记为通过';
  passBtn.title = eligible
    ? '当前剪法已完成全片复核且无预警，可以标记通过'
    : '需要先对当前剪法完成全片复核且没有预警';
}

/* ---------------- 片段编辑列表 ---------------- */

function parseSwitchText(text, duration) {
  const tokens = String(text || '')
    .replace(/，/g, ',').replace(/[;；\n]/g, ',')
    .split(',').map(t => t.trim()).filter(Boolean);
  const times = [];
  for (const tok of tokens) {
    if (!/^\d+$/.test(tok)) return { error: `切换毫秒「${tok}」不是整数` };
    const t = Number(tok);
    if (t <= 0 || t >= duration) return { error: `切换毫秒 ${t} 必须在 0 与时长 ${duration} 之间（不含端点）` };
    times.push(t);
  }
  return { times: [...new Set(times)].sort((a, b) => a - b) };
}

function renderSegments() {
  const list = $('#segmentList');
  list.innerHTML = '';
  state.segments.forEach((seg, idx) => {
    const card = document.createElement('article');
    card.className = 'seg-card';
    card.dataset.sid = seg.id;
    card.draggable = false; // 拖拽由手柄发起
    card.innerHTML = `
      <div class="seg-head">
        <span class="drag-handle" title="拖动排序" aria-label="拖动排序">⠿</span>
        <span class="seg-index">${idx + 1}</span>
        <input class="seg-name-input" data-field="name" type="text" maxlength="60"
               value="${esc(seg.name)}" aria-label="片段名称">
        <span class="seg-order-btns">
          <button type="button" class="btn-icon" data-action="up" title="上移" ${idx === 0 ? 'disabled' : ''}>↑</button>
          <button type="button" class="btn-icon" data-action="down" title="下移" ${idx === state.segments.length - 1 ? 'disabled' : ''}>↓</button>
          <button type="button" class="btn-icon danger" data-action="delete" title="删除片段">删</button>
        </span>
      </div>
      <div class="seg-body">
        <label class="field">
          <span>时长（毫秒）</span>
          <input type="number" min="1" step="1" data-field="duration_ms" value="${seg.duration_ms}">
        </label>
        <label class="field">
          <span>初始明暗</span>
          <select data-field="initial">
            <option value="dark" ${seg.initial === 'dark' ? 'selected' : ''}>暗（片段起点）</option>
            <option value="bright" ${seg.initial === 'bright' ? 'selected' : ''}>亮（片段起点）</option>
          </select>
        </label>
        <label class="field">
          <span>保留起点（含）</span>
          <input type="number" min="0" step="1" data-field="keep_start_ms" value="${seg.keep_start_ms}">
        </label>
        <label class="field">
          <span>保留终点（不含）</span>
          <input type="number" min="1" step="1" data-field="keep_end_ms" value="${seg.keep_end_ms}">
        </label>
        <label class="field" style="grid-column: span 2;">
          <span>切换毫秒（相对片段起点，逗号分隔）</span>
          <input type="text" data-field="switches_ms" value="${esc(seg.switches_ms.join(', '))}"
                 placeholder="例如：800, 2100, 3600">
          <span class="field-error" data-error-for="switches_ms"></span>
        </label>
        <div class="mini-track">
          <div class="mini-track-label">
            <span>保留区间 ${seg.keep_start_ms} ~ ${seg.keep_end_ms}（不含终点）</span>
            <span>原时长 ${seg.duration_ms} ms</span>
          </div>
          <div class="mini-track-bar" data-mini-bar>
            <div class="mini-keep" style="left:${seg.keep_start_ms / seg.duration_ms * 100}%;
                 width:${(seg.keep_end_ms - seg.keep_start_ms) / seg.duration_ms * 100}%"></div>
            ${seg.switches_ms.map(t => `<span class="mini-tick" title="原片切换 @${t}ms"
                 style="left:${t / seg.duration_ms * 100}%"></span>`).join('')}
          </div>
        </div>
      </div>`;
    list.appendChild(card);
  });
}

function cardPayload(card) {
  const get = f => card.querySelector(`[data-field="${f}"]`);
  const name = get('name').value.trim();
  const duration = Number(get('duration_ms').value);
  const initial = get('initial').value;
  const keepStart = Number(get('keep_start_ms').value);
  const keepEnd = Number(get('keep_end_ms').value);
  const swText = get('switches_ms').value;

  const markInvalid = (field, msg) => {
    const input = get(field);
    input.classList.add('input-invalid');
    const errEl = card.querySelector(`[data-error-for="${field}"]`);
    if (errEl) errEl.textContent = msg || '';
  };
  const clearInvalid = () => {
    card.querySelectorAll('.input-invalid').forEach(el => el.classList.remove('input-invalid'));
    card.querySelectorAll('[data-error-for]').forEach(el => { el.textContent = ''; });
  };
  clearInvalid();

  if (!name) { markInvalid('name', '名称不能为空'); return { error: '片段名称不能为空' }; }
  if (!Number.isInteger(duration) || duration < 1) { markInvalid('duration_ms', '时长需为正整数'); return { error: '时长需为正整数' }; }
  if (![0, 1].includes(keepStart) && (!Number.isInteger(keepStart) || keepStart < 0)) {
    markInvalid('keep_start_ms', '起点需为非负整数'); return { error: '保留起点不合法' };
  }
  if (!Number.isInteger(keepEnd) || keepEnd < 1) { markInvalid('keep_end_ms', '终点需为正整数'); return { error: '保留终点不合法' }; }
  if (keepStart >= duration) { markInvalid('keep_start_ms', `起点必须小于时长 ${duration}`); return { error: '保留起点超出时长' }; }
  if (keepEnd > duration) { markInvalid('keep_end_ms', `终点不能超过时长 ${duration}`); return { error: '保留终点超出时长' }; }
  if (keepStart >= keepEnd) { markInvalid('keep_end_ms', '必须满足 起点 < 终点'); return { error: '保留区间要求起点 < 终点' }; }
  const parsed = parseSwitchText(swText, duration);
  if (parsed.error) { markInvalid('switches_ms', parsed.error); return { error: parsed.error }; }

  return {
    payload: {
      name, duration_ms: duration, initial,
      switches_ms: swText,
      keep_start_ms: keepStart, keep_end_ms: keepEnd,
    },
  };
}

function flashSaveHint(text) {
  let hint = $('#saveHint');
  if (!hint) {
    hint = document.createElement('span');
    hint.id = 'saveHint';
    hint.className = 'save-hint';
    $('#segmentsTitle').insertAdjacentElement('afterend', hint);
  }
  hint.textContent = `✓ ${text}`;
  hint.style.opacity = '1';
  clearTimeout(flashSaveHint._t);
  flashSaveHint._t = setTimeout(() => { hint.style.opacity = '0'; }, 1800);
}

async function saveCard(card) {
  const sid = card.dataset.sid;
  const result = cardPayload(card);
  if (result.error) { toast(result.error, 'error'); return; }
  try {
    state = await api(`/api/segments/${encodeURIComponent(sid)}`, {
      method: 'PUT', body: JSON.stringify(result.payload),
    });
    renderAll();
    flashSaveHint('剪口已保存，时间线已更新');
  } catch (err) {
    toast(err.message, 'error');
    await loadState();
  }
}

async function reorderIds(ids) {
  try {
    state = await api('/api/reorder', { method: 'POST', body: JSON.stringify({ order: ids }) });
    renderAll();
    flashSaveHint('排序已保存');
  } catch (err) {
    toast(err.message, 'error');
    await loadState();
  }
}

/* ---------------- 时间线 ---------------- */

function renderTimeline() {
  const track = $('#timeline');
  const tl = state.timeline;
  const total = tl.total_ms || 1;
  const dense = liveDenseIds(tl);
  const queryHitIds = new Set((queryData && queryData.switches || []).map(s => s.id));

  track.innerHTML = '';

  const layers = document.createElement('div');
  layers.className = 'tl-pieces';
  tl.pieces.forEach((p, i) => {
    const block = document.createElement('div');
    block.className = `tl-piece palette-${i % 4}`;
    block.style.left = `${p.film_start_ms / total * 100}%`;
    block.style.width = `${Math.max(p.kept_ms / total * 100, 0.35)}%`;
    block.title = `${p.name}：成片 ${p.film_start_ms}–${p.film_end_ms} ms；保留原片 [${p.keep_start_ms}, ${p.keep_end_ms})；开头${p.head_label} / 末态${p.tail_label}`;
    block.innerHTML = `<div style="min-width:0">
        <div class="tl-piece-name">${esc(p.order + 1)}. ${esc(p.name)}</div>
        <div class="tl-piece-range">${fmtAxis(p.film_start_ms)}–${fmtAxis(p.film_end_ms)}</div>
      </div>`;
    layers.appendChild(block);
  });
  track.appendChild(layers);

  if (queryTime !== null) {
    const ql = Math.min(queryTime, total) / total * 100;
    const qw = Math.max(0, Math.min(1000, total - Math.min(queryTime, total))) / total * 100;
    const win = document.createElement('div');
    win.className = 'tl-window';
    win.style.left = `${ql}%`;
    win.style.width = `${qw}%`;
    track.appendChild(win);

    const cursor = document.createElement('div');
    cursor.className = 'tl-cursor';
    cursor.style.left = `${Math.min(queryTime, total) / total * 100}%`;
    cursor.dataset.label = `${queryTime}ms`;
    track.appendChild(cursor);
  }

  tl.switches.forEach(sw => {
    const m = document.createElement('button');
    m.type = 'button';
    m.className = `tl-marker kind-${sw.kind}` +
      (dense.ids.has(sw.id) ? ' in-dense' : '') +
      (queryHitIds.has(sw.id) ? ' in-query' : '');
    m.style.left = `${sw.time_ms / total * 100}%`;
    m.title = `第 ${sw.order} 次切换｜${sw.kind_label}｜成片 ${sw.time_ms} ms\n${sw.position_label}\n${sw.change_text}`;
    m.setAttribute('aria-label', m.title.replace(/\n/g, '；'));
    m.addEventListener('click', (ev) => {
      ev.stopPropagation();
      setQueryTime(sw.time_ms);
    });
    track.appendChild(m);
  });

  // 轴刻度
  const axis = $('#timelineAxis');
  axis.innerHTML = '';
  [0, 0.25, 0.5, 0.75, 1].forEach(r => {
    const lab = document.createElement('span');
    lab.className = 'tl-tick-label';
    lab.style.left = `${r * 100}%`;
    lab.textContent = fmtAxis(total * r);
    if (r === 0) lab.style.transform = 'none';
    if (r === 1) lab.style.transform = 'translateX(-100%)';
    axis.appendChild(lab);
  });
}

async function setQueryTime(ms) {
  queryTime = Math.max(0, Math.round(ms));
  const input = $('#queryTimeInput');
  if (document.activeElement !== input) input.value = String(queryTime);
  renderTimeline();
  await runQuery(queryTime);
}

async function runQuery(ms, opts = {}) {
  const rangeEl = $('#queryRange');
  const resultEl = $('#queryResult');
  try {
    queryData = await api('/api/query', { method: 'POST', body: JSON.stringify({ time_ms: ms }) });
    renderTimeline();
    renderQueryResult();
  } catch (err) {
    if (!opts.silent) toast(err.message, 'error');
    resultEl.innerHTML = `<p class="muted" style="color:var(--danger)">查询失败：${esc(err.message)}</p>`;
  }
}

function renderQueryResult() {
  const resultEl = $('#queryResult');
  const rangeEl = $('#queryRange');
  if (!queryData) return;
  const { click_ms, range_end_ms, count, switches, total_ms } = queryData;
  rangeEl.textContent = `查询区间 [${fmtMs(click_ms)}, ${fmtMs(range_end_ms)})${total_ms ? `（成片总长 ${fmtMs(total_ms)}）` : ''}`;
  if (click_ms > total_ms) {
    resultEl.innerHTML = `<p class="muted" style="color:var(--warn)">点击时刻 ${fmtMs(click_ms)} 已超出成片总时长 ${fmtMs(total_ms)}，随后一秒内没有切换。</p>`;
    return;
  }
  if (count === 0) {
    resultEl.innerHTML = `<p class="muted">随后 1 秒内（${fmtMs(click_ms)} ~ ${fmtMs(range_end_ms)}，不含右端点）没有明暗切换。</p>`;
    return;
  }
  resultEl.innerHTML = `<p class="muted" style="margin-bottom:8px">找到 <strong>${count}</strong> 次切换（当前剪法实时计算）：</p>` +
    switches.map(sw => `
      <div class="query-hit">
        <span class="qh-time">${sw.time_ms} ms</span>
        <span><span class="kind-tag ${sw.kind}">${sw.kind_label}</span></span>
        <span class="qh-loc">
          <span class="pos-main">${esc(sw.position_label)}</span>
          <small>第 ${sw.order} 次切换 · ${esc(sw.change_text)}</small>
        </span>
        <span class="qh-change">${changeHtml(sw)}</span>
      </div>`).join('');
}

/* ---------------- 全片复核结果 ---------------- */

function renderReview() {
  const statusEl = $('#reviewStatus');
  const listEl = $('#warningList');
  const review = state.review;
  const fresh = state.review_fresh;

  if (state.passed) {
    statusEl.innerHTML = `<div class="status-line ok">✓ 当前剪法 v${state.version} 已通过：全片复核查完且无预警。此后一旦修改排序或剪口，通过标记会自动失效，需重新复核。</div>`;
  } else if (fresh && review) {
    if (review.warning_count === 0) {
      statusEl.innerHTML = `<div class="status-line ok">✓ 全片复核完成（剪法 v${review.version}，${esc(review.ran_at)}）：共 ${review.switch_count} 次切换，<strong>未发现</strong>连续四次首末不足 1000 ms 的窗口。可点击右上角「标记为通过」。</div>`;
    } else {
      statusEl.innerHTML = `<div class="status-line bad">⚠ 全片复核完成（剪法 v${review.version}，${esc(review.ran_at)}）：共 ${review.switch_count} 次切换，发现 <strong>${review.warning_count}</strong> 组过密四连。请在左侧调整剪口或排序后重新复核。</div>`;
    }
  } else if (review) {
    statusEl.innerHTML = `<div class="status-line stale">⏳ 当前剪法为 v${state.version}，上次全片复核基于 v${review.version}（${esc(review.ran_at)}），结果已过期。左侧仍可继续改剪口；请重新点击「全片复核」。下方先展示旧结果供对照。</div>`;
  } else {
    statusEl.innerHTML = `<div class="status-line idle">尚未进行全片复核。点击「全片复核」后才会按当前剪法列出全部过密四连；在此之前「标记为通过」不可用。</div>`;
  }

  if (!review || !review.warnings.length) {
    listEl.innerHTML = fresh && review && review.warning_count === 0
      ? `<div class="empty-warnings">✓ 没有预警：当前剪法下不存在连续四次切换首末相隔不足 1000 ms 的情况。</div>`
      : '';
    return;
  }

  listEl.classList.toggle('stale-results', !fresh);
  listEl.innerHTML = review.warnings.map((w, wi) => `
    <article class="warning-card" ${fresh ? '' : 'style="opacity:.72"'}>
      <h3>
        预警 ${wi + 1}：连续四次切换过密
        <span class="kind-tag ${fresh ? 'dense' : 'splice'}">首末相隔 ${w.span_ms} ms &lt; ${w.threshold_ms} ms</span>
        ${fresh ? '' : '<span class="kind-tag splice">旧剪法 v' + review.version + ' 结果</span>'}
      </h3>
      <p class="warning-meta">
        对应成片第 ${w.seq_start}–${w.seq_end} 次切换；四次位置的成片时刻为
        ${w.first_time_ms}、${w.switches[1].time_ms}、${w.switches[2].time_ms}、${w.last_time_ms} ms。
      </p>
      <table class="warn-pos-table">
        <thead><tr><th style="width:42px">次序</th><th style="width:96px">成片时刻</th><th style="width:92px">位置类型</th><th>位置（原片时刻 / 拼接处）与明暗变化</th></tr></thead>
        <tbody>
          ${w.switches.map((sw, i) => `
            <tr class="is-${sw.kind}">
              <td class="t">${w.seq_start + i}</td>
              <td class="t">${sw.time_ms} ms</td>
              <td><span class="kind-tag ${sw.kind}">${sw.kind_label}</span></td>
              <td>
                <div class="pos-main">${esc(sw.position_label)}</div>
                <div class="pos-detail">${esc(sw.location_detail)}</div>
                <div style="margin-top:3px">${changeHtml(sw)}</div>
              </td>
            </tr>`).join('')}
        </tbody>
      </table>
    </article>`).join('');
}

/* ---------------- 明细表 ---------------- */

function renderTables() {
  const tl = state.timeline;
  const dense = liveDenseIds(tl);
  const body = $('#switchTableBody');
  body.innerHTML = tl.switches.map(sw => `
    <tr class="${dense.ids.has(sw.id) ? 'row-dense' : ''}">
      <td class="num">${sw.order}</td>
      <td class="num">${sw.time_ms} ms</td>
      <td><span class="kind-tag ${sw.kind}">${sw.kind_label}</span></td>
      <td class="pos-cell">
        <div class="pos-main">${esc(sw.position_label)}</div>
        <div class="pos-sub">${esc(sw.location_detail)}</div>
      </td>
      <td>${changeHtml(sw)}</td>
    </tr>`).join('') || `<tr><td colspan="5" class="muted">当前剪法没有任何明暗切换。</td></tr>`;

  const pbody = $('#pieceTableBody');
  pbody.innerHTML = tl.pieces.map(p => `
    <tr>
      <td class="num">${p.order + 1}</td>
      <td><strong>${esc(p.name)}</strong></td>
      <td class="num">${p.source_duration_ms} ms</td>
      <td class="num">[${p.keep_start_ms}, ${p.keep_end_ms})</td>
      <td class="num">${p.kept_ms} ms</td>
      <td>${stateChip(p.head_state)} <small>${p.head_label}</small></td>
      <td>${stateChip(p.tail_state)} <small>${p.tail_label}</small></td>
      <td class="num">${p.film_start_ms}–${p.film_end_ms} ms</td>
    </tr>`).join('') || `<tr><td colspan="8" class="muted">还没有片段，请先添加。</td></tr>`;
}

/* ---------------- 帧指令排表 ---------------- */

const ROUND_LABEL = { exact: '恰好整帧', floor: '向下取整', ceil: '向上取整' };

function scheduleKindTag(kind) {
  if (kind === 'splice') return '<span class="kind-tag splice">拼接处</span>';
  if (kind === 'source') return '<span class="kind-tag source">原片时刻</span>';
  return '<span class="kind-tag">初始</span>';
}

function renderScheduleRows(rows) {
  const body = $('#scheduleTableBody');
  body.innerHTML = rows.map(r => `
    <tr class="${r.kind === 'initial' ? 'row-initial' : ''}">
      <td class="num"><strong>${r.frame}</strong></td>
      <td>${stateChip(r.target)}</td>
      <td class="num">${r.kind === 'initial' ? '0 ms（第 0 帧）' : `${Number(r.time_ms).toLocaleString('zh-CN')} ms`}</td>
      <td>${r.kind === 'initial' ? '—' : esc(ROUND_LABEL[r.rounding] || r.rounding)}</td>
      <td class="pos-cell">
        <div>${scheduleKindTag(r.kind)}</div>
        <div class="pos-main">${esc(r.source)}</div>
      </td>
    </tr>`).join('');
}

function renderSchedule() {
  const btn = $('#btnSchedule');
  const dl = $('#btnDownloadCsv');
  const fpsSel = $('#scheduleFps');
  const hint = $('#scheduleHint');
  const statusEl = $('#scheduleStatus');
  const blockedEl = $('#scheduleBlocked');
  const wrap = $('#scheduleTableWrap');
  const selectedFps = Number(fpsSel.value);
  const schedule = state.schedule;
  const fresh = state.schedule_fresh;

  hint.textContent = '';
  blockedEl.innerHTML = '';
  wrap.hidden = true;
  dl.disabled = true;
  btn.disabled = !state.passed;
  btn.title = state.passed
    ? `按 ${selectedFps} 帧/秒对当前已通过剪法排表`
    : '需要先全片复核、零预警并「标记为通过」后才能排表';

  if (!state.passed) {
    statusEl.innerHTML = `<div class="status-line idle">排表仅对<strong>已通过</strong>的剪法开放：请先完成③全片复核并标记通过，再选择帧率排表。</div>`;
    return;
  }

  if (!schedule || !fresh) {
    statusEl.innerHTML = `<div class="status-line idle">当前剪法（v${state.version}）尚未排表${schedule ? '，旧排表随剪法修改/恢复示例已失效' : ''}。选择帧率后点击「排表」；改剪法、恢复示例或换帧率后都需重新排表才能下载。</div>`;
    return;
  }

  const fpsMismatch = Number(schedule.fps) !== selectedFps;
  if (schedule.feasible) {
    statusEl.innerHTML = `<div class="status-line ok">
        ✓ 排表完成（剪法 v${schedule.version}，${schedule.fps} 帧/秒，${esc(schedule.ran_at)}）：
        成片 ${schedule.total_ms.toLocaleString('zh-CN')} ms → 共 <strong>${schedule.total_frames}</strong> 帧
        （末帧 ${schedule.total_frames - 1}），保留 <strong>${schedule.switch_count}</strong> 次切换
        （原片时刻与拼接处均保留），指令 ${schedule.rows.length} 行（含第 0 帧初始明暗）。
      </div>`;
    wrap.hidden = false;
    renderScheduleRows(schedule.rows);
    if (fpsMismatch) {
      hint.textContent = `当前排表基于 ${schedule.fps} 帧/秒，帧率已选为 ${selectedFps} 帧/秒：请重新排表后再下载。`;
    } else {
      hint.textContent = `排表与所选帧率一致（${schedule.fps} 帧/秒），可下载 CSV。`;
      dl.disabled = false;
    }
    return;
  }

  // 排不出：指出卡住的切换，不提供下载
  const b = schedule.blocked || {};
  statusEl.innerHTML = `<div class="status-line bad">
      ⚠ 排不出合规帧表（${schedule.fps} 帧/秒，共 ${schedule.total_frames} 帧）：第 ${b.order ?? '?'} 次切换卡住，
      所有允许的帧位都不满足约束。请调整剪法后重新复核、通过并重新排表；<strong>此状态不提供 CSV 下载</strong>。
    </div>`;
  blockedEl.innerHTML = `
    <article class="warning-card">
      <h3>卡住的切换
        <span class="kind-tag ${b.kind === 'splice' ? 'splice' : 'source'}">${esc(b.kind_label || '')}</span>
      </h3>
      <table class="warn-pos-table">
        <tbody>
          <tr><td class="t">成片时刻</td><td><strong>${b.time_ms} ms</strong></td></tr>
          <tr><td class="t">精确帧位</td><td>${b.exact_frame} 帧（${schedule.fps} 帧/秒）</td></tr>
          <tr><td class="t">允许落到</td><td>第 ${(b.allowed_frames || []).join(' / ')} 帧（原时刻向上或向下取整）</td></tr>
          <tr><td class="t">约束要求</td><td>最早只能排第 ${b.required_min_frame} 帧，且须 0 &lt; 帧号 &lt; ${b.total_frames}、严格递增</td></tr>
          <tr><td class="t">原出处</td><td><div class="pos-main">${esc(b.position_label || '')}</div><div class="pos-detail">${esc(b.location_detail || '')}</div></td></tr>
          <tr><td class="t">明暗变化</td><td>${esc(b.change_text || '')}</td></tr>
        </tbody>
      </table>
      <ul class="blocked-reasons">
        ${(b.reasons || []).map(r => `<li>${esc(r)}</li>`).join('')}
      </ul>
    </article>`;
  if (Array.isArray(schedule.rows) && schedule.rows.length > 1) {
    wrap.hidden = false;
    renderScheduleRows(schedule.rows);
  }
}

async function runSchedule(btn) {
  const fps = Number($('#scheduleFps').value);
  const original = btn.textContent;
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner" style="display:inline-block;vertical-align:-3px;margin-right:6px"></span>排表中…';
  try {
    const data = await api('/api/schedule', { method: 'POST', body: JSON.stringify({ fps }) });
    state = data;
    renderAll();
    const r = data.schedule_result;
    if (r.feasible) {
      toast(`排表完成：${r.total_frames} 帧，含 ${r.switch_count} 次切换`, 'success');
    } else {
      toast('排不出合规帧表：已标出卡住的切换', 'error');
    }
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    btn.disabled = !state.passed;
    btn.textContent = original;
  }
}

async function downloadCsv() {
  const fps = $('#scheduleFps').value;
  try {
    const res = await fetch(`/api/schedule.csv?fps=${encodeURIComponent(fps)}`);
    if (!res.ok) {
      let msg = `下载失败（HTTP ${res.status}）`;
      try { msg = (await res.json()).error || msg; } catch (_) { /* 非 JSON */ }
      throw new Error(msg);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `light-commands-${fps}fps-v${state.version}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast('CSV 帧指令已下载', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ---------------- 动作 ---------------- */

async function runAnalyze(btn) {
  const original = btn ? btn.textContent : null;
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner" style="display:inline-block;vertical-align:-3px;margin-right:6px"></span>复核中…'; }
  try {
    const data = await api('/api/analyze', { method: 'POST' });
    state = data;
    renderAll();
    const r = data.review_result;
    if (r.warning_count > 0) toast(`复核完成：发现 ${r.warning_count} 组过密四连`, 'error');
    else toast('复核完成：当前剪法无过密预警', 'success');
  } catch (err) {
    toast(err.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = original; }
  }
}

async function runPass() {
  try {
    state = await api('/api/pass', { method: 'POST' });
    renderAll();
    toast('已标记为通过：当前剪法全片复核完成且无预警', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function runReset() {
  if (!window.confirm('恢复内置示例剪法？当前页面上的全部修改都会被清除。')) return;
  try {
    state = await api('/api/reset', { method: 'POST' });
    queryTime = null; queryData = null;
    $('#queryTimeInput').value = '';
    renderAll();
    toast('已恢复内置示例剪法', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function submitAddForm(ev) {
  ev.preventDefault();
  const form = ev.currentTarget;
  const errEl = $('#addError');
  errEl.textContent = '';
  const fd = new FormData(form);
  const payload = {
    name: String(fd.get('name') || '').trim(),
    duration_ms: Number(fd.get('duration_ms')),
    initial: String(fd.get('initial')),
    switches_ms: String(fd.get('switches_ms') || ''),
    keep_start_ms: Number(fd.get('keep_start_ms')),
    keep_end_ms: Number(fd.get('keep_end_ms')),
  };
  const duration = payload.duration_ms;
  const parsed = parseSwitchText(payload.switches_ms, Number.isInteger(duration) && duration > 0 ? duration : 1);
  if (parsed.error) { errEl.textContent = parsed.error; return; }
  if (!Number.isInteger(payload.duration_ms) || payload.duration_ms < 1) { errEl.textContent = '时长需为正整数'; return; }
  if (!(payload.keep_start_ms >= 0 && payload.keep_start_ms < payload.duration_ms)) { errEl.textContent = '保留起点需满足 0 ≤ 起点 < 时长'; return; }
  if (!(payload.keep_end_ms > payload.keep_start_ms && payload.keep_end_ms <= payload.duration_ms)) { errEl.textContent = '保留终点需满足 起点 < 终点 ≤ 时长'; return; }
  const btn = form.querySelector('button[type=submit]');
  btn.disabled = true;
  try {
    state = await api('/api/segments', { method: 'POST', body: JSON.stringify(payload) });
    form.reset();
    form.querySelector('[name=duration_ms]').value = '5000';
    form.querySelector('[name=keep_start_ms]').value = '0';
    form.querySelector('[name=keep_end_ms]').value = '5000';
    delete form.querySelector('[name=keep_end_ms]').dataset.touched;
    renderAll();
    toast('已添加片段', 'success');
  } catch (err) {
    errEl.textContent = err.message;
    toast(err.message, 'error');
  } finally {
    btn.disabled = false;
  }
}

function submitQueryInput() {
  const raw = $('#queryTimeInput').value.trim();
  if (raw === '') { toast('请先输入或点击选择一个成片时刻', 'error'); return; }
  const ms = Number(raw);
  if (!Number.isInteger(ms) || ms < 0) { toast('成片时刻必须是非负整数毫秒', 'error'); return; }
  setQueryTime(ms);
}

/* ---------------- 事件绑定 ---------------- */

function bindEvents() {
  $('#btnAnalyze').addEventListener('click', (e) => runAnalyze(e.currentTarget));
  $('#btnAnalyze2').addEventListener('click', (e) => runAnalyze(e.currentTarget));
  $('#btnPass').addEventListener('click', runPass);
  $('#btnReset').addEventListener('click', runReset);
  $('#btnQuery').addEventListener('click', submitQueryInput);
  $('#btnSchedule').addEventListener('click', (e) => runSchedule(e.currentTarget));
  $('#btnDownloadCsv').addEventListener('click', downloadCsv);
  $('#scheduleFps').addEventListener('change', renderSchedule);
  $('#queryTimeInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') submitQueryInput(); });
  $('#addForm').addEventListener('submit', submitAddForm);

  // 添加表单：未手动改过保留终点时，让它默认跟随时长
  const addDur = $('#addForm [name=duration_ms]');
  const addEnd = $('#addForm [name=keep_end_ms]');
  addDur.addEventListener('input', () => { if (!addEnd.dataset.touched) addEnd.value = addDur.value; });
  addEnd.addEventListener('change', () => { addEnd.dataset.touched = '1'; });

  const list = $('#segmentList');

  // 字段修改自动保存
  list.addEventListener('change', (e) => {
    const card = e.target.closest('.seg-card');
    if (card && e.target.dataset.field) saveCard(card);
  });

  // 上移 / 下移 / 删除
  list.addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-action]');
    if (!btn) return;
    const card = e.target.closest('.seg-card');
    const sid = card.dataset.sid;
    const ids = state.segments.map(s => s.id);
    const idx = ids.indexOf(sid);
    const action = btn.dataset.action;
    if (action === 'up' && idx > 0) {
      [ids[idx - 1], ids[idx]] = [ids[idx], ids[idx - 1]];
      await reorderIds(ids);
    } else if (action === 'down' && idx < ids.length - 1) {
      [ids[idx + 1], ids[idx]] = [ids[idx], ids[idx + 1]];
      await reorderIds(ids);
    } else if (action === 'delete') {
      const seg = state.segments[idx];
      if (!window.confirm(`确定删除片段「${seg.name}」吗？该剪法会立即失效并需要重新复核。`)) return;
      try {
        state = await api(`/api/segments/${encodeURIComponent(sid)}`, { method: 'DELETE' });
        renderAll();
        toast('片段已删除', 'success');
      } catch (err) { toast(err.message, 'error'); }
    }
  });

  // 拖拽排序（从手柄发起）
  list.addEventListener('dragstart', (e) => {
    const card = e.target.closest('.seg-card');
    if (!card) return;
    if (!e.target.closest('.drag-handle')) { e.preventDefault(); return; }
    dragId = card.dataset.sid;
    card.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    try { e.dataTransfer.setData('text/plain', dragId); } catch (_) {}
  });
  list.addEventListener('dragend', () => {
    dragId = null;
    $$('.seg-card').forEach(c => c.classList.remove('dragging', 'drag-over'));
  });
  list.addEventListener('dragover', (e) => {
    const card = e.target.closest('.seg-card');
    if (!card || !dragId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const rect = card.getBoundingClientRect();
    const before = e.clientY < rect.top + rect.height / 2;
    $$('.seg-card').forEach(c => c.classList.remove('drag-over'));
    card.classList.add('drag-over');
    card.dataset.dropBefore = before ? '1' : '0';
  });
  list.addEventListener('drop', async (e) => {
    e.preventDefault();
    const card = e.target.closest('.seg-card');
    if (!card || !dragId) return;
    const targetId = card.dataset.sid;
    const before = card.dataset.dropBefore === '1';
    const ids = state.segments.map(s => s.id);
    const from = ids.indexOf(dragId);
    if (from === -1) return;
    ids.splice(from, 1);
    let to = ids.indexOf(targetId);
    if (!before) to += 1;
    ids.splice(to, 0, dragId);
    dragId = null;
    await reorderIds(ids);
  });

  // 时间线点击点查
  $('#timeline').addEventListener('click', (e) => {
    if (e.target.closest('.tl-marker')) return; // 标记自身处理
    const track = $('#timeline');
    const rect = track.getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    const ms = Math.round(ratio * state.timeline.total_ms);
    setQueryTime(ms);
  });
}

document.addEventListener('DOMContentLoaded', async () => {
  bindEvents();
  try {
    await loadState();
  } catch (err) {
    $('#statusBadge').textContent = '加载失败';
    toast(`无法加载复核状态：${err.message}`, 'error');
  }
});
