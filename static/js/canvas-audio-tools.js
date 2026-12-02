/* canvas-audio-tools.js —— 音频素材：右键菜单 + 灯箱试听 + 裁剪工坊
 *
 * 背景（2026-11-20 用户：「音频素材怎么还有提示词框，怎么才能裁剪音频」）：
 *   画布把音频当素材卡渲染（h3-card > h3-media.h3-audio > <audio controls>），
 *   但**没有任何本地音频工具**：右键菜单只认「卡里有 <img> 且没有 <video>」的图片卡，
 *   音频卡落到上游原菜单，只剩下载/删除；双击还会走 openLightbox(url,'image')，
 *   拿 <img src=xxx.wav> 去加载，结果是一张 415 破图。裁剪更是完全没入口
 *   （第二段素材当时是命令行 ffmpeg 切的）。
 *
 * 这个文件补三件事，全部是「素材原子性」的做法（R2：产物是新节点 + 连线）：
 *   1. 音频卡右键菜单：下载 / 复制链接 / 裁剪音频… / 重置尺寸 / 删除节点；
 *   2. 双击音频卡 → 灯箱里是 <audio autoplay>，不再是破图；
 *   3. 裁剪工坊：浏览器解码画波形、拖两个把手选区、试听、交给
 *      /api/media/audio-trim 用 ffmpeg 切（不重编码，pcm_s16le 搬比特）。
 *
 * 为什么不自己在浏览器编码：WebAudio 能把 AudioBuffer 播出来，但要写回文件只有
 * encodeAudioBuffer（opus 有损）一条路；母带这种素材经不起二次压缩，也拿不到
 * 「和原文件逐采样对齐」的区间。所以波形/试听在前端（零往返、所见即所得），
 * 真正落盘交给 ffmpeg。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.21.1';
  var CSS_HREF = '/static/css/canvas-audio-tools.css?v=' + (window.__ASSET_V__ || VERSION);

  var menu = null, openedAt = 0;
  var modal = null;
  var st = null;              /* 当前工坊状态 */

  function h3() { return window.__h3 || null; }
  function ab() { return window.__ab || null; }
  function state() { var h = h3(); return (h && h.state) || null; }

  function nodeOf(ref) {
    if (!ref) return null;
    if (typeof ref === 'string') {
      var s = state();
      return s ? (s.nodes || []).find(function (x) { return x.id === ref; }) || null : null;
    }
    return ref;
  }

  /* 卡片的最终媒体地址：素材卡 images[0].url，生成节点走 __ab 的统一口径 */
  function audioUrlOf(n) {
    if (!n) return '';
    var b = ab();
    if (b && b.nodeFinalUrl) {
      var u = b.nodeFinalUrl(n) || '';
      if (u) return u;
    }
    var pool = Array.isArray(n.images) ? n.images : [];
    var it = pool[0];
    if (typeof it === 'string') return it;
    return (it && (it.url || it.path || it.src)) || '';
  }

  function fileNameOf(n, url) {
    var pool = Array.isArray(n && n.images) ? n.images : [];
    var it = pool[0];
    var name = String((it && typeof it === 'object' && it.name) || (n && n.name) || '').trim();
    if (name) return name;
    try { return decodeURIComponent(String(url || '').split('?')[0].split('/').pop() || '音频'); }
    catch (e) { return '音频'; }
  }

  function toast(msg, bad) {
    if (window.__mt && window.__mt.toast) { window.__mt.toast(msg, bad); return; }
    if (window.__h3 && window.__h3.toast) { window.__h3.toast(msg, bad); return; }
  }

  function injectCss() {
    if (document.querySelector('link[data-at-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-at-css', '1');
    document.head.appendChild(link);
  }

  /* --------------------------- 音频卡识别 --------------------------- */
  /* 判据与 canvas-img-context.js 互补：那边认「有 img、无 video」，这边认
     「有 <audio>、无 img、无 video」。视频卡（带音轨）仍走上游原菜单。 */
  function audioNodeOf(e) {
    var t = e && e.target;
    var card = t && t.closest ? t.closest('.h3-node') : null;
    if (!card || card.closest('.h3-panel, .h3-pop, .h3-ctx, .mt-modal')) return null;
    if (card.querySelector('img') || card.querySelector('video')) return null;
    var audio = card.querySelector('audio');
    if (!audio) return null;
    return { card: card, audio: audio, id: card.getAttribute('data-id') || '' };
  }

  /* ------------------------------ 右键菜单 ------------------------------ */
  function closeMenu() { if (menu) { menu.hidden = true; menu._items = null; } }

  function openMenu(cx, cy, target) {
    if (!menu) {
      menu = document.createElement('div');
      menu.className = 'h3-ctx';
      menu.hidden = true;
      document.body.appendChild(menu);
      menu.addEventListener('mousedown', function (e) { e.stopPropagation(); });
      menu.addEventListener('click', function (e) {
        var b = e.target.closest('[data-at-ctx]');
        if (!b) return;
        var item = (menu._items || [])[Number(b.getAttribute('data-at-ctx'))];
        closeMenu();
        if (item && item.onClick) item.onClick();
      });
    }
    var n = nodeOf(target.id);
    var url = audioUrlOf(n) || target.audio.getAttribute('src') || '';
    var origin = (window.location && window.location.origin) || '';
    var abs = url.charAt(0) === '/' ? origin + url : url;
    var ext = (String(url).split('?')[0].match(/\.(\w{2,5})$/) || [, 'wav'])[1];
    var fname = fileNameOf(n, url).replace(/\.[^.]+$/, '') + '.' + ext;

    menu._items = [
      { label: '下载音频', onClick: function () { download(abs, fname); } },
      { label: '复制音频链接', onClick: function () { copyText(abs, '音频链接已复制'); } },
      { sep: true },
      {
        label: '自动分段…',
        title: '按闭口自动切成多段（每段不超过模型上限），一次生成多张素材卡',
        onClick: function () { openSeg(n, url); }
      },
      {
        label: '裁剪音频…',
        title: '拖两个把手选区间，切出新素材卡（原音频不动）',
        onClick: function () { open(n, url); }
      },
      {
        /* 音频卡的高度由 canvas-media-fit 按 332×168 归位，手动拖过缩放柄后
           一键回到标准档，和图片卡的「重置尺寸」同一个语义 */
        label: '重置尺寸',
        onClick: function () {
          var mf = window.__mf;
          if (!mf || !mf.auto) { toast('自动适配还没加载，刷新后再试', true); return; }
          mf.auto(target.id);
          if (mf.rescan) mf.rescan();
          toast('已按素材比例重置尺寸');
        }
      },
      { sep: true },
      {
        label: '删除节点', danger: true,
        onClick: function () { deleteNode(target.id); }
      }
    ];
    menu.innerHTML = menu._items.map(function (it, i) {
      if (it.sep) return '<div class="h3-ctx-sep"></div>';
      return '<button class="h3-ctx-item' + (it.danger ? ' danger' : '') +
        '" data-at-ctx="' + i + '" title="' + esc(it.title || it.label) + '"><span>' +
        esc(it.label) + '</span></button>';
    }).join('');
    menu.hidden = false;
    openedAt = Date.now();
    var w = menu.offsetWidth, h = menu.offsetHeight;
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
    menu.style.left = Math.min(Math.max(cx, 8), vw - w - 8) + 'px';
    menu.style.top = Math.min(Math.max(cy, 8), vh - h - 8) + 'px';
  }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function download(abs, fname) {
    if (window.TingyinSave) { window.TingyinSave.url(abs, fname || 'audio.wav'); return; }
    var a = document.createElement('a');
    a.href = abs;
    a.download = fname || 'audio.wav';
    a.rel = 'noopener';
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  function copyText(text, okMsg) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast(okMsg); },
        function () { toast('复制失败', true); });
    } else {
      toast('这个浏览器不支持剪贴板写入', true);
    }
  }

  /* 删除节点：改 state（画布 JSON 是唯一真相），DOM 交给资产桥重画 */
  function deleteNode(id) {
    var s = state();
    if (!s || !id) return;
    var i = (s.nodes || []).findIndex(function (x) { return x.id === id; });
    if (i < 0) return;
    s.nodes.splice(i, 1);
    s.connections = (s.connections || []).filter(function (c) {
      return c.from !== id && c.to !== id;
    });
    if (s.selId === id) s.selId = '';
    var b = ab();
    if (b && b.commit) b.commit(s, null, id);
    else if (h3() && h3().render) h3().render();
    var r = document.querySelector('.h3-node[data-id="' + id + '"]');
    if (r) r.remove();
    toast('已删除节点');
  }

  /* --------------------------- 双击播放（灯箱） --------------------------- */
  /* 上游 dblclick 用 `cardKind(n) === 'video' ? 'video' : 'image'` 决定灯箱类型，
     音频卡拿到 'image' → <img src="xxx.wav"> → 415 破图（实测截图）。这里在
     capture 阶段先接住音频卡，喂正确的 kind。 */
  function onDblClick(e) {
    var t = audioNodeOf(e);
    if (!t) return;
    var n = nodeOf(t.id);
    var url = audioUrlOf(n) || t.audio.getAttribute('src') || '';
    if (!url) return;
    e.preventDefault();
    e.stopPropagation();
    var lb = document.getElementById('lightbox');
    var inner = document.getElementById('lbInner');
    if (!lb || !inner) return;
    inner.innerHTML = '<audio src="' + esc(url) + '" controls autoplay style="width:min(560px,80vw)"></audio>';
    lb.hidden = false;
  }

  /* ------------------------------ 裁剪工坊 ------------------------------ */
  function build() {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'h3-modal mt-modal';
    modal.id = 'atModal';
    modal.hidden = true;
    modal.innerHTML =
      '<div class="mt-card at-card" role="dialog" aria-modal="true" aria-labelledby="atTitle">' +
        '<div class="mt-head">' +
          '<h3 id="atTitle">裁剪音频</h3>' +
          '<span class="at-src" id="atSrc"></span>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-x" type="button" data-at-close aria-label="关闭">' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
            '<path d="M6 6l12 12M18 6L6 18"/></svg></button>' +
        '</div>' +
        '<div class="at-stage" id="atStage">' +
          '<canvas class="at-wave" id="atWave"></canvas>' +
          '<div class="at-dim at-dim-l" id="atDimL"></div>' +
          '<div class="at-dim at-dim-r" id="atDimR"></div>' +
          '<div class="at-sel" id="atSel">' +
            '<i class="at-grip at-grip-l" data-at-grip="l"></i>' +
            '<i class="at-grip at-grip-r" data-at-grip="r"></i>' +
          '</div>' +
          '<div class="at-play" id="atPlay" hidden></div>' +
        '</div>' +
        '<div class="at-axis" id="atAxis"></div>' +
        '<div class="at-fields">' +
          '<label class="at-field">起点<input type="number" id="atStart" step="0.01" min="0"></label>' +
          '<label class="at-field">终点<input type="number" id="atEnd" step="0.01" min="0"></label>' +
          '<span class="at-len" id="atLen">—</span>' +
        '</div>' +
        '<div class="at-actions">' +
          '<button class="mt-btn" type="button" data-at="all">全选</button>' +
          '<button class="mt-btn" type="button" data-at="play">试听选区</button>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-btn" type="button" data-at-close>取消</button>' +
          '<button class="mt-btn primary" type="button" data-at="go" id="atGo">裁剪生成</button>' +
        '</div>' +
        '<div class="at-note" id="atNote">拖两侧把手选区间，或直接点波形定位；生成的是新素材卡，原音频一个字节都不动。</div>' +
      '</div>';
    document.body.appendChild(modal);
    bindEvents();
  }

  function bindEvents() {
    var stage = document.getElementById('atStage');

    modal.addEventListener('click', function (e) {
      if (e.target === modal || e.target.closest('[data-at-close]')) { close(); return; }
      var act = e.target.closest('[data-at]');
      if (!act) return;
      var k = act.getAttribute('data-at');
      if (k === 'all') { setSel(0, st.dur); }
      else if (k === 'play') { togglePlay(); }
      else if (k === 'go') { submit(); }
    });

    ['atStart', 'atEnd'].forEach(function (id) {
      var input = document.getElementById(id);
      input.addEventListener('change', function () {
        if (!st) return;
        var v = Number(input.value);
        if (!isFinite(v)) { syncUi(); return; }
        if (id === 'atStart') setSel(Math.min(v, st.end - 0.05), st.end);
        else setSel(st.start, Math.max(v, st.start + 0.05));
      });
    });

    /* 波形上按下：把手 → 拖边界；选区内部 → 整体平移；空白 → 就近移动边界 */
    stage.addEventListener('pointerdown', function (e) {
      if (!st || !st.dur) return;
      var grip = e.target.closest('[data-at-grip]');
      var inSel = e.target.closest('.at-sel');
      var rect = stage.getBoundingClientRect();
      var x = e.clientX - rect.left;
      st.drag = grip ? { mode: grip.getAttribute('data-at-grip') }
        : inSel ? { mode: 'move', x0: x, s0: st.start, e0: st.end }
          : { mode: 'near', x0: x };
      if (st.drag.mode === 'near') {
        var t = posToTime(x, rect.width);
        if (Math.abs(t - st.start) <= Math.abs(t - st.end)) setSel(t, st.end);
        else setSel(st.start, t);
        st.drag.mode = 'l';
      }
      /* 合成事件 / pointercancel 之后 pointerId 可能已经失效，捕获失败不能
         把后半段（preventDefault）也带停 —— 抓不到指针最多是拖出边界时丢帧 */
      try { if (stage.setPointerCapture) stage.setPointerCapture(e.pointerId); } catch (err) { }
      e.preventDefault();
    });

    stage.addEventListener('pointermove', function (e) {
      if (!st || !st.drag) return;
      var rect = stage.getBoundingClientRect();
      var x = Math.min(Math.max(0, e.clientX - rect.left), rect.width);
      var t = posToTime(x, rect.width);
      var d = st.drag;
      if (d.mode === 'l') setSel(Math.min(t, st.end - 0.05), st.end);
      else if (d.mode === 'r') setSel(st.start, Math.max(t, st.start + 0.05));
      else if (d.mode === 'move') {
        var dt = posToTime(x, rect.width) - posToTime(d.x0, rect.width);
        var span = d.e0 - d.s0;
        var s0 = Math.min(Math.max(0, d.s0 + dt), Math.max(0, st.dur - span));
        setSel(s0, s0 + span);
      }
    });

    ['pointerup', 'pointercancel'].forEach(function (ev) {
      stage.addEventListener(ev, function () { if (st) st.drag = null; });
    });

    document.addEventListener('keydown', function (e) {
      if (!st || !modal || modal.hidden) return;
      if (e.key === 'Escape') { e.preventDefault(); close(); }
    });
  }

  function posToTime(x, w) {
    return Math.min(st.dur, Math.max(0, (x / Math.max(1, w)) * st.dur));
  }

  function setSel(start, end) {
    if (!st) return;
    var s = Math.min(Math.max(0, start), st.dur);
    var e = Math.min(Math.max(s + 0.05, end), st.dur);
    if (e - s < 0.05) e = Math.min(st.dur, s + 0.05);
    st.start = s;
    st.end = e;
    syncUi();
  }

  function syncUi() {
    if (!st) return;
    var pctS = (st.start / st.dur) * 100;
    var pctE = (st.end / st.dur) * 100;
    var sel = document.getElementById('atSel');
    sel.style.left = pctS + '%';
    sel.style.width = Math.max(0.4, pctE - pctS) + '%';
    document.getElementById('atDimL').style.width = pctS + '%';
    document.getElementById('atDimR').style.width = (100 - pctE) + '%';
    document.getElementById('atStart').value = st.start.toFixed(2);
    document.getElementById('atEnd').value = st.end.toFixed(2);
    document.getElementById('atLen').textContent =
      '选区 ' + (st.end - st.start).toFixed(2) + 's / 全长 ' + st.dur.toFixed(2) + 's';
    document.getElementById('atAxis').innerHTML = axisMarks(st.dur);
  }

  function fmt(t) {
    var m = Math.floor(t / 60);
    var s = t - m * 60;
    return m + ':' + (s < 10 ? '0' : '') + s.toFixed(1);
  }

  function axisMarks(dur) {
    var n = 5, out = [];
    for (var i = 0; i <= n; i++) {
      var t = (dur * i) / n;
      out.push('<span style="left:' + ((i / n) * 100) + '%">' + fmt(t) + '</span>');
    }
    return out.join('');
  }

  /* 波形：解码一次、按像素列画峰值。宽取 stage 实际宽度（窗口缩放时重画）。 */
  function drawWave() {
    if (!st || !st.buf) return;
    var canvas = document.getElementById('atWave');
    var stage = document.getElementById('atStage');
    var w = Math.max(200, Math.round(stage.clientWidth));
    var h = 132;
    var dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = w + 'px';
    canvas.style.height = h + 'px';
    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    var chans = [];
    for (var c = 0; c < Math.min(2, st.buf.numberOfChannels); c++) chans.push(st.buf.getChannelData(c));
    var total = st.buf.length;
    var step = Math.max(1, Math.floor(total / w));
    var mid = h / 2;

    ctx.fillStyle = 'rgba(126,178,255,.85)';
    for (var x = 0; x < w; x++) {
      var from = x * step, to = Math.min(total, from + step);
      var peak = 0, sum = 0, n = 0;
      for (var i = from; i < to; i += 4) {
        var v = 0;
        for (var k = 0; k < chans.length; k++) v += chans[k][i] || 0;
        v /= Math.max(1, chans.length);
        var a = v < 0 ? -v : v;
        if (a > peak) peak = a;
        sum += v * v; n++;
      }
      var rms = n ? Math.sqrt(sum / n) : 0;
      var amp = Math.max(peak * 0.9, rms * 1.5);
      var hh = Math.max(1, amp * mid);
      ctx.fillRect(x, mid - hh, 1, hh * 2);
    }
    ctx.strokeStyle = 'rgba(255,255,255,.10)';
    ctx.beginPath(); ctx.moveTo(0, mid); ctx.lineTo(w, mid); ctx.stroke();
  }

  /* 打开裁剪工坊。
     - ref + url：普通素材卡；
     - ref 传 null 只有 url：从别处（如合成台的「整片音轨」字段）带一个地址进来，
       不是画布节点也能裁，产物交给 opts.onDone 处理。
     返回 Promise：确认裁剪后拿到 {url,name,start,end}，取消拿到 null。
     调用方据此做忙碌态与回填，不需要自己去猜弹窗什么时候关。 */
  function open(ref, url, opts) {
    opts = opts || {};
    var n = nodeOf(ref);
    var src = url || (n && audioUrlOf(n)) || '';
    if (!src) { toast('这里没有音频', true); return Promise.resolve(null); }
    build();
    modal.hidden = false;
    document.getElementById('atSrc').textContent =
      (opts.title ? opts.title + ' · ' : '') + fileNameOf(n, src);
    document.getElementById('atNote').textContent = '正在解码波形…';
    document.getElementById('atGo').disabled = true;
    document.getElementById('atAxis').innerHTML = '';
    return new Promise(function (resolve) {
      st = { node: n, url: src, dur: 0, start: 0, end: 0, buf: null, ctx: null,
             srcNode: null, raf: 0, onDone: opts.onDone || null, resolve: resolve };

      fetch(src, { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.arrayBuffer(); })
        .then(function (buf) {
          var AC = window.AudioContext || window.webkitAudioContext;
          if (!AC) throw new Error('这个浏览器没有 WebAudio');
          st.ctx = st.ctx || new AC();
          return new Promise(function (ok, bad) {
            var p = st.ctx.decodeAudioData(buf, ok, bad);
            if (p && p.then) p.then(ok, bad);
          });
        })
        .then(function (audioBuf) {
          if (!st) return;                 /* 解码回来之前用户已经关掉了 */
          st.buf = audioBuf;
          st.dur = audioBuf.duration;
          st.start = 0;
          st.end = st.dur;
          drawWave();
          syncUi();
          document.getElementById('atNote').textContent =
            '拖两侧把手选区间，或直接点波形定位；生成的是新素材卡，原音频一个字节都不动。';
          document.getElementById('atGo').disabled = false;
        })
        .catch(function (err) {
          if (!st) return;
          document.getElementById('atNote').textContent =
            '解码失败：' + (err && err.message ? err.message : err) + '（可以改用命令行 ffmpeg 处理）';
          toast('音频解码失败：' + (err && err.message ? err.message : err), true);
        });
    });
  }

  /* silent：已经拿到结果时用 true 调用，别再用 null 把结果盖掉（resolve 只认第一次） */
  function close(silent) {
    stopPlay();
    if (modal) modal.hidden = true;
    if (st && st.ctx && st.ctx.state === 'running' && st.ctx.suspend) {
      try { st.ctx.suspend(); } catch (e) { }
    }
    var done = st && st.resolve;
    st = null;
    if (done && !silent) done(null);   /* 取消 = 拿到 null，调用方的忙碌态才能解除 */
  }

  function stopPlay() {
    if (st && st.srcNode) {
      try { st.srcNode.stop(); } catch (e) { }
      st.srcNode = null;
    }
    if (st && st.raf) { cancelAnimationFrame(st.raf); st.raf = 0; }
    var play = document.getElementById('atPlay');
    if (play) play.hidden = true;
    var btn = document.querySelector('[data-at="play"]');
    if (btn) btn.textContent = '试听选区';
  }

  function togglePlay() {
    if (!st || !st.buf) return;
    if (st.srcNode) { stopPlay(); return; }
    if (st.ctx.state === 'suspended') { st.ctx.resume(); }
    var src = st.ctx.createBufferSource();
    src.buffer = st.buf;
    src.connect(st.ctx.destination);
    var from = st.start, len = st.end - st.start;
    src.start(0, from, len);
    st.srcNode = src;
    src.onended = function () { if (st && st.srcNode === src) stopPlay(); };
    var play = document.getElementById('atPlay');
    play.hidden = false;
    var btn = document.querySelector('[data-at="play"]');
    if (btn) btn.textContent = '停止';
    var t0 = st.ctx.currentTime;
    (function tick() {
      if (!st || !st.srcNode) return;
      var t = from + (st.ctx.currentTime - t0);
      if (t >= st.end) { stopPlay(); return; }
      play.style.left = ((t / st.dur) * 100) + '%';
      st.raf = requestAnimationFrame(tick);
    })();
  }

  function submit() {
    if (!st) return;
    var start = st.start, end = st.end;
    var srcUrl = st.url;
    var host = st.node && st.node.id;
    var onDone = st.onDone;
    var settle = st.resolve;
    var label = '裁 ' + start.toFixed(2) + '–' + end.toFixed(2) + 's';
    var btn = document.getElementById('atGo');
    btn.disabled = true;
    stopPlay();
    toast('正在裁剪…');
    fetch('/api/media/audio-trim', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: srcUrl, start: start, end: end })
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data && data.detail ? data.detail : 'HTTP ' + res.status);
        return data;
      });
    }).then(function (file) {
      file.start = start;
      file.end = end;
      close(true);      /* 先关窗但别结算，结果要用 file 结算 */
      /* 两种情况：字段动作（onDone 把地址写回参数）还是素材卡派生出新节点 */
      if (onDone) {
        try { onDone(file); } catch (e) { toast('写回失败：' + (e && e.message || e), true); }
      } else if (host && window.__mt && window.__mt.derive) {
        window.__mt.derive(host, { url: file.url, kind: 'audio', name: file.name }, label,
          { w: 332, h: 168 });
      } else {
        toast('裁好了：' + file.name);
      }
      if (settle) settle(file);
    }).catch(function (err) {
      btn.disabled = false;
      var msg = err && err.message ? err.message : String(err);
      var note = document.getElementById('atNote');
      if (note) note.textContent = '裁剪失败：' + msg;
      toast('裁剪失败：' + msg, true);
    });
  }

  /* ------------------------------ 自动分段 ------------------------------ */
  /* 用户口径（2026-11-21）：「有没有音频自动分段工具，方便将一个完整音频分成
     多段生成视频，一般视频最多 15s，如果音频大于 15s 就需要分段，而且分段最好
     要在闭口处，需要波形检测，推荐分段，比如分几段人，然后自动分段」。

     与裁剪工坊的分工：裁剪是「我自己知道要哪一段」，分段是「让工具告诉我该切成
     几段、切在哪儿」。所以这里不重造波形解码，只把服务端算出来的闭口和推荐方案
     画在波形上，切点做成可拖的——推荐只是推荐，用户永远能改。
     真正的切盘仍然交给 ffmpeg（/api/media/audio-split），产物是一段一张素材卡。 */

  var segModal = null;
  var sst = null;

  /* 12s 是 h3_engine.timing.MAX_SECONDS 的真实上限（17k+5 帧网格），
     选了更大的值不会被这里拦，但提交生成时引擎会报错——所以标出来。 */
  var SEG_MAX_OPTS = [[8, '8s'], [10, '10s'], [12, '12s · H3 上限'],
                      [15, '15s'], [20, '20s']];
  /* 段数：0 = 自动（按闭口与上限推荐）。具体数字由服务端 count_range 生成，
     这里是首帧占位——还没分析完时不知道可行区间，先只有「自动」可选。 */
  var SEG_COUNT_OPTS = [[0, '自动']];
  var SEG_TARGET_OPTS = [[0, '自动（按上限均分）'], [4, '每段约 4s'],
                         [6, '每段约 6s'], [8, '每段约 8s'], [10, '每段约 10s']];
  var SEG_SIL_OPTS = [[0.15, '0.15s'], [0.2, '0.2s'], [0.3, '0.3s'], [0.45, '0.45s']];
  var SEG_MIN_GAP = 1.0;        /* 两刀之间至少留 1 秒，否则就是一格空镜 */
  var SEG_SNAP_PX = 12;         /* 拖切点时，离得这么近的闭口就吸过去 */
  var SEG_COUNT_CAP = 24;       /* 段数下拉最多列到 24：再多列表比波形还长，用不上 */
  var SEG_LABEL = { single: '不用切', silence: '切在闭口',
                    relaxed: '为闭口多切一段', hard: '等分硬切' };

  function buildSeg() {
    if (segModal) return;
    segModal = document.createElement('div');
    segModal.className = 'h3-modal mt-modal';
    segModal.id = 'asModal';
    segModal.hidden = true;
    segModal.innerHTML =
      '<div class="mt-card as-card" role="dialog" aria-modal="true" aria-labelledby="asTitle">' +
        '<div class="mt-head">' +
          '<h3 id="asTitle">音频自动分段</h3>' +
          '<span class="at-src" id="asSrc"></span>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-x" type="button" data-as-close aria-label="关闭">' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
            '<path d="M6 6l12 12M18 6L6 18"/></svg></button>' +
        '</div>' +
        '<div class="as-stage" id="asStage">' +
          '<canvas class="at-wave" id="asWave"></canvas>' +
          '<div class="at-play" id="asPlay" hidden></div>' +
        '</div>' +
        '<div class="at-axis" id="asAxis"></div>' +
        '<div class="as-params">' +
          '<label class="at-field">单段上限' + segSelect('asMax', SEG_MAX_OPTS, 12, 's') + '</label>' +
          '<label class="at-field">段数' + segSelect('asCount', SEG_COUNT_OPTS, 0, '') + '</label>' +
          '<label class="at-field">目标段长' + segSelect('asTarget', SEG_TARGET_OPTS, 0, '') + '</label>' +
          '<label class="at-field">最小闭口' + segSelect('asSil', SEG_SIL_OPTS, 0.2, '') + '</label>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-btn" type="button" data-as="replan">重新推荐</button>' +
        '</div>' +
        '<div class="as-sum" id="asSum">正在分析闭口…</div>' +
        '<div class="as-rows" id="asRows"></div>' +
        '<div class="at-actions">' +
          '<span class="as-hint" id="asHint"></span>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-btn" type="button" data-as-close>取消</button>' +
          '<button class="mt-btn primary" type="button" data-as="go" id="asGo">生成分段素材</button>' +
        '</div>' +
        '<div class="at-note" id="asNote"></div>' +
      '</div>';
    document.body.appendChild(segModal);
    bindSeg();
  }

  function segSelect(id, opts, value, suffix) {
    return '<select id="' + id + '">' + opts.map(function (item) {
      var v = Array.isArray(item) ? item[0] : item;
      var label = Array.isArray(item) ? item[1] : (item + suffix);
      return '<option value="' + v + '"' + (Number(v) === Number(value) ? ' selected' : '') +
        '>' + esc(label) + '</option>';
    }).join('') + '</select>';
  }

  /* 段数下拉的选项来自服务端 `count_range`——和 `_plan_count` 的校验是同一个
     `feasible_counts` 算出来的，所以不会出现「下拉里能选、点了却报不可行」。
     改了单段上限或最小闭口，区间会变，这里按新区间重建；原选择仍可行就保留。 */
  function segRebuildCounts(plan, force) {
    var sel = document.getElementById('asCount');
    if (!sel) return;
    var range = plan && plan.count_range;
    var lo = range ? Number(range[0]) || 1 : 1;
    var hi = range ? Math.min(Number(range[1]) || 0, SEG_COUNT_CAP) : 0;
    var want = force !== undefined ? force : (sst ? sst.count : 0);
    var opts = [[0, '自动']];
    for (var n = Math.max(2, lo); n <= hi; n++) opts.push([n, n + ' 段']);
    SEG_COUNT_OPTS = opts;
    sel.innerHTML = opts.map(function (item) {
      return '<option value="' + item[0] + '">' + esc(item[1]) + '</option>';
    }).join('');
    var keep = opts.some(function (o) { return Number(o[0]) === Number(want); }) ? Number(want) : 0;
    if (sst) sst.count = keep;
    sel.value = String(keep);
    segSyncCount();
  }

  /* 指定段数时「目标段长」不参与：段数已经决定段长，两个一起开着只会互相打 */
  function segSyncCount() {
    var sel = document.getElementById('asCount');
    var tgt = document.getElementById('asTarget');
    if (!sel || !tgt) return;
    var fixed = Number(sel.value) > 0;
    tgt.disabled = fixed;
    tgt.title = fixed ? '已指定段数，目标段长不再参与计算' : '';
  }

  function bindSeg() {
    var stage = document.getElementById('asStage');
    segModal.addEventListener('click', function (e) {
      if (e.target === segModal || e.target.closest('[data-as-close]')) { segClose(); return; }
      var act = e.target.closest('[data-as]');
      if (act) {
        var k = act.getAttribute('data-as');
        if (k === 'go') segSplit();
        else if (k === 'replan') segReplan();
        return;
      }
      var play = e.target.closest('[data-as-play]');
      if (play) { segPlay(Number(play.getAttribute('data-as-play'))); }
    });

    ['asMax', 'asCount', 'asTarget', 'asSil'].forEach(function (id) {
      document.getElementById(id).addEventListener('change', function () {
        if (id === 'asCount') segSyncCount();
        segReplan();
      });
    });

    /* 切点拖动：只认距切点 12px 以内的按下，其余位置当「试听定位」忽略 ——
       这个弹窗里波形不承担选区职能，误触代价比裁剪工坊小，但也没必要乱跳。 */
    stage.addEventListener('pointerdown', function (e) {
      if (!sst || !sst.dur || !sst.cuts.length) return;
      var rect = stage.getBoundingClientRect();
      var x = e.clientX - rect.left;
      var hit = -1, best = SEG_SNAP_PX;
      sst.cuts.forEach(function (c, i) {
        var d = Math.abs(c.t / sst.dur * rect.width - x);
        if (d <= best) { best = d; hit = i; }
      });
      if (hit < 0) return;
      sst.drag = hit;
      try { if (stage.setPointerCapture) stage.setPointerCapture(e.pointerId); } catch (err) { }
      e.preventDefault();
    });

    stage.addEventListener('pointermove', function (e) {
      if (!sst || !sst.dur || sst.drag === null || sst.drag === undefined) return;
      var rect = stage.getBoundingClientRect();
      var x = Math.min(Math.max(0, e.clientX - rect.left), rect.width);
      segMoveCut(sst.drag, (x / Math.max(1, rect.width)) * sst.dur);
    });

    ['pointerup', 'pointercancel'].forEach(function (ev) {
      stage.addEventListener(ev, function () {
        if (!sst) return;
        var wasDragging = sst.drag !== null && sst.drag !== undefined;
        sst.drag = null;
        /* 拖动中只重画笔（每帧重建列表会掉帧），松手时再对齐列表里的数字 */
        if (wasDragging) segRows();
      });
    });

    document.addEventListener('keydown', function (e) {
      if (!sst || !segModal || segModal.hidden) return;
      if (e.key === 'Escape') { e.preventDefault(); segClose(); }
    });
    window.addEventListener('resize', function () { if (sst && sst.dur) segDraw(); });
  }

  function segClose() {
    segStop();
    if (segModal) segModal.hidden = true;
    if (sst && sst.ctx && sst.ctx.state === 'running' && sst.ctx.suspend) {
      try { sst.ctx.suspend(); } catch (e) { }
    }
    sst = null;
  }

  /* 打开分段台。ref 可以是节点 id 或节点本身；url 可覆盖（字段里带地址进来的情况）。 */
  function openSeg(ref, url) {
    var n = nodeOf(ref);
    var src = url || (n && audioUrlOf(n)) || '';
    if (!src) { toast('这里没有音频', true); return Promise.resolve(null); }
    buildSeg();
    segModal.hidden = false;
    document.getElementById('asSrc').textContent = fileNameOf(n, src);
    document.getElementById('asRows').innerHTML = '';
    document.getElementById('asSum').textContent = '正在分析闭口…';
    document.getElementById('asHint').textContent = '';
    document.getElementById('asNote').textContent = '';
    document.getElementById('asGo').disabled = true;
    sst = { node: n, url: src, dur: 0, buf: null, ctx: null, peaks: null,
            plan: null, silences: [], cuts: [], drag: null,
            srcNode: null, raf: 0, busy: false,
            maxSec: Number(document.getElementById('asMax').value) || 12,
            count: Number(document.getElementById('asCount').value) || 0,
            targetSec: Number(document.getElementById('asTarget').value) || 0,
            minSilence: Number(document.getElementById('asSil').value) || 0.2 };
    segSyncCount();
    segDecodeLocal();          /* 试听用；解不开就只画服务端波形，不影响推荐 */
    return segAnalyze();
  }

  /* 本地解码只为一件事：试听。失败不拦路（某些浏览器解不开 flac/opus），
     波形还有服务端 peaks 兜底。 */
  function segDecodeLocal() {
    var target = sst;
    fetch(target.url, { credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.arrayBuffer(); })
      .then(function (buf) {
        var AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) throw new Error('没有 WebAudio');
        target.ctx = target.ctx || new AC();
        return new Promise(function (ok, bad) {
          var p = target.ctx.decodeAudioData(buf, ok, bad);
          if (p && p.then) p.then(ok, bad);
        });
      })
      .then(function (audioBuf) {
        if (sst !== target) return;      /* 关掉又开了另一个：别把新状态盖掉 */
        target.buf = audioBuf;
        if (!target.dur) target.dur = audioBuf.duration;
        segDraw();
      })
      .catch(function () { /* 试听不可用，波形走 peaks */ });
  }

  function segAnalyze(allowFallback) {
    if (!sst) return Promise.resolve(null);
    var body = { url: sst.url, max_sec: sst.maxSec, min_silence: sst.minSilence };
    /* 指定段数时目标段长不参与（段数已经定死段长），别把两个意图一起发过去 */
    if (sst.count) body.count = sst.count;
    else if (sst.targetSec) body.target_sec = sst.targetSec;
    var target = sst;
    document.getElementById('asGo').disabled = true;
    return fetch('/api/media/audio-segment', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data && data.detail ? data.detail : 'HTTP ' + res.status);
        return data;
      });
    }).then(function (data) {
      if (sst !== target) return null;
      target.plan = data;
      target.dur = data.duration || target.dur;
      target.silences = data.silences || [];
      target.peaks = data.peaks || null;
      segApplyPlan(data);
      segDraw();
      segRows();
      document.getElementById('asAxis').innerHTML = axisMarks(target.dur);
      document.getElementById('asGo').disabled = !(data.count > 0);
      return data;
    }).catch(function (err) {
      /* 指定的段数在「当前上限 / 最小闭口」下不可行（塞不进上限、或碎到每段不足
         一口气）：退回自动推荐并说明。用户改的是上限，不是要放弃段数意图，
         卡在一个 400 上只会让他反复试数字。 */
      if (sst === target && target.count && allowFallback !== false) {
        var bad = target.count;
        target.count = 0;
        segRebuildCounts(target.plan, 0);
        toast('当前参数切不了 ' + bad + ' 段，已回到自动推荐', true);
        return segAnalyze(false);
      }
      var msg = err && err.message ? err.message : String(err);
      var sum = document.getElementById('asSum');
      if (sum) sum.textContent = '分析失败：' + msg;
      var note = document.getElementById('asNote');
      if (note) note.textContent = '装 ffmpeg 后重试；或先用「裁剪音频」手动切一段试试。';
      toast('音频分析失败：' + msg, true);
      return null;
    });
  }

  /* 把服务端的 segments 变成可拖的切点：第 i 个 cut 是第 i 段的结尾。 */
  function segApplyPlan(plan) {
    var segs = plan.segments || [];
    sst.cuts = segs.slice(0, -1).map(function (s) {
      return { t: s.end, span: s.cut_span || 0, kind: s.cut_kind };
    });
    segRebuildCounts(plan);
    var sum = document.getElementById('asSum');
    var label = SEG_LABEL[plan.mode] || plan.mode || '';
    sum.textContent = (plan.fixed ? '指定 ' : '推荐 ') + plan.count + ' 段 · ' + label +
      ' · 全长 ' + sst.dur.toFixed(2) + 's' +
      (plan.threshold_db !== undefined ? ' · 阈值 ' + plan.threshold_db + 'dB' : '');
    var note = document.getElementById('asNote');
    note.textContent = (plan.notes || []).join(' ');
    document.getElementById('asHint').textContent =
      plan.count > 1 ? '切点可拖；拖动时会吸附到最近的闭口' : '';
  }

  /* 前端只负责显示与提交，段长由切点算出来，和后端同一套口径（不各算一份）。
     抽成不依赖 sst 的纯函数，好让探针能直接喂 cuts 验边界。 */
  function segsFrom(cuts, dur) {
    var bounds = [0];
    (cuts || []).forEach(function (c) { bounds.push(c.t); });
    bounds.push(dur);
    var out = [];
    for (var i = 0; i < bounds.length - 1; i++) {
      var cut = cuts[i];
      out.push({
        index: i + 1,
        start: bounds[i],
        end: bounds[i + 1],
        span: bounds[i + 1] - bounds[i],
        cut_kind: cut ? cut.kind : 'edge',
        cut_span: cut && cut.span ? cut.span : null
      });
    }
    return out;
  }

  function segsOf() {
    return sst ? segsFrom(sst.cuts, sst.dur) : [];
  }

  function segMoveCut(i, t) {
    if (!sst || i >= sst.cuts.length) return;
    var lo = (i > 0 ? sst.cuts[i - 1].t : 0) + SEG_MIN_GAP;
    var hi = (i < sst.cuts.length - 1 ? sst.cuts[i + 1].t : sst.dur) - SEG_MIN_GAP;
    if (hi < lo) return;
    var snap = segNearestSilence(t);
    var point = snap ? _clamp(snap.at, lo, hi) : _clamp(t, lo, hi);
    sst.cuts[i] = {
      t: point,
      span: snap ? snap.span : 0,
      kind: snap ? 'silence' : 'hard'
    };
    segDraw();
  }

  function segNearestSilence(t) {
    return nearestSilence(sst.silences || [], t, 0.25);
  }

  /* 吸附半径 0.25s：够吸住手抖，又不会在气口密集处跳到隔壁那一刀上 */
  function nearestSilence(list, t, tol) {
    var best = null, bestD = tol;
    (list || []).forEach(function (s) {
      var d = Math.abs(s.at - t);
      if (d < bestD) { bestD = d; best = s; }
    });
    return best;
  }

  function _clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

  function segDraw() {
    var cv = document.getElementById('asWave');
    var stage = document.getElementById('asStage');
    if (!cv || !stage || !sst || !sst.dur) return;
    var w = Math.max(240, Math.round(stage.clientWidth));
    var h = 150;
    var dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
    cv.style.width = w + 'px';
    cv.style.height = h + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    var mid = h / 2;

    /* 隔段交替底色：一眼能数出几段，比只看竖线直观 */
    segsOf().forEach(function (s, i) {
      if (i % 2) {
        ctx.fillStyle = 'rgba(126,178,255,.055)';
        ctx.fillRect(s.start / sst.dur * w, 0,
          Math.max(0.5, (s.end - s.start) / sst.dur * w), h);
      }
    });

    if (sst.buf) {
      var chans = [];
      for (var c = 0; c < Math.min(2, sst.buf.numberOfChannels); c++) {
        chans.push(sst.buf.getChannelData(c));
      }
      var total = sst.buf.length;
      var step = Math.max(1, Math.floor(total / w));
      ctx.fillStyle = 'rgba(126,178,255,.8)';
      for (var x = 0; x < w; x++) {
        var from = x * step, to = Math.min(total, from + step);
        var peak = 0, sum = 0, n = 0;
        for (var i = from; i < to; i += 4) {
          var v = 0;
          for (var k = 0; k < chans.length; k++) v += chans[k][i] || 0;
          v /= Math.max(1, chans.length);
          var a = v < 0 ? -v : v;
          if (a > peak) peak = a;
          sum += v * v; n++;
        }
        var rms = n ? Math.sqrt(sum / n) : 0;
        var hh = Math.max(1, Math.max(peak * 0.9, rms * 1.5) * mid);
        ctx.fillRect(x, mid - hh, 1, hh * 2);
      }
    } else if (sst.peaks && sst.peaks.length) {
      /* 服务端包络：桶宽可能不足 1px，按列取邻近桶的最大值 */
      var list = sst.peaks, buckets = list.length;
      ctx.fillStyle = 'rgba(126,178,255,.8)';
      for (var px = 0; px < w; px++) {
        var b0 = Math.floor(px / w * buckets);
        var b1 = Math.max(b0 + 1, Math.floor((px + 1) / w * buckets));
        var top = 0;
        for (var b = b0; b < b1 && b < buckets; b++) top = Math.max(top, list[b]);
        var h2 = Math.max(1, top * (mid - 6));
        ctx.fillRect(px, mid - h2, 1, h2 * 2);
      }
    }
    ctx.strokeStyle = 'rgba(255,255,255,.10)';
    ctx.beginPath(); ctx.moveTo(0, mid); ctx.lineTo(w, mid); ctx.stroke();

    /* 切点：实线=闭口，虚线=硬切。用户一眼能看出哪几刀是"干净"的。
       闭口线不能跟波形同一个蓝（waveform 也是 126,178,255）——同色叠在上面
       等于没画，实测闭口切点在密集波形里完全看不见，而它恰恰是这工具的重点。
       改用绿：#58d68d 与蓝波形、橙硬切三方都分得开，且「绿=切得干净」的语义直给。 */
    sst.cuts.forEach(function (cut, i) {
      var x = cut.t / sst.dur * w;
      var clean = cut.kind === 'silence';
      ctx.strokeStyle = clean ? 'rgba(88,214,141,.98)' : 'rgba(255,207,107,.95)';
      ctx.lineWidth = 1.5;
      ctx.setLineDash(clean ? [] : [4, 3]);
      ctx.beginPath();
      ctx.moveTo(x + 0.5, 0);
      ctx.lineTo(x + 0.5, h);
      ctx.stroke();
      ctx.setLineDash([]);
      /* 编号压一层深底：连续音乐段波形几乎填满竖向空间，纯文字会被波形糊掉 */
      ctx.fillStyle = 'rgba(8,10,16,.78)';
      ctx.fillRect(x + 1, 1, 14, 13);
      ctx.fillStyle = clean ? 'rgba(123,231,168,.98)' : 'rgba(255,207,107,.98)';
      ctx.font = '10px ui-monospace, monospace';
      ctx.fillText(String(i + 1), x + 4, 11);
    });
    ctx.lineWidth = 1;
  }

  function segRows() {
    var box = document.getElementById('asRows');
    if (!box || !sst) return;
    var segs = segsOf();
    box.innerHTML = segs.map(function (s, i) {
      var tag = s.cut_kind === 'silence' ? '闭口 ' + (s.cut_span || 0).toFixed(2) + 's'
        : (s.cut_kind === 'hard' ? '硬切' : '结尾');
      var cls = s.cut_kind === 'silence' ? 'ok' : (s.cut_kind === 'hard' ? 'warn' : '');
      return '<div class="as-row" data-i="' + i + '">' +
        '<b>' + (i + 1) + '</b>' +
        '<span class="as-range">' + s.start.toFixed(2) + ' – ' + s.end.toFixed(2) + 's</span>' +
        '<span class="as-dur">' + s.span.toFixed(2) + 's</span>' +
        '<span class="as-fill"></span>' +
        '<span class="as-cut ' + cls + '">' + tag + '</span>' +
        '<button class="mt-btn as-play" type="button" data-as-play="' + i + '">试听</button>' +
        '</div>';
    }).join('');
  }

  function segReplan() {
    if (!sst) return;
    sst.maxSec = Number(document.getElementById('asMax').value) || 12;
    sst.count = Number(document.getElementById('asCount').value) || 0;
    sst.targetSec = Number(document.getElementById('asTarget').value) || 0;
    sst.minSilence = Number(document.getElementById('asSil').value) || 0.2;
    segAnalyze().then(function (data) {
      if (data) toast(data.fixed ? '已按指定段数重新切' : '已按新参数重新推荐');
    });
  }

  function segStop() {
    if (sst && sst.srcNode) {
      try { sst.srcNode.stop(); } catch (e) { }
      sst.srcNode = null;
    }
    if (sst && sst.raf) { cancelAnimationFrame(sst.raf); sst.raf = 0; }
    var play = document.getElementById('asPlay');
    if (play) play.hidden = true;
    var btns = document.querySelectorAll('[data-as-play]');
    for (var i = 0; i < btns.length; i++) btns[i].textContent = '试听';
  }

  function segPlay(i) {
    if (!sst || !sst.buf) {
      toast('这个音频浏览器解不开，无法试听（生成不受影响）', true);
      return;
    }
    var segs = segsOf();
    var seg = segs[i];
    if (!seg) return;
    if (sst.srcNode) {
      var same = sst.playing === i;
      segStop();
      if (same) return;
    }
    if (sst.ctx.state === 'suspended') sst.ctx.resume();
    var src = sst.ctx.createBufferSource();
    src.buffer = sst.buf;
    src.connect(sst.ctx.destination);
    src.start(0, seg.start, seg.span);
    sst.srcNode = src;
    sst.playing = i;
    src.onended = function () { if (sst && sst.srcNode === src) segStop(); };
    var play = document.getElementById('asPlay');
    play.hidden = false;
    var btn = document.querySelector('[data-as-play="' + i + '"]');
    if (btn) btn.textContent = '停止';
    var t0 = sst.ctx.currentTime;
    (function tick() {
      if (!sst || !sst.srcNode) return;
      var t = seg.start + (sst.ctx.currentTime - t0);
      if (t >= seg.end) { segStop(); return; }
      play.style.left = ((t / sst.dur) * 100) + '%';
      sst.raf = requestAnimationFrame(tick);
    })();
  }

  function segSplit() {
    if (!sst || sst.busy) return;
    var segs = segsOf();
    if (!segs.length) return;
    var host = sst.node && sst.node.id;
    var btn = document.getElementById('asGo');
    var slice = segs.map(function (s) {
      return { start: Math.round(s.start * 1000) / 1000, end: Math.round(s.end * 1000) / 1000 };
    });
    sst.busy = true;
    btn.disabled = true;
    segStop();
    document.getElementById('asSum').textContent = '正在切 ' + slice.length + ' 段…';
    fetch('/api/media/audio-split', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url: sst.url, max_sec: sst.maxSec, min_silence: sst.minSilence,
        segments: slice
      })
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data && data.detail ? data.detail : 'HTTP ' + res.status);
        return data;
      });
    }).then(function (data) {
      var files = data.files || [];
      var mt = window.__mt;
      /* 没有宿主卡片（从字段地址打开的情况）时切出来的文件没有任何出口：
         既不派生节点，也不进素材库，用户会以为"点了没反应"。这里明确说出来。 */
      if (!host || !mt || !mt.derive) {
        segClose();
        toast(files.length + ' 段已切好，但没有源卡片可挂：' +
          (files[0] ? files[0].filename : ''), true);
        return;
      }
      files.forEach(function (file, i) {
        var label = '第' + (i + 1) + '段 ' + file.from.toFixed(2) + '-' + file.to.toFixed(2) + 's';
        mt.derive(host, { url: file.url, kind: 'audio', name: file.name },
          label, { w: 332, h: 168 });
      });
      segClose();
      toast('已切出 ' + files.length + ' 段素材，排在源卡右侧');
    }).catch(function (err) {
      if (sst) sst.busy = false;
      btn.disabled = false;
      var msg = err && err.message ? err.message : String(err);
      document.getElementById('asNote').textContent = '切分出错：' + msg;
      toast('切分失败：' + msg, true);
    });
  }

  /* ------------------------- 字段动作：整片音轨直接裁 ------------------------- */

  /* 音轨字段（合成台的「整片音轨」）旁边的「裁剪」：把裁剪结果直接写回字段，
     省掉「先裁一张卡、再拖一条线、再手改起点」这三步。
     刻意的取舍：**同时**派生一张素材卡（可见、可复用、能连到别的节点），
     但字段值优先（合成台 wiredAudio 里 params.audio 先于连线），
     这样即使母带卡还连着，也不会出现「裁完却被旧连线覆盖」的怪事。 */
  function isAudioUrl(u) {
    return /\.(wav|mp3|m4a|aac|ogg|flac|opus)(\?|$)/i.test(String(u || ''));
  }

  function firstAudioSource(node) {
    var s = state(); if (!s || !node) return null;
    var edges = (Array.isArray(s.connections) ? s.connections : []).filter(function (c) {
      return String(c.to) === String(node.id) || String(c.toId) === String(node.id);
    });
    for (var i = 0; i < edges.length; i++) {
      var from = edges[i].from != null ? edges[i].from : edges[i].fromId;
      var src = nodeOf(from);
      if (src && isAudioUrl(audioUrlOf(src))) return src;
    }
    return null;
  }

  function fmtSec(v) {
    return (Math.round(Number(v || 0) * 100) / 100).toString();
  }

  function trimForField(node, ctx) {
    if (!node) return null;
    var params = node.params || {};
    var fixed = String(params.audio || node.audio || '').trim();
    var srcNode = null, url = fixed;
    if (!url) {
      srcNode = firstAudioSource(node);
      url = srcNode ? audioUrlOf(srcNode) : '';
    }
    if (!url) {
      toast('先连一条音频卡进来，或在「整片音轨」里填音频地址', true);
      return null;
    }
    if (!isAudioUrl(url)) {
      toast('这不是音频文件：' + url, true);
      return null;
    }
    return open(srcNode, url, {
      title: (ctx && ctx.field && ctx.field.label) || '整片音轨',
      onDone: function (file) {
        node.params = node.params || {};
        node.params.audio = file.url;
        /* 区间已经切进文件里了，起点必须归零——留着旧起点会在新文件上再偏一次，
           裁出来的段头又被切掉一截，而且看起来像「裁剪没对准」。 */
        node.params.audio_from = 0;
        var H = h3();
        if (H && H.scheduleSave) H.scheduleSave();
        try {
          document.dispatchEvent(new CustomEvent('canvas:node-params', {
            detail: { nodeId: node.id, key: 'audio', value: file.url }
          }));
        } catch (e) { /* 老浏览器没有 CustomEvent 构造器，忽略 */ }
        if (window.__mt && window.__mt.derive) {
          window.__mt.derive(node.id, { url: file.url, kind: 'audio', name: file.name },
            '音轨 ' + fmtSec(file.start) + '–' + fmtSec(file.end) + 's', { w: 332, h: 168 });
        }
        toast('整片音轨已换成裁剪版（起点归零）');
      }
    });
  }

  /* 字段模块可能比本文件晚执行（defer 顺序），注册表要到那时才存在 —— 等它就绪，
     而不是在启动瞬间注册失败后彻底没有按钮。 */
  function registerActions(tries) {
    var NF = window.__nodeFields;
    if (NF && NF.action) {
      NF.action('audio-trim', trimForField);
      return;
    }
    if ((tries || 0) > 40) return;
    setTimeout(function () { registerActions((tries || 0) + 1); }, 100);
  }

  /* ------------------------------ 挂载 ------------------------------ */
  function boot() {
    injectCss();
    document.addEventListener('contextmenu', function (e) {
      var t = audioNodeOf(e);
      if (!t) return;
      e.preventDefault();
      e.stopPropagation();
      openMenu(e.clientX, e.clientY, t);
    }, true);
    document.addEventListener('dblclick', onDblClick, true);
    document.addEventListener('pointerdown', function (e) {
      if (menu && !menu.hidden && !e.target.closest('.h3-ctx')) closeMenu();
      if (menu && !menu.hidden && Date.now() - openedAt < 120) e.stopPropagation();
    }, true);
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && menu && !menu.hidden) closeMenu();
    }, true);
    window.addEventListener('resize', function () { if (st && st.buf) drawWave(); });

    window.__at = { open: open, openSeg: openSeg, close: close,
                    trimField: trimForField, version: VERSION,
                    /* 排障/探针用：分段台当前算出来的切点。只读，不提供写入口——
                       写入口径只有拖动和「重新推荐」两条，别让外部能绕过约束。 */
                    segState: function () {
                      if (!sst) return null;
                      return { dur: sst.dur, cuts: sst.cuts,
                               mode: sst.plan && sst.plan.mode,
                               count: sst.plan && sst.plan.count,
                               fixed: !!(sst.plan && sst.plan.fixed),
                               range: sst.plan && sst.plan.count_range };
                    } };
    registerActions(0);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
