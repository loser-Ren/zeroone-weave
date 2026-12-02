/* 画布实时桥 · 页面侧（补丁层组件）
 *
 * 它做的事只有两件：
 *   1. 把「这一屏画布现在长什么样」上报给本机服务端（节点 / 连线 / 选区 / 视口）；
 *   2. 接住服务端推下来的 tool_call，在**内存 state** 上执行，再把结果回传。
 *
 * 为什么要它：
 * REST 那套 MCP 工具改的是磁盘 JSON，看不见没保存的改动、看不见选区，改完页面也不刷新。
 * 这里让外部 AI（WorkBuddy / MCP 客户端）操作的是用户眼前这一屏。
 *
 * 约束（AGENTS.md）：
 *   - R3：不碰 h3-canvas.js / h3-canvas.css 一行。只读 `window.__h3` / `window.__ab`，
 *     以及 `canvas-agent.js` 暴露的 `window.__cagent`（节点语义只有一份实现）。
 *   - R10：原生 ES，无构建链。
 *   - 只做「编排 + 触发生成」：不复制生成通道，生成仍走页面自己的 #runBtn。
 */
(() => {
  'use strict';

  const EVENTS = '/api/live/events';
  const STATE_URL = '/api/live/state';
  const RESULT_URL = '/api/live/result';
  const PING_URL = '/api/live/ping';
  const PUSH_MS = 3000;        // 定时上报（也顺带捕捉选区/视口变化，不用监听到处挂钩子）
  const MAX_NODES = 120;

  const local = {
    clientId: '', queue: Promise.resolve(), timer: 0,
    pushing: false, connected: false, retries: 0, lastSig: '',
  };

  const h3 = () => window.__h3;
  const ab = () => window.__ab;
  const cg = () => window.__cagent;

  function st() {
    try { const api = h3(); return api && api.state ? api.state : null; } catch (err) { return null; }
  }

  function canvasId() {
    const s = st();
    return s && s.canvas ? String(s.canvas.id || '') : '';
  }

  function canvasTitle() {
    const s = st();
    return s ? String((s.canvas && s.canvas.title) || s.title || '') : '';
  }

  /* --------------------------------- 上报 --------------------------------- */

  function promptOf(n) {
    try { return String(h3().promptTextOf(n) || ''); } catch (err) { return String(n.prompt || n.text || ''); }
  }

  function imageUrls(n) {
    const rows = Array.isArray(n.images) ? n.images : [];
    return rows.map((m) => (typeof m === 'string' ? m : String((m && m.url) || ''))).filter(Boolean);
  }

  function brief(n, cut) {
    const text = promptOf(n);
    /* `images` 必须带上：AI 建完流、点了生成之后，唯一能判断「到底出没出片」的就是这个字段。
       之前只回 id/type/坐标/提示词，调用方只能看任务状态猜，节点其实已经有图也看不见。 */
    const urls = imageUrls(n);
    return {
      id: String(n.id), type: String(n.type || ''), name: String(n.name || ''),
      x: Math.round(Number(n.x) || 0), y: Math.round(Number(n.y) || 0),
      w: Math.round(Number(n.w) || 0), h: Math.round(Number(n.h) || 0),
      prompt: cut ? text.slice(0, cut) : text,
      images: urls.slice(0, 3), imageCount: urls.length,
    };
  }

  function snapshot() {
    const s = st();
    if (!s) return null;
    const nodes = (s.nodes || []).slice(0, MAX_NODES).map((n) => brief(n, 200));
    const view = s.view || { x: 0, y: 0, s: 1 };
    return {
      canvas_id: canvasId(), title: canvasTitle(),
      nodes, total: (s.nodes || []).length,
      connections: (s.connections || []).map((c) => ({ id: c.id, from: c.from, to: c.to })),
      selected: s.selId ? [s.selId] : [],
      panel: s.panelId || '',
      view: { x: Math.round(view.x), y: Math.round(view.y), s: Number(view.s.toFixed(3)) },
      at: Date.now(),
    };
  }

  async function pushState(force) {
    const body = snapshot();
    if (!body || !local.clientId) return;
    /* 签名要含产物件数：出片只改 images、不改节点数，漏了它服务端就永远拿不到「已出片」。 */
    const sig = JSON.stringify([body.nodes.length, body.connections.length, body.selected, body.view,
      body.canvas_id, body.nodes.reduce((sum, n) => sum + (n.imageCount || 0), 0)]);
    if (!force && sig === local.lastSig) return;
    if (local.pushing) return;
    local.pushing = true;
    try {
      await fetch(`${STATE_URL}?client_id=${encodeURIComponent(local.clientId)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body), keepalive: true,
      });
      local.lastSig = sig;
    } catch (err) { /* 服务端没起来时静默：下次定时上报会补 */ }
    finally { local.pushing = false; }
  }

  /* -------------------------------- 工具执行 -------------------------------- */

  function need(api, label) {
    const value = api();
    if (!value) throw new Error(`画布${label}没就绪（可能还在加载，或补丁层未引入）`);
    return value;
  }

  function commit() {
    /* 标一次 h3Tidy：基线「首次打开会自动整理布局」（h3-canvas.js 载入末尾），
       不标的话下次刷新会把这里刚排好的位置整行重排——AI 编排的成果当场被抹掉。 */
    try {
      const s = st();
      if (s && s.canvas) s.canvas.settings = Object.assign({}, s.canvas.settings, { h3Tidy: true });
    } catch (err) { /* 没有 settings 就不标，不影响下面落盘 */ }
    try { cg().commit(st()); } catch (err) { /* 兜底走下面两行 */ }
    try { if (h3().scheduleSave) h3().scheduleSave(); } catch (err) { /* 无保存钩子 */ }
    try { if (h3().render) h3().render(); } catch (err) { /* 渲染失败不吞结果 */ }
  }

  function nodeOf(id) {
    const s = need(st, '状态');
    const n = (s.nodes || []).find((x) => x.id === String(id));
    if (!n) throw new Error(`找不到节点 ${id}`);
    return n;
  }

  /* 生成参数的对外名字 → canvas-agent `node.set_params` 的白名单名。
     snake / camel 两种写法都收：工具 schema 用 aspect_ratio（模板契约名），
     而节点字段一直是 aspectRatio，模型两边都可能写。
     参数**不能裸写节点**：视频节点的生效值是 seg 那一份，`n.duration` 是死字段
     ——裸写会出现「卡片显示改了、跑出来还是老时长」（2026-11-25 实测）。
     落位规则只有 set_params 一份。 */
  const GEN_PARAM_ALIASES = {
    model: 'model', aspectRatio: 'aspectRatio', aspect_ratio: 'aspectRatio',
    duration: 'duration', seed: 'seed', megapixels: 'megapixels',
    imgCount: 'imgCount', imgLong: 'imgLong',
  };

  function genParamsFrom(input) {
    const out = {};
    Object.keys(input || {}).forEach((key) => {
      const name = GEN_PARAM_ALIASES[key];
      if (!name) return;
      const value = input[key];
      if (value === null || value === undefined || value === '') return;
      out[name] = value;
    });
    return out;
  }

  async function applyGenParams(nodeId, params) {
    const keys = Object.keys(params || {});
    if (!keys.length) return {};
    const ca = need(cg, '补丁层');
    if (typeof ca.runTool !== 'function') throw new Error('画布补丁层没就绪，改不了生成参数');
    await ca.runTool('node.set_params', { node_ids: [nodeId], params });
    const applied = {};
    keys.forEach((key) => { applied[key] = params[key]; });
    return applied;
  }

  /* 这个节点「这次生成到底会用什么」。模型在画布上有三个落点
     （imageModel / customModel.id / workflow），视频参数在 seg 上——只读不写。 */
  function genParamsOf(n) {
    const segs = Array.isArray(n.segments) ? n.segments : [];
    const seg = segs.find((x) => x.id === n.selectedSegmentId) || segs[0] || {};
    return {
      model: String(n.imageModel || (n.customModel && n.customModel.id) || n.model || ''),
      workflow: String(n.workflow || ''),
      aspectRatio: String(seg.aspectRatio || n.aspectRatio || ''),
      megapixels: Number(seg.megapixels || n.megapixels || 0) || 0,
      duration: Number(seg.duration || n.duration || 0) || 0,
      seed: (seg.seed != null ? seg.seed : (n.seed != null ? n.seed : null)),
    };
  }

  /* 刚提交的任务号：h3-canvas 把「节点 → taskId」记在 localStorage 里
     （刷新后能接回结果的那一份），从它暴露的钩子读，别在这儿重算键名。 */
  function taskOf(nodeId) {
    try {
      const api = h3();
      if (api && typeof api.pendingTaskOf === 'function') {
        return String(api.pendingTaskOf(nodeId) || '');
      }
    } catch (err) { /* 老页面没有这个钩子：task_id 留空，调用方按 node_id 查 */ }
    return '';
  }

  /* 任务号是「上传完素材、POST 回来」之后才有的（带参考图时要上传几秒）。
     node.generate 只负责点按钮，所以这里给一个有限的等待窗口：拿到就回精确的
     task_id，拿不到就回空串并说明——调用方还能用 node_id 过滤，不必干等。 */
  async function taskOfSoon(nodeId, budget) {
    const until = Date.now() + (budget || 3000);
    let id = taskOf(nodeId);
    while (!id && Date.now() < until) {
      await sleep(150);
      id = taskOf(nodeId);
    }
    return id;
  }

  function targetNode(input) {
    const s = need(st, '状态');
    const id = String(input.node_id || s.selId || '');
    if (!id) throw new Error('没指定节点，当前也没有选中任何节点');
    return nodeOf(id);
  }

  function nextSpot() {
    const s = st();
    const sel = (s.nodes || []).find((n) => n.id === s.selId);
    if (sel) return { x: (Number(sel.x) || 0) + 560, y: Number(sel.y) || 0 };
    const maxX = (s.nodes || []).reduce((m, n) => Math.max(m, Number(n.x) || 0), 1200);
    return { x: maxX + 480, y: 120 };
  }

  function create(type, input) {
    const s = need(st, '状态');
    const spot = nextSpot();
    const x = Number.isFinite(Number(input.x)) ? Number(input.x) : spot.x;
    const y = Number.isFinite(Number(input.y)) ? Number(input.y) : spot.y;
    /* 落点由调用方说了算：createNodeLocal 只负责卡片形态与默认参数，
       它内部按「选中节点右侧」挑位置，这里统一改写成外部要求的绝对坐标。 */
    const n = need(cg, '补丁层').createNodeLocal(s, type, Object.assign({}, input, { x, y }));
    n.x = Math.round(x);
    n.y = Math.round(y);
    return n;
  }

  function connectMany(pairs) {
    const s = need(st, '状态');
    const bridge = need(ab, '资产桥');
    const done = [];
    pairs.forEach((pair) => {
      const from = String(pair.from || '');
      const to = String(pair.to || '');
      if (!nodeOf(from) || !nodeOf(to)) throw new Error(`连线两端不都存在：${from} → ${to}`);
      bridge.connectBridge(s, from, to);
      done.push({ from, to });
    });
    return done;
  }

  function fitAll() {
    const s = need(st, '状态');
    const nodes = s.nodes || [];
    if (!nodes.length) return { ok: true, note: '画布是空的' };
    const xs = nodes.map((n) => Number(n.x) || 0);
    const ys = nodes.map((n) => Number(n.y) || 0);
    const xe = nodes.map((n) => (Number(n.x) || 0) + (Number(n.w) || 332));
    const ye = nodes.map((n) => (Number(n.y) || 0) + (Number(n.h) || 240));
    const minX = Math.min.apply(null, xs);
    const minY = Math.min.apply(null, ys);
    const width = Math.max(Math.max.apply(null, xe) - minX, 400);
    const height = Math.max(Math.max.apply(null, ye) - minY, 300);
    const vw = Math.max(640, window.innerWidth - 120);
    const vh = Math.max(480, window.innerHeight - 160);
    const scale = Math.min(Math.min(vw / width, vh / height), 1.2);
    s.view.s = Math.max(0.15, Number(scale.toFixed(3)));
    s.view.x = Math.round(vw / 2 - (minX + width / 2) * s.view.s);
    s.view.y = Math.round(vh / 2 - (minY + height / 2) * s.view.s);
    h3().applyView();
    return { ok: true, view: { x: s.view.x, y: s.view.y, s: s.view.s } };
  }

  /* 页面自己的提示条（#toast）就是「成功/失败」的真相：基线里前置条件不满足
     （提示词空、引用素材对不上）只会 toast 一下就 return，不抛错也不写 runError。
     这里只观察、不复制它的判定规则——它说什么，我们就照实回什么。 */
  const toastLog = { text: '', err: false, at: 0 };

  function watchToast() {
    const box = document.getElementById('toast');
    if (!box || box.__liveWatched) return;
    box.__liveWatched = true;
    const note = () => {
      if (!box.classList.contains('show')) return;
      toastLog.text = String(box.textContent || '').trim();
      toastLog.err = box.classList.contains('err');
      toastLog.at = Date.now();
    };
    new MutationObserver(note).observe(box, { attributes: true, childList: true,
      subtree: true, characterData: true });
    note();
  }

  const sleep = (ms) => new Promise((r) => window.setTimeout(r, ms));

  async function clickGenerate(nodeId) {
    /* 点之前先记一眼 toast：#toast 是全局共用的，上一个任务跑完的「图片生成完成」很可能
       正好在这个窗口里弹出。拿它当「这次被拦下的原因」会说出与事实无关的话——
       实测踩过：空提示词被拦下，却报「页面提示：图片生成完成 · 共 1 版」。 */
    const before = { text: toastLog.text, at: toastLog.at };
    const at = Date.now();
    need(cg, '补丁层').runTool('node.generate', { node_id: nodeId });
    let fresh = null;
    for (let i = 0; i < 8; i += 1) {
      await sleep(180);
      const s = st() || {};
      if ((s.running || {})[nodeId]) return { running: true };
      const changed = toastLog.at >= at && toastLog.text && toastLog.text !== before.text;
      if (changed) fresh = toastLog;
      if (fresh && fresh.err) throw new Error(`页面拦下了这次生成：${fresh.text}`);
    }
    /* 没跑起来、而且只看到提示/成功类 toast：那多半是别的任务在报信，
       不能当成这次的原因。如实说「没起来」，别编一个理由。 */
    const hint = fresh ? `（页面上最后一条提示是「${fresh.text}」，可能是别的任务，未必与这次有关）` : '';
    throw new Error(`点了生成但任务没起来${hint}`);
  }

  const RUNNERS = {
    'canvas_state': (input) => {
      const body = snapshot();
      if (!body) throw new Error('画布状态还没就绪');
      const limit = Math.min(MAX_NODES, Math.max(1, Number(input.limit) || MAX_NODES));
      return Object.assign({}, body, { nodes: body.nodes.slice(0, limit) });
    },
    'canvas_selection': () => {
      const s = need(st, '状态');
      const id = s.selId ? String(s.selId) : '';
      if (!id) return { ok: true, nodes: [] };
      return { ok: true, nodes: [brief(nodeOf(id), 0)] };
    },
    'node_list': (input) => {
      const s = need(st, '状态');
      const query = String(input.query || '').toLowerCase();
      const limit = Math.min(60, Math.max(1, Number(input.limit) || 30));
      const rows = (s.nodes || []).filter((n) => (!input.type || n.type === input.type)
        && (!query || `${n.id} ${n.name || ''} ${promptOf(n)}`.toLowerCase().includes(query)));
      return { ok: true, total: rows.length, nodes: rows.slice(0, limit).map((n) => brief(n, 160)) };
    },
    'node_get': (input) => ({ ok: true, node: targetNode(input) }),
    'node_create': (input) => {
      /* 自定义类型（合成台这类）不在基线四类里，但只靠手点菜单就等于「AI 驱动」
         在拼接这一步断链。type_id 优先，认不出来再退回四类。 */
      const typeId = String(input.type_id || '').trim();
      if (typeId) {
        const ext = window.__extNodes;
        if (!ext || typeof ext.create !== 'function') throw new Error('本机没有自定义节点能力');
        const made = ext.create(typeId, { x: Number(input.x), y: Number(input.y) });
        if (!made) throw new Error('建不出自定义节点：' + typeId);
        commit();
        return { ok: true, node_id: made.id, type: made.type, x: made.x, y: made.y };
      }
      const type = ['prompt', 'image', 'video', 'audio', 'asset'].includes(input.node_type) ? input.node_type : 'prompt';
      const n = create(type, input);
      commit();
      return { ok: true, node_id: n.id, type: n.type, x: n.x, y: n.y };
    },
    'node_create_many': (input) => {
      const items = Array.isArray(input.items) ? input.items : [];
      if (!items.length) throw new Error('items 不能为空');
      const start = Number.isFinite(Number(input.x)) ? Number(input.x) : nextSpot().x;
      const startY = Number.isFinite(Number(input.y)) ? Number(input.y) : nextSpot().y;
      const gap = Number.isFinite(Number(input.gap)) ? Number(input.gap) : 60;
      const column = input.direction === 'column';
      const made = [];
      items.forEach((item, i) => {
        const offset = i * (column ? 220 + gap : 340 + gap);
        const n = create('prompt', { text: String(item.text || ''), name: item.name,
          x: column ? start : start + offset, y: column ? startY + offset : startY });
        made.push({ node_id: n.id, name: n.name || '', text: String(item.text || '').slice(0, 40) });
      });
      commit();
      return { ok: true, count: made.length, nodes: made };
    },
    'node_update': async (input) => {
      const n = targetNode(input);
      const changed = [];
      if (typeof input.text === 'string') { h3().setPromptOf(n, input.text); changed.push('text'); }
      if (typeof input.name === 'string') { n.name = input.name; changed.push('name'); }
      if (input.patch && typeof input.patch === 'object') {
        const patch = Object.assign({}, input.patch);
        if (Object.prototype.hasOwnProperty.call(patch, 'model')
            && !String(patch.model == null ? '' : patch.model).trim()) {
          throw new Error('model 不能为空');
        }
        /* 生成参数（模型 / 画幅 / 时长 / 清晰度 / 种子）统一交给 canvas-agent 的
           node.set_params：目录校验、中文 label、「节点 + seg 一起写」都在那一处。
           以前这里直接 n.model = xxx / n.duration = xxx，而生成读的是
           customModel.id 与 seg.duration —— 改完重跑还是旧值，最坏的一种成功。 */
        const genParams = genParamsFrom(patch);
        Object.keys(patch).forEach((raw) => {
          if (GEN_PARAM_ALIASES[raw]) delete patch[raw];
        });
        const applied = await applyGenParams(n.id, genParams);
        Object.keys(applied).forEach((key) => changed.push(key));
        Object.keys(patch).forEach((key) => {
          if (['id', 'type', 'x', 'y'].includes(key)) throw new Error(`node_update 不允许改 ${key}，请用 node_move`);
          n[key] = patch[key];
          changed.push(key);
        });
      }
      if (!changed.length) throw new Error('没有要改的字段（text / name / patch 至少给一个）');
      commit();
      return { ok: true, node_id: n.id, changed };
    },
    'node_move': (input) => {
      const items = Array.isArray(input.items) ? input.items : [];
      if (!items.length) throw new Error('items 不能为空');
      const moved = items.map((item, i) => {
        /* id / node_id 都收：别的工具一律叫 node_id，模型顺手写 node_id 不该白跑一趟。 */
        const id = String(item.id || item.node_id || '');
        if (!id) throw new Error(`items[${i}] 缺少 id（节点 id）`);
        const n = nodeOf(id);
        if (!n) throw new Error(`找不到节点 ${id}`);
        if (Number.isFinite(Number(item.x))) n.x = Math.round(Number(item.x));
        if (Number.isFinite(Number(item.y))) n.y = Math.round(Number(item.y));
        if (Number.isFinite(Number(item.dx))) n.x = Math.round((Number(n.x) || 0) + Number(item.dx));
        if (Number.isFinite(Number(item.dy))) n.y = Math.round((Number(n.y) || 0) + Number(item.dy));
        return { id: n.id, x: n.x, y: n.y };
      });
      commit();
      return { ok: true, moved };
    },
    'node_resize': (input) => {
      const n = targetNode(input);
      n.w = Math.round(Number(input.w));
      n.h = Math.round(Number(input.h));
      commit();
      return { ok: true, node_id: n.id, w: n.w, h: n.h };
    },
    'node_delete': (input) => {
      const ids = (Array.isArray(input.node_ids) ? input.node_ids : []).map(String);
      if (!ids.length) throw new Error('node_ids 不能为空');
      const runTool = need(cg, '补丁层').runTool;
      const removed = [];
      ids.forEach((id) => { runTool('node.delete', { node_id: id }); removed.push(id); });
      commit();
      return { ok: true, removed };
    },
    'link_nodes': (input) => ({ ok: true, connections: connectMany(Array.isArray(input.connections) ? input.connections : []) }),
    'node_select': (input) => {
      const s = need(st, '状态');
      const ids = (Array.isArray(input.ids) ? input.ids : []).map(String);
      s.selId = ids[0] || '';
      commit();
      return { ok: true, selected: s.selId ? [s.selId] : [] };
    },
    'node_focus': (input) => {
      const n = targetNode({ node_id: input.node_id });
      need(cg, '补丁层').runTool('node.focus', { node_id: n.id });
      return { ok: true, node_id: n.id };
    },
    'viewport_set': (input) => {
      const s = need(st, '状态');
      if (Number.isFinite(Number(input.x))) s.view.x = Math.round(Number(input.x));
      if (Number.isFinite(Number(input.y))) s.view.y = Math.round(Number(input.y));
      if (Number.isFinite(Number(input.s))) s.view.s = Math.min(4, Math.max(0.1, Number(input.s)));
      h3().applyView();
      return { ok: true, view: { x: s.view.x, y: s.view.y, s: s.view.s } };
    },
    'viewport_fit': () => fitAll(),
    'node_generate': async (input) => {
      const n = targetNode(input);
      if (typeof input.prompt === 'string' && input.prompt) h3().setPromptOf(n, input.prompt);
      /* 画幅 / 清晰度 / 时长 / 种子可以在同一次调用里给全：不给就用节点当前值，
         与用户「在参数面板上改完再点生成」完全等价。 */
      const asked = await applyGenParams(n.id, genParamsFrom(input));
      /* 记录**提交时实际生效的值**：调用方拿它才对得上产物的宽高与时长，
         不用再猜「我说的 0.7MP 到底生效了没有」。 */
      const params = genParamsOf(n);
      const out = await clickGenerate(n.id);
      const taskId = out.running ? await taskOfSoon(n.id) : '';
      commit();
      return { ok: true, node_id: n.id, running: out.running, task_id: taskId,
               params, changed: Object.keys(asked) };
    },
    'flow_create': async (input) => {
      const mode = input.mode === 'video' ? 'video' : 'image';
      const spot = { x: Number.isFinite(Number(input.x)) ? Number(input.x) : nextSpot().x,
                     y: Number.isFinite(Number(input.y)) ? Number(input.y) : nextSpot().y };
      /* 提示词必须落在**生成节点自己**身上：本项目的生成只读 `promptOf(生成节点)`，
         连一个提示词卡过去不会把文字带进生成（上游只收图片/视频/音频素材）。
         这一条踩过：卡上写了、生成却说「提示词是空的」。 */
      const g = create(mode, { x: spot.x, y: spot.y });
      h3().setPromptOf(g, String(input.prompt || ''));
      if (input.name) g.name = String(input.name);
      const s = need(st, '状态');
      let card = '';
      if (input.prompt_card) {
        const p = create('prompt', { text: String(input.prompt || ''), name: `${input.name || '提示词'}草稿`,
                                     x: spot.x - 360, y: spot.y });
        need(ab, '资产桥').connectBridge(s, p.id, g.id);
        card = p.id;
      }
      (Array.isArray(input.reference_ids) ? input.reference_ids : []).forEach((id) => {
        if (nodeOf(id)) ab().connectBridge(s, String(id), g.id);
      });
      /* 参数在建链这一步就能给（模型 / 画幅 / 清晰度 / 时长）：等建完再单独调一次
         node_generate 也能改，但「建好、跑错了画质、再改再跑」白白多跑一次生成。 */
      if (input.params && typeof input.params === 'object') {
        await applyGenParams(g.id, genParamsFrom(input.params));
      }
      commit();
      /* 建链和「跑起来」是两件事：页面拦下生成（提示词空 / 素材对不上）时，
         节点已经建好但任务没起，要如实说清楚，不能让调用方以为出片了。 */
      let started = false;
      let note = '';
      let taskId = '';
      if (input.auto_run) {
        try {
          started = (await clickGenerate(g.id)).running;
          taskId = started ? await taskOfSoon(g.id) : '';
        } catch (err) { note = (err && err.message) || String(err); }
      }
      return { ok: true, gen_node_id: g.id, mode, prompt_card_id: card,
               auto_run: started, task_id: taskId, params: genParamsOf(g), note };
    },
    /* 通用编排：界面（和内置助手）能做的动作，外面也应该能点。逐个包装 20 多个
       动作既会漂，也会漏；这里直接转到 canvas-agent 的执行器，规则只有一份。
       专用工具（上面那些）仍然优先：它们的 schema 更明确，模型不容易写错。 */
    'canvas_tools': () => {
      const ca = need(cg, '补丁层');
      const rows = (typeof ca.toolList === 'function') ? ca.toolList() : [];
      if (!rows.length) throw new Error('补丁层没报工具清单（可能页面还是旧版，刷新一下）');
      return { ok: true, total: rows.length, tools: rows };
    },
    'canvas_agent_tool': async (input) => {
      const name = String(input.name || '').trim();
      if (!name) throw new Error('name 不能为空；先用 canvas_tools 看有哪些动作');
      const args = (input.args && typeof input.args === 'object') ? input.args : {};
      const ca = need(cg, '补丁层');
      if (typeof ca.runTool !== 'function') throw new Error('画布补丁层没就绪');
      /* 异常原样上抛（含「未知工具 xxx」）：调用方要能看见是动作名写错了，
         而不是收一句「执行失败」。 */
      const out = await ca.runTool(name, args);
      commit();
      return { ok: true, tool: name, result: out };
    },
  };

  async function run(name, input) {
    const runner = RUNNERS[name];
    if (!runner) throw new Error(`页面不支持工具 ${name}（可能要刷新页面加载新版补丁层）`);
    return await runner(input || {});
  }

  /* --------------------------------- 事件 --------------------------------- */

  function postResult(requestId, payload) {
    return fetch(`${RESULT_URL}?client_id=${encodeURIComponent(local.clientId)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.assign({ requestId }, payload)),
    }).catch(() => { /* 回传失败说明页面在断开，服务端会自己超时收尾 */ });
  }

  function handle(type, data) {
    if (type === 'hello') {
      local.clientId = String(data.clientId || '');
      local.connected = true;
      local.retries = 0;
      pushState(true);
      return;
    }
    if (type === 'ping') {
      /* 回心跳。服务端靠它判「这屏还在不在」：页面被强杀时 TCP 可能几分钟不报错，
         没有心跳的话下一个调用会白等满 30 秒才报「没有响应」。 */
      if (local.clientId) {
        fetch(`${PING_URL}?client_id=${encodeURIComponent(local.clientId)}`,
          { method: 'POST', keepalive: true }).catch(() => {});
      }
      return;
    }
    if (type !== 'tool_call') return;
    const requestId = String(data.requestId || '');
    const name = String(data.name || '');
    // 串行执行：一次只动一个节点批次，避免两条指令交叉改同一份 state
    local.queue = local.queue.then(async () => {
      try {
        const result = await run(name, data.input || {});
        await postResult(requestId, { result });
      } catch (err) {
        await postResult(requestId, { error: (err && err.message) || String(err) });
      } finally {
        pushState(true);
      }
    });
  }

  function connect() {
    try { if (local.es) local.es.close(); } catch (err) { /* 旧连接已失效 */ }
    const id = canvasId();
    const url = `${EVENTS}?canvas_id=${encodeURIComponent(id)}&title=${encodeURIComponent(canvasTitle())}`;
    const es = new EventSource(url);
    local.es = es;
    ['hello', 'tool_call', 'ping'].forEach((name) => {
      es.addEventListener(name, (evt) => {
        let data = {};
        try { data = JSON.parse(evt.data || '{}'); } catch (err) { return; }
        handle(name, data);
      });
    });
    es.onerror = () => {
      local.connected = false;
      try { es.close(); } catch (err) { /* 已经关了 */ }
      local.retries += 1;
      const wait = Math.min(30000, 1000 * Math.pow(2, Math.min(local.retries, 5)));
      window.setTimeout(connect, wait);
    };
  }

  function boot() {
    if (!h3() || !ab() || !cg()) { window.setTimeout(boot, 400); return; }
    watchToast();
    connect();
    local.timer = window.setInterval(() => {
      if (document.hidden) return;
      if (!local.connected) return;
      pushState(false);
    }, PUSH_MS);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) pushState(true); });
    window.addEventListener('beforeunload', () => { try { local.es && local.es.close(); } catch (err) { /* 走了 */ } });
  }

  /* 给排障与自动化用：不用打开面板就能看连接状态、手动推一次快照 */
  window.__live = {
    status: () => ({ clientId: local.clientId, connected: local.connected,
                     canvasId: canvasId(), canvasTitle: canvasTitle() }),
    push: () => pushState(true),
    call: (name, input) => run(name, input || {}),
  };

  boot();
})();
