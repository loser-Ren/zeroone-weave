/* canvas-frame-studio.js —— 视频截帧工坊
 *
 * 主路径：浏览器 `<video>` 已经解码出画面，seek 到时间点 → canvas.drawImage → PNG →
 * /api/upload → 新派生节点。零往返、所见即所得，也不会撞 ffmpeg 的 keyframe 偏移。
 * 兜底：H.265 / 特殊封装浏览器解不了时，把时间点交给 `/api/media/frame`（ffmpeg），
 * 成功后同样落新节点。
 *
 * 工程细节（都是踩过的坑）：
 *   · 等 `seeked` 之后再等一次 `requestVideoFrameCallback`，否则画布上还是上一帧；
 *   · duration 可能是 Infinity（分片/拼接视频），用 seekable.end() 兜底；
 *   · 尾帧取 duration-0.05，精确 duration 常常是黑帧或 0 字节。
 */
(function () {
  'use strict';

  var STEP = 1 / 24;          // 逐帧步进 24fps：成片帧率另算，这里只管拖动时的步进粒度
  var TAIL_GUARD = 0.05;

  var modal = null;
  var st = null;

  function el(id) { return document.getElementById(id); }
  function toast(msg, bad) {
    if (window.__mt && window.__mt.toast) window.__mt.toast(msg, bad);
  }

  function build() {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'h3-modal mt-modal';
    modal.id = 'fvModal';
    modal.hidden = true;
    modal.innerHTML =
      '<div class="mt-card fv-card" role="dialog" aria-modal="true" aria-labelledby="fvTitle">' +
        '<div class="mt-head">' +
          '<h3 id="fvTitle">视频截帧</h3>' +
          '<span class="fv-clock" id="fvClock">0.00s</span>' +
          '<button class="mt-x" type="button" data-fv-close aria-label="关闭">' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
            '<path d="M6 6l12 12M18 6L6 18"/></svg></button>' +
        '</div>' +
        '<div class="fv-stage"><video id="fvVideo" controls playsinline preload="auto"></video></div>' +
        '<div class="fv-bar">' +
          '<input type="range" id="fvRange" min="0" max="0" step="0.01" value="0">' +
        '</div>' +
        '<div class="fv-actions">' +
          '<button class="mt-btn" type="button" data-seek="first">首帧</button>' +
          '<button class="mt-btn" type="button" data-step="-1">上一帧</button>' +
          '<button class="mt-btn" type="button" data-step="1">下一帧</button>' +
          '<button class="mt-btn" type="button" data-seek="last">尾帧</button>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-btn" type="button" id="fvServer" ' +
            'title="浏览器解不了的编码（H.265 等）走 ffmpeg">后端截帧</button>' +
          '<button class="mt-btn primary" type="button" id="fvGrab">抓这一帧</button>' +
        '</div>' +
        '<div class="fv-note" id="fvNote">拖时间轴或点「上一帧 / 下一帧」定位，抓帧会新建节点并连到这条视频。</div>' +
      '</div>';
    document.body.appendChild(modal);

    var video = el('fvVideo');
    video.addEventListener('loadedmetadata', readMeta);
    video.addEventListener('timeupdate', function () { syncUi(); });
    video.addEventListener('error', function () {
      note('浏览器解不了这条视频（编码/封装不支持），点「后端截帧」让 ffmpeg 来。');
      el('fvGrab').disabled = true;
    });

    el('fvRange').addEventListener('input', function (e) {
      if (!st) return;
      seek(video, Number(e.target.value));
    });
    modal.addEventListener('click', function (e) {
      if (e.target === modal || e.target.closest('[data-fv-close]')) { close(); return; }
      var seekBtn = e.target.closest('[data-seek]');
      if (seekBtn) {
        if (!st) return;
        if (seekBtn.dataset.seek === 'last') seek(video, Math.max(0, st.dur - TAIL_GUARD));
        else seek(video, 0);
        return;
      }
      var stepBtn = e.target.closest('[data-step]');
      if (stepBtn) {
        if (!st) return;
        seek(video, (video.currentTime || 0) + Number(stepBtn.dataset.step) * STEP);
        return;
      }
      if (e.target.closest('#fvGrab')) { grab(false); return; }
      if (e.target.closest('#fvServer')) { grab(true); }
    });
    document.addEventListener('keydown', function (e) {
      if (!modal || modal.hidden) return;
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault(); e.stopPropagation();
        if (st) seek(video, (video.currentTime || 0) + (e.key === 'ArrowRight' ? STEP : -STEP));
      }
    }, true);
  }

  function note(text) {
    var box = el('fvNote');
    if (box) box.textContent = text;
  }

  function readMeta() {
    if (!st) return;
    var video = el('fvVideo');
    var duration = Number(video.duration);
    if (!isFinite(duration) || duration <= 0) {
      try {
        var seekable = video.seekable;
        duration = seekable && seekable.length ? Number(seekable.end(seekable.length - 1)) : 0;
      } catch (e) { duration = 0; }
    }
    st.dur = isFinite(duration) && duration > 0 ? duration : 0;
    var range = el('fvRange');
    range.max = String(st.dur || 0);
    range.value = '0';
    note(st.dur
      ? '时长 ' + st.dur.toFixed(2) + 's · 抓帧会新建节点并连到这条视频。'
      : '拿不到时长（流式/分片视频），时间轴可能不可用；仍可用「后端截帧」按当前时间抓。');
    syncUi();
  }

  function syncUi() {
    if (!st) return;
    var video = el('fvVideo');
    var t = Number(video.currentTime) || 0;
    var clock = el('fvClock');
    if (clock) clock.textContent = t.toFixed(2) + 's' + (st.dur ? ' / ' + st.dur.toFixed(2) + 's' : '');
    var range = el('fvRange');
    if (range && document.activeElement !== range) range.value = String(t);
  }

  function seek(video, t) {
    if (!st) return;
    var target = Math.max(0, Math.min(Number(t) || 0, st.dur ? st.dur : Number(t) || 0));
    try { video.currentTime = target; } catch (e) { /* 还没 metadata：等 loadedmetadata */ }
    syncUi();
  }

  function seeked(video) {
    return new Promise(function (resolve) {
      var done = false;
      function fin() {
        if (done) return;
        done = true;
        video.removeEventListener('seeked', fin);
        resolve();
      }
      video.addEventListener('seeked', fin);
      /* 目标位置不可解码时不会发 seeked：超时也要放行，后面还有 frameReady 兜一次 */
      setTimeout(fin, 1500);
    });
  }

  function frameReady(video) {
    return new Promise(function (resolve) {
      if (typeof video.requestVideoFrameCallback === 'function') {
        var id = video.requestVideoFrameCallback(function () { resolve(); });
        setTimeout(function () {
          try { video.cancelVideoFrameCallback(id); } catch (e) { }
          resolve();
        }, 800);
      } else {
        setTimeout(resolve, 120);
      }
    });
  }

  function setBusy(on, label) {
    var grabBtn = el('fvGrab');
    var serverBtn = el('fvServer');
    if (grabBtn) { grabBtn.disabled = !!on; grabBtn.textContent = on ? (label || '正在抓帧…') : '抓这一帧'; }
    if (serverBtn) serverBtn.disabled = !!on;
  }

  function grab(useServer) {
    if (!st) return;
    var video = el('fvVideo');
    var host = st.node;
    var t = Number(video.currentTime) || 0;
    if (useServer) { grabServer(host, st.url, t); return; }
    if (!video.videoWidth) { toast('浏览器还没有解出画面，试试「后端截帧」', true); return; }
    setBusy(true, '正在抓帧…');
    var atTarget = Math.abs((Number(video.currentTime) || 0) - t) < 0.002;
    var wait;
    if (atTarget) {
      wait = frameReady(video);
    } else {
      wait = seeked(video);
      seek(video, t);
      wait = wait.then(function () { return frameReady(video); });
    }
    wait.then(function () {
      var canvas = document.createElement('canvas');
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      var ctx = canvas.getContext('2d');
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      return window.__mt.canvasToBlob(canvas);
    }).then(function (blob) {
      return window.__mt.uploadBlob(blob, 'frame-' + Math.round(t * 1000) + '.png');
    }).then(function (file) {
      window.__mt.derive(host, file, '截帧 ' + t.toFixed(2) + 's',
        { w: canvas.width, h: canvas.height });
    }, function (err) {
      toast('抓帧失败：' + (err && err.message ? err.message : err) + '，可试「后端截帧」', true);
    }).then(function () { setBusy(false); });
  }

  function grabServer(host, url, t) {
    setBusy(true, '后端抽帧中…');
    window.__mt.frameOnServer(url, 'time', t).then(function (file) {
      window.__mt.derive(host, file, '截帧 ' + t.toFixed(2) + 's');
    }, function (err) {
      toast('后端截帧失败：' + (err && err.message ? err.message : err), true);
    }).then(function () {
      setBusy(false);
      var grabBtn = el('fvGrab');
      if (grabBtn) grabBtn.disabled = false;
    });
  }

  function open(ref) {
    var n = window.__mt && window.__mt.nodeOf(ref);
    var url = n && window.__mt.finalUrl(n);
    if (!n || !url) { toast('这个节点还没有视频', true); return; }
    build();
    st = { node: n, url: url, dur: 0 };
    modal.hidden = false;
    note('正在加载视频…');
    var video = el('fvVideo');
    video.src = url;
    video.currentTime = 0;
    video.load();
    setBusy(false);
    var grabBtn = el('fvGrab');
    if (grabBtn) grabBtn.disabled = false;
    el('fvRange').max = '0';
    el('fvRange').value = '0';
    el('fvClock').textContent = '0.00s';
  }

  function close() {
    if (!modal) return;
    var video = el('fvVideo');
    if (video) {
      try { video.pause(); } catch (e) { }
      try { video.removeAttribute('src'); video.load(); } catch (e) { }
    }
    modal.hidden = true;
    st = null;
  }

  function boot() {
    if (window.__fv) return;
    window.__fv = { open: open, close: close, step: STEP };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
