/* canvas-exec-source.js —— 画布级执行源：顶栏 chip + 弹层
 *
 * 背景：渠道里登记了多台机器之后，「这条任务发给谁」散在三处 —— 节点参数条上的
 *   ⇄ pill（node.channelId，节点级）、渠道页的全局默认、以及应用页每个模型自己的
 *   渠道。画布上没有「这张画布整体用哪个渠道」的入口，想让整张画布都走某一台，
 *   只能逐个节点点 pill；渠道里有多台机器时也没法说「这张画布只用一台」。
 *
 * 口径（与后端 app_exec.channel_keys / _pin 同一份，显示与请求都只走 resolve()）：
 *   - 优先级：节点 n.channelId > 画布 settings.execChannel > 全局默认。
 *     请求里的 channel_id = 前两者里非空的那个；都空就不带（后端按全局算）。
 *   - 画布 settings.execNode = '<pid>:<endpoint_id>'：渠道内「只用一台（单发）」。
 *     只在 cid 等于画布渠道时随请求带 channel_node；钉的机器下线 / 不在渠道里
 *     → 后端 _pin 原样返回候选（回到自动分流），前端把下拉标成离线。
 *   - 「并发」指多条任务同时跑（全局 gen_concurrency，与设置页同一份）；
 *     渠道里多台机器时每条任务只派给最闲的一台，不存在同一条任务群发。
 *
 * 落点：顶栏右列一颗 chip（#execSrcBtn）→ 弹层 #xesPop（渠道单选 / 渠道内机器 /
 *   多任务并发 / 去渠道页）。请求侧包一层 window.fetch：本脚本在 h3.html 里排在
 *   其它包过 fetch 的补丁之后，所以是最外层 —— 改完 body 再交给它们（模型菜单会
 *   重建 payload，那边也把 channel_node 带上）。
 * 数据：GET /api/exec-channels、GET|PUT /api/gen-concurrency、state.canvas.settings。
 * 约束：不改基线 h3-canvas.js（R3）；按钮用 data-x / data-xch，避开基线 [data-act]
 *   与分组浮条 [data-a] 的委托；Esc 挂 window 捕获，抢在 dock / 框选的 document
 *   捕获之前，否则关一次弹层选中集就没了。逻辑与 DOM 分开装：测试用假 DOM 只跑
 *   逻辑（window.__execSrc），不碰顶栏。 */
