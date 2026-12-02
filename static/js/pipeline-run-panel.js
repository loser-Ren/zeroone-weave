/* 流水线执行面板：把「后台在跑的这次执行」变成看得见的过程。
 *
 * 为什么需要它
 * ------------
 * 编排和生成都在后端线程里（见 app/pipeline_runs.py 顶部说明），这本身是对的：
 * 关掉窗口、换台机器，任务都该接着跑。但「后台跑」一旦没有画面，就等于黑盒 ——
 * 用户看到「执行中」三个字等四十秒，分不清是在正常写、在复读任务要求、还是卡死了。
 *
 * 所以这个面板只做一件事：把后端已经吐出来的过程流（`/trace` 增量）画出来。
 * 它不持有任何状态 —— 关掉它任务照跑，重开它从偏移 0 回放整段历史，
 * 因为过程是 append-only 落盘的。面板是观察窗，不是执行器。
 *
 * 三条约定
 * --------
 * 1. 轮询一律带偏移：`?offset=N&wait=1.2`，新增多少读多少。整段重拉会在跑了几分钟后
 *    变成几 MB 的往返，而其中 99% 是已经画过的。
 * 2. 确认卡按 key 复用 DOM：用户正在改参数时若被轮询重建，输入就没了。
 *    只有「等的是哪一步 / 哪一类闸 / 第几次尝试」变了才重建。
 * 3. 自动跟随到底，但用户往上滚过就停 —— 抢滚动条比不滚更烦人。
 *
 * 数据形状见 app/routes_pipeline_runs.py：`{rows, offset, run}`。
 */
