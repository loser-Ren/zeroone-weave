/* canvas-multi-select.js —— 画布节点 / 素材批量选择 + 批量移动
 *
 * 背景（2026-11-13，用户口径「增加节点、素材批量选择，ctrl+鼠标左键框选，然后批量移动」）：
 *   基线 h3-canvas.js 只有单选 state.selId，board 的 mousedown 只分「拖单节点 / 平移画布」，
 *   完全没有框选与多选。这里在补丁层补齐，覆盖画布上所有 .h3-node
 *   （素材卡、生成节点、提示词节点一视同仁）。
 *
 * 交互：
 *   · Ctrl/⌘ + 左键拖框 = 加选框内节点（拖框过程实时预览命中）；
 *   · Ctrl/⌘ + 左键点节点 = 切换该节点；点空白 = 清空；
 *   · 直接拖动任一已选节点 = 全部选中节点一起移动；
 *   · 普通点空白 / 未选节点 = 清空多选（回到基线单选）；Ctrl+A 全选；Esc 取消。
 *   · 2026-11-24：Ctrl/⌘ 起手的选中，msel:change 带 detail.multi=true。对比浮层据此
 *     延迟自动弹——否则 Ctrl+点第二张图就被全屏浮层盖住，第三张根本点不到。
 *
 * 与基线的分工（关键，别改成自己接管拖拽）：
 *   · Ctrl 起手在 document 捕获阶段 stopPropagation，挡掉基线 mousedown（否则会同时拖节点/平移）；
 *   · 批量移动**不拦 mousedown**，让基线 drag 正常拖「抓住的那一个」并负责 rAF 重绘连线、
 *     mouseup 调 scheduleSave；本脚本只在 window 捕获阶段的 mousemove 里，把同一世界位移
 *     镜像写到其余选中节点（state.nodes 的 x/y + el.style.transform），
 *     基线的 renderWires 在同一帧末读到的数据已是最终位置。
 *   · state.selId 一律不碰（paintSelection / 连线流光只认单选，见 canvas-wire-select.js 的坑）。
 *
 * 约束（AGENTS.md R3 / R10）：h3-canvas.js / css 一行不改；原生 ES，无构建链、无 CDN。
 * 样式在 canvas-node-ux.css 的 msel-* 段。
 *
 * 2026-11-16（节点分组配套）：选中集不再是本脚本内部私有——
 *   · paint() 末尾广播 `msel:change`（detail.ids / detail.size），canvas-groups.js 靠它
 *     即时刷新「新建分组」浮条与组框高亮，不必轮询；
 *   · 对外加 set(ids) / add(ids)：点组头「选中整组」走这里，选中态仍只有一份（本脚本的 Set）；
 *   · onDown 对 .grp-head/.grp-bar 早退；.grp-box 仅在无修饰键时早退（Ctrl 起手可框选）：
 *     这里也不能顺手 clearSelection（单击组头本身就是选中整组）。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.24.1';
  var selected = new Set();
  var box = null, tip = null, obs = null;
  var marquee = null, batch = null;
  var suppressUntil = 0;
  var multiGesture = false;   /* 最近一次选中来自 Ctrl/⌘ 多选手势（供对比浮层让路） */

  function st() {
    var h = window.__h3;
    if (!h || !h.state) return null;
    return typeof h.state === 'function' ? h.state() : h.state;
  }
  function board() { return document.getElementById('board'); }
  function nodeEl(id) { return document.getElementById('n_' + id); }

  /* 基线 screenToWorld 同款：减 board 原点与 view.x/y，除 view.s（J:2668-2673） */
  function worldAt(cx, cy) {
    var b = board(), s = st();
    if (!b) return { x: 0, y: 0 };
    var r = b.getBoundingClientRect();
    var v = (s && s.view) || { x: 0, y: 0, s: 1 };
    var k = Math.max(v.s || 1, 0.01);
    return { x: (cx - r.left - v.x) / k, y: (cy - r.top - v.y) / k };
  }

  /* 浮层/表单不参与框选，避免吃掉按钮、菜单的输入 */
  function uiTarget(t) {
    return !!(t && t.closest && t.closest(
      'button,input,textarea,select,[contenteditable="true"],' +
      '.h3-panel,.h3-pop,.h3-ctx,.h3-createmenu,.h3-fab,.h3-top,.h3-side,' +
      '.ab-menu,.ab-plus,.cdlg-mask'));
  }

  function ensureUI() {
    if (box) return;
    box = document.createElement('div');
    box.className = 'msel-marquee';
    box.hidden = true;
    document.body.appendChild(box);
    tip = document.createElement('div');
    tip.className = 'msel-tip';
    tip.hidden = true;
    document.body.appendChild(tip);
  }

  function paint() {
    var s = st();
    if (!s) return;
    var live = new Set((s.nodes || []).map(function (n) { return n.id; }));
    selected.forEach(function (id) { if (!live.has(id)) selected.delete(id); });
    var preview = marquee ? marquee.hit : null;
    document.querySelectorAll('.h3-node').forEach(function (el) {
      var id = el.dataset.id;
      el.classList.toggle('msel-on', selected.has(id));
      el.classList.toggle('msel-preview', !!preview && preview.has(id) && !selected.has(id));
    });
    if (tip) {
      tip.hidden = selected.size === 0;
      if (selected.size) {
        tip.textContent = '已选 ' + selected.size + ' 个节点 · 拖动任一节点批量移动 · Ctrl+框选加选 · Esc 取消';
      }
    }
    /* 选中集变化广播：分组脚本（canvas-groups.js）据此画「新建分组」浮条与组框高亮，
       两处各自维护自己的 DOM，不再互相轮询 selection()。 */
    try {
      window.dispatchEvent(new CustomEvent('msel:change', {
        detail: { ids: Array.from(selected), size: selected.size, multi: multiGesture }
      }));
    } catch (err) { /* 老浏览器没有 CustomEvent 构造器时忽略（只影响浮条即时刷新） */ }
  }

  /* 状态落定的 paint 同步跑：选中反馈不依赖 rAF（后台/低帧率下会明显延迟） */
  function clearSelection() {
    if (!selected.size) return;
    selected.clear();
    paint();
  }

  function toggle(id) {
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    paint();
  }

  function normRect(x0, y0, x1, y1) {
    return {
      left: Math.min(x0, x1), top: Math.min(y0, y1),
      right: Math.max(x0, x1), bottom: Math.max(y0, y1)
    };
  }

  /* 命中判定用屏幕矩形相交（节点 rect 已含 view 缩放），绕开未暴露的 rectOf/cardSize */
  function hitNodes(r) {
    var ids = new Set();
    document.querySelectorAll('.h3-node').forEach(function (el) {
      var b = el.getBoundingClientRect();
      if (b.width < 1 || b.height < 1) return;
      if (b.right >= r.left && b.left <= r.right && b.bottom >= r.top && b.top <= r.bottom) {
        ids.add(el.dataset.id);
      }
    });
    return ids;
  }

  function startMarquee(e) {
    var b = board();
    if (!b || !b.contains(e.target)) return;
    var hit = e.target.closest ? e.target.closest('.h3-node') : null;
    e.preventDefault();
    e.stopPropagation();               /* 基线 board mousedown 不能同时起 drag/pan */
    ensureUI();
    marquee = {
      x0: e.clientX, y0: e.clientY, x: e.clientX, y: e.clientY,
      moved: false, hit: new Set(), startId: hit ? hit.dataset.id : ''
    };
  }

  function updateMarquee(e) {
    var m = marquee;
    if (!m) return;
    m.x = e.clientX;
    m.y = e.clientY;
    if (!m.moved && Math.abs(m.x - m.x0) + Math.abs(m.y - m.y0) > 3) m.moved = true;
    if (!m.moved) return;
    var r = normRect(m.x0, m.y0, m.x, m.y);
    box.hidden = false;
    box.style.left = r.left + 'px';
    box.style.top = r.top + 'px';
    box.style.width = (r.right - r.left) + 'px';
    box.style.height = (r.bottom - r.top) + 'px';
    m.hit = hitNodes(r);
    paint();                             /* 逐事件同步刷，最后一次移动也不落后 */
  }

  function finishMarquee() {
    var m = marquee;
    if (!m) return;
    marquee = null;                     /* 先清状态，paint 才会把预览 class 摘掉 */
    if (box) box.hidden = true;
    if (m.moved) {
      m.hit.forEach(function (id) { selected.add(id); });
      paint();
    } else if (m.startId) {
      toggle(m.startId);
    } else {
      clearSelection();
    }
    suppressUntil = Date.now() + 400;  /* 吃掉随后那次 click，别让基线开面板 */
  }

  function cancelMarquee() {
    marquee = null;
    if (box) box.hidden = true;
    paint();
    suppressUntil = Date.now() + 400;
  }

  /* 批量移动：只记录初值，位移交给每帧镜像；抓住的那个由基线 drag 自己写 */
  function startBatch(e, hit) {
    var s = st();
    if (!s) return;
    var p0 = worldAt(e.clientX, e.clientY);
    var entries = [];
    (s.nodes || []).forEach(function (n) {
      if (!selected.has(n.id)) return;
      entries.push({ id: n.id, node: n, x: Number(n.x || 0), y: Number(n.y || 0) });
    });
    batch = {
      grabId: hit.dataset.id, p0: p0, entries: entries,
      sx: e.clientX, sy: e.clientY, moved: false, dx: 0, dy: 0
    };
  }

  function moveBatch(e) {
    var b = batch;
    if (!b) return;
    if (Math.abs(e.clientX - b.sx) + Math.abs(e.clientY - b.sy) > 3) b.moved = true;
    var p = worldAt(e.clientX, e.clientY);
    var dx = p.x - b.p0.x, dy = p.y - b.p0.y;
    b.dx = dx;
    b.dy = dy;
    b.entries.forEach(function (it) {
      if (it.id === b.grabId) return;
      it.node.x = Math.round(it.x + dx);
      it.node.y = Math.round(it.y + dy);
      var el = nodeEl(it.id);
      if (el) el.style.transform = 'translate3d(' + it.node.x + 'px,' + it.node.y + 'px,0)';
    });
    /* 不自己调 renderWires：基线本帧末的 scheduleFrame({wires:true}) 会按 state 全量重画 */
  }

  function finishBatch() {
    var b = batch;
    batch = null;
    if (!b || !b.moved) return;
    suppressUntil = Date.now() + 400;
    /* 兜底：基线 drag 若被别的补丁拦下，抓住的那个节点没动，这里按同一位移补齐 */
    var grab = null;
    b.entries.forEach(function (it) { if (it.id === b.grabId) grab = it; });
    if (grab && grab.node.x === grab.x && grab.node.y === grab.y) {
      grab.node.x = Math.round(grab.x + b.dx);
      grab.node.y = Math.round(grab.y + b.dy);
      var el = nodeEl(grab.id);
      if (el) el.style.transform = 'translate3d(' + grab.node.x + 'px,' + grab.node.y + 'px,0)';
    }
    try {
      if (window.__h3.renderWires) window.__h3.renderWires();
      if (window.__h3.scheduleSave) window.__h3.scheduleSave();
    } catch (err) { /* 基线未就绪时下一次 mousemove 会补上 */ }
  }

  function onDown(e) {
    if (e.button !== 0) return;
    var b = board();
    if (!b || !b.contains(e.target)) return;
    /* 分组组头 / 浮条：交给 canvas-groups.js（拖组头 = 整组移动，单击 = 选中整组）。
       这里必须早退、且不能 clearSelection —— 否则点组头会先把选中集清空。
       组框例外：不按修饰键时交给分组脚本（按住框内空白 = 整组拖动），
       按住 Ctrl/⌘ 时仍归这里（从框上起手也能框选）。 */
    if (e.target.closest && e.target.closest('.grp-head,.grp-bar')) return;
    if (e.target.closest && e.target.closest('.grp-box') && !(e.ctrlKey || e.metaKey)) return;
    if (e.ctrlKey || e.metaKey) {
      multiGesture = true;              /* 一直留到下一次普通点选 / Esc，覆盖整段多选手势 */
      if (uiTarget(e.target)) return;
      startMarquee(e);
      return;
    }
    multiGesture = false;
    var hit = e.target.closest ? e.target.closest('.h3-node') : null;
    if (uiTarget(e.target)) { clearSelection(); return; }
    if (hit && selected.has(hit.dataset.id)) { startBatch(e, hit); return; }
    clearSelection();
  }

  function onMove(e) {
    if (marquee) { updateMarquee(e); return; }
    if (batch) moveBatch(e);
  }

  function onUp() {
    if (marquee) { finishMarquee(); return; }
    if (batch) finishBatch();
  }

  /* Ctrl 框选/批量拖动后紧跟的 click 会触发基线 nodeLayer 的 openPanel，压掉它 */
  function onClick(e) {
    if (Date.now() > suppressUntil) return;
    var b = board();
    if (!b || !b.contains(e.target)) return;
    e.stopPropagation();
    e.preventDefault();
    suppressUntil = 0;
  }

  function onKey(e) {
    if (e.key === 'Escape' || e.key === 'Esc') {
      multiGesture = false;
      if (marquee) { cancelMarquee(); return; }
      clearSelection();
      return;
    }
    if (!(e.ctrlKey || e.metaKey) || (e.key !== 'a' && e.key !== 'A')) return;
    var ae = document.activeElement;
    if (ae && (/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName || '') || ae.isContentEditable)) return;
    var s = st();
    if (!s) return;
    multiGesture = true;                /* Ctrl+A 也是多选手势，别顺手开对比 */
    e.preventDefault();
    e.stopPropagation();
    selected.clear();
    (s.nodes || []).forEach(function (n) { selected.add(n.id); });
    paint();
  }

  function onBlur() { marquee = null; batch = null; paint(); }

  function attachObs() {
    var layer = document.getElementById('nodeLayer');
    if (!layer) return false;
    if (!obs && typeof MutationObserver !== 'undefined') {
      obs = new MutationObserver(paint);   /* 节点增删/重建后补回选中态 */
      obs.observe(layer, { childList: true });
    }
    return true;
  }

  function boot() {
    if (window.__msel) return;
    ensureUI();
    document.addEventListener('mousedown', onDown, true);
    document.addEventListener('click', onClick, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('mousemove', onMove, true);
    window.addEventListener('mouseup', onUp, true);
    window.addEventListener('blur', onBlur);
    var n = 0;
    var t = setInterval(function () {
      n += 1;
      if (attachObs() || n > 30) clearInterval(t);
    }, 100);
    window.__msel = {
      version: VERSION,
      selection: function () { return Array.from(selected); },
      clear: clearSelection,
      sync: paint,
      /* 分组脚本 / 自动化验收用：直接改写选中集（只收活节点，空集合等于清空） */
      set: function (ids) {
        var s = st();
        if (!s) return [];
        var live = new Set((s.nodes || []).map(function (n) { return n.id; }));
        selected.clear();
        (ids || []).forEach(function (id) { if (live.has(id)) selected.add(id); });
        paint();
        return Array.from(selected);
      },
      add: function (ids) {
        var s = st();
        if (!s) return [];
        var live = new Set((s.nodes || []).map(function (n) { return n.id; }));
        (ids || []).forEach(function (id) { if (live.has(id)) selected.add(id); });
        paint();
        return Array.from(selected);
      },
      marqueeRect: function () {
        return marquee && marquee.moved
          ? normRect(marquee.x0, marquee.y0, marquee.x, marquee.y) : null;
      }
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
