/* canvas-dialog.js —— 全站通用弹窗（画布补丁层 + 应用库 / 画布列表 / 素材库共用）
 *
 * 2026-11-12：把 dock「模板」里会触发 window.confirm 的替换确认换成站内深色弹窗。
 * 2026-11-13：升级为全站删除确认的统一入口——原生 confirm 是浅色系统框，压在深色
 *             界面上很割裂；这里按 libtv 的观感做（圆角深卡、灰字说明、右侧按钮，
 *             确认键白底深字）。对外两个别名：
 *               window.siteConfirm(opts) → Promise<boolean>
 *               window.siteChoose(opts)  → Promise<index|null>
 *             页面没加载本脚本时，调用方用 `(window.siteConfirm ? … : confirm(…))`
 *             一行回退，不会点了没反应。
 * 2026-11-14：补 **输入框模式**——原生 window.prompt（「新项目名称」那种）是浏览器
 *             顶部的一条白条，既不带标签也没法校验，和站内弹层完全两个世界。现在
 *             `window.sitePrompt(opts) → Promise<string|null>`，标题 + 说明 + 单个输入框，
 *             回车即提交、Esc 取消；取消返回 null（和原生 prompt 语义一致）。
 * 约束 R3：不碰 h3-canvas.js（基线删除确认按基线偏移另行登记）。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-dialog.css?v=' + (window.__ASSET_V__ || '');
  var VERSION = '2026.11.14.1';
  var mask = null;
  var titleEl = null;
  var msgEl = null;
  var noteEl = null;
  var listEl = null;
  var fieldEl = null;
  var labelEl = null;
  var inputEl = null;
  var footEl = null;
  var resolver = null;
  var mode = 'confirm';
  var previousFocus = null;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function injectCss() {
    if (document.querySelector('link[data-cdlg-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-cdlg-css', '1');
    document.head.appendChild(link);
  }

  function ensure() {
    if (mask) return;
    injectCss();
    mask = document.createElement('div');
    mask.className = 'cdlg-mask';
    mask.hidden = true;
    mask.innerHTML = '<div class="cdlg-card" role="dialog" aria-modal="true" aria-labelledby="cdlgTitle">'
      + '<div class="cdlg-head"><div class="cdlg-title" id="cdlgTitle"></div></div>'
      + '<div class="cdlg-msg"></div>'
      + '<div class="cdlg-field" hidden><label class="cdlg-label" for="cdlgInput"></label>'
      + '<input class="cdlg-input" id="cdlgInput" type="text" autocomplete="off" spellcheck="false"></div>'
      + '<div class="cdlg-note" hidden></div>'
      + '<div class="cdlg-list" hidden></div>'
      + '<div class="cdlg-foot"></div></div>';
    document.body.appendChild(mask);
    titleEl = mask.querySelector('.cdlg-title');
    msgEl = mask.querySelector('.cdlg-msg');
    noteEl = mask.querySelector('.cdlg-note');
    listEl = mask.querySelector('.cdlg-list');
    fieldEl = mask.querySelector('.cdlg-field');
    labelEl = mask.querySelector('.cdlg-label');
    inputEl = mask.querySelector('.cdlg-input');
    footEl = mask.querySelector('.cdlg-foot');
    mask.addEventListener('mousedown', function (e) {
      // 点遮罩等同取消：删除类确认不该因为点空白就误执行
      if (e.target === mask) finish(null);
    });
    listEl.addEventListener('click', function (e) {
      var b = e.target.closest('[data-cdlg-i]');
      if (!b) return;
      var i = Number(b.dataset.cdlgI);
      if (mode === 'choose' && Number.isFinite(i)) finish(i);
    });
    footEl.addEventListener('click', function (e) {
      var b = e.target.closest('[data-cdlg-act]');
      if (!b) return;
      finish(b.dataset.cdlgAct === 'ok');
    });
    document.addEventListener('keydown', onKey, true);
  }

  function finish(value) {
    if (!resolver) return;
    // 输入模式：回车 / 确定这类「布尔同意」要带出输入框里的值
    if (mode === 'prompt' && value === true) value = inputEl ? inputEl.value : '';
    var done = resolver;
    resolver = null;
    mask.hidden = true;
    if (previousFocus && previousFocus.focus) {
      try { previousFocus.focus(); } catch (e) { }
    }
    done(value);
  }

  function onKey(e) {
    if (!mask || mask.hidden) return;
    // 输入框里按 Esc 不该顺手关掉确认框；但输入模式里 Esc 就是「取消」
    var tag = (e.target && e.target.tagName || '').toLowerCase();
    if (e.key === 'Escape') {
      e.preventDefault();
      if (tag === 'input' || tag === 'textarea') {
        if (mode === 'prompt') finish(null);
        return;
      }
      finish(null);
      return;
    }
    if (e.key === 'Enter' && (mode === 'confirm' || mode === 'prompt')) {
      if (tag === 'textarea') return;
      e.preventDefault();
      finish(true);
    }
  }

  function buttons(opts) {
    var cancel = '<button type="button" class="cdlg-btn" data-cdlg-act="cancel">'
      + esc(opts.cancelText || '取消') + '</button>';
    if (mode === 'choose') return cancel;
    // 危险操作也走「白底深字」的确认键（libtv 口径）：红色留给文案，不给按钮上色
    return cancel + '<button type="button" class="cdlg-btn ' + (opts.danger ? 'danger' : 'primary')
      + '" data-cdlg-act="ok">' + esc(opts.okText || (opts.danger ? '确定删除' : '确定')) + '</button>';
  }

  function open(opts) {
    ensure();
    if (resolver) finish(null);
    mode = opts.mode === 'choose' ? 'choose' : (opts.mode === 'prompt' ? 'prompt' : 'confirm');
    previousFocus = document.activeElement;
    titleEl.textContent = opts.title || '提示';
    // 老调用方习惯用 \n 拼多句，textContent + pre-wrap 能原样换行
    msgEl.textContent = opts.message || '';
    msgEl.hidden = !opts.message;
    noteEl.textContent = opts.note || '';
    noteEl.hidden = !opts.note;
    listEl.hidden = mode !== 'choose';
    listEl.innerHTML = mode === 'choose' ? (opts.items || []).map(function (item, i) {
      return '<button type="button" class="cdlg-item" data-cdlg-i="' + i + '"><b>' + esc(item.label)
        + '</b>' + (item.meta ? '<small>' + esc(item.meta) + '</small>' : '') + '</button>';
    }).join('') : '';
    fieldEl.hidden = mode !== 'prompt';
    if (mode === 'prompt') {
      labelEl.textContent = opts.label || '';
      labelEl.hidden = !opts.label;
      inputEl.value = opts.value == null ? '' : String(opts.value);
      inputEl.placeholder = opts.placeholder || '';
      inputEl.maxLength = Number(opts.maxLength) > 0 ? Number(opts.maxLength) : 524288;
    }
    footEl.innerHTML = buttons(opts);
    mask.hidden = false;
    var first = mode === 'prompt' ? inputEl
      : (listEl.querySelector('button') || footEl.querySelector('[data-cdlg-act="ok"]')
        || footEl.querySelector('button'));
    if (first) {
      try {
        first.focus();
        if (mode === 'prompt' && first.select) first.select();
      } catch (e) { }
    }
    return new Promise(function (resolve) { resolver = resolve; });
  }

  function confirm(opts) {
    var o = opts || {};
    o.mode = 'confirm';
    return open(o).then(function (v) { return v === true; });
  }

  function choose(opts) {
    var o = opts || {};
    o.mode = 'choose';
    return open(o).then(function (v) { return v == null ? null : v; });
  }

  /* 输入框模式：取消返回 null（和原生 prompt 一致），确定返回原始字符串
     （不替调用方 trim——「空白视为未填」这类判断留在业务侧）。 */
  function ask(opts) {
    var o = opts || {};
    o.mode = 'prompt';
    return open(o).then(function (v) {
      if (v === true || typeof v === 'string') return String(v);
      return null;
    });
  }

  window.__dlg = {
    version: VERSION,
    confirm: confirm,
    choose: choose,
    prompt: ask,
    close: function () { finish(null); },
    isOpen: function () { return !!(mask && !mask.hidden); }
  };
  /* 全站别名：非画布页面（应用库 / 画布列表 / 素材库）不用知道 __dlg 的来历 */
  window.siteConfirm = confirm;
  window.siteChoose = choose;
  window.sitePrompt = ask;
})();
