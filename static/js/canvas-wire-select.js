/* canvas-wire-select.js —— 「只动一个，别带动一片」
 *
 * 背景（2026-11-08 浏览器逐帧实测，159 节点 / 354 连线）：
 *   ① 点连线：上游 h3-canvas.js:2962 只做 `state.wireSel = ...; renderWires()`，本身不碰节点；
 *      但 renderWires() 的 focusOn 依赖 state.selId，选中节点没解除时点线仍是
 *      「7 条线 lit 跑流光 + 347 条线 dim + 端点圆点挪动」，每 180ms 约 300 像素在变。
 *   ② 点节点：更主要的一片闪 —— focusOn 点亮 7 条线 / 压暗 347 条线，并生成一条覆盖
 *      (372,351)-(957,822) 的合并流光 path 跑 h3wireflow 动画。归因实验：暂停全部 video
 *      只从 332 降到 295，关掉流光动画直接归 0。
 *
 * 分工：
 *   JS（本文件）在 document capture 阶段做两件对称的事 ——
 *     · 命中连线：清 selId、只摘带 .sel 的那张卡、直接收面板，不拦事件，
 *       让上游自己那一次 renderWires() 在 focusOn=false 下渲染；
 *     · 命中节点：清 wireSel（上一轮遗留项），「一次只选一个」，上游这次渲染自会摘 .active。
 *   CSS（canvas-wire-select.css）把焦点联动的视觉差异抹平：隐藏流光 path、lit/dim 回到
 *     默认线色、关掉主题全局流光与生成中红点脉冲。这样点节点时其它 347 条线完全不动。
 *
 * 不调 paintSelection() / renderWires()（都会全量重算 354 条线），不 stopPropagation，
 * 不改上游状态字段语义。约束（AGENTS.md R3 / docs/PLAN.md 1.3）：h3-canvas.js /
 * h3-canvas.css 一行未动，只在 h3.html 末尾追加一行 script。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.08.3';

  function state() {
    var h = window.__h3;
    if (!h || !h.state) return null;
    return typeof h.state === 'function' ? h.state() : h.state;
  }

  function wireHit(e) {
    var t = e && e.target;
    return t && t.closest ? t.closest('[data-wire]') : null;
  }

  function nodeHit(e) {
    var t = e && e.target;
    return t && t.closest ? t.closest('.h3-node') : null;
  }

  /* 节点浮层是「事件驱动 rAF」：点线时同步唤醒一次，避免浮层多挂一帧像没生效。
     这些钩子都是追加组件自己导出的，缺失时静默跳过（组件可能未加载）。 */
  function wakeAddons() {
    try { if (window.__ndWake) window.__ndWake(3); } catch (e) { }
    try { if (window.__nux && window.__nux.syncBar) window.__nux.syncBar(); } catch (e) { }
    try { if (window.__ab && window.__ab.syncPlus) window.__ab.syncPlus(); } catch (e) { }
  }

  /* 返回是否命中连线（测试钩子用）。只在真正命中时才碰 DOM。 */
  function isolate(e, opts) {
    if (!wireHit(e)) return false;
    var s = state();
    if (!s) return false;

    /* 1. 解除节点选中：只动带 .sel 的卡；没有选中节点时一次 DOM 写入都不做 */
    var sels = document.querySelectorAll('.h3-node.sel');
    for (var i = 0; i < sels.length; i++) {
      if (sels[i].classList && sels[i].classList.contains('sel')) sels[i].classList.remove('sel');
    }
    if (s.selId) s.selId = '';

    /* 2. 完整面板/浮层直接收（不走 closePanel → paintSelection → renderWires） */
    if (s.panelId) s.panelId = '';
    var panel = document.getElementById('panel');
    if (panel && !panel.hidden) panel.hidden = true;
    var pop = document.getElementById('popover');
    if (pop && !pop.hidden) pop.hidden = true;

    /* 3. 唤醒追加组件；4. 不拦事件，上游自己会 toggle wireSel + renderWires() 一次 */
    if (!opts || !opts.silent) wakeAddons();
    return true;
  }

  /* 点节点时把线的选中态也清掉：与「点线清节点态」对称，一次只选一个。
     只改 state，不动 DOM —— 上游这次 renderWires() 会按 wireSel='' 自己摘掉 .active。 */
  function releaseWire(e) {
    if (wireHit(e) || !nodeHit(e)) return false;
    var s = state();
    if (!s || !s.wireSel) return false;
    s.wireSel = '';
    return true;
  }

  function onMouseDown(e) {
    /* 只管左键，和上游 board mousedown 的 `if (e.button !== 0) return` 对齐 */
    if (e && typeof e.button === 'number' && e.button !== 0) return;
    if (isolate(e)) return;
    releaseWire(e);
  }

  function onContextMenu(e) { if (!isolate(e)) releaseWire(e); }

  function injectCss() {
    if (document.querySelector('link[data-ws-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('data-ws-css', '1');
    link.href = '/static/css/canvas-wire-select.css?v=' + (window.__ASSET_V__ || VERSION);
    (document.head || document.body).appendChild(link);
  }

  function boot() {
    if (window.__ws) return;
    injectCss();
    /* document capture 早于上游 #board 的 bubble mousedown，且不放 stopPropagation */
    document.addEventListener('mousedown', onMouseDown, true);
    /* 右键菜单里的「选中这条连线」也会 renderWires()，同样先摘掉节点态 */
    document.addEventListener('contextmenu', onContextMenu, true);
    window.__ws = {
      version: VERSION,
      isolate: isolate,
      releaseWire: releaseWire,
      wireHit: wireHit,
      nodeHit: nodeHit,
      wakeAddons: wakeAddons,
      state: state
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
