/* 统一「另存为」：全站所有下载共用一个交互。
 *
 * 为什么要这层（2026-11-23）
 * ------------------------------------------------------------------
 * 过去每个下载点各写一套 `Blob + <a download>`：点了没反应、文件悄悄落进
 * 默认下载目录，用户根本没机会选目录。改成 `showSaveFilePicker` 也不够——
 * 它是实验特性（MDN: limited availability），且要求 transient user activation，
 * 异步 click 之后调用必失败，Windows 的 WebView2 上尤其不稳。
 *
 * 现在三路分流，优先级固定：
 *   1. Windows 桌面壳：原生 `desktop.saveTextAs` → 系统「另存为」对话框，
 *      用户点了「保存」才写盘。IPC 不受 user activation 限制，二进制走 base64。
 *   2. 浏览器：File System Access API（`showSaveFilePicker`），同样弹系统对话框。
 *   3. 兜底：老式 `<a download>`，并明确提示「没弹窗说明当前环境不支持选目录」。
 *
 * 交互一致的实现方式：本脚本由 asset_version.render() 注入**每个页面**，
 * 用捕获阶段的事件委托拦下所有 `a[download]`（含程序化 `a.click()`），
 * 统一改走上面的分流。因此 R3 基线文件（h3-canvas.js）不必改动。
 *
 * 自带 toast，操作 `#toast`（各页面都有），不依赖页面模块私有的 toast 函数。
 */
(function () {
  'use strict';
  if (window.TingyinSave) return;

  var MIME = {
    json: 'application/json', txt: 'text/plain', md: 'text/plain',
    csv: 'text/csv', srt: 'text/plain', vtt: 'text/plain',
    png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg',
    webp: 'image/webp', gif: 'image/gif', bmp: 'image/bmp',
    mp4: 'video/mp4', webm: 'video/webm', mov: 'video/quicktime',
    mp3: 'audio/mpeg', wav: 'audio/wav', flac: 'audio/flac',
    ogg: 'audio/ogg', m4a: 'audio/mp4', aac: 'audio/aac',
    zip: 'application/zip', libapp: 'application/octet-stream',
    pdf: 'application/pdf'
  };

  function notify(msg, bad) {
    var el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle('err', !!bad);
    el.classList.add('show');
    clearTimeout(notify._t);
    notify._t = setTimeout(function () { el.classList.remove('show'); }, bad ? 4200 : 2400);
  }

  function msgOf(e) {
    return (e && e.message) ? String(e.message) : String(e || '未知错误');
  }
  function isCancel(e) {
    return e && (e.name === 'AbortError' || /cancel|取消/i.test(msgOf(e)));
  }
  function desktop() {
    try { return window.__TINGYIN_CANVAS_DESKTOP__ || null; }
    catch (e) { return null; }
  }

  /* Windows 文件名不能带 \ / : * ? " < > |，也不能超长；这里统一收口 */
  function safeName(name) {
    var s = String(name == null || name === '' ? 'download' : name);
    s = s.split(/[\\\/]/).pop();
    s = s.replace(/[<>:"|?*\x00-\x1f]/g, '_').trim();
    return s.slice(0, 180) || 'download';
  }
  function extOf(name) {
    var m = /\.([a-z0-9]{1,8})$/i.exec(String(name || ''));
    return m ? m[1].toLowerCase() : '';
  }
  function pickerTypes(name) {
    var ext = extOf(name);
    if (!ext) return undefined;
    var accept = {};
    accept[MIME[ext] || 'application/octet-stream'] = ['.' + ext];
    return [{ description: ext.toUpperCase() + ' 文件', accept: accept }];
  }
  function blobToBase64(blob) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () {
        var s = String(r.result || '');
        resolve(s.indexOf(',') < 0 ? s : s.slice(s.indexOf(',') + 1));
      };
      r.onerror = function () { reject(r.error || new Error('读取文件失败')); };
      r.readAsDataURL(blob);
    });
  }

  /* 兜底：老式下载。打标记，避免被自己的事件委托再次拦住 */
  function legacy(blob, name) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = name; a.__tySaveHandled = 1;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
    notify('已用浏览器默认下载（当前环境不支持选择保存位置）', true);
  }

  async function desktopSave(pending, name, bridge) {
    try {
      var blob = await pending;
      var b64 = await blobToBase64(blob);
      var written = await bridge.saveTextAs({
        defaultName: name,
        content: b64,
        extension: extOf(name),
        encoding: 'base64'
      });
      if (written === null || written === undefined) return; // 用户取消，静默
      notify('已保存到 ' + written);
    } catch (e) {
      if (isCancel(e)) return;
      notify('保存失败：' + msgOf(e), true);
    }
  }

  async function browserSave(pending, name) {
    if (window.showSaveFilePicker) {
      var handle = null;
      try {
        // 必须先调 picker：它要求 transient user activation，await 之后就过期了
        handle = await window.showSaveFilePicker({
          suggestedName: name, types: pickerTypes(name)
        });
      } catch (e) {
        if (isCancel(e)) return;
        // 不支持 / 无手势 → 落到兜底
      }
      if (handle) {
        try {
          var w = await handle.createWritable();
          await w.write(await pending);
          await w.close();
          notify('已保存到你选择的位置：' + name);
          return;
        } catch (e) {
          if (isCancel(e)) return;
          notify('写入失败，改用浏览器下载：' + msgOf(e), true);
        }
      }
    }
    try { legacy(await pending, name); }
    catch (e) { notify('下载失败：' + msgOf(e), true); }
  }

  /* pending: Promise<Blob>。桌面可以先取内容再弹 IPC；浏览器必须先弹 picker */
  function savePending(pending, name) {
    name = safeName(name);
    var bridge = desktop();
    if (bridge && typeof bridge.saveTextAs === 'function')
      return desktopSave(pending, name, bridge);
    return browserSave(pending, name);
  }

  function nameFromUrl(url) {
    var u = String(url || '');
    var named = /[?&]filename=([^&]*)/.exec(u);
    if (named) {
      try { return decodeURIComponent(named[1]); }
      catch (e) { return named[1]; }
    }
    var seg = u.split('?')[0].split('#')[0].split('/').pop() || '';
    try { return decodeURIComponent(seg); }
    catch (e) { return seg; }
  }

  window.TingyinSave = {
    /** 已拿到 Blob：直接保存。 */
    blob: function (blob, name) {
      return savePending(Promise.resolve(blob), name);
    },
    /** 文本（JSON 等）：包成 Blob 保存。 */
    text: function (text, name, mime) {
      return savePending(Promise.resolve(
        new Blob([text], { type: mime || 'application/json;charset=utf-8' })
      ), name);
    },
    /** 只有 URL：先发起 fetch（抢在外部 revoke blob: 之前），再保存。 */
    url: function (url, name) {
      var pending = fetch(url).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.blob();
      });
      return savePending(pending, name || nameFromUrl(url));
    }
  };

  /* 全局事件委托：拦下所有 a[download]（静态模板 + 程序化 a.click()）。
     capture 阶段抢在默认下载前；fetch 同步发起，避免 blob: URL 被外部提前 revoke。 */
  document.addEventListener('click', function (e) {
    var el = e.target && e.target.closest ? e.target.closest('a[download]') : null;
    if (!el || el.__tySaveHandled) return;
    var href = el.getAttribute('href') || '';
    if (!href || href.charAt(0) === '#') return;
    var name = el.getAttribute('download') || nameFromUrl(href);
    e.preventDefault();
    window.TingyinSave.url(href, name);
  }, true);
})();
