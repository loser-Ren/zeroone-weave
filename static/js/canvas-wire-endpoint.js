/* canvas-wire-endpoint.js —— 选中节点后，在「关联节点那一头」的连线端点画绿圈
 *
 * 背景（2026-11-08 第十七轮，用户口径「关联节点的那头的连接点最好标绿圈，好反找」）：
 *   大画布（160 节点 / 353 线）里选中一个节点后，第十四轮恢复了 .lit 点亮，
 *   但「这条线通到哪个节点」仍要肉眼沿线爬——远景下尤其费劲。
 *   在每条关联线的「对端」画一颗绿圈，扫一眼就知道线落在谁身上。
 *
 * 实现：circle 直绘（不用 marker）——
 *   真浏览器三轮对照实验（chromium-1243 无头）：markerUnits=strokeWidth 的 marker
 *   挂上 attr、computed style 全部生效，但**像素层一律不渲染**；userSpaceOnUse
 *   可渲染但单位受视口缩放牵连。与其在浏览器 marker 兼容泥潭里打转，改用行为
 *   100% 确定的 circle 元素：世界坐标直接放进 #wireLayer（与连线同一坐标系），
 *   拖节点/缩放/平移时线动圈不动的问题用 MutationObserver 听 d 属性解决。
 *
 * 坐标来源：不依赖未导出的 portPoint/rectOf——每条 lit 线的 path d 里就有答案：
 *   d = 'M x1,y1 C ... x2,y2'，起点=from 节点 out 端口、终点=to 节点 in 端口
 *   （上游 wirePathD 的世界坐标）。conn.from === 选中 → 对端是终点；
 *   conn.to === 选中 → 对端是起点。
 *
 * 触发与开销（遵守大画布性能约定）：
 *   · MutationObserver 只挂 #wireLayer、attributeFilter ['class','d','style']——
 *     拖节点时上游每帧只重写被拖节点关联线的 d（1~6 条，不是 354 条），
 *     回调 rAF 合并，sync 只更新那几颗圈的坐标；
 *     缩放时上游 applyView 只在 |Δs|>0.002 才写一次 wireLayer 的 --wf-* 变量
 *     （style 属性），触发一次 r 补偿重算；
 *   · 选中变化：上游 renderWires 全量重写 class → observer 把一次切换的
 *     ~354 条记录合并成一次微任务回调 → rAF 一帧 → 增量对齐（值比对写）；
 *   · 上游首帧 renderWires() 会 wireLayer.innerHTML='' 清场——圈池随 childList
 *     记录自动重建；
 *   · 静止态：零回调零写入。
 *
 * 不改上游任何状态与 DOM 结构，只在 #wireLayer 里追加自己的 circle 池；
 * h3-canvas.js / h3-canvas.css 一行未动（AGENTS.md R3 / docs/PLAN.md 1.3）。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.08.3';
  var SVGNS = 'http://www.w3.org/2000/svg';
  var DOT_R = 7;          // 屏幕半径 px（世界半径按 1/view.s 补偿）
  var DOT_STROKE = '2.5'; // 屏幕线宽 px（vector-effect 不随缩放）

  var layer = null;      // #wireLayer
  var group = null;      // 圈容器 <g>（innerHTML 清场后整组重建）
  var pool = [];         // circle 池（复用，不逐次建删）
  var mo = null;
  var pending = false;

  function state() {
    var h = window.__h3;
    if (!h || !h.state) return null;
    return typeof h.state === 'function' ? h.state() : h.state;
  }

  /* d = 'M x1,y1 C a,b c,d x2,y2' → {x1,y1,x2,y2}（世界坐标，一次正则） */
  function endsOf(d) {
    var m = /^M([\d.eE+-]+),([\d.eE+-]+).* ([\d.eE+-]+),([\d.eE+-]+)$/.exec(d || '');
    if (!m) return null;
    return { x1: +m[1], y1: +m[2], x2: +m[3], y2: +m[4] };
  }

  function ensureGroup() {
    if (group && group.parentNode === layer) return group;
    group = document.createElementNS(SVGNS, 'g');
    group.setAttribute('class', 'nd-end-dots');
    group.setAttribute('pointer-events', 'none');
    layer.appendChild(group);
    pool.length = 0;
    return group;
  }

  function takeDot(i) {
    var c = pool[i];
    if (!c) {
      c = document.createElementNS(SVGNS, 'circle');
      c.setAttribute('class', 'nd-end-dot');
      c.setAttribute('fill', 'rgba(34,197,94,.18)');
      c.setAttribute('stroke', '#22c55e');
      c.setAttribute('stroke-width', DOT_STROKE);
      c.setAttribute('vector-effect', 'non-scaling-stroke');
      group.appendChild(c);
      pool[i] = c;
    }
    return c;
  }

  /* 增量对齐：lit 线各得一颗圈，圈心=对端端口世界坐标。
     全量扫描 + 值比对写（~354 次 classList 布尔读 + lit 数次坐标写）。 */
  function sync() {
    pending = false;
    layer = document.querySelector('#wireLayer');
    if (!layer) return;
    ensureGroup();
    var s = state();
    var focus = s ? (s.selId || '') : '';
    var conns = s && s.connections ? s.connections : null;
    var k = 1 / Math.max((s && s.view ? s.view.s : 1) || 1, 0.01);
    var lines = layer.querySelectorAll('.h3-wire');
    var used = 0;
    var connMap = null;
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (!line.classList.contains('lit')) continue;
      if (!focus || !conns) continue;
      if (!connMap) {
        connMap = new Map();
        for (var j = 0; j < conns.length; j++) connMap.set(conns[j].id, conns[j]);
      }
      /* 线本体与 hit 成对 append：hit 是后一个兄弟节点，带 data-wire */
      var hit = line.nextElementSibling;
      var conn = hit && hit.getAttribute ? connMap.get(hit.getAttribute('data-wire')) : null;
      if (!conn) continue;
      var ends = endsOf(line.getAttribute('d'));
      if (!ends) continue;
      /* 对端 = marker 那一头：conn.from===选中 → 终点；conn.to===选中 → 起点 */
      var x = conn.from === focus ? ends.x2 : ends.x1;
      var y = conn.from === focus ? ends.y2 : ends.y1;
      var dot = takeDot(used++);
      var r = (DOT_R * k).toFixed(1);
      if (dot.getAttribute('cx') !== null && +dot.getAttribute('cx') !== x) dot.setAttribute('cx', x);
      else if (dot.getAttribute('cx') === null) dot.setAttribute('cx', x);
      if (dot.getAttribute('cy') !== null && +dot.getAttribute('cy') !== y) dot.setAttribute('cy', y);
      else if (dot.getAttribute('cy') === null) dot.setAttribute('cy', y);
      if (dot.getAttribute('r') !== r) dot.setAttribute('r', r);
    }
    /* 回收多余的圈（藏起来而不是删，避免反复建删） */
    for (var n = used; n < pool.length; n++) {
      if (pool[n].getAttribute('display') !== 'none') pool[n].setAttribute('display', 'none');
    }
    for (var a = 0; a < used; a++) {
      if (pool[a].getAttribute('display') !== null) pool[a].removeAttribute('display');
    }
  }

  /* observer 回调 → rAF 合并成一次 pass */
  function schedule() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(sync);
  }

  function attach() {
    if (mo) return true;
    layer = document.querySelector('#wireLayer');
    if (!layer) return false;
    mo = new MutationObserver(schedule);
    /* class：选中变化（lit/dim）；d：拖节点时只有关联线的 d 被重写（1~6 条/帧）；
       style：缩放时上游写 --wf-* CSS 变量（|Δs|>0.002 一次）→ 重算圈半径。 */
    mo.observe(layer, { subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'd', 'style'] });
    schedule();
    return true;
  }

  function onDocClick() { if (!mo) attach(); }   // wireLayer 缺失的兜底重试

  function boot() {
    if (window.__wep) return;
    document.addEventListener('click', onDocClick, true);
    window.__wep = {
      version: VERSION,
      sync: sync,
      attach: attach,
      observer: function () { return mo; }
    };
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', attach, { once: true });
      return;
    }
    attach();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