(() => {
  'use strict';

  const API = '/api';
  const CSS_HREF = '/static/css/pipeline-run-panel.css?v=' + (window.__ASSET_V__ || '');

  const RUN_LABEL = {
    pending: '待开始', running: '运行中', awaiting: '等你确认',
    paused: '已暂停', done: '已完成', failed: '失败', cancelled: '已取消',
  };
  const STEP_LABEL = {
    pending: '未开始', running: '跑着', done: '完成',
    failed: '失败', skipped: '跳过', stale: '上游变了',
  };
  const KIND_LABEL = { text: '文本', image: '图像', video: '视频', compose: '合成' };

  /* 过程行的样式与图标。后端只给 kind，前台只认这张表 ——
     新增一种事件（比如 image 的进度百分比）时加一行就够。 */
  const EV = {
    create: { cls: 'is-meta', mark: '·' },
    start: { cls: 'is-meta', mark: '▶' },
    step: { cls: 'is-step', mark: '▶' },
    stage: { cls: 'is-stage', mark: '·' },
    delta: { cls: 'is-delta', mark: '' },
    step_done: { cls: 'is-ok', mark: '✓' },
    wait: { cls: 'is-wait', mark: '⏸' },
    resume: { cls: 'is-meta', mark: '▶' },
    pause: { cls: 'is-meta', mark: '⏸' },
    confirm: { cls: 'is-meta', mark: '✓' },
    error: { cls: 'is-bad', mark: '✕' },
    done: { cls: 'is-ok', mark: '✓' },
    cancel: { cls: 'is-meta', mark: '■' },
    recover: { cls: 'is-bad', mark: '!' },
    trace_full: { cls: 'is-meta', mark: '·' },
  };

  const el = {};
  let runId = '';
  let offset = 0;
  let visible = false;
  let timer = 0;
  let seq = 0;                 // 每开一次面板 +1，用来丢弃上一轮的迟到响应
  let lastRun = null;
  let gateKey = '';
  let expanded = {};           // step_id -> true，展开看产物
  let products = {};           // step_id -> {key, text}：产物正文缓存，轮询不再是每次重拉
  let lastDelta = null;        // { step, node }：连续 delta 合并成一块
  let follow = true;

  // ---------------------------------------------------------------- 工具

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function sizeText(n) {
    n = Number(n) || 0;
    if (n >= 10000) return (n / 10000).toFixed(1) + ' 万字';
    if (n >= 1000) return (n / 1000).toFixed(1) + 'k 字';
    return n + ' 字';
  }

  function clockOf(at) {
    if (!at) return '';
    const d = new Date(Number(at) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleTimeString('zh-CN', { hour12: false });
  }

  function post(url, body) {
    return fetch(API + url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }).then(async (res) => {
      const text = await res.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch (_) { data = { detail: text }; }
      if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
      return data;
    });
  }

  function get(url) {
    return fetch(API + url, { cache: 'no-store' }).then(async (res) => {
      const text = await res.text();
      let data = {};
      try { data = text ? JSON.parse(text) : {}; } catch (_) { data = { detail: text }; }
      if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
      return data;
    });
  }

  function note(text, bad) {
    const box = el.notice;
    if (!box) return;
    box.textContent = text || '';
    box.classList.toggle('is-bad', !!bad);
    box.hidden = !text;
    if (text && !bad) {
      clearTimeout(note._t);
      note._t = setTimeout(() => { if (el.notice) el.notice.hidden = true; }, 2600);
    }
  }

  // ---------------------------------------------------------------- DOM

  function injectCss() {
    if (document.querySelector('link[data-prp]')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-prp', '1');
    document.head.appendChild(link);
  }

  function buildDom() {
    if (el.panel) return;
    const wrap = document.createElement('div');
    wrap.innerHTML = [
      '<aside class="prp" id="prp" hidden>',
      '  <header class="prp-head">',
      '    <span class="prp-pulse" id="prpPulse"></span>',
      '    <div class="prp-title"><b id="prpName">执行</b><small id="prpMeta">—</small></div>',
      '    <button class="prp-icon" id="prpMin" title="收起（任务继续在后台跑）">—</button>',
      '  </header>',
      '  <div class="prp-bar"><i id="prpBar"></i></div>',
      '  <ol class="prp-steps" id="prpSteps"></ol>',
      '  <div class="prp-gate" id="prpGate" hidden></div>',
      '  <div class="prp-live" id="prpLive"><div class="prp-idle">等待过程…</div></div>',
      '  <div class="prp-notice" id="prpNotice" hidden></div>',
      '  <footer class="prp-foot" id="prpFoot"></footer>',
      '</aside>',
      /* 画布顶栏的常驻条。面板是「想看过程时打开」，这条是「不打开也知道它在跑」
         —— 只在聊天里弹面板是不够的：执行跑完（或刷新过页面）之后画布上一片空白，
         用户会以为流程根本没跑过。原来那枚右下胶囊在这里被取代了：同一个状态
         显示两遍，画布上读起来更乱。 */
      '<button class="prp-runbar" id="prpRunbar" hidden title="这次执行的过程">',
      '  <span class="prp-runbar-dot"></span>',
      '  <span class="prp-runbar-text"><b id="prpRunbarMain">执行</b><em id="prpRunbarSub"></em></span>',
      '  <i class="prp-runbar-line"><i id="prpRunbarBar"></i></i>',
      '</button>',
    ].join('');
    while (wrap.firstChild) document.body.appendChild(wrap.firstChild);

    el.panel = document.getElementById('prp');
    el.pulse = document.getElementById('prpPulse');
    el.name = document.getElementById('prpName');
    el.meta = document.getElementById('prpMeta');
    el.bar = document.getElementById('prpBar');
    el.steps = document.getElementById('prpSteps');
    el.gate = document.getElementById('prpGate');
    el.live = document.getElementById('prpLive');
    el.notice = document.getElementById('prpNotice');
    el.foot = document.getElementById('prpFoot');
    el.runbar = document.getElementById('prpRunbar');
    el.runbarMain = document.getElementById('prpRunbarMain');
    el.runbarSub = document.getElementById('prpRunbarSub');
    el.runbarBar = document.getElementById('prpRunbarBar');

    // 顶栏右侧只放工具图标，这条读起来是「画布的状态」，所以排在最前面。
    const host = document.querySelector('.h3-top-right');
    if (host) host.insertBefore(el.runbar, host.firstChild);

    document.getElementById('prpMin').addEventListener('click', () => close());
    el.runbar.addEventListener('click', () => {
      if (visible) close();
      else if (runId) open(runId);
    });
    el.live.addEventListener('scroll', () => {
      follow = el.live.scrollTop + el.live.clientHeight >= el.live.scrollHeight - 48;
    });
    el.steps.addEventListener('click', onStepClick);
    el.gate.addEventListener('click', onGateClick);
    el.foot.addEventListener('click', onFootClick);
  }

  // ---------------------------------------------------------------- 开合

  function open(id) {
    buildDom();
    const next = String(id || '');
    // 从顶栏条恢复出来的 lastRun 是列表瘦身视图（没有 steps），
    // 不能拿它渲染面板，否则步骤区永远是空的。这种情况按「新开」处理。
    const switching = next !== runId || !lastRun || !Array.isArray(lastRun.steps);
    runId = next;
    visible = true;
    el.panel.hidden = false;
    if (el.runbar) el.runbar.classList.add('is-open');
    if (lastRun && !switching) paintBadge(lastRun);
    // 无条件作废上一轮循环：同一个 run 被重复 open（比如模型连调两次 status）
    // 时若只置 visible，就会有两个循环同时轮询，请求翻倍、过程行还会重复。
    seq += 1;
    clearTimeout(timer);
    if (switching) {
      offset = 0;
      lastRun = null;
      gateKey = '';
      lastDelta = null;
      follow = true;
      expanded = {};
      products = {};
      el.live.innerHTML = '<div class="prp-idle">连接中…</div>';
      el.gate.hidden = true;
      el.gate.innerHTML = '';
    }
    loop(seq);
  }

  function close() {
    visible = false;
    if (el.panel) el.panel.hidden = true;
    if (el.runbar) el.runbar.classList.remove('is-open');
    clearTimeout(timer);
  }

  function reopen() {
    if (!runId) return;
    buildDom();
    visible = true;
    el.panel.hidden = false;
    if (el.runbar) el.runbar.classList.add('is-open');
    loop(seq);
  }

  /* 顶栏条：把同一个 run 折成一行。列表接口给的是瘦身视图（`counts`），
     面板给的是带 `steps` 的完整视图，两种都要能吃。 */
  function paintBadge(run) {
    if (!el.runbar) return;
    const total = Number(run.total) || (run.steps || []).length || 0;
    const counts = run.counts || {};
    let done = Number(counts.done);
    if (Number.isNaN(done)) {
      done = (run.steps || []).filter((s) => s.status === 'done').length;
    }
    const status = String(run.status || '');
    const wait = run.waiting_step && typeof run.waiting_step === 'object' ? run.waiting_step : null;

    el.runbar.hidden = false;
    el.runbar.className = 'prp-runbar is-' + (status || 'idle') + (visible ? ' is-open' : '');
    let main = '执行 ' + done + '/' + total;
    let sub = RUN_LABEL[status] || '';
    if (status === 'running') {
      const cur = (run.steps || []).find((s) => s.status === 'running');
      sub = (cur && cur.name) || '正在生成';
    } else if (status === 'awaiting') {
      main = '等你确认';
      sub = (wait && wait.name) || (done + '/' + total);
    } else if (status === 'done') {
      main = done + '/' + total + ' 完成';
      sub = '';
    } else if (status === 'failed') {
      main = '执行失败';
      sub = '';
    } else if (status === 'paused') {
      main = '已暂停';
      sub = done + '/' + total;
    } else if (status === 'cancelled') {
      main = '已取消';
      sub = done + '/' + total;
    }
    el.runbarMain.textContent = main;
    el.runbarSub.textContent = sub;
    el.runbarBar.style.width = total ? Math.round((done / total) * 100) + '%' : '0%';
    el.runbar.title = (run.pipeline_name || '执行') + ' · ' + (RUN_LABEL[status] || status)
      + '（点开看过程）';
  }

  // ---------------------------------------------------------------- 轮询

  async function loop(my) {
    clearTimeout(timer);
    if (my !== seq || !visible) return;
    const wait = lastRun && lastRun.status === 'running' ? 1.2 : 0;
    try {
      const data = await get('/pipeline-runs/' + encodeURIComponent(runId)
        + '/trace?offset=' + offset + '&wait=' + wait);
      if (my !== seq || !visible) return;
      if (data.run) {
        lastRun = data.run;
        renderRun(data.run);
      }
      if (data.rows && data.rows.length) appendRows(data.rows);
      if (typeof data.offset === 'number') offset = data.offset;
      el.panel.classList.remove('is-error');
    } catch (err) {
      if (my !== seq || !visible) return;
      el.panel.classList.add('is-error');
      note('读不到执行进度：' + err.message, true);
    }
    if (my !== seq || !visible) return;
    const busy = lastRun && (lastRun.status === 'running' || lastRun.status === 'awaiting');
    timer = setTimeout(() => loop(my), busy ? 120 : 1200);
  }

  // ---------------------------------------------------------------- 渲染：头部与步骤

  function renderRun(run) {
    const total = run.total || (run.steps || []).length;
    const done = (run.steps || []).filter((s) => s.status === 'done').length;
    el.name.textContent = run.pipeline_name || run.pipeline_id || '执行';
    el.meta.textContent = done + '/' + total + ' · ' + (RUN_LABEL[run.status] || run.status)
      + (run.error ? ' · ' + run.error : '');
    el.meta.title = run.error || '';
    el.panel.dataset.state = run.status || '';
    el.pulse.className = 'prp-pulse is-' + (run.status || 'idle');
    el.bar.style.width = total ? Math.round((done / total) * 100) + '%' : '0%';
    renderSteps(run);
    renderGate(run);
    renderFoot(run);
    paintBadge(run);
  }

  function renderSteps(run) {
    const keep = el.steps.scrollTop;
    const rows = (run.steps || []).map((s) => {
      const wait = s.waiting ? (s.waiting === 'params' ? '等参数' : '等确认') : '';
      const tag = wait || (STEP_LABEL[s.status] || s.status);
      const bits = [tag];
      if (s.chars) bits.push(sizeText(s.chars));
      if (s.attempt > 1) bits.push('第 ' + s.attempt + ' 次');
      if (s.kind) bits.push(KIND_LABEL[s.kind] || s.kind);
      // 「跑这步」只在整条链没在动的时候给：awaiting / running 时点它会和
      // 正在跑的那一步抢游标，看着像点了没反应。
      const canRun = ['pending', 'paused', 'failed', 'stale'].indexOf(s.status) >= 0
        && ['pending', 'paused', 'failed'].indexOf(run.status) >= 0;
      const open = !!expanded[s.id];
      return [
        '<li class="prp-step is-' + esc(s.status || 'pending') + (wait ? ' is-waiting' : '') + '"',
        ' data-step="' + esc(s.id) + '" data-toggle="' + (open ? '1' : '0') + '">',
        '  <span class="prp-st-dot"></span>',
        '  <span class="prp-st-name">' + esc(s.name) + '</span>',
        '  <span class="prp-st-tag">' + esc(bits.join(' · ')) + '</span>',
        canRun ? '  <button class="prp-chip" data-act="only" data-step="' + esc(s.id)
          + '" title="只跑这一步">跑这步</button>' : '',
        '  <span class="prp-st-caret">' + (open ? '▾' : '▸') + '</span>',
        open ? '  <div class="prp-st-body" data-body="' + esc(s.id) + '">'
          + (products[s.id] || '<div class="prp-idle">加载产物…</div>') + '</div>' : '',
        '</li>',
      ].join('');
    });
    el.steps.innerHTML = rows.join('') || '<li class="prp-idle">这个执行没有步骤</li>';
    el.steps.scrollTop = keep;
    (run.steps || []).forEach((s) => { if (expanded[s.id]) ensureProduct(s); });
  }

  /* 产物按「状态 + 字数 + 第几次」认版本：这三个没变就不用重拉。
     轮询每 120ms 一次，每轮都把展开的产物整段重拉等于自己做 DoS。 */
  function ensureProduct(s) {
    const key = [s.status, s.chars, s.attempt, s.error || ''].join('|');
    const hit = products[s.id];
    if (hit && hit.key === key) return;
    const sid = s.id;
    get('/pipeline-runs/' + encodeURIComponent(runId) + '/step/' + encodeURIComponent(sid))
      .then((data) => {
        products[sid] = { key: key, html: productHtml(data) };
        const box = el.steps.querySelector('[data-body="' + sid + '"]');
        if (box) box.innerHTML = products[sid].html;
      })
      .catch((err) => {
        products[sid] = { key: key, html: '<div class="prp-st-err">' + esc(err.message) + '</div>' };
      });
  }

  /* 产物渲染：生成类（图/视频/音频）给缩略图和「放上画布」，文本类给正文。
     没有「放上画布」这一下，用户看到图之后还要手动存盘、再拖进画布 ——
     跑到这里等于白跑一趟。落地走 __cagent 的 asset 通道，不直接改节点树。 */
  function productHtml(data) {
    const art = data.artifacts && typeof data.artifacts === 'object' ? data.artifacts : {};
    const items = Array.isArray(art.items) ? art.items.filter((it) => it && it.url) : [];
    const body = data.text || (items.length ? '' : (data.artifacts ? JSON.stringify(data.artifacts, null, 2) : ''));
    let html = '';
    if (data.error) html += '<div class="prp-st-err">' + esc(data.error) + '</div>';
    if (items.length) {
      html += '<div class="prp-thumbs">' + items.map(thumbHtml).join('') + '</div>';
    } else if (body) {
      html += '<pre>' + esc(body) + '</pre>';
    }
    return html || '<div class="prp-idle">（这一步还没有产物）</div>';
  }

  function thumbHtml(item) {
    const url = String(item.url || '');
    const kind = String(item.kind || 'image');
    const name = String(item.name || url.split('/').pop() || '产');
    const safe = esc(url);
    const label = esc(name);
    let media = '';
    if (kind === 'video') {
      media = '<video src="' + safe + '" controls preload="metadata" playsinline></video>';
    } else if (kind === 'audio') {
      media = '<audio src="' + safe + '" controls preload="none"></audio>';
    } else {
      media = '<a href="' + safe + '" target="_blank" rel="noreferrer">'
        + '<img src="' + safe + '" loading="lazy" alt="' + label + '"></a>';
    }
    return '<figure class="prp-thumb">' + media
      + '<figcaption><span title="' + label + '">' + label + '</span>'
      + '<button class="prp-chip" data-act="to-canvas" data-url="' + safe
      + '" data-kind="' + esc(kind) + '" data-name="' + label + '">放上画布</button>'
      + '</figcaption></figure>';
  }

  // ---------------------------------------------------------------- 渲染：闸门卡

  function renderGate(run) {
    const wait = run.waiting_step;
    if (!wait) {
      gateKey = '';
      el.gate.hidden = true;
      el.gate.innerHTML = '';
      return;
    }
    const step = (run.steps || []).find((s) => s.id === wait.id) || {};
    const key = [wait.id, wait.waiting, step.attempt || 0, step.status, run.status].join('|');
    if (key === gateKey) return;        // 同一道闸：不重建，别把用户改到一半的输入冲掉
    gateKey = key;
    el.gate.hidden = false;

    const noteText = step.gate_note || '';
    const params = step.params && Object.keys(step.params).length
      ? JSON.stringify(step.params, null, 2) : '{}';

    if (wait.waiting === 'params') {
      el.gate.innerHTML = [
        '<div class="prp-gate-card">',
        '  <b>「' + esc(step.name || wait.name) + '」跑之前先定参数</b>',
        noteText ? '  <p class="prp-gate-note">' + esc(noteText) + '</p>' : '',
        step.gate_groups && step.gate_groups.length
          ? '  <p class="prp-gate-hint">可选：' + step.gate_groups.map((g) => {
            const opts = (g.options || []).map((o) => o.label || o.value).join(' / ');
            return esc(g.label || g.key) + (opts ? '（' + esc(opts) + '）' : '');
          }).join('，') + '</p>' : '',
        '  <textarea class="prp-json" data-field="params" spellcheck="false">' + esc(params) + '</textarea>',
        '  <div class="prp-gate-acts">',
        '    <button class="prp-btn is-primary" data-act="approve">确认，开始跑</button>',
        '    <button class="prp-btn" data-act="approve-hold">确认，先别跑</button>',
        '  </div>',
        '</div>',
      ].join('');
      return;
    }

    // result 闸：产物已经出来了，决定留不留、要不要重跑
    const prev = step.preview || '';
    el.gate.innerHTML = [
      '<div class="prp-gate-card">',
      '  <b>「' + esc(step.name || wait.name) + '」跑完了，看要不要留</b>',
      noteText ? '  <p class="prp-gate-note">' + esc(noteText) + '</p>' : '',
      step.status === 'stale'
        ? '  <p class="prp-gate-hint">上游改过了，这份产物可能已经过期。</p>' : '',
      '  <textarea class="prp-json prp-json-big" data-field="artifacts" spellcheck="false">'
        + esc(prev) + '</textarea>',
      '  <div class="prp-gate-acts">',
      '    <button class="prp-btn is-primary" data-act="approve-result">用它，继续往下</button>',
      step.status === 'stale' ? '    <button class="prp-btn" data-act="keep">沿用旧的，别重跑</button>' : '',
      '    <button class="prp-btn is-danger" data-act="rerun">不要，重跑这一步</button>',
      '  </div>',
      '</div>',
    ].join('');
    const box = el.gate.querySelector('[data-field="artifacts"]');
    if (box) bindArtifactBox(box, prev);
    // 产物比预览长：异步补全文再让人改。直接拿 6000 字的预览当编辑底稿，
    // 用户改完一提交，后面几万字就没了 —— 这是会真丢内容的坑。
    if (box && Number(step.chars || 0) > prev.length) loadFullArtifact(step.id, box);
  }

  function bindArtifactBox(box, base) {
    box.dataset.base = base;
    box.addEventListener('input', () => { box.dataset.touched = '1'; });
  }

  function loadFullArtifact(sid, box) {
    get('/pipeline-runs/' + encodeURIComponent(runId) + '/step/' + encodeURIComponent(sid))
      .then((data) => {
        const full = data.text || '';
        if (!box.isConnected || box.dataset.touched === '1') return;
        box.value = full;                 // 没动过才补，别把正在输入的内容冲掉
        box.dataset.base = full;
      })
      .catch(() => {});
  }

  // ---------------------------------------------------------------- 渲染：底部动作

  function renderFoot(run) {
    const st = run.status;
    const acts = [];
    // 停在闸上时，动作在确认卡里：底部再放一颗「继续跑」是两颗主按钮打架，
    // 而且点了也只是回到同一张卡（闸没表态，状态机原地不动）。
    const onGate = !!run.waiting_step;
    if (st === 'running') acts.push('<button class="prp-btn" data-act="pause">暂停</button>');
    if (!onGate && (st === 'paused' || st === 'awaiting')) acts.push('<button class="prp-btn is-primary" data-act="resume">继续跑</button>');
    if (st === 'pending') acts.push('<button class="prp-btn is-primary" data-act="resume">开跑</button>');
    if (st !== 'done' && st !== 'cancelled') acts.push('<button class="prp-btn is-danger" data-act="cancel">取消</button>');
    if (st === 'failed') acts.push('<button class="prp-btn" data-act="retry">从断点重跑</button>');
    acts.push('<button class="prp-btn" data-act="close">收起</button>');
    el.foot.innerHTML = acts.join('');
  }

  // ---------------------------------------------------------------- 渲染：过程流

  function appendRows(rows) {
    const idle = el.live.querySelector('.prp-idle');
    if (idle) idle.remove();
    rows.forEach((row) => {
      const kind = String(row.kind || 'log');
      const meta = EV[kind] || EV.stage;

      if (kind === 'delta') {
        const step = String(row.step || '');
        // 连续 delta 拼进同一块：每个 60 字的片段都新建一段的话，
        // 一屏就是几十个碎块，读起来像被切碎的句子。
        if (lastDelta && lastDelta.step === step && lastDelta.node.isConnected) {
          lastDelta.node.textContent += String(row.text || '');
        } else {
          const pre = document.createElement('pre');
          pre.className = 'prp-delta';
          pre.textContent = String(row.text || '');
          el.live.appendChild(pre);
          lastDelta = { step: step, node: pre };
        }
        scrollLive();
        return;
      }

      lastDelta = null;
      const line = document.createElement('div');
      line.className = 'prp-ev ' + meta.cls;
      const time = clockOf(row.at);
      const data = row.data || {};
      let extra = '';
      if (data.chars) extra = ' <em>' + esc(sizeText(data.chars)) + '</em>';
      else if (data.elapsed) extra = ' <em>' + esc(data.elapsed) + 's</em>';
      line.innerHTML = '<span class="prp-ev-t">' + esc(time) + '</span>'
        + '<span class="prp-ev-m">' + esc(meta.mark) + '</span>'
        + '<span class="prp-ev-x">' + esc(row.text) + extra + '</span>';
      el.live.appendChild(line);
      scrollLive();
    });
  }

  function scrollLive() {
    if (!follow) return;
    el.live.scrollTop = el.live.scrollHeight;
  }

  // ---------------------------------------------------------------- 交互

  /* 新节点可能落在视口外（空画布曾经必然如此；已有画布的 maxX+480 也可能）。
     用户刚点完「放上画布」，如果画布上什么都没变，他会以为失败 ——
     所以只在「不在视口里」时把视图对过去，本来就在眼前就不打扰。 */
  function revealNode(id) {
    const h3 = window.__h3;
    const st = h3 && h3.state;
    const board = document.getElementById('board');
    if (!st || !Array.isArray(st.nodes) || !board || !id) return;
    const n = st.nodes.find((x) => x.id === id);
    if (!n) return;
    const v = st.view || { x: 0, y: 0, s: 1 };
    const x = Number(n.x || 0) * v.s + v.x;
    const y = Number(n.y || 0) * v.s + v.y;
    const w = Number(n.w || 332) * v.s;
    const h = Number(n.h || 244) * v.s;
    const inside = x >= 0 && y >= 0
      && x + w <= board.clientWidth && y + h <= board.clientHeight;
    if (!inside && typeof h3.focusNode === 'function') h3.focusNode(id);
  }

  function onStepClick(e) {
    const toCanvas = e.target.closest('[data-act="to-canvas"]');
    if (toCanvas) {
      e.stopPropagation();
      const cg = window.__cagent;
      if (!cg || typeof cg.runTool !== 'function') {
        note('当前页没有画布能力，去画布页再放', true);
        return;
      }
      const url = toCanvas.getAttribute('data-url');
      toCanvas.disabled = true;
      // 走画布自己的 asset 通道（node.create → addAssetNode）：
      // 面板不认识节点结构，也不该认识 —— 它只递一次「这个文件要上画布」。
      cg.runTool('node.create', {
        node_type: 'asset', materials: [url],
        kind: toCanvas.getAttribute('data-kind') || 'image',
        name: toCanvas.getAttribute('data-name') || '',
      }).then((res) => {
        if (res && res.type === 'prompt') {
          // 画布不支持素材卡时会退化成空提示词节点 —— 那等于什么都没放，
          // 不如明说，别让用户以为已经落地了。
          toCanvas.disabled = false;
          note('这张画布不支持素材卡，产物在 /media 下，可手动拖入', true);
          return;
        }
        toCanvas.textContent = '已放上';
        revealNode(res && res.node_id);
        note('已放上画布' + (res && res.node_id ? '：' + res.node_id : ''));
        /* 面板 430px 宽，浮在画布右上 —— 新节点多半正好在它底下，
           用户点完「放上画布」只看到一块被挡住的边，等于没放。
           落地是这一步的终点：收起面板，让人直接看见节点；
           还要看过程就点顶栏那条，状态没丢。 */
        close();
      }).catch((err) => {
        toCanvas.disabled = false;
        note(err.message, true);
      });
      return;
    }
    const only = e.target.closest('[data-act="only"]');
    if (only) {
      e.stopPropagation();
      const sid = only.getAttribute('data-step');
      only.disabled = true;
      only.textContent = '…';
      // 「跑这步」= 从这一步跑到这一步。单步与整跑是同一条指令的两种边界，
      // 不在前台再定义一套「下一步」语义（见 pipeline_runs.start）。
      post('/pipeline-runs/' + encodeURIComponent(runId) + '/start', { only_step: sid })
        .then(() => { note('已让「' + sid + '」单独跑一次'); restartLoop(); })
        .catch((err) => { note(err.message, true); only.disabled = false; only.textContent = '跑这步'; });
      return;
    }
    const li = e.target.closest('[data-step]');
    if (!li) return;
    const sid = li.getAttribute('data-step');
    if (!sid) return;
    expanded[sid] = !expanded[sid];
    if (lastRun) renderSteps(lastRun);
  }

  function readJson(field, fallback) {
    const box = el.gate.querySelector('[data-field="' + field + '"]');
    if (!box) return fallback;
    const text = box.value.trim();
    if (!text) return fallback;
    try {
      return JSON.parse(text);
    } catch (_) {
      throw new Error('参数不是合法 JSON：检查引号与逗号');
    }
  }

  function readArtifactEdits(step) {
    const box = el.gate.querySelector('[data-field="artifacts"]');
    if (!box) return null;
    const text = box.value;
    if (!text.trim()) return null;
    // 比的是「框里最初的内容」，不是轮询拿到的预览：产物长于预览时，
    // 框里已经被补齐成全文，拿预览比会把「没改」误判成「改了」。
    const base = box.dataset.base != null ? box.dataset.base : '';
    if (text === base) return null;         // 没改就别覆盖产物
    // 只改正文：产物里可能还有 provider / model / chars 之类的元数据，
    // 用一段裸文本整体替换会把它们抹掉（后端按 `{text}` 单字段做合并）。
    return { artifacts: { text } };
  }

  function onGateClick(e) {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const act = btn.getAttribute('data-act');
    const step = (lastRun && lastRun.waiting_step) || null;
    if (!step) return;
    if (act === 'rerun') {
      send('/confirm', { step_id: step.id, action: 'rerun' });
      return;
    }
    if (act === 'keep') {
      send('/confirm', { step_id: step.id, action: 'keep' });
      return;
    }
    let edits = null;
    try {
      if (act === 'approve' || act === 'approve-hold') {
        // 「先别跑」也要带上改过的参数：否则用户改完点它，改动白改。
        const params = readJson('params', null);
        if (params && typeof params === 'object') edits = { params };
      } else if (act === 'approve-result') {
        edits = readArtifactEdits(step);
      }
    } catch (err) {
      note(err.message, true);
      return;
    }
    send('/confirm', {
      step_id: step.id,
      action: 'approve',
      auto_resume: act !== 'approve-hold',
      edits,
    });
  }

  function onFootClick(e) {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const act = btn.getAttribute('data-act');
    if (act === 'close') { close(); return; }
    if (act === 'pause') { send('/pause', {}); return; }
    if (act === 'resume') {
      // 两种「往前走」是两回事：`/resume` 是「从停下的地方继续」，后端只认
      // awaiting/paused；`/start` 才是「开始跑」。pending 的 run 还没开始过，
      // 走 resume 会被 409 顶回来 —— 而那颗按钮恰恰是面板自己渲染的「开跑」。
      if (!lastRun || lastRun.status === 'pending') {
        post('/pipeline-runs/' + encodeURIComponent(runId) + '/start', {})
          .then(() => restartLoop())
          .catch((err) => note(err.message, true));
        return;
      }
      send('/resume', {});
      return;
    }
    if (act === 'cancel') { send('/cancel', {}); return; }
    if (act === 'retry') {
      // 从断点重跑：交给 start 不带参数 —— 游标还停在失败那一步。
      post('/pipeline-runs/' + encodeURIComponent(runId) + '/start', {})
        .then(() => restartLoop())
        .catch((err) => note(err.message, true));
    }
  }

  function send(path, body) {
    return post('/pipeline-runs/' + encodeURIComponent(runId) + path, body)
      .then(() => restartLoop())
      .catch((err) => note(err.message, true));
  }

  /* 动作之后立刻再问一次：等 1.2 秒的长轮询会让「点了没反应」的感觉放大。
     `seq += 1` 不是为了重置状态，是为了让**正在飞的那次长轮询**作废 ——
     不作废的话它回来后又给自己排一个 timer，两个循环同时跑，请求翻倍。 */
  function restartLoop() {
    gateKey = '';
    seq += 1;
    clearTimeout(timer);
    loop(seq);
  }

  // ---------------------------------------------------------------- 对外

  window.__runPanel = {
    open,
    close,
    reopen,
    get runId() { return runId; },
    get visible() { return visible; },
    /* 供别处（AI 工具卡）判断「是不是已经在这个 run 上了」，避免重复清屏。 */
    watching(id) { return visible && String(id || '') === runId; },
  };

  injectCss();

  /* 画布 id 从哪来
   * ----------------
   * `window.__h3.state` 里**没有** `canvasId` 这个字段（之前那段恢复逻辑就是
   * 这么写的，所以永远拿不到 id、永远不显示 —— 顶栏条从来没出现过）。
   * 真实来源是 URL：`/h3/<id>`，旧链接用 `?id=`。画布对象加载完还有 `state.canvas.id`。
   * 按「URL → 已加载的画布对象」找，两者都没有就说明这页根本不在画布上。 */
  function canvasIdNow() {
    const m = location.pathname.match(/^\/h3\/([^/?#]+)\/?$/);
    if (m) return decodeURIComponent(m[1]);
    const q = location.search.match(/[?&]id=([^&?]+)/);
    if (q) return decodeURIComponent(q[1]);
    const st = window.__h3 && window.__h3.state;
    return String((st && st.canvas && st.canvas.id) || '');
  }

  /* 画布一打开就把顶栏条接上。
     `state.canvas` 要等画布 JSON 拉回来，所以先按 URL 挂、拿到 id 后再刷新一次
     —— 赌一次的结果就是「有时候有、有时候没有」。 */
  function restoreBadge(tries) {
    const cid = canvasIdNow();
    if (!cid) {
      if ((tries || 0) < 20) setTimeout(() => restoreBadge((tries || 0) + 1), 250);
      return;
    }
    buildDom();
    get('/pipeline-runs?canvas_id=' + encodeURIComponent(cid) + '&limit=1')
      .then((data) => {
        const run = (data.runs || [])[0];
        if (!run) return;
        runId = String(run.id);
        paintBadge(run);
      })
      .catch(() => {});
  }

  document.addEventListener('DOMContentLoaded', () => restoreBadge(0));
  // defer 脚本执行时 DOMContentLoaded 可能已经过了。
  if (document.readyState !== 'loading') restoreBadge(0);
})();
