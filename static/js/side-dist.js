/*!
 * 侧栏版本行：版本号 + 「网盘下载」入口（取代原来的「检查更新」按钮）。
 *
 * 为什么换：这个位置原来是 `site-update.js` 插的「检查更新」按钮，而本产品的
 * 更新源是 GitHub 上的占位仓库——`/api/update` 稳定返回 `state=no_release`，
 * 按钮的常态输出就是橙色的「没有发布记录」：一个长得像报错、点了也没有结果的
 * 控件。真正的分发货架只有网盘一条（配置在数据目录 `distribution.json`），
 * 所以位置让给能直接用的下载入口。
 *
 * 三条硬规矩：
 *   1. 链接只从 `/api/dist` 取，前端不存第二份地址——换网盘 / 换提取码只改那份 JSON。
 *   2. 拿不到链接（配置坏了、接口没响应）就保持隐藏，绝不留一个点了没反应的假按钮。
 *   3. 桌面壳里 `target=_blank` 不会唤起系统浏览器，必须走桥接；没有桥接才交给 <a>。
 */
(function () {
  'use strict';

  var STYLE_ID = 'sdStyle';

  function injectStyle() {
    if (document.getElementById(STYLE_ID)) return;
    var css = ''
      + '.sd-link{font:inherit;font-size:11px;line-height:1.5;'
      + 'color:var(--text2,#a7a7b0);text-decoration:none;padding:0 6px;'
      + 'border:1px solid var(--line,rgba(127,127,127,.28));border-radius:6px;white-space:nowrap;}'
      + '.sd-link:hover{color:var(--text,#ececef);background:var(--st-wash,rgba(127,127,127,.12));}'
      + '.sd-link[hidden]{display:none}';
    var tag = document.createElement('style');
    tag.id = STYLE_ID;
    tag.textContent = css;
    document.head.appendChild(tag);
  }

  /* 推到 .side-meta 行尾：`v0.2.22 · getway [网盘下载]`。
     不动「版本 · 作者」这组既有文案，插在中间会把一对信息拆开。 */
  function hostOf(ver) {
    return (ver.closest && ver.closest('.side-meta')) || ver.parentNode;
  }

  function ensureLink(ver) {
    var link = document.getElementById('distLink');
    if (link) return link;
    link = document.createElement('a');
    link.id = 'distLink';
    link.textContent = '网盘下载';
    link.href = '#';
    link.target = '_blank';
    link.rel = 'noopener';
    link.hidden = true;
    hostOf(ver).appendChild(link);
    return link;
  }

  function loadVersion(ver) {
    fetch('/api/status', { headers: { Accept: 'application/json' } })
      .then(function (res) { return res.ok ? res.json() : {}; })
      .then(function (info) {
        if (info && info.version) {
          ver.textContent = 'v' + String(info.version).replace(/^v/i, '');
        }
      })
      .catch(function () { /* 读不到就留页面自己的默认值，不影响出图 */ });
  }

  function onClick(url) {
    return function (ev) {
      var bridge = window.__TINGYIN_CANVAS_DESKTOP__;
      if (!bridge || typeof bridge.openExternal !== 'function') return;   // 浏览器：<a> 自己开
      ev.preventDefault();
      Promise.resolve(bridge.openExternal(url)).catch(function () {
        /* 打不开系统浏览器至少还能让人把地址带走，而不是点了没反应 */
        try { navigator.clipboard.writeText(url); } catch (e) { /* 老 webview 没有剪贴板 API */ }
        window.alert('打不开网盘，链接已尝试复制：\n' + url);
      });
    };
  }

  function loadLink(ver) {
    var link = ensureLink(ver);
    fetch('/api/dist', { headers: { Accept: 'application/json' } })
      .then(function (res) { return res.ok ? res.json() : {}; })
      .then(function (dist) {
        var win = (dist && dist.windows) || {};
        var url = String(win.link || '').trim();
        if (!/^https?:\/\//i.test(url)) return;      // 只认 http(s)：配置坏了就没有入口
        injectStyle();
        link.className = 'sd-link';
        link.href = url;
        link.hidden = false;
        link.title = '网盘下载最新安装包' + (win.passcode ? ' · 提取码 ' + win.passcode : '');
        link.addEventListener('click', onClick(url));
      })
      .catch(function () { /* 接口没响应：只剩版本号，不留假链接 */ });
  }

  function paint() {
    var ver = document.getElementById('appVersion');
    if (!ver || ver.getAttribute('data-sd-ready') === '1') return;
    ver.setAttribute('data-sd-ready', '1');
    loadVersion(ver);
    loadLink(ver);
  }

  if (document.getElementById('appVersion')) paint();
  else document.addEventListener('DOMContentLoaded', paint);
})();