(() => {
  'use strict';
  if (window.__execSrc) return;   // 测试里可能重复装载

  const H = () => window.__h3 || null;
  const esc = s => String(s ?? '').replace(/[&<>"]/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const liveOf = row => (row && Array.isArray(row.live_nodes)) ? row.live_nodes : [];

  /* ============================ 画布设置 ============================
     getter 不建对象：只是读一下就把 settings 建出来，会让每张老画布的存盘多一个
     空壳。写走 setCfg（基线写法 state.canvas.settings = {...spread, k: v}）。 */
  function cfg() {
    const h = H();
    return (h && h.state && h.state.canvas && h.state.canvas.settings) || null;
  }
  function canvasChannel() { const c = cfg(); return c ? String(c.execChannel || '').trim() : ''; }
  function canvasNode() { const c = cfg(); return c ? String(c.execNode || '').trim() : ''; }
  function setCfg(key, val) {
    const h = H();
    const cv = h && h.state && h.state.canvas;
    if (!cv) return;
    const next = Object.assign({}, cv.settings || {});
    if (val) next[key] = val; else delete next[key];
    cv.settings = next;
    try { h.scheduleSave && h.scheduleSave(); } catch (e) { /* 存盘尽力而为 */ }
  }

  /* ============================ 清单 / 并发 ============================ */
  const S = {
    every: null, rows: null, defId: '', defName: '', at: 0, loading: false, failed: false, ver: '',
    conc: null, concAt: 0, concBusy: false, concFail: false, concErr: ''
  };
  const FRESH_MS = 15000, FAIL_MS = 5000;

  function rowOf(id) {
    const k = String(id || '');
    return k && S.every ? S.every.find(r => r.id === k) || null : null;
  }
  function nameOf(id) { const r = rowOf(id); return (r && r.name) || String(id || ''); }
  function defaultName() { return S.defName || nameOf(S.defId) || ''; }
  function loaded() { return !!S.every; }

  /* 版本串：只有它变了才重画（2.5s 轮询不该每轮都重建弹层 DOM） */
  function ver() {
    const parts = (S.all || []).map(r => [r.id, r.enabled === false ? 0 : 1, r.name,
      liveOf(r).map(n => n.key).join(',')].join(':'));
    return [S.failed ? 1 : 0, S.defId, S.defName].concat(parts).join('|');
  }
  function applyChannels(d) {
    const every = ((d && d.channels) || []).filter(c => c && c.id);
    S.every = every;
    S.all = every.filter(c => c.protocol === 'comfyui');
    S.rows = S.all.filter(c => c.enabled !== false);
    S.defId = String((d && d.default) || '');
    S.defName = String((d && d.default_name) || '');
    S.at = Date.now();
    S.failed = false;
  }
  async function getJson(url, opt) {
    const r = await window.fetch(url, Object.assign(
      { headers: { Accept: 'application/json' } }, opt || {}));
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }
  async function load(force) {
    if (S.loading) return;
    if (!force && ((S.every && Date.now() - S.at < FRESH_MS) || (S.failed && Date.now() - S.at < FAIL_MS))) return;
    const before = S.ver;
    S.loading = true;
    try {
      applyChannels(await getJson('/api/exec-channels'));
    } catch (e) {
      S.failed = true;
      S.at = Date.now();
    } finally { S.loading = false; }
    S.ver = ver();
    if (S.ver !== before) onData();
  }
  function onData() {
    paintChip();
    emitChange();
    refreshPop();
  }
  function emitChange() {
    try { window.dispatchEvent(new CustomEvent('execsrc:change')); } catch (e) { /* 旧环境没 CustomEvent */ }
  }

  /* ============================ 口径 ============================ */
  /* 渠道为什么不可用：'' 可用 / 'gone' 不存在或停用 / 'external' 不是 ComfyUI 渠道 /
     'offline' 登记的机器一台都不在线。清单没回来时一律当可用，别闪一帧琥珀。 */
  function whyOf(row, show) {
    if (!S.every || !show) return '';
    if (!row || row.enabled === false) return 'gone';
    if (row.protocol !== 'comfyui') return 'external';
    if (liveOf(row).length === 0) return 'offline';
    return '';
  }
  function deadSuffix(why) {
    return why === 'offline' ? '（无可用机器）' : why === 'external' ? '（非 ComfyUI 渠道）' : '（已停用）';
  }
  /* n 省略 = 画布本身（顶栏 chip 用）。
     cid   = 请求里会写的 channel_id（节点自己钉的，否则画布的）；
     show  = 显示用渠道（都没有就是全局默认）；
     pin   = 随请求带的 channel_node，只在 cid 等于画布渠道时生效；
     machine = 钉住且在线的那台；钉了但离线 → null（后端同样回到自动分流）。 */
  function resolve(n) {
    const own = String((n && n.channelId) || '').trim();
    const cc = canvasChannel();
    const cid = own || cc;
    const show = own || cc || S.defId;
    const row = rowOf(show);
    const why = whyOf(row, show);
    const pin = (cid && cid === cc && !why) ? canvasNode() : '';
    const machine = pin ? liveOf(row).find(x => x.key === pin) || null : null;
    const name = (row && row.name) || (show === S.defId && S.defName) || show;
    const scope = own ? 'node' : (cc ? 'canvas' : 'global');
    return { scope, cid, show, row, dead: !!why, why, pin, machine, name };
  }
  /* ============================ 并发（全局，与设置页同一份） ============================ */
  function maxLimit() { return Math.max(1, Number((S.conc && S.conc.max_limit) || 32)); }
  /* 生效渠道里有几台机器在线：停用/离线时后端回落本机，按 1 台算 */
  function machines() {
    const r = resolve(null);
    return r.dead ? 1 : Math.max(1, liveOf(r.row).length);
  }
  function concState(c) {
    const waiting = Number(c.waiting || 0);
    return '全局设置（与设置里同一份）：在跑 ' + Number(c.running || 0) + '/' + c.limit
      + (waiting ? ' · 排队 ' + waiting : '');
  }
  function concNote(c, n) {
    if (c.mode !== 'parallel') return '一次只跑一条，后面的在自己的队列里等。最稳；16G 单卡建议就用这个。';
    if (n <= 1) {
      return '只有 1 个执行端还开 ' + c.limit + ' 条：同一台 ComfyUI 会同时接 ' + c.limit
        + ' 条，显存不够时会一起 OOM。再接一台机器再调大更稳。';
    }
    return '最多同时往 ' + n + ' 个执行端压 ' + c.limit + ' 条，按「最闲优先」分发；每台各接几条仍看执行端自己的上限。';
  }
  function paintConc() {
    if (!pop || pop.hidden) return;
    const c = S.conc || { mode: 'serial', limit: 1 };
    const mode = c.mode === 'parallel' ? 'parallel' : 'serial';
    const limit = clamp(Number(c.limit) || 1, 1, maxLimit());
    const on = mode === 'parallel' && !S.concBusy;
    pop.querySelectorAll('[data-x="serial"],[data-x="parallel"]').forEach(
      b => b.classList.toggle('on', b.dataset.x === mode));
    const inp = pop.querySelector('[data-x="limit"]');
    if (inp) {
      inp.max = String(maxLimit());
      inp.disabled = !on;
      if (document.activeElement !== inp) inp.value = String(mode === 'parallel' ? limit : 1);
    }
    pop.querySelectorAll('.xes-step').forEach(b => { b.disabled = !on; });
    const st = pop.querySelector('[data-x="conc-state"]');
    if (st) {
      st.textContent = S.concErr ? '没存上：' + S.concErr
        : S.conc ? concState(c) : (S.concFail ? '读不到并发设置' : '正在读取并发设置…');
      st.className = 'xes-note' + (S.concErr ? ' warn' : Number(c.waiting || 0) > 0 ? ' warn'
        : Number(c.running || 0) > 0 ? ' ok' : '');
    }
    const note = pop.querySelector('[data-x="conc-note"]');
    if (note) note.textContent = concNote({ mode, limit }, machines());
  }
  async function loadConc(force) {
    if (S.concBusy) return;
    if (!force && ((S.conc && Date.now() - S.concAt < FRESH_MS) || (S.concFail && Date.now() - S.concAt < FAIL_MS))) return;
    try {
      S.conc = await getJson('/api/gen-concurrency');
      S.concAt = Date.now();
      S.concFail = false;
    } catch (e) { S.concFail = true; S.concAt = Date.now(); }
    paintConc();
  }
  async function saveConc(mode, limit) {
    if (S.concBusy) return false;
    S.concBusy = true;
    const body = { mode };
    if (limit) body.limit = limit;
    try {
      S.conc = await getJson('/api/gen-concurrency', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      S.concAt = Date.now();
      S.concFail = false;
      S.concErr = '';
    } catch (e) {
      S.concErr = (e && e.message) || '未知错误';
    } finally { S.concBusy = false; }
    paintConc();
    return !S.concErr;
  }
  function stepLimit(delta) {
    const cur = clamp(Number((S.conc || {}).limit) || 1, 1, maxLimit());
    return saveConc('parallel', clamp(cur + delta, 1, maxLimit()));
  }

  /* ============================ 顶栏 chip ============================ */
  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">'
    + '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/>'
    + '<path d="M7 7.5h.01M7 16.5h.01"/></svg>';
  let chip = null, pop = null, timer = 0;
  const isOpen = () => !!(pop && !pop.hidden);
  function q(root, sel) {
    try { return root && root.querySelector ? root.querySelector(sel) : null; } catch (e) { return null; }
  }
  function toast(msg, isErr) {
    const el = typeof document.getElementById === 'function' ? document.getElementById('toast') : null;
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle('err', !!isErr);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 4200 : 2200);
  }

  function chipTitle(r) {
    const head = r.scope === 'canvas' ? '本画布的执行渠道：' + r.name : '跟随全局默认渠道：' + r.name;
    const tail = r.dead ? '——' + deadSuffix(r.why).slice(1, -1) + '，任务会回落到本机'
      : r.machine ? '，只用一台：' + r.machine.label + '（单发）' : '，渠道内多台机器自动分流';
    return head + tail + '。点开可改；节点参数条上的 ⇄ 可单独覆盖';
  }
  function paintChip() {
    const b = chip || (typeof document.getElementById === 'function' ? document.getElementById('execSrcBtn') : null);
    if (!b) return;
    const txt = q(b, '.xes-chip-txt');
    const base = 'h3-chip xes-chip';
    if (!loaded()) {
      if (txt) txt.textContent = '执行源';
      b.className = base;
      b.title = S.failed ? '读不到渠道清单，点开重试' : '执行源：正在读取渠道清单…';
      return;
    }
    const r = resolve(null);
    if (txt) {
      txt.textContent = (r.machine ? '单发 · ' + r.machine.label
        : (r.scope === 'canvas' ? '画布 · ' : '全局 · ') + r.name) + (r.dead ? deadSuffix(r.why) : '');
    }
    b.className = base + (r.scope === 'canvas' ? ' is-canvas' : '')
      + (r.dead ? ' is-dead' : '') + (isOpen() ? ' is-open' : '');
    b.title = chipTitle(r);
  }

  /* ============================ 弹层 ============================ */
  function item(id, name, sub, on, dead, disabled) {
    return '<button type="button" class="xes-item' + (on ? ' on' : '') + (dead ? ' is-dead' : '')
      + '" data-xch="' + esc(id) + '"' + (disabled ? ' disabled' : '') + '><i class="xes-dot"></i><b>'
      + esc(name) + '</b><span class="xes-sub">' + esc(sub || '') + '</span></button>';
  }
  function chHtml() {
    const cc = canvasChannel();
    const r = resolve(null);
    let html = '<div class="xes-head"><b>执行源</b><button type="button" class="xes-x" data-x="close" title="关闭（Esc）">✕</button></div>'
      + '<p class="xes-lead">没单独指定渠道的节点，都按这里的设置发。</p>'
      + '<div class="xes-sec"><label>渠道</label>';
    if (!loaded()) {
      return html + (S.failed
        ? '<p class="xes-note warn">读不到渠道清单。<button type="button" class="xes-link" data-x="retry">重试</button></p>'
        : '<p class="xes-note">正在读取渠道清单…</p>') + '</div>';
    }
    const whyDef = whyOf(rowOf(S.defId), S.defId);
    /* 画布引用的渠道已不可用：跟随行顺带说明「点这里就是清除」 */
    const followSub = '全局默认：' + defaultName() + (whyDef ? deadSuffix(whyDef) : '')
      + (cc && r.dead ? ' · 点这里清除' : '');
    html += item('', '跟随', followSub, !cc);
    /* 渠道被删：列表里没有它，单独补一行让人能清掉 */
    if (cc && !rowOf(cc)) html += item('', cc + '（已不存在）', '点这里清除，回到跟随', true, true);
    html += (S.all || []).map(c => {
      const why = whyOf(c, c.id);
      const total = Number(c.node_count) || 0;
      const extra = why === 'gone' ? '已停用'
        : why === 'offline' ? (total ? total + ' 台机器都不可用' : '没有可用机器')
        : liveOf(c).length + ' 台可用' + (c.stale ? ' · 有机器不可用' : '')
          + (c.id === S.defId ? ' · 全局默认' : '');
      return item(c.id, c.name, extra, c.id === cc, !!why, !!why);
    }).join('');
    /* 跟随全局时机器由全局渠道定：想钉一台得先给画布选渠道，这里说清楚 */
    if (!cc && liveOf(rowOf(S.defId)).length >= 2) {
      html += '<p class="xes-note">跟随时机器按全局渠道自动分流；要「只用一台」，先给本画布选渠道。</p>';
    }
    return html + '</div>';
  }
  function machineLabel(m) {
    const c = Number(m.concurrency) || 0;
    return m.label + (c > 1 ? ' · 并发 ' + c : '');
  }
  function machineHtml() {
    const cc = canvasChannel();
    const r = resolve(null);
    if (!cc || r.dead) return '';
    const live = liveOf(r.row);
    const pin = canvasNode();
    if (live.length < 2 && !pin) return '';
    const one = !!pin;
    let html = '<div class="xes-sec"><label>渠道内机器</label><div class="xes-seg">'
      + '<button type="button" data-x="auto"' + (one ? '' : ' class="on"') + '>自动分流（并发）</button>'
      + '<button type="button" data-x="one"' + (one ? ' class="on"' : '') + '>只用一台（单发）</button></div>';
    if (one) {
      html += '<div class="xes-row"><select class="xes-select" data-x="machine" aria-label="只用一台">';
      if (!r.machine) html += '<option value="' + esc(pin) + '" selected disabled>原机器已离线（暂按自动分流）</option>';
      html += live.map(m => '<option value="' + esc(m.key) + '"' + (m.key === pin ? ' selected' : '') + '>'
        + esc(machineLabel(m)) + '</option>').join('') + '</select></div>';
    }
    html += '<p class="xes-note">' + (one
      ? (r.machine ? '本画布所有任务都发给这一台，多节点按顺序排队。'
        : '钉的机器不在渠道可用列表里，暂时回到自动分流；重新选一台即可钉住。')
      : '每条任务只派给当前最闲的一台，不会同一条任务群发。') + '</p></div>';
    return html;
  }
  function concHtml() {
    return '<div class="xes-sec"><label>多节点同时生成 <em>· 全局</em></label><div class="xes-seg">'
      + '<button type="button" data-x="serial">单发（串行）</button>'
      + '<button type="button" data-x="parallel">并发</button></div>'
      + '<div class="xes-row xes-num"><button type="button" class="xes-step" data-x="minus">−</button>'
      + '<input class="xes-input" data-x="limit" type="number" min="1" step="1" aria-label="同时生成的条数">'
      + '<span>条同时跑</span><button type="button" class="xes-step" data-x="plus">+</button></div>'
      + '<p class="xes-note" data-x="conc-state"></p><p class="xes-note" data-x="conc-note"></p></div>';
  }
  function footHtml() {
    return '<div class="xes-foot"><p>节点参数条上的「⇄」可单独覆盖本画布设置。</p>'
      + '<button type="button" data-x="settings">渠道与机器…</button></div>';
  }
  function renderPop() {
    if (!pop || pop.hidden) return;
    pop.innerHTML = chHtml() + machineHtml() + concHtml() + footHtml();
    paintConc();
  }
  function renderPopKeepScroll() {
    if (!isOpen()) return;
    const top = pop.scrollTop;
    renderPop();
    pop.scrollTop = top;
  }
  /* 轮询刷新：焦点还在弹层里（下拉 / 数字框）就不重建 DOM，别把用户正在操作的东西抽走 */
  function refreshPop() {
    if (!isOpen() || pop.contains(document.activeElement)) return;
    renderPopKeepScroll();
  }
  function position() {
    if (!chip || !pop) return;
    const r = chip.getBoundingClientRect();
    const w = pop.offsetWidth, h = pop.offsetHeight;
    pop.style.right = clamp(innerWidth - r.right, 8, Math.max(8, innerWidth - w - 8)) + 'px';
    pop.style.top = (r.bottom + 8 + h > innerHeight - 8 ? Math.max(8, r.top - h - 8) : r.bottom + 8) + 'px';
  }
  function open() {
    if (!pop || isOpen()) return;
    pop.hidden = false;
    renderPopKeepScroll();
    position();
    paintChip();
    load(true);
    loadConc(true);
    clearInterval(timer);
    timer = setInterval(() => {
      if (!isOpen()) { clearInterval(timer); timer = 0; return; }
      load(true);
      loadConc(true);
    }, 2500);
  }
  function close() {
    if (!pop || pop.hidden) return;
    pop.hidden = true;
    pop.innerHTML = '';
    paintChip();
    clearInterval(timer);
    timer = 0;
  }
  function toggle() { if (isOpen()) close(); else open(); }
  function openSettings() {
    try {
      if (window.__settingsModal && window.__settingsModal.open) window.__settingsModal.open('comfy');
    } catch (e) { /* 设置弹窗没加载：chip 本身照常可用 */ }
  }

  /* ============================ 交互 ============================ */
  function afterChange() { paintChip(); renderPop(); emitChange(); }
  function pickChannel(id) {
    const before = canvasChannel();
    if (!id) {
      setCfg('execChannel', '');
      setCfg('execNode', '');
      toast('执行源：跟随全局默认' + (defaultName() ? '（' + defaultName() + '）' : ''));
    } else {
      const row = rowOf(id);
      if (!row || whyOf(row, id)) return;
      setCfg('execChannel', id);
      /* 换渠道时原来钉的机器多半不在新渠道里：清掉，回到新渠道的自动分流 */
      if (before !== id) setCfg('execNode', '');
      toast('执行源：本画布走「' + row.name + '」');
    }
    afterChange();
  }
  function setMachine(key) {
    const live = liveOf(resolve(null).row);
    const m = key ? live.find(x => x.key === key) : null;
    if (key && !m) return;
    setCfg('execNode', key);
    toast(key ? '本画布只用一台：' + machineLabel(m) : '渠道内自动分流');
    afterChange();
  }
  function onPopClick(e) {
    const el = e.target.closest('[data-x],[data-xch]');
    if (!el) return;
    e.stopPropagation();
    if (el.hasAttribute('data-xch')) return pickChannel(el.dataset.xch || '');
    const act = el.dataset.x;
    if (act === 'close') return close();
    if (act === 'retry') return load(true).then(renderPopKeepScroll);
    if (act === 'auto') return setMachine('');
    if (act === 'one') {
      const live = liveOf(resolve(null).row);
      return live.length ? setMachine(live[0].key) : undefined;
    }
    if (act === 'serial' || act === 'parallel') return saveConc(act);
    if (act === 'minus' || act === 'plus') return stepLimit(act === 'plus' ? 1 : -1);
    if (act === 'settings') { close(); return openSettings(); }
    return undefined;
  }
  function onPopChange(e) {
    const sel = e.target.closest('[data-x="machine"]');
    if (sel) return setMachine(sel.value);
    const inp = e.target.closest('[data-x="limit"]');
    if (inp) return saveConc('parallel', clamp(parseInt(inp.value, 10) || 1, 1, maxLimit()));
    return undefined;
  }
  function onChipClick(e) {
    e.stopPropagation();
    e.preventDefault();
    toggle();
  }
  function onDocDown(e) {
    if (!isOpen()) return;
    const t = e.target;
    if ((pop && pop.contains(t)) || (chip && chip.contains(t))) return;
    close();
    /* 点画布只是为了关弹层：别让这一下顺带清掉选中 / 起一次框选 */
    if (t && t.closest && t.closest('#board')) e.stopPropagation();
  }
  function onKey(e) {
    if (e.key !== 'Escape' || !isOpen()) return;
    close();
    e.stopPropagation();
    e.preventDefault();
  }

  /* ============================ 请求侧：补渠道与钉子 ============================ */
  const JSON_POSTS = new Set(['/api/canvas-comfy-tasks', '/api/gen/tasks', '/api/upload/ensure']);
  const FORM_POSTS = new Set(['/api/upload', '/api/ai/upload']);
  const nativeFetch = window.fetch;
  function pathOf(u) {
    let p = String(u || '');
    const q1 = p.indexOf('?');
    if (q1 >= 0) p = p.slice(0, q1);
    const q2 = p.indexOf('#');
    if (q2 >= 0) p = p.slice(0, q2);
    const m = p.match(/^(?:[a-z]+:\/\/[^/]+)?(\/.*)?$/i);
    return m ? (m[1] || '/') : p;
  }
  /* 请求里的渠道：body 已经指定就用它；否则看发请求的节点有没有钉；最后才是画布 */
  function channelIdOf(body) {
    const own = String((body && body.channel_id) || '').trim();
    if (own) return own;
    const nid = body && body.snapshot && body.snapshot.node_id;
    const h = H();
    let n = null;
    try { n = (nid && h && h.nodeById) ? h.nodeById(nid) : null; } catch (e) { n = null; }
    return String((n && n.channelId) || '').trim() || canvasChannel();
  }
  function patchJson(body) {
    const cc = canvasChannel();
    const cid = channelIdOf(body);
    if (!cid) return null;
    body.channel_id = cid;
    const pin = cid === cc ? canvasNode() : '';
    if (pin && !String(body.channel_node || '').trim()) body.channel_node = pin;
    return body;
  }
  function wrapFetch(input, init) {
    let out = init;
    try {
      const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      if (method === 'POST' && init) {
        const p = pathOf(typeof input === 'string' ? input : (input && input.url) || '');
        if (JSON_POSTS.has(p) && typeof init.body === 'string') {
          const body = JSON.parse(init.body);
          if (body && typeof body === 'object' && !Array.isArray(body) && patchJson(body)) {
            out = Object.assign({}, init, { body: JSON.stringify(body) });
          }
        } else if (FORM_POSTS.has(p) && canvasChannel() && typeof FormData !== 'undefined'
                   && init.body instanceof FormData && !init.body.get('channel_id')) {
          const fd = new FormData(init.body);
          fd.append('channel_id', canvasChannel());
          const pin = canvasNode();
          if (pin) fd.append('channel_node', pin);
          out = Object.assign({}, init, { body: fd });
        }
      }
    } catch (e) { /* 改不动就原样发：后端按「没带渠道」走全局，不会更糟 */ }
    return nativeFetch.call(this, input, out);
  }

  /* ============================ DOM 装配 ============================ */
  function injectCss() {
    if (typeof document.querySelector !== 'function' || document.querySelector('link[data-xes-css]')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('data-xes-css', '1');
    link.href = '/static/css/canvas-exec-source.css?v=' + (window.__ASSET_V__ || '');
    (document.head || document.documentElement).appendChild(link);
  }
  function ensureDom() {
    if (typeof document.querySelector !== 'function') return false;
    const right = document.querySelector('.h3-top-right');
    if (!right) return false;
    if (!chip) {
      chip = document.createElement('button');
      chip.type = 'button';
      chip.id = 'execSrcBtn';
      chip.className = 'h3-chip xes-chip';
      chip.innerHTML = ICON + '<span class="xes-chip-txt">执行源</span>';
      chip.addEventListener('click', onChipClick);
      /* 右列 ⋯ 按钮由 canvas-topbar-tools 建；它排在前面所以通常已有 —— 插在它前面，
         没有就放末尾，不阻塞 */
      const t = document.getElementById('topToolsBtn');
      if (t && t.parentNode === right) right.insertBefore(chip, t); else right.appendChild(chip);
    }
    if (!pop) {
      pop = document.createElement('div');
      pop.id = 'xesPop';
      pop.className = 'xes-pop';
      pop.hidden = true;
      pop.addEventListener('pointerdown', e => e.stopPropagation());
      pop.addEventListener('click', onPopClick);
      pop.addEventListener('change', onPopChange);
      pop.addEventListener('keydown', e => e.stopPropagation());
      (document.body || document.documentElement).appendChild(pop);
    }
    paintChip();
    return true;
  }
  function bootDom() {
    try {
      injectCss();
      document.addEventListener('mousedown', onDocDown, true);
      window.addEventListener('keydown', onKey, true);
      window.addEventListener('resize', () => { if (isOpen()) position(); });
      load();
      loadConc();
      setInterval(() => { load(); loadConc(); }, FRESH_MS);
      /* 顶栏极少数情况下由别的补丁晚建：3 秒内重试 */
      let n = 0;
      const t = setInterval(() => { n += 1; if (ensureDom() || n > 30) clearInterval(t); }, 100);
    } catch (e) { /* 顶栏没建出来也不许拖垮画布 */ }
  }

  window.__execSrc = {
    load, loadConc, saveConc, rows: () => S.rows || [], all: () => S.all || [],
    loaded, loading: () => S.loading, failed: () => S.failed, defaultName,
    resolve, deadSuffix, canvasChannel, canvasNode, setCfg,
    open, close, toggle, isOpen, paintChip, renderPop, state: S
  };
  window.fetch = wrapFetch;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bootDom, { once: true });
  else bootDom();
})();