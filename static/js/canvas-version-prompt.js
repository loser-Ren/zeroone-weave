/* canvas-version-prompt.js —— 版本历史里的「文」：上图上词，可复制 / 可复用
 *
 * 背景（2026-11-10，用户口径）：「点击文的时候弹窗的是提示词和图片效果，
 *   上面是图片，下面是提示词，可以复制和复用」。上游两处「文」各干各的：
 *   · 图片版本（h3-canvas.js:4139）点「文」= 立刻把提示词写回输入框 + 打开大图，
 *     还没看清这版长什么样，输入框就先被改了；只想摘一段文案也得先污染再手工恢复。
 *   · 视频版本点「文」= verModal 只有文字，看不到这一版的画面。
 *   这里统一成一个弹窗：上图上词、复制与复用分开，打开只读，点「复用这版」才写回。
 *
 * 约束（AGENTS.md R3）：不改上游 h3-canvas.js / h3-canvas.css 一行。
 *   · document capture 阶段拦 #panelHistory 里的 [data-img-hist-prompt] / [data-ver-prompt]，
 *     stopPropagation 掉上游 #panelHistory 的 bubble 处理（否则会顺手改掉输入框）；
 *   · 版本数据只读 __h3.imageVersions / __h3.state；视频段版本按上游 segOf / segVersions
 *     同一口径重建（它没挂到 __h3）；
 *   · 写回提示词只走 __h3.setPromptOf / setPromptText / updatePromptFoot / scheduleSave，
 *     且「面板停在别的节点」时绝不碰 #promptBox（历史坑：A 的提示词画进 B 的框里）。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.10.2';
  var CSS_HREF = '/static/css/canvas-version-prompt.css?v=' + (window.__ASSET_V__ || VERSION);
  var modal = null;
  var ctx = { nodeId: '', kind: '', prompt: '' };

  function h3() { return window.__h3 || null; }
  function state() { var h = h3(); return (h && h.state) || null; }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  /* ------------------------------- toast ------------------------------- */
  var toastEl = null, toastTimer = 0;
  function toast(msg, bad) {
    if (!toastEl) {
      toastEl = document.createElement('div');
      toastEl.className = 'cvp-toast';
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.classList.toggle('bad', !!bad);
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, bad ? 3800 : 2200);
  }

  function injectCss() {
    if (document.querySelector('link[data-cvp-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-cvp-css', '1');
    document.head.appendChild(link);
  }

  /* ------------------------------ 版本数据 ------------------------------ */
  function mediaUrl(it) {
    if (typeof it === 'string') return it;
    return (it && (it.url || it.path)) || '';
  }

  function fmtTime(ts) {
    if (!ts) return '';
    var d = new Date(ts);
    if (isNaN(d.getTime())) return '';
    return d.toLocaleString('zh-CN', { hour12: false });
  }

  /* 上游 segVersions 没导出：按同一口径重建（state.segId → 当前镜头 → results，新的在前） */
  function segOf(n) {
    var segs = (n && Array.isArray(n.segments)) ? n.segments : [];
    if (!segs.length) return null;
    var s = state();
    var id = (s && s.segId && segs.some(function (x) { return x.id === s.segId; })) ? s.segId : '';
    var want = id || n.selectedSegmentId;
    for (var i = 0; i < segs.length; i++) if (segs[i].id === want) return segs[i];
    return segs[0];
  }

  function videoVersions(n) {
    var seg = segOf(n);
    if (!seg) return [];
    var list = Array.isArray(seg.results)
      ? seg.results.filter(function (r) { return r && (r.url || r.path); }) : [];
    if (!list.length && seg.result && (seg.result.url || seg.result.path)) list.push(seg.result);
    return list;
  }

  /* 图片版本池最老的在第 1 位（v1 在先生成），视频 results 反过来（新的在前） */
  function imageVersionOf(n, url) {
    var h = h3();
    var list = (h && h.imageVersions) ? h.imageVersions(n) : [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].url !== url) continue;
      return {
        kind: 'image', url: url, prompt: String(list[i].prompt || ''),
        label: 'v' + (i + 1), item: list[i], total: list.length
      };
    }
    return null;
  }

  function videoVersionOf(n, url) {
    var list = videoVersions(n);
    for (var i = 0; i < list.length; i++) {
      if (mediaUrl(list[i]) !== url) continue;
      return {
        kind: 'video', url: url, prompt: String(list[i].prompt || ''),
        label: 'v' + (list.length - i), item: list[i], total: list.length
      };
    }
    return null;
  }

  /* 音色节点：n.history 是全部台词版本（新的在前，与面板 renderHistory 同口径） */
  function audioVersionOf(n, url) {
    var list = (n && Array.isArray(n.history)) ? n.history.filter(function (h) {
      return h && mediaUrl(h);
    }) : [];
    for (var i = 0; i < list.length; i++) {
      if (mediaUrl(list[i]) !== url) continue;
      return {
        kind: 'audio', url: url, prompt: String(list[i].prompt || ''),
        label: 'v' + (list.length - i), item: list[i], total: list.length
      };
    }
    return null;
  }

  function nodeTitle(n) {
    if (!n) return '节点';
    var own = String(n.title || '').trim();
    if (own) return own.slice(0, 24);
    try {
      var el = document.getElementById('n_' + n.id);
      var head = el && el.querySelector('.h3-node-head > b');
      var text = head ? String(head.textContent || '').trim() : '';
      if (text) return text.slice(0, 24);
    } catch (e) { /* 节点还没渲染：退回 id */ }
    return String(n.id || '节点').slice(0, 24);
  }

  function metaOf(v) {
    var it = v.item || {};
    var bits = [];
    if (v.kind === 'image') {
      bits.push(it.origin === 'import' ? 'v1 · 最初版本（导入）' : v.label);
      if (it.model) bits.push(it.model);
    } else if (v.kind === 'audio') {
      bits.push(v.label);
      if (it.name) bits.push(it.name);
    } else {
      bits.push(v.label);
      if (Number(it.duration)) bits.push(Number(it.duration).toFixed(1) + 's');
    }
    if (it.seed !== '' && it.seed != null) bits.push('seed ' + it.seed);
    var ts = v.kind === 'image' ? it.ts : (v.kind === 'audio' ? it.ts : it.createdAt);
    if (fmtTime(ts)) bits.push(fmtTime(ts));
    bits.push('共 ' + v.total + ' 版');
    return bits.join(' · ');
  }

  /* 缩略预览走服务端 webp（原图常 10MB+），回源失败时 error 监听换回原图 */
  function previewUrl(url) {
    if (/^\/assets\//.test(url) || /^\/api\/view(\b|$)/.test(url)) {
      return '/api/media-preview?url=' + encodeURIComponent(url) + '&w=1280';
    }
    return url;
  }

  /* -------------------------------- 弹窗 -------------------------------- */
  function build() {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'h3-modal cvp-modal';
    modal.id = 'cvpModal';
    modal.hidden = true;
    modal.innerHTML =
      '<div class="cvp-card" role="dialog" aria-modal="true" aria-labelledby="cvpTitle">' +
        '<div class="cvp-head">' +
          '<h3 id="cvpTitle">版本提示词</h3>' +
          '<div class="cvp-acts">' +
            '<button class="cvp-btn" id="cvpCopy" type="button" ' +
              'title="只复制到剪贴板，不改输入框">复制提示词</button>' +
            '<button class="cvp-btn primary" id="cvpReuse" type="button" ' +
              'title="把这版提示词写回节点的提示词框">复用这版</button>' +
            '<button class="cvp-x" id="cvpClose" type="button" aria-label="关闭">' +
              '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
              '<path d="M6 6l12 12M18 6L6 18"/></svg>' +
            '</button>' +
          '</div>' +
        '</div>' +
        '<div class="cvp-media" id="cvpMedia"></div>' +
        '<div class="cvp-meta" id="cvpMeta"></div>' +
        '<pre class="cvp-prompt" id="cvpPrompt"></pre>' +
        '<div class="cvp-foot" id="cvpFoot"></div>' +
      '</div>';
    document.body.appendChild(modal);

    modal.addEventListener('click', function (e) {
      var t = e.target;
      if (!t || !t.closest) return;
      if (t === modal) { close(); return; }
      if (t.closest('#cvpCopy')) { copyPrompt(); return; }
      if (t.closest('#cvpReuse')) { reusePrompt(); return; }
      if (t.closest('#cvpClose')) { close(); return; }
      if (t.closest('#cvpImg')) {
        var box = document.getElementById('cvpMedia');
        if (box) box.classList.toggle('zoomed');
      }
    });
    /* 缩略图回源失败：data-full 是原图，换回来再试一次（只换一次，避免死循环） */
    modal.addEventListener('error', function (e) {
      var img = e.target;
      if (!img || img.tagName !== 'IMG') return;
      var full = img.getAttribute('data-full');
      if (full && img.getAttribute('src') !== full) img.setAttribute('src', full);
    }, true);
  }

  function fill(n, v) {
    var box = document.getElementById('cvpMedia');
    if (box) box.classList.remove('zoomed');
    box.innerHTML = v.kind === 'image'
      ? '<img id="cvpImg" src="' + esc(previewUrl(v.url)) + '" data-full="' + esc(v.url) +
        '" alt="这一版的效果图">'
      : v.kind === 'audio'
        ? '<audio id="cvpAudio" src="' + esc(v.url) + '" controls preload="metadata"></audio>'
        : '<video id="cvpVideo" src="' + esc(v.url) + '" controls playsinline ' +
          'preload="metadata"></video>';
    document.getElementById('cvpTitle').textContent = nodeTitle(n) + ' · ' + v.label + ' 提示词';
    document.getElementById('cvpMeta').textContent = metaOf(v);
    var pre = document.getElementById('cvpPrompt');
    pre.textContent = v.prompt || '这版没有留下提示词（功能上线前的旧版本）';
    pre.classList.toggle('empty', !v.prompt);
    document.getElementById('cvpCopy').disabled = !v.prompt;
    document.getElementById('cvpReuse').disabled = !v.prompt;
    document.getElementById('cvpFoot').textContent = v.prompt
      ? '「复制提示词」只进剪贴板，不改输入框；「复用这版」把它写回节点提示词框。'
      : '这一版没有提示词可复制 / 复用，只能看效果。';
  }

  /* 直接按（节点 / 地址 / 类型）打开：dock 的生成历史浮层用它，
     不必先借面板里的「文」按钮（canvas-node-dock.openHistPop）。 */
  function openAt(nodeId, url, kind) {
    var h = h3();
    var n = (h && nodeId) ? h.nodeById(nodeId) : null;
    if (!n || !url) return false;
    var v = kind === 'video' ? videoVersionOf(n, url)
      : kind === 'audio' ? audioVersionOf(n, url)
        : imageVersionOf(n, url);
    if (!v || !v.url) return false;
    ctx = { nodeId: n.id, kind: v.kind, prompt: v.prompt };
    build();
    fill(n, v);
    modal.hidden = false;
    var focusEl = document.getElementById(v.prompt ? 'cvpCopy' : 'cvpClose');
    if (focusEl) { try { focusEl.focus(); } catch (e) { } }
    return true;
  }

  function show(btn) {
    var h = h3();
    var s = state();
    var n = (h && s && s.panelId) ? h.nodeById(s.panelId) : null;
    if (!n) return;
    var isImage = btn.hasAttribute('data-img-hist-prompt');
    var url = btn.getAttribute(isImage ? 'data-img-hist-prompt' : 'data-ver-prompt');
    if (!openAt(n.id, url, isImage ? 'image' : 'video')) {
      toast('这一版已经不在版本池里了，重开面板再看', true);
    }
  }

  function close() {
    if (!modal) return;
    var video = document.getElementById('cvpVideo');
    if (video) { try { video.pause(); } catch (e) { } }
    var audio = document.getElementById('cvpAudio');
    if (audio) { try { audio.pause(); } catch (e) { } }
    var box = document.getElementById('cvpMedia');
    if (box) box.classList.remove('zoomed');
    modal.hidden = true;
    ctx = { nodeId: '', kind: '', prompt: '' };
  }

  /* ------------------------------ 两个动作 ------------------------------ */
  function copyPrompt() {
    var text = ctx.prompt;
    if (!text) return;
    function ok() { toast('提示词已复制，可以直接粘贴到别处'); }
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
      document.body.appendChild(ta);
      ta.select();
      var done = false;
      try { done = document.execCommand('copy'); } catch (e) { done = false; }
      ta.remove();
      if (done) ok(); else toast('复制失败，可手动选中提示词', true);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(ok, fallback);
    } else fallback();
  }

  function reusePrompt() {
    var h = h3();
    var s = state();
    var n = (h && ctx.nodeId) ? h.nodeById(ctx.nodeId) : null;
    if (!h || !n || !ctx.prompt) { close(); return; }
    h.setPromptOf(n, ctx.prompt);
    var onPanel = !!s && s.panelId === n.id;
    if (onPanel) {
      h.setPromptText(n, ctx.prompt);
      h.updatePromptFoot();
    }
    h.scheduleSave();
    close();
    var box = document.getElementById('promptBox');
    if (onPanel && box) { try { box.focus(); } catch (e) { } }
    toast('已复用这版提示词，可直接改完再生成');
  }

  /* ------------------------------ 事件接线 ------------------------------ */
  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var btn = t.closest('[data-img-hist-prompt],[data-ver-prompt]');
    if (!btn || !btn.closest('#panelHistory')) return;
    e.preventDefault();
    e.stopPropagation();
    show(btn);
  }

  /* Esc 关弹窗：capture 先于上游 window 的 keydown，顺手关掉面板的情况不会发生 */
  function onKey(e) {
    if (!modal || modal.hidden) return;
    if (e.key !== 'Escape') return;
    e.preventDefault();
    e.stopPropagation();
    close();
  }

  function boot() {
    if (window.__cvp) return;
    injectCss();
    document.addEventListener('click', onClick, true);
    document.addEventListener('keydown', onKey, true);
    window.__cvp = {
      version: VERSION,
      open: show,
      openVersion: openAt,
      close: close,
      modal: function () { return modal; }
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
