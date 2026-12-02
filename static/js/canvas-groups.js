/* canvas-groups.js —— 画布节点分组（组框 / 组头 / 整组执行 / 解组）
 *
 * 背景（2026-11-16，用户截图 libtv「预设 - 图片高清」分组）：
 *   基线只有一个个散节点，一条派生链（参考图 → 编辑 → 放大）走完就散在画布上，
 *   想「把这一串当一个整体搬走 / 一起跑 / 收起来」都没有入口。这里补一层分组：
 *   多选 → 建组 → 组框包住成员，组头拖动即整组移动，组头按钮能整组执行或解组。
 *
 * 交互（对齐 libtv 截图）：
 *   · Ctrl/⌘ + 框选或点选 ≥2 个节点 → 底部浮出「已选 N 个节点｜新建分组｜解组」；
 *   · 建组后组框跟随成员包围盒自适应（拖动节点 / 新增成员立刻跟着长）；
 *   · 拖组头、或按住组框内空白处，都能整组移动（节点卡片仍在框之上，点卡片还是编辑卡片）；
 *     把没分组的节点拖进框里 = 加入这一组；
 *   · 单击组头 = 选中全组成员（接到 msel 的选中集，可继续批量操作）；
 *   · 双击组头（或 ✎）= 改名；色点 = 换颜色；⤫ = 解组（只拆容器，节点一个不删）；
 *   · ▶ = 整组执行：按左→右顺序逐个开面板点「生成」，一条跑完再跑下一条；
 *   · Ctrl/⌘ + G 建组，Ctrl/⌘ + Shift + G 解组。
 *
 * 数据：**只写在 state.canvas.settings.canvasGroups**（saveNow 整份 PUT，服务端
 *   canvas_store.save_nodes 只透传 nodes/connections/viewport/logs/settings，
 *   顶层加自定义字段会被丢掉，所以不能另起一个 canvas.groups）。节点对象一字不改，
 *   成员关系只存在组里；节点被删 → 组自动收缩，空了就整组消失。
 *
 * 与基线 / 其它补丁的分工（关键，别改成自己接管拖拽 / 重绘）：
 *   · 组框挂在 #world 里的独立 #grpLayer（z 序在 #nodeLayer 之前），
 *     **不能塞进 nodeLayer** —— renderNodes() 会 remove 掉所有不在 keep 集合里的子元素；
 *   · 组头 mousedown 在 document 捕获阶段 stopPropagation，挡掉基线的「空白 = 平移画布」；
 *   · 移动只写 state.nodes 的 x/y + el.style.transform，连线交给基线 renderWires；
 *   · 刷新不常驻 rAF：鼠标移动 / 滚轮 / 键盘 / DOM 变动时「加热」600ms，热期内每帧比一次
 *     包围盒签名，变了才写 style（153 节点画布上读取 offsetWidth 是强制布局，不能随便跑）；
 *   · state.selId 一律不碰（选中只看 msel 的集合，见 canvas-multi-select.js）。
 *
 * 约束（AGENTS.md R3 / R10）：h3-canvas.js / h3-canvas.css 一行不改；原生 ES，
 * 无构建链、无 CDN。样式在 canvas-groups.css（运行时注入，带版本查询串）。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.16.2';
  var KEY = 'canvasGroups';
  var PAD = 26;                 /* 组框到节点的留白（世界坐标 px） */
  var HEAD_GAP = 32;            /* 组头浮在框外上方的高度 */
  var HOT_MS = 600;             /* 交互后保持逐帧刷新的时长 */

  /* 组色：只做区分，不表达语义；深浅两套主题下都能看清 */
  var COLORS = ['#6f8dff', '#39b98a', '#e79a3c', '#b483ff', '#ef6b8a', '#3fb6d8'];

  var layer = null, headLayer = null, bar = null;
  var drag = null;
  var down = null;            /* 本次按下的是哪个节点（松手判「拖进组框」） */
  var rafOn = false, hotUntil = 0;
  var barSig = '', tipBusy = false;
  var execBusy = false;

  /* ------------------------------- 基础工具 ------------------------------- */
  function st() {
    var h = window.__h3;
    if (!h || !h.state) return null;
    return typeof h.state === 'function' ? h.state() : h.state;
  }
  function board() { return document.getElementById('board'); }
  function nodeLayer() { return document.getElementById('nodeLayer'); }
  function nodeEl(id) { return document.getElementById('n_' + id); }
  function nodeById(id) {
    var s = st();
    if (!s) return null;
    var list = s.nodes || [];
    for (var i = 0; i < list.length; i += 1) if (list[i] && list[i].id === id) return list[i];
    return null;
  }
  function toast(msg, isErr) {
    var h = window.__h3;
    if (h && typeof h.toast === 'function') h.toast(msg, !!isErr);
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  /* UUIDv4：分组 ID 也是同一套规则，避免与节点渲染层各自一套实现 */
  function uid() {
    var c = window.crypto || {};
    if (typeof c.randomUUID === 'function') return 'grp_' + c.randomUUID().replace(/-/g, '');
    var b = new Uint8Array(16);
    if (typeof c.getRandomValues === 'function') c.getRandomValues(b);
    else for (var i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    return 'grp_' + Array.from(b, function (x) { return x.toString(16).padStart(2, '0'); }).join('');
  }
  function clamp(v, a, b) { return Math.min(b, Math.max(a, v)); }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  /* 基线 screenToWorld 同款：减 board 原点与 view.x/y，再除缩放 */
  function worldAt(cx, cy) {
    var b = board(), s = st();
    if (!b) return { x: 0, y: 0 };
    var r = b.getBoundingClientRect();
    var v = (s && s.view) || { x: 0, y: 0, s: 1 };
    var k = Math.max(v.s || 1, 0.01);
    return { x: (cx - r.left - v.x) / k, y: (cy - r.top - v.y) / k };
  }

  /* ------------------------------- 数据读写 ------------------------------- */
  /* settings.canvasGroups 是唯一真源；state.canvas 没载入前返回空数组（别造临时副本） */
  function groups() {
    var s = st();
    if (!s || !s.canvas) return [];
    var set = s.canvas.settings;
    if (!set || typeof set !== 'object') { set = {}; s.canvas.settings = set; }
    if (!Array.isArray(set[KEY])) set[KEY] = [];
    return set[KEY];
  }
  function save() {
    var h = window.__h3;
    if (h && typeof h.scheduleSave === 'function') {
      try { h.scheduleSave(); } catch (e) { /* 基线未就绪，下一次编辑会补 */ }
    }
  }
  function findGroup(gid) {
    var gs = groups();
    for (var i = 0; i < gs.length; i += 1) if (gs[i] && gs[i].id === gid) return gs[i];
    return null;
  }
  function groupOf(nodeId) {
    var gs = groups();
    for (var i = 0; i < gs.length; i += 1) {
      if ((gs[i].nodeIds || []).indexOf(nodeId) >= 0) return gs[i];
    }
    return null;
  }
  function defaultName() {
    var gs = groups(), n = 1;
    var used = {};
    gs.forEach(function (g) { used[String(g.name || '')] = 1; });
    while (used['分组 ' + n]) n += 1;
    return '分组 ' + n;
  }
  function nextColor() {
    var gs = groups();
    var used = {};
    gs.forEach(function (g) { used[String(g.color || '')] = 1; });
    for (var i = 0; i < COLORS.length; i += 1) if (!used[COLORS[i]]) return COLORS[i];
    return COLORS[gs.length % COLORS.length];
  }

  /* 清洗：成员必须是活节点；空组消失；一个节点只归一个组（后建的组赢）。
     返回「有没有真的改过数据」，只有改过才写盘，避免每次刷新都 scheduleSave。 */
  function sanitize(gs) {
    var s = st(), changed = false;
    var live = {};
    ((s && s.nodes) || []).forEach(function (n) { if (n && n.id) live[n.id] = 1; });
    for (var i = gs.length - 1; i >= 0; i -= 1) {
      var g = gs[i];
      if (!g || typeof g !== 'object' || !g.id) { gs.splice(i, 1); changed = true; continue; }
      var ids = Array.isArray(g.nodeIds) ? g.nodeIds : (g.nodeIds = []);
      var kept = [];
      for (var k = 0; k < ids.length; k += 1) {
        if (live[ids[k]] && kept.indexOf(ids[k]) < 0) kept.push(ids[k]);
        else changed = true;
      }
      if (kept.length !== ids.length) { g.nodeIds = kept; changed = true; }
      if (!g.nodeIds.length) { gs.splice(i, 1); changed = true; continue; }
      if (!g.name) { g.name = defaultName(); changed = true; }
      if (!g.color) { g.color = COLORS[i % COLORS.length]; changed = true; }
    }
    /* 重复归属：从前往后扫，已认领的从后面的组里摘掉 */
    var owner = {};
    gs.forEach(function (g) {
      g.nodeIds = g.nodeIds.filter(function (id) {
        if (owner[id]) { changed = true; return false; }
        owner[id] = 1;
        return true;
      });
    });
    for (var j = gs.length - 1; j >= 0; j -= 1) if (!gs[j].nodeIds.length) { gs.splice(j, 1); changed = true; }
    return changed;
  }

  /* ------------------------------- 渲染 ------------------------------- */
  /* 两层：#grpLayer 在 #nodeLayer 之前（框永远压在卡片下面），
     #grpHeads 追加在 #nodeLayer 之后（组头要能被点到 —— 若和框同层，
     上方任一节点卡片都会把组头盖住，点不着也看不见）。 */
  function ensureLayer() {
    var w = document.getElementById('world');
    var nl = nodeLayer();
    if (!w || !nl) return null;
    if (!layer || !layer.isConnected || layer.parentNode !== w) {
      layer = document.createElement('div');
      layer.id = 'grpLayer';
      layer.className = 'grp-layer';
      w.insertBefore(layer, nl);
    }
    if (!headLayer || !headLayer.isConnected || headLayer.parentNode !== w) {
      headLayer = document.createElement('div');
      headLayer.id = 'grpHeads';
      headLayer.className = 'grp-heads';
      w.appendChild(headLayer);
    }
    return layer;
  }

  /* 成员包围盒（世界坐标）。尺寸读 offsetWidth/offsetHeight：节点用 transform 定位，
     offsetLeft 拿不到位置；offsetWidth 不受 world 的 scale 影响，正好是卡片逻辑尺寸。 */
  function boundsOf(g) {
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity, any = false;
    (g.nodeIds || []).forEach(function (id) {
      var n = nodeById(id), el = nodeEl(id);
      if (!n || !el) return;
      var w = el.offsetWidth || Number(n.w) || 0;
      var h = el.offsetHeight || Number(n.h) || 0;
      if (!w || !h) return;
      var x = Number(n.x) || 0, y = Number(n.y) || 0;
      any = true;
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x + w > maxX) maxX = x + w;
      if (y + h > maxY) maxY = y + h;
    });
    if (!any) return null;
    return {
      x: Math.round(minX - PAD),
      y: Math.round(minY - PAD),
      w: Math.round(Math.max(160, maxX - minX + PAD * 2)),
      h: Math.round(Math.max(90, maxY - minY + PAD * 2))
    };
  }

  var ICO = {
    run: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.4v13.2L19 12z"/></svg>',
    pen: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14.5 5.5l4 4"/></svg>',
    ungroup: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><rect x="3" y="3" width="7.4" height="7.4" rx="1.6"/><rect x="13.6" y="13.6" width="7.4" height="7.4" rx="1.6"/></svg>',
    group: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="18" height="18" rx="3" stroke-dasharray="3 2.6"/><rect x="7.4" y="7.4" width="4.6" height="4.6" rx="1"/><rect x="12.4" y="12.4" width="4.6" height="4.6" rx="1"/></svg>'
  };

  function headHTML(g) {
    return '<span class="grp-dot" data-g="color" title="换个颜色"></span>'
      + '<span class="grp-name">' + esc(g.name || '分组') + '</span>'
      + '<span class="grp-n">' + (g.nodeIds || []).length + '</span>'
      + '<span class="grp-acts">'
      + '<button type="button" data-g="run" title="整组执行（按从左到右顺序逐个跑）">' + ICO.run + '</button>'
      + '<button type="button" data-g="rename" title="重命名">' + ICO.pen + '</button>'
      + '<button type="button" data-g="ungroup" title="解组（只拆容器，节点都留着）">' + ICO.ungroup + '</button>'
      + '</span>';
  }

  /* 组框 / 组头刷新：几何每帧只写 style（变了才写），文案与选中态按签名重建 innerHTML。
     拖动某一组时该组只更新几何，不重建 DOM —— 否则头里的按钮每帧重建，指针会跳。 */
  function paintBoxes() {
    var s = st();
    if (!s) return;
    var gs = groups();
    /* 画布还没载入（nodes 为空）时不清洗：此刻「成员都不存在」是假象，
       真删了会把画布 settings 里的分组一起抹掉。等有节点了再收孤儿。 */
    if (gs.length && s.nodes && s.nodes.length) {
      if (sanitize(gs)) save();
    }
    var host = ensureLayer();
    if (!host || !headLayer) return;

    var sel = {};
    if (window.__msel && typeof window.__msel.selection === 'function') {
      window.__msel.selection().forEach(function (id) { sel[id] = 1; });
    }

    var seen = {};
    gs.forEach(function (g, idx) {
      seen[g.id] = 1;
      var b = boundsOf(g);
      var boxEl = host.querySelector('.grp-box[data-gid="' + g.id + '"]');
      var headEl = headLayer.querySelector('.grp-head[data-gid="' + g.id + '"]');
      if (!b) { if (boxEl) boxEl.remove(); if (headEl) headEl.remove(); return; }
      if (!boxEl) {
        boxEl = document.createElement('div');
        boxEl.className = 'grp-box';
        boxEl.dataset.gid = g.id;
        host.appendChild(boxEl);
      }
      if (!headEl) {
        headEl = document.createElement('div');
        headEl.className = 'grp-head';
        headEl.dataset.gid = g.id;
        headEl.setAttribute('title', '拖动整组移动 · 单击选中全部 · 双击改名');
        headLayer.appendChild(headEl);
        boxEl._sig = headEl._sig = '';
      }
      var color = g.color || COLORS[idx % COLORS.length];
      var on = true;
      for (var i = 0; i < g.nodeIds.length; i += 1) if (!sel[g.nodeIds[i]]) { on = false; break; }

      boxEl.style.left = b.x + 'px';
      boxEl.style.top = b.y + 'px';
      boxEl.style.width = b.w + 'px';
      boxEl.style.height = b.h + 'px';
      headEl.style.left = (b.x - 1) + 'px';
      headEl.style.top = (b.y - HEAD_GAP) + 'px';

      if (drag && drag.gid === g.id) {
        boxEl._sig = headEl._sig = 'drag';
        return;
      }
      var sig = [b.x, b.y, b.w, b.h, color, on ? 1 : 0].join('|');
      if (boxEl._sig !== sig) {
        boxEl._sig = sig;
        boxEl.style.setProperty('--grp', color);
        boxEl.classList.toggle('on', on);
      }
      var hsig = [g.name, g.nodeIds.length, color, on ? 1 : 0].join('|');
      if (headEl._sig !== hsig) {
        headEl._sig = hsig;
        headEl.style.setProperty('--grp', color);
        headEl.classList.toggle('on', on);
        headEl.innerHTML = headHTML(g);
      }
    });

    /* 数据里已经没有的组：两层 DOM 一起清掉 */
    [host, headLayer].forEach(function (l) {
      Array.prototype.slice.call(l.children).forEach(function (el) {
        if (!seen[el.dataset.gid]) el.remove();
      });
    });

    paintBar();
  }

  /* --------------------------- 底部多选浮条 --------------------------- */
  function selection() {
    if (window.__msel && typeof window.__msel.selection === 'function') return window.__msel.selection();
    return [];
  }
  function commonGroup(ids) {
    if (!ids.length) return null;
    var g = groupOf(ids[0]);
    if (!g) return null;
    for (var i = 1; i < ids.length; i += 1) if (groupOf(ids[i]) !== g) return null;
    return g;
  }
  function selRect() {
    var left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity, any = false;
    selection().forEach(function (id) {
      var el = nodeEl(id);
      if (!el) return;
      var r = el.getBoundingClientRect();
      if (!r.width || !r.height) return;
      any = true;
      left = Math.min(left, r.left); top = Math.min(top, r.top);
      right = Math.max(right, r.right); bottom = Math.max(bottom, r.bottom);
    });
    return any ? { left: left, top: top, right: right, bottom: bottom } : null;
  }

  function ensureBar() {
    if (bar) return bar;
    bar = document.createElement('div');
    bar.className = 'grp-bar';
    bar.hidden = true;
    document.body.appendChild(bar);
    return bar;
  }

  function paintBar() {
    var b = ensureBar();
    var ids = selection();
    var panel = document.getElementById('panel');
    var busyOverlay = (panel && !panel.hidden);
    if (ids.length < 2 || busyOverlay) { b.hidden = true; barSig = ''; return; }

    var g = commonGroup(ids);
    var sig = ids.length + '|' + (g ? g.id + '|' + g.name : '');
    if (sig !== barSig) {
      barSig = sig;
      b.innerHTML = '<span class="grp-bar-n">已选 ' + ids.length + ' 个节点</span>'
        + '<button type="button" data-a="group">' + ICO.group + '<b>新建分组</b></button>'
        + (g ? '<button type="button" data-a="ungroup">' + ICO.ungroup + '<b>解组</b></button>' : '')
        + '<button type="button" data-a="clear">取消</button>';
    }
    var r = selRect();
    if (!r) { b.hidden = true; return; }
    b.hidden = false;
    var bw = b.offsetWidth || 260;
    var left = clamp(r.left + (r.right - r.left) / 2 - bw / 2, 8, Math.max(8, innerWidth - bw - 8));
    var top = r.top - 46;
    if (top < 64) top = Math.min(innerHeight - 60, r.bottom + 12);
    if (bar.style.left !== left + 'px') bar.style.left = left + 'px';
    if (bar.style.top !== top + 'px') bar.style.top = top + 'px';
  }

  /* --------------------------- 热区刷新调度 --------------------------- */
  /* 只在「刚有交互」的窗口里逐帧刷新：节点拖拽每帧都会 mousemove / 触发重绘，
     静止时一次也不跑（读取 offsetWidth 会强制布局，常驻 rAF 是纯浪费）。 */
  function pulse(ms) {
    hotUntil = Math.max(hotUntil, Date.now() + (ms || HOT_MS));
    if (rafOn) return;
    rafOn = true;
    var step = function () {
      paintBoxes();
      if (Date.now() < hotUntil) requestAnimationFrame(step);
      else rafOn = false;
    };
    requestAnimationFrame(step);
  }

  /* ------------------------------- 建组 / 解组 ------------------------------- */
  async function askName(title, value) {
    if (window.sitePrompt) {
      var v = await window.sitePrompt({
        mode: 'prompt', title: title, label: '分组名称',
        value: value || '', placeholder: '例如：主角定妆 · 高清',
        okText: '确定', cancelText: '取消'
      });
      return v == null ? null : String(v).trim();
    }
    var raw = window.prompt(title, value || '');
    return raw == null ? null : String(raw).trim();
  }

  async function createGroup() {
    var ids = selection();
    if (ids.length < 2) { toast('先选中至少 2 个节点（Ctrl/⌘ + 框选）', true); return; }
    var order = ids.slice();
    var name = await askName('新建分组', defaultName());
    if (name == null) return;
    if (!name) name = defaultName();
    var gs = groups();
    /* 一个节点只归一个组：先把这些节点从旧组里摘出来 */
    gs.forEach(function (g) {
      g.nodeIds = (g.nodeIds || []).filter(function (id) { return order.indexOf(id) < 0; });
    });
    for (var i = gs.length - 1; i >= 0; i -= 1) if (!gs[i].nodeIds.length) gs.splice(i, 1);
    gs.push({
      id: uid(), name: name, color: nextColor(),
      nodeIds: order, ts: Date.now()
    });
    pulse();
    save();
    toast('已建分组 · ' + name + '（拖动组头可整组移动）');
  }

  function removeGroup(g) {
    if (!g) return;
    var gs = groups();
    var i = gs.indexOf(g);
    if (i < 0) return;
    gs.splice(i, 1);
    pulse();
    save();
    toast('已解组 · ' + (g.name || '分组') + '（节点都还在）');
  }

  async function renameGroup(g) {
    if (!g) return;
    var name = await askName('重命名分组', g.name || '');
    if (name == null || !name) return;
    g.name = name;
    pulse();
    save();
  }

  function cycleColor(g) {
    if (!g) return;
    var i = COLORS.indexOf(g.color);
    g.color = COLORS[(i + 1) % COLORS.length];
    pulse();
    save();
  }

  /* 单击组头 = 选中整组成员（接到 msel 的选中集，后续还能批量拖动 / 再建组） */
  function selectGroup(g) {
    if (!g) return;
    if (window.__msel && typeof window.__msel.set === 'function') {
      window.__msel.set(g.nodeIds.slice());
      return;
    }
    var s = st();
    if (s && g.nodeIds.length) { s.selId = g.nodeIds[0]; }
  }

  /* ------------------------------- 整组执行 ------------------------------- */
  function runnable(n) {
    if (!n) return false;
    var h = window.__h3;
    var kind = (h && typeof h.nodeKindOf === 'function') ? h.nodeKindOf(n) : '';
    if (kind !== 'gen') return false;
    if (n.type === 'prompt') return false;      /* 文本节点没有生成动作 */
    return true;
  }

  function waitIdle(id, limitMs) {
    var until = Date.now() + (limitMs || 20 * 60 * 1000);
    return new Promise(function (resolve) {
      (function poll() {
        var s = st();
        var running = !!(s && s.running && s.running[id]);
        if (!running || Date.now() > until) return resolve(!running);
        setTimeout(poll, 500);
      })();
    });
  }

  async function runGroup(g) {
    if (!g) return;
    if (execBusy) { toast('整组执行正在进行中', true); return; }
    var s = st();
    if (!s) return;
    var ids = (g.nodeIds || []).filter(function (id) {
      var n = nodeById(id);
      return n && runnable(n) && !(s.running && s.running[id]);
    }).sort(function (a, b) {
      var na = nodeById(a), nb = nodeById(b);
      return ((Number(na.x) || 0) - (Number(nb.x) || 0)) || ((Number(na.y) || 0) - (Number(nb.y) || 0));
    });
    if (!ids.length) { toast('组里没有可执行的生成节点（或都在跑）', true); return; }

    var ok = true;
    if (window.siteConfirm) {
      ok = await window.siteConfirm({
        title: '整组执行 · ' + (g.name || '分组'),
        message: '按从左到右的顺序逐个执行 ' + ids.length + ' 个生成节点，一条跑完再开下一条。',
        note: '期间会依次切换右侧面板；要停就在面板上点取消。',
        okText: '开始执行'
      });
    } else {
      ok = window.confirm('整组执行 ' + ids.length + ' 个节点？');
    }
    if (!ok) return;

    execBusy = true;
    try {
      for (var i = 0; i < ids.length; i += 1) {
        if (!nodeById(ids[i])) continue;
        if (window.__h3 && typeof window.__h3.openPanel === 'function') {
          window.__h3.openPanel(ids[i]);
        }
        await sleep(180);
        var btn = document.getElementById('runBtn');
        if (!btn || btn.disabled) continue;
        btn.click();
        await sleep(260);
        await waitIdle(ids[i]);
      }
      toast('整组执行完成 · ' + (g.name || '分组'));
    } finally {
      execBusy = false;
      pulse();
    }
  }

  /* ------------------------------- 事件 ------------------------------- */
  /* 组头按下：捕获阶段拦掉基线「空白处 = 平移画布」；拖动写成员 x/y */
  function onDown(e) {
    if (e.button !== 0) return;
    /* 记下「按下的是哪个节点」：松手时若真的拖动过，再看它落点是否在某个组框里
       （拖进框 = 加入分组）。Ctrl/⌘/Shift 起手是框选，不算拖动。 */
    if (!(e.ctrlKey || e.metaKey || e.shiftKey)) {
      var nel = e.target.closest ? e.target.closest('.h3-node') : null;
      down = nel ? { id: nel.dataset.id, x: e.clientX, y: e.clientY } : null;
    } else {
      down = null;
    }
    var head = e.target.closest ? e.target.closest('.grp-head') : null;
    var boxEl = head ? null : (e.target.closest ? e.target.closest('.grp-box') : null);
    if (!head && !boxEl) return;
    /* 组框内按住 Ctrl/⌘ 起手是框选：不接管，放给 canvas-multi-select（要圈选就别拖组） */
    if (!head && (e.ctrlKey || e.metaKey)) return;
    var g = findGroup(head ? head.dataset.gid : boxEl.dataset.gid);
    if (!g) return;
    /* 按钮 / 色点各管各的，不启动拖动（否则点一下也会被判成 drag 而丢掉 click） */
    if (head && e.target.closest('[data-g="run"],[data-g="rename"],[data-g="ungroup"],[data-g="color"]')) return;
    e.preventDefault();
    e.stopPropagation();
    var p0 = worldAt(e.clientX, e.clientY);
    var items = [];
    (g.nodeIds || []).forEach(function (id) {
      var n = nodeById(id);
      if (n) items.push({ id: id, node: n, x: Number(n.x) || 0, y: Number(n.y) || 0 });
    });
    /* from：'head' 松手不动 = 选中整组；'box' 松手不动 = 当点空白（清选中） */
    drag = {
      gid: g.id, from: head ? 'head' : 'box', p0: p0, items: items,
      sx: e.clientX, sy: e.clientY, moved: false, dx: 0, dy: 0
    };
    if (headLayer) headLayer.classList.add('dragging');
    if (layer) layer.classList.add('dragging');
  }

  /* 拖动单个节点松手：节点中心落在某个组框里 → 加入该组（已经在里面就不动） */
  function joinGroupByDrop(id) {
    var n = nodeById(id), el = nodeEl(id);
    if (!n || !el) return;
    var r = el.getBoundingClientRect();
    if (!r.width || !r.height) return;
    var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    var gs = groups(), target = null;
    for (var i = 0; i < gs.length; i += 1) {
      var be = layer && layer.querySelector('.grp-box[data-gid="' + gs[i].id + '"]');
      if (!be) continue;
      var br = be.getBoundingClientRect();
      if (cx >= br.left && cx <= br.right && cy >= br.top && cy <= br.bottom) { target = gs[i]; break; }
    }
    if (!target) return;
    var cur = groupOf(id);
    if (cur === target) return;
    if (cur) cur.nodeIds = (cur.nodeIds || []).filter(function (x) { return x !== id; });
    target.nodeIds.push(id);
    pulse();
    save();
    toast('已加入分组 · ' + (target.name || '分组'));
  }

  function onMove(e) {
    if (!drag) return;
    if (Math.abs(e.clientX - drag.sx) + Math.abs(e.clientY - drag.sy) > 3) drag.moved = true;
    if (!drag.moved) return;
    var p = worldAt(e.clientX, e.clientY);
    var dx = p.x - drag.p0.x, dy = p.y - drag.p0.y;
    drag.dx = dx;
    drag.dy = dy;
    drag.items.forEach(function (it) {
      it.node.x = Math.round(it.x + dx);
      it.node.y = Math.round(it.y + dy);
      var el = nodeEl(it.id);
      if (el) el.style.transform = 'translate3d(' + it.node.x + 'px,' + it.node.y + 'px,0)';
    });
    pulse(200);
  }

  function onUp(e) {
    var d = drag;
    drag = null;
    if (headLayer) headLayer.classList.remove('dragging');
    if (layer) layer.classList.remove('dragging');
    if (d) {
      var g = findGroup(d.gid);
      if (d.moved) {
        try {
          if (window.__h3 && window.__h3.renderWires) window.__h3.renderWires();
        } catch (err) { }
        save();
        pulse();
        return;
      }
      /* 没拖动：点组头 = 选中整组（选中后再按 Ctrl+G 可另起上层分组）；
         点框内空白 = 点画布空白，清掉选中，别让框把「取消选择」也吃了。 */
      if (g) {
        if (d.from === 'head') selectGroup(g);
        else if (window.__msel && typeof window.__msel.clear === 'function') window.__msel.clear();
      }
    }
    var nd = down;
    down = null;
    if (nd && e && Math.abs(e.clientX - nd.x) + Math.abs(e.clientY - nd.y) > 8) {
      joinGroupByDrop(nd.id);
    }
  }

  function onClick(e) {
    var b = e.target.closest ? e.target.closest('[data-a]') : null;
    if (b) {
      e.preventDefault();
      e.stopPropagation();
      var act = b.dataset.a;
      if (act === 'group') createGroup();
      else if (act === 'ungroup') { var g = commonGroup(selection()); if (g) removeGroup(g); }
      else if (act === 'clear' && window.__msel) window.__msel.clear();
      return;
    }
    var btn = e.target.closest ? e.target.closest('.grp-head [data-g]') : null;
    if (!btn) return;
    var head = btn.closest('.grp-head');
    var g2 = head ? findGroup(head.dataset.gid) : null;
    if (!g2) return;
    e.preventDefault();
    e.stopPropagation();
    var what = btn.dataset.g;
    if (what === 'run') runGroup(g2);
    else if (what === 'rename') renameGroup(g2);
    else if (what === 'ungroup') removeGroup(g2);
    else if (what === 'color') cycleColor(g2);
  }

  function onDblClick(e) {
    var head = e.target.closest ? e.target.closest('.grp-head') : null;
    if (!head) return;
    var g = findGroup(head.dataset.gid);
    if (!g) return;
    e.preventDefault();
    e.stopPropagation();
    renameGroup(g);
  }

  function onKey(e) {
    if (!(e.ctrlKey || e.metaKey) || (e.key !== 'g' && e.key !== 'G')) return;
    var ae = document.activeElement;
    if (ae && (/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName || '') || ae.isContentEditable)) return;
    var dlg = window.__dlg;
    if (dlg && typeof dlg.isOpen === 'function' && dlg.isOpen()) return;
    var ids = selection();
    if (ids.length < 2) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.shiftKey) {
      var g = commonGroup(ids);
      if (g) removeGroup(g); else toast('这些节点不在同一个分组里', true);
      return;
    }
    createGroup();
  }

  function onSelectionChange() {
    pulse(260);
  }

  function onMouseMoveWindow() { pulse(220); }

  function attachObserver() {
    var nl = nodeLayer();
    if (!nl || typeof MutationObserver === 'undefined') return false;
    var obs = new MutationObserver(function () { pulse(260); });
    obs.observe(nl, { childList: true, subtree: false });
    return true;
  }

  /* ------------------------------- 启动 ------------------------------- */
  function injectCss() {
    if (document.querySelector('link[data-grp-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('data-grp-css', '1');
    link.href = '/static/css/canvas-groups.css?v=' + (window.__ASSET_V__ || VERSION);
    (document.head || document.body).appendChild(link);
  }

  function boot() {
    if (window.__grp) return;
    injectCss();
    ensureLayer();
    document.addEventListener('mousedown', onDown, true);
    document.addEventListener('click', onClick, true);
    document.addEventListener('dblclick', onDblClick, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('mousemove', onMove, true);
    window.addEventListener('mouseup', onUp, true);
    window.addEventListener('mousemove', onMouseMoveWindow, true);
    window.addEventListener('wheel', function () { pulse(320); }, { capture: true, passive: true });
    window.addEventListener('resize', function () { pulse(320); });
    window.addEventListener('msel:change', onSelectionChange);

    var n = 0;
    var t = setInterval(function () {
      n += 1;
      if (attachObserver() || n > 40) clearInterval(t);
    }, 120);
    attachObserver();
    pulse();

    window.__grp = {
      version: VERSION,
      groups: groups,
      list: function () { return groups().map(function (g) {
        return { id: g.id, name: g.name, color: g.color, nodeIds: (g.nodeIds || []).slice() };
      }); },
      create: createGroup,
      remove: function (gid) { removeGroup(findGroup(gid)); },
      rename: function (gid, name) {
        var g = findGroup(gid);
        if (!g || !name) return false;
        g.name = String(name);
        pulse(); save(); return true;
      },
      run: function (gid) { return runGroup(findGroup(gid)); },
      select: function (gid) { selectGroup(findGroup(gid)); },
      groupOf: groupOf,
      sync: paintBoxes
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
