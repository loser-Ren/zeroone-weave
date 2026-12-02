/* hardcode-audit: ui-form —— 顶栏工具项是界面形态；审计跳过，新增模型/模板清单不在此列 */
/* canvas-topbar-tools.js —— 顶栏右列收口：只留一个「设置」（2026-11-15）
 *
 * 用户口径：「这个改为设置，左侧的设置就不要了」。原「⋯ 更多工具」浮层
 *   （操作日志 / 主题 / 说明 / 版本徽标）整体退役，右上角改成齿轮「设置」，
 *   点击直接开全局设置弹窗（settings-modal.js 的 __settingsModal.open）。
 *   画布页侧栏的「设置」项同步撤掉（canvas-app-nav.js），画布里不再有第二个设置入口；
 *   其它页面仍保留自己的侧栏项，Ctrl+, 依旧全站可用。
 *
 * 低频工具不删 DOM：沿用「移动原节点、不克隆不重建」的口径，append 进
 *   #topToolsSink（display:none）。原因：① 主题按钮 / 版本徽标是别的补丁后注入的，
 *   直接 remove 会在它们重建时又冒回顶栏；② 原按钮的事件绑定完整保留，
 *   以后要恢复，把 sink 换成可见容器即可。MutationObserver 继续盯 .h3-top-right。
 *
 * 约束（AGENTS.md R3 / R10）：基线 h3.html / h3-canvas.js / css 一概不动，
 * 本文件是纯补丁层，原生 ES，无构建链、无 CDN。样式在 canvas-node-ux.css 的 tbt-* 段。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.15.1';
  /* 这四项不再占顶栏；顺序无所谓，只用于把它们从右列摘走 */
  var ITEMS = ['btnOpLog', 'ctBtn', 'btnHelp', 'editionTag'];

  var right = null, top = null, btn = null, sink = null, obs = null;
  var busy = false;

  function makeSink() {
    sink = document.createElement('div');
    sink.id = 'topToolsSink';
    sink.className = 'tbt-sink';
    sink.hidden = true;
    /* 挂 .h3-top 而不是 .h3-top-right：observer 只看右列的 childList，
       往 sink 里塞节点不会反复触发自己 */
    top.appendChild(sink);
  }

  function makeBtn() {
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'topToolsBtn';
    btn.className = 'h3-chip tbt-btn tbt-settings';
    btn.title = '设置（Ctrl+,）';
    btn.setAttribute('aria-label', '设置');
    btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
      + '<circle cx="12" cy="12" r="3.1"/>'
      + '<path d="M19.1 14.2a1.6 1.6 0 00.3 1.8l.1.1-1.9 1.9-.1-.1a1.6 1.6 0 00-1.8-.3'
      + ' 1.6 1.6 0 00-1 1.5v.2h-2.7v-.2a1.6 1.6 0 00-1-1.5 1.6 1.6 0 00-1.8.3l-.1.1-1.9-1.9.1-.1'
      + 'a1.6 1.6 0 00.3-1.8 1.6 1.6 0 00-1.5-1H5.8v-2.7h.2a1.6 1.6 0 001.5-1 1.6 1.6 0 00-.3-1.8l-.1-.1'
      + ' 1.9-1.9.1.1a1.6 1.6 0 001.8.3 1.6 1.6 0 001-1.5V5.8h2.7v.2a1.6 1.6 0 001 1.5 1.6 1.6 0 001.8-.3'
      + 'l.1-.1 1.9 1.9-.1.1a1.6 1.6 0 00-.3 1.8 1.6 1.6 0 001.5 1h.2v2.7h-.2'
      + 'a1.6 1.6 0 00-1.5 1z"/></svg><span>设置</span>';
    right.appendChild(btn);
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (window.__settingsModal && typeof window.__settingsModal.open === 'function') {
        window.__settingsModal.open();
      } else {
        /* 组件没起来时退回落地页：settings.html 自己会 open()，不会白屏 */
        location.href = '/settings';
      }
    });
  }

  /* 摘走低频项：只在父节点真的不对时动 DOM，避免 observer 自激 */
  function capture() {
    if (busy || !sink) return;
    busy = true;
    try {
      ITEMS.forEach(function (id) {
        var el = document.getElementById(id);
        if (el && el.parentNode !== sink) sink.appendChild(el);
      });
    } finally {
      busy = false;
    }
  }

  function ensure() {
    top = document.querySelector('.h3-top');
    right = document.querySelector('.h3-top-right');
    if (!top || !right) return false;
    if (btn && sink) return true;
    makeSink();
    makeBtn();
    capture();
    if (!obs && typeof MutationObserver !== 'undefined') {
      obs = new MutationObserver(capture);
      obs.observe(right, { childList: true });
    }
    return true;
  }

  function boot() {
    if (window.__tbt) return;
    window.__tbt = { version: VERSION, sync: capture };
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', ensure, { once: true });
    } else {
      ensure();
    }
    /* 顶栏极少数情况下由别的补丁晚建；3 秒内重试，成功即停 */
    var n = 0;
    var t = setInterval(function () {
      n += 1;
      if (ensure() || n > 30) clearInterval(t);
    }, 100);
  }

  boot();
})();
