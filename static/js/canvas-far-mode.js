/* canvas-far-mode.js —— 大画布 / 远景态适配（只做状态同步，不抢渲染权）
 *
 * 背景（2026-11-08 真浏览器实测，161 节点 / 356 连线，view.s=0.1）：
 *   上游 applyView() 在缩放 < 0.34 时给 #board 打 .h3-far（h3-canvas.js:991）。
 *   此时节点卡只有 33×25，而追加组件的浮层是 fixed 固定尺寸、不随画布缩放：
 *     · .nd-dock 640×214 压在中央 —— 点一个节点后可见节点采样 243 → 161；
 *       且 dock 吃掉滚轮缩放（view.s 不变）与拖拽平移（view.x/y 不变）。
 *       = 用户说的「鼠标点上去节点都没有了」。
 *     · + 号 22px / 44px 热区、工具条 163×34 比节点卡还大，hover 必误触。
 *   另外远景态下 hover 视频自动播放仍会拉起 mp4 解码，64 张视频卡一起挂着没必要。
 *
 * 本组件做的事：
 *   1. 只读 #board 的 class（上游自己维护），同步到 <html data-h3-far="1"> 供 CSS 用；
 *      MutationObserver 只听 #board 的 class 变化 —— 上游只在跨 0.34 阈值时写一次，
 *      平移/缩放帧完全不触发，空闲零开销。
 *   2. 切换远景态时唤醒 dock 的 rAF 一帧（位置要重算），并暂停正在播放的视频。
 *   3. 远景态命中节点时，下一帧撤回 hover 自动播放；正常缩放完全不干预（用户要求保留）。
 *
 * 不改 state 任何字段、不拦事件、不调 render/renderWires/paintSelection。
 * 约束（AGENTS.md R3 / docs/PLAN.md 1.3）：h3-canvas.js / h3-canvas.css 一行未动，
 * 只在 h3.html 末尾追加一行 script；样式由本组件注入，不新增路由。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.15.3';
  var ATTR = 'data-h3-far';

  function isFar() {
    var b = document.getElementById('board');
    return !!(b && b.classList && b.classList.contains('h3-far'));
  }

  function wakeDock() {
    try { if (window.__ndWake) window.__ndWake(3); } catch (e) { }
  }

  function pauseVideos() {
    /* 只在切换进远景态时跑一次，不进 rAF 循环 */
    var list = document.querySelectorAll('#nodeLayer video');
    for (var i = 0; i < list.length; i++) {
      var v = list[i];
      if (v.dataset && v.dataset.userPlayed) continue;   // 用户手动点过播放的不抢
      try { if (!v.paused) v.pause(); } catch (e) { }
    }
  }

  var lastFar = null;
  function sync() {
    var far = isFar();
    var root = document.documentElement;
    var wasKnown = lastFar !== null;
    /* 值比对：赋同值也会产生 attribute mutation，绝不能每帧写 */
    if (far !== lastFar) {
      lastFar = far;
      /* 再比一次真实属性值：避免重复 boot / 外部脚本加类时产生无谓 mutation */
      if (far) {
        if (root.getAttribute(ATTR) !== '1') root.setAttribute(ATTR, '1');
      } else if (root.hasAttribute(ATTR)) {
        root.removeAttribute(ATTR);
      }
      if (far) pauseVideos();
      /* 首次启动且不在远景态时什么都不用重算；切入/退出远景都唤醒 dock 重新定位 */
      if (wasKnown || far) wakeDock();
    }
    return far;
  }

  /* 远景态 hover 不跑视频预览：dock 的 pointerover 监听注册得更早（加载顺序），
     这里不拦事件、不动别人，只在下一帧把刚发起的 play() 撤回，零耦合。 */
  function onPointerOver(e) {
    if (lastFar !== true) return;
    var t = e && e.target;
    var node = t && t.closest ? t.closest('.h3-node') : null;
    if (!node) return;
    var v = node.querySelector && node.querySelector('video');
    if (!v || !v.play) return;
    requestAnimationFrame(function () {
      try {
        if (v.dataset && v.dataset.userPlayed) return;
        if (!v.paused) v.pause();
      } catch (err) { }
    });
  }

  function injectCss() {
    if (document.querySelector('link[data-far-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('data-far-css', '1');
    link.href = '/static/css/canvas-far-mode.css?v=' + (window.__ASSET_V__ || VERSION);
    (document.head || document.body).appendChild(link);
  }

  function boot() {
    if (window.__far) return;
    injectCss();
    sync();
    /* 上游只在跨阈值时 toggle，回调极少；不听 style/transform（平移每帧都写） */
    var board = document.getElementById('board');
    if (board && typeof MutationObserver !== 'undefined') {
      var ov = new MutationObserver(function () { sync(); });
      ov.observe(board, { attributes: true, attributeFilter: ['class'] });
    }
    document.addEventListener('pointerover', onPointerOver, true);
    window.addEventListener('resize', function () { sync(); });
    window.__far = {
      version: VERSION,
      isFar: isFar,
      sync: sync,
      pauseVideos: pauseVideos,
      attr: ATTR
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
