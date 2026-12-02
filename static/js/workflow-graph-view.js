/* 节点图视图交互：滚轮缩放 / 拖拽平移 / 框选局部放大 / 大图浮层 / 小地图。
 *
 * 挂载：window.__wfGraphView.attach(svg, {w, h, nodes, pos, nw, nh})
 * 约定：svg 的 viewBox 固定为 "0 0 w h"，所有图形都在 <g class="we-glayer"> 内；
 *       视图变换只改这个 g 的 transform="translate(px,py) scale(k)"。
 *       这样容器尺寸变化（含大图浮层）无需重算，内容坐标始终是同一套。
 * 与 workflow-exchange.js 的交界只有三处：attach / fit / consumeDrag。
 */
(function () {
  'use strict';

  var MAX_K = 12;          // 最大放大倍数
  var MIN_FACTOR = 0.45;   // 相对「适应窗口」还能再缩小的比例
  var FIT_PAD = 0.94;      // 适应窗口时四周留白
  var HIT = 3;             // 拖拽判定阈值（屏幕 px）
  var cur = null;
  var backdrop = null;
  var dragFlag = false;    // 拖拽/框选产生的 click 不应被「点节点看参数」吃掉

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  function mk(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function btn(label, title, extra) {
    var b = mk('button', 'wgv-btn' + (extra ? ' ' + extra : ''), label);
    b.type = 'button';
    b.title = title;
    return b;
  }

  /* 屏幕坐标 → viewBox 坐标。viewBox 固定，getScreenCTM 只受容器尺寸影响。 */
  function project(svg, x, y) {
    var m = svg.getScreenCTM && svg.getScreenCTM();
    if (!m) return null;
    try {
      var p;
      if (typeof DOMPoint === 'function') p = new DOMPoint(x, y);
      else { p = svg.createSVGPoint(); p.x = x; p.y = y; }
      var t = p.matrixTransform(m.inverse());
      return { x: t.x, y: t.y };
    } catch (e) { return null; }
  }

  /* 视口中心永远锁在实际有节点的范围内：拖再远也不会把图拖丢、只剩一片空白。 */
  function clampPan(c) {
    var b = c.bbox || { x: 0, y: 0, w: c.W, h: c.H };
    var cx = clamp((c.W / 2 - c.px) / c.k, b.x, b.x + b.w);
    var cy = clamp((c.H / 2 - c.py) / c.k, b.y, b.y + b.h);
    c.px = c.W / 2 - cx * c.k;
    c.py = c.H / 2 - cy * c.k;
  }

  function apply(c) {
    clampPan(c);
    if (c.layer) {
      c.layer.setAttribute('transform',
        'translate(' + c.px.toFixed(2) + ',' + c.py.toFixed(2) + ') scale(' + c.k.toFixed(4) + ')');
    }
    c.pct.textContent = Math.round(c.k * 100) + '%';
    if (c.miniView) {
      c.miniView.setAttribute('x', (-c.px / c.k).toFixed(2));
      c.miniView.setAttribute('y', (-c.py / c.k).toFixed(2));
      c.miniView.setAttribute('width', (c.W / c.k).toFixed(2));
      c.miniView.setAttribute('height', (c.H / c.k).toFixed(2));
    }
  }

  /* 按「实际节点占的那一块」适配，而不是按理论画布边界：
     层数多但节点稀疏时，理论宽度会把图挤成左侧一条，右边全空。 */
  function fit(c) {
    var b = c.bbox || { x: 0, y: 0, w: c.W, h: c.H };
    c.fitK = clamp(Math.min(c.W / b.w, c.H / b.h) * FIT_PAD, 0.2, 6);
    c.k = c.fitK;
    c.px = c.W / 2 - (b.x + b.w / 2) * c.k;
    c.py = c.H / 2 - (b.y + b.h / 2) * c.k;
    apply(c);
  }

  /* 以屏幕点为锚缩放：锚点对应的内容在缩放前后停在原处。 */
  function zoomAt(c, factor, clientX, clientY) {
    var a = (clientX == null) ? { x: c.W / 2, y: c.H / 2 } : project(c.svg, clientX, clientY);
    if (!a) return;
    var k2 = clamp(c.k * factor, c.fitK * MIN_FACTOR, MAX_K);
    if (k2 === c.k) return;
    var r = k2 / c.k;
    c.px = a.x - (a.x - c.px) * r;
    c.py = a.y - (a.y - c.py) * r;
    c.k = k2;
    apply(c);
  }

  function oneToOne(c) {
    var cx = (c.W / 2 - c.px) / c.k, cy = (c.H / 2 - c.py) / c.k;
    c.k = 1;
    c.px = c.W / 2 - cx;
    c.py = c.H / 2 - cy;
    apply(c);
  }

  /* 把一块内容矩形放大到铺满视口 —— 「局部放大」的核心。 */
  function zoomToRect(c, r) {
    if (!r || r.w < 1 || r.h < 1) return;
    var k2 = clamp(Math.min(c.W / r.w, c.H / r.h), c.fitK * MIN_FACTOR, MAX_K);
    c.k = k2;
    c.px = c.W / 2 - (r.x + r.w / 2) * k2;
    c.py = c.H / 2 - (r.y + r.h / 2) * k2;
    apply(c);
  }

  /* 把一组节点居中并适度放大：参数 ⇄ 节点联动用，别把单个节点怼到满屏而丢掉上下文。 */
  function focusIds(c, ids) {
    if (!c || !ids || !ids.length) return false;
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    ids.forEach(function (id) {
      var p = c.pos[String(id)];
      if (!p) return;
      x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y);
      x1 = Math.max(x1, p.x + c.nw); y1 = Math.max(y1, p.y + c.nh);
    });
    if (!isFinite(x0)) return false;
    var padX = Math.max(58, c.nw * 0.7), padY = Math.max(46, c.nh * 1.7);
    var r = { x: x0 - padX, y: y0 - padY,
              w: (x1 - x0) + 2 * padX, h: (y1 - y0) + 2 * padY };
    var k2 = clamp(Math.min(c.W / r.w, c.H / r.h), c.fitK, Math.max(c.fitK * 2.2, 1.15));
    c.k = k2;
    c.px = c.W / 2 - (r.x + r.w / 2) * k2;
    c.py = c.H / 2 - (r.y + r.h / 2) * k2;
    apply(c);
    return true;
  }

  function marqueeAt(c, x0, y0, x1, y1) {
    var box = c.container.getBoundingClientRect();
    var m = c.marquee.style;
    m.display = 'block';
    m.left = (Math.min(x0, x1) - box.left) + 'px';
    m.top = (Math.min(y0, y1) - box.top) + 'px';
    m.width = Math.abs(x1 - x0) + 'px';
    m.height = Math.abs(y1 - y0) + 'px';
  }

  function resetDragSoon() {
    setTimeout(function () { dragFlag = false; }, 0);
  }

  function onDown(ev) {
    var c = cur;
    if (!c || ev.button !== 0) return;
    dragFlag = false;
    var rect = c.boxMode || ev.shiftKey;
    c.drag = {
      x: ev.clientX, y: ev.clientY, px: c.px, py: c.py,
      moved: false, rect: rect, id: ev.pointerId
    };
    if (rect) marqueeAt(c, ev.clientX, ev.clientY, ev.clientX, ev.clientY);
    try { c.svg.setPointerCapture(ev.pointerId); } catch (e) { /* 老浏览器忽略 */ }
  }

  function onMove(ev) {
    var c = cur, d = c && c.drag;
    if (!d) return;
    var dx = ev.clientX - d.x, dy = ev.clientY - d.y;
    if (d.rect) { marqueeAt(c, d.x, d.y, ev.clientX, ev.clientY); return; }
    if (!d.moved && Math.abs(dx) + Math.abs(dy) < HIT) return;
    d.moved = true;
    c.container.classList.add('wgv-dragging');
    var a = project(c.svg, d.x, d.y), b = project(c.svg, ev.clientX, ev.clientY);
    if (a && b) {
      c.px = d.px + (b.x - a.x);
      c.py = d.py + (b.y - a.y);
      apply(c);
    }
  }

  function onUp(ev) {
    var c = cur, d = c && c.drag;
    if (!d) return;
    c.drag = null;
    try { c.svg.releasePointerCapture(ev.pointerId); } catch (e) { /* 已自动释放 */ }
    c.container.classList.remove('wgv-dragging');
    if (d.rect) {
      c.marquee.style.display = 'none';
      if (Math.abs(ev.clientX - d.x) > 8 && Math.abs(ev.clientY - d.y) > 8) {
        var a = project(c.svg, Math.min(d.x, ev.clientX), Math.min(d.y, ev.clientY));
        var b = project(c.svg, Math.max(d.x, ev.clientX), Math.max(d.y, ev.clientY));
        if (a && b) zoomToRect(c, {
          x: (a.x - c.px) / c.k, y: (a.y - c.py) / c.k,
          w: (b.x - a.x) / c.k, h: (b.y - a.y) / c.k
        });
        dragFlag = true;
        resetDragSoon();
      }
    } else if (d.moved) {
      dragFlag = true;
      resetDragSoon();
    }
  }

  function onWheel(ev) {
    var c = cur;
    if (!c) return;
    ev.preventDefault();
    var unit = ev.deltaMode === 1 ? 0.05 : 0.0015;
    zoomAt(c, Math.exp(-ev.deltaY * unit), ev.clientX, ev.clientY);
  }

  function onDblClick(ev) {
    var c = cur;
    if (c) zoomAt(c, ev.shiftKey ? 1 / 1.8 : 1.8, ev.clientX, ev.clientY);
  }

  function buildMini(c) {
    var parts = ['<rect x="0" y="0" width="' + c.W + '" height="' + c.H +
      '" fill="rgba(255,255,255,.025)"></rect>'];
    (c.nodes || []).forEach(function (n) {
      var p = c.pos[n.id];
      if (!p) return;
      var color = n.role === 'output' ? '#1d9e75' :
                  n.role === 'sampler' ? '#7f77dd' :
                  n.role === 'loader' ? '#378add' : '#5a5a68';
      parts.push('<rect x="' + p.x + '" y="' + p.y + '" width="' + c.nw +
        '" height="' + c.nh + '" rx="3" fill="' + color + '" opacity=".55"></rect>');
    });
    parts.push('<rect class="wgv-mini-view" x="0" y="0" width="0" height="0"></rect>');
    c.miniSvg.setAttribute('viewBox', '0 0 ' + c.W + ' ' + c.H);
    c.miniSvg.innerHTML = parts.join('');
    c.miniView = c.miniSvg.querySelector('.wgv-mini-view');
  }

  function miniCenter(c, clientX, clientY) {
    var p = project(c.miniSvg, clientX, clientY);
    if (!p) return;
    c.px = c.W / 2 - p.x * c.k;
    c.py = c.H / 2 - p.y * c.k;
    apply(c);
  }

  function toggleMax(c, force) {
    c.max = (force === undefined) ? !c.max : !!force;
    c.container.classList.toggle('wgv-max', c.max);
    document.body.classList.toggle('wgv-max-open', c.max);
    if (backdrop) backdrop.hidden = !c.max;
    c.maxBtn.textContent = c.max ? '⛶ 退出大图' : '⛶ 大图';
    c.maxBtn.classList.toggle('on', c.max);
    if (!c.max) c.container.focus({ preventScroll: true });
  }

  function toggleBox(c) {
    c.boxMode = !c.boxMode;
    c.container.classList.toggle('wgv-box', c.boxMode);
    c.boxBtn.classList.toggle('on', c.boxMode);
  }

  function onKey(ev) {
    var c = cur;
    if (!c) return;
    if (ev.key === 'Escape' && c.max) { toggleMax(c, false); return; }
    if (!c.max && document.activeElement !== c.container) return;
    var tag = (ev.target && ev.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (ev.key === '+' || ev.key === '=') zoomAt(c, 1.25);
    else if (ev.key === '-' || ev.key === '_') zoomAt(c, 1 / 1.25);
    else if (ev.key === '0') fit(c);
    else if (ev.key === '1') oneToOne(c);
    else if (ev.key === 'f' || ev.key === 'F') toggleMax(c);
    else if (ev.key === 'b' || ev.key === 'B') toggleBox(c);
    else return;
    ev.preventDefault();
  }

  function make(svg) {
    var container = svg.parentNode;
    var c = {
      svg: svg, container: container, layer: null,
      W: 1, H: 1, nodes: [], pos: {}, nw: 132, nh: 40,
      k: 1, px: 0, py: 0, fitK: 1,
      max: false, boxMode: false, drag: null
    };
    container.classList.add('wgv-host');
    container.tabIndex = 0;
    ['wgv-bar', 'wgv-mini', 'wgv-marquee', 'wgv-hint'].forEach(function (cls) {
      var old = container.querySelector('.' + cls);
      if (old) old.remove();
    });

    var bar = mk('div', 'wgv-bar');
    c.zoomOut = btn('−', '缩小（快捷键 -）');
    c.pct = mk('button', 'wgv-pct', '100%');
    c.pct.type = 'button';
    c.pct.title = '按 1:1 原始大小显示（快捷键 1）';
    c.zoomIn = btn('＋', '放大（快捷键 +）');
    c.fitBtn = btn('适应', '适应窗口，看到全部节点（快捷键 0）');
    c.oneBtn = btn('1:1', '原始大小（快捷键 1）');
    c.boxBtn = btn('框选', '拖一个框，把这块放大到铺满（或按住 Shift 直接拖，快捷键 B）');
    c.maxBtn = btn('⛶ 大图', '放大成浮层看整张图（快捷键 F，Esc 退出）');
    [c.zoomOut, c.pct, c.zoomIn, mk('i', 'wgv-sep'),
     c.fitBtn, c.oneBtn, c.boxBtn, c.maxBtn].forEach(function (n) { bar.appendChild(n); });
    container.appendChild(bar);

    c.mini = mk('div', 'wgv-mini');
    c.mini.title = '小地图：点一下或拖着走，快速定位到图的某一块';
    c.miniSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    c.miniSvg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    c.mini.appendChild(c.miniSvg);
    container.appendChild(c.mini);

    c.marquee = mk('div', 'wgv-marquee');
    container.appendChild(c.marquee);
    container.appendChild(mk('div', 'wgv-hint',
      '滚轮缩放 · 拖拽平移 · Shift+拖框选放大 · 双击放大 · 右下小地图定位'));

    if (!backdrop) {
      backdrop = mk('div', 'wgv-backdrop');
      backdrop.hidden = true;
      backdrop.addEventListener('click', function () { if (cur) toggleMax(cur, false); });
      document.body.appendChild(backdrop);
    }

    c.zoomOut.addEventListener('click', function () { zoomAt(c, 1 / 1.25); });
    c.zoomIn.addEventListener('click', function () { zoomAt(c, 1.25); });
    c.pct.addEventListener('click', function () { oneToOne(c); });
    c.oneBtn.addEventListener('click', function () { oneToOne(c); });
    c.fitBtn.addEventListener('click', function () { fit(c); });
    c.boxBtn.addEventListener('click', function () { toggleBox(c); });
    c.maxBtn.addEventListener('click', function () { toggleMax(c); });

    c.mini.addEventListener('pointerdown', function (ev) {
      ev.preventDefault();
      miniCenter(c, ev.clientX, ev.clientY);
      try { c.mini.setPointerCapture(ev.pointerId); } catch (e) { /* 忽略 */ }
    });
    c.mini.addEventListener('pointermove', function (ev) {
      if (ev.buttons & 1) miniCenter(c, ev.clientX, ev.clientY);
    });

    svg.addEventListener('pointerdown', onDown);
    svg.addEventListener('pointermove', onMove);
    svg.addEventListener('pointerup', onUp);
    svg.addEventListener('pointercancel', onUp);
    svg.addEventListener('dblclick', onDblClick);
    container.addEventListener('wheel', onWheel, { passive: false });
    return c;
  }

  function attach(svg, opts) {
    if (!svg) return false;
    if (!cur || cur.svg !== svg) cur = make(svg);
    var c = cur;
    c.W = opts.w || 1;
    c.H = opts.h || 1;
    c.nodes = opts.nodes || [];
    c.pos = opts.pos || {};
    c.nw = opts.nw || 132;
    c.nh = opts.nh || 40;
    var x0 = Infinity, y0 = Infinity, x1 = 0, y1 = 0;
    c.nodes.forEach(function (n) {
      var p = c.pos[n.id];
      if (!p) return;
      x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y);
      x1 = Math.max(x1, p.x + c.nw); y1 = Math.max(y1, p.y + c.nh);
    });
    if (!isFinite(x0)) { x0 = 0; y0 = 0; x1 = c.W; y1 = c.H; }
    c.bbox = { x: x0, y: y0, w: Math.max(1, x1 - x0), h: Math.max(1, y1 - y0) };
    svg.setAttribute('viewBox', '0 0 ' + c.W + ' ' + c.H);
    svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    c.layer = svg.querySelector('.we-glayer');
    c.container.classList.remove('wgv-off');
    buildMini(c);
    fit(c);
    return true;
  }

  document.addEventListener('keydown', onKey);

  window.__wfGraphView = {
    attach: attach,
    fit: function () { if (!cur) return false; fit(cur); return true; },
    hide: function () { if (cur) cur.container.classList.add('wgv-off'); },
    consumeDrag: function () { var v = dragFlag; dragFlag = false; return v; },
    focus: function (ids) { return cur ? focusIds(cur, ids || []) : false; },
    view: function () {
      return cur ? { k: cur.k, px: cur.px, py: cur.py, max: cur.max,
                     boxMode: cur.boxMode, w: cur.W, h: cur.H,
                     fitK: cur.fitK, bbox: cur.bbox } : null;
    },
    toggleMax: function () { if (cur) toggleMax(cur); },
    zoom: function (factor, x, y) { if (cur) zoomAt(cur, factor, x, y); }
  };
})();
