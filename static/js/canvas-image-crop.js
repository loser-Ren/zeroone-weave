/* hardcode-audit: ui-form —— 裁剪比例按钮是界面形态；审计跳过，新增模型/模板清单不在此列 */
/* canvas-image-crop.js —— 图片裁剪工坊（浏览器 canvas 烘焙 → /api/upload → 新派生节点）
 *
 * 为什么不用后端 Pillow：裁剪框是「显示坐标」，服务端拿到的是「原图坐标」，两边各写
 * 一套取整/比例规则必然漂 1px。这里只在前端换算一次（比例 = naturalWidth / 显示宽），
 * 服务端只当文件仓库，产物仍是普通 /assets/input PNG，ComfyUI 侧照旧能读。
 *
 * 交互：拖框移动、8 个把手缩放、比例锁（自由/原图/1:1/4:3/3:4/16:9/9:16）、
 *       Esc 取消、Enter 确认。确认后不覆盖原图，新建节点并连线（R2）。
 */
(function () {
  'use strict';

  var RATIOS = [
    { k: 'free', label: '自由', r: 0 },
    { k: 'origin', label: '原图', r: -1 },
    { k: '1:1', label: '1:1', r: 1 },
    { k: '4:3', label: '4:3', r: 4 / 3 },
    { k: '3:4', label: '3:4', r: 3 / 4 },
    { k: '16:9', label: '16:9', r: 16 / 9 },
    { k: '9:16', label: '9:16', r: 9 / 16 }
  ];
  var HANDLES = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
  var MIN_BOX = 20;

  var modal = null;
  var st = null;

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function el(id) { return document.getElementById(id); }
  function toast(msg, bad) {
    if (window.__mt && window.__mt.toast) window.__mt.toast(msg, bad);
  }

  function build() {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'h3-modal mt-modal';
    modal.id = 'icropModal';
    modal.hidden = true;
    modal.innerHTML =
      '<div class="mt-card icrop-card" role="dialog" aria-modal="true" aria-labelledby="icropTitle">' +
        '<div class="mt-head">' +
          '<h3 id="icropTitle">裁剪图片</h3>' +
          '<div class="icrop-ratios" id="icropRatios"></div>' +
          '<button class="mt-x" type="button" data-icrop-close aria-label="关闭">' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
            '<path d="M6 6l12 12M18 6L6 18"/></svg></button>' +
        '</div>' +
        '<div class="icrop-stage" id="icropStage">' +
          '<img id="icropImg" alt="待裁剪的图片" draggable="false">' +
          '<div class="icrop-box" id="icropBox">' +
            HANDLES.map(function (h) {
              return '<span class="icrop-h icrop-h-' + h + '" data-h="' + h + '"></span>';
            }).join('') +
            '<span class="icrop-size" id="icropSize"></span>' +
          '</div>' +
        '</div>' +
        '<div class="mt-foot">' +
          '<span class="icrop-info" id="icropInfo"></span>' +
          '<span class="mt-spacer"></span>' +
          '<button class="mt-btn" type="button" data-icrop-close>取消</button>' +
          '<button class="mt-btn primary" type="button" id="icropOk">裁剪并生成</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(modal);

    var stage = el('icropStage');
    stage.addEventListener('pointerdown', onDown);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);

    el('icropRatios').addEventListener('click', function (e) {
      var b = e.target.closest('[data-r]');
      if (!b || !st) return;
      st.ratio = b.dataset.r;
      paintChips();
      resetBox();
    });
    el('icropOk').addEventListener('click', confirmCrop);
    modal.addEventListener('click', function (e) {
      if (e.target === modal || e.target.closest('[data-icrop-close]')) close();
    });
    document.addEventListener('keydown', function (e) {
      if (!modal || modal.hidden) return;
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); confirmCrop(); }
    }, true);
  }

  function paintChips() {
    var box = el('icropRatios');
    if (!box) return;
    box.innerHTML = RATIOS.map(function (r) {
      return '<button type="button" class="icrop-chip' + (st && st.ratio === r.k ? ' on' : '') +
        '" data-r="' + r.k + '">' + r.label + '</button>';
    }).join('');
  }

  function ratioValue() {
    var hit = RATIOS.find(function (r) { return r.k === (st && st.ratio); });
    if (!hit || hit.r === 0) return 0;
    if (hit.r < 0) return st.dispW / st.dispH;
    return hit.r;
  }

  function boxFor(ratio) {
    var W = st.dispW, H = st.dispH;
    if (!ratio) return { x: 0, y: 0, w: W, h: H };
    var w = W, h = W / ratio;
    if (h > H) { h = H; w = H * ratio; }
    return {
      x: Math.round((W - w) / 2), y: Math.round((H - h) / 2),
      w: Math.max(1, Math.round(w)), h: Math.max(1, Math.round(h))
    };
  }

  function resetBox() {
    if (!st) return;
    st.box = boxFor(ratioValue());
    paintBox();
  }

  function cropRect() {
    var r = st.img.naturalWidth / st.dispW;
    var b = st.box;
    var x = clamp(Math.round(b.x * r), 0, st.img.naturalWidth - 1);
    var y = clamp(Math.round(b.y * r), 0, st.img.naturalHeight - 1);
    var w = clamp(Math.round(b.w * r), 1, st.img.naturalWidth - x);
    var h = clamp(Math.round(b.h * r), 1, st.img.naturalHeight - y);
    return { x: x, y: y, w: w, h: h };
  }

  function paintBox() {
    if (!st) return;
    var b = st.box;
    var box = el('icropBox');
    box.style.left = b.x + 'px';
    box.style.top = b.y + 'px';
    box.style.width = b.w + 'px';
    box.style.height = b.h + 'px';
    var rect = cropRect();
    var size = el('icropSize');
    if (size) size.textContent = rect.w + '×' + rect.h;
    var info = el('icropInfo');
    if (info) {
      info.textContent = '原图 ' + st.img.naturalWidth + '×' + st.img.naturalHeight +
        ' · 选中 ' + rect.w + '×' + rect.h;
    }
  }

  function layout(img) {
    var maxW = Math.min(920, Math.max(320, window.innerWidth - 200));
    var maxH = Math.max(240, Math.min(window.innerHeight - 300, 600));
    var scale = Math.min(maxW / img.naturalWidth, maxH / img.naturalHeight, 1);
    st.dispW = Math.max(48, Math.round(img.naturalWidth * scale));
    st.dispH = Math.max(48, Math.round(img.naturalHeight * scale));
    var stage = el('icropStage');
    stage.style.width = st.dispW + 'px';
    stage.style.height = st.dispH + 'px';
    el('icropImg').src = img.src;
    resetBox();
  }

  function onDown(e) {
    if (!st || !st.img || st.busy) return;
    var stage = el('icropStage');
    var rect = stage.getBoundingClientRect();
    var px = clamp(e.clientX - rect.left, 0, st.dispW);
    var py = clamp(e.clientY - rect.top, 0, st.dispH);
    var handle = e.target.closest && e.target.closest('[data-h]');
    var b = st.box;
    e.preventDefault();
    if (handle) {
      st.drag = { mode: 'resize', h: handle.dataset.h, box: copyBox(b), px: px, py: py };
    } else if (px >= b.x && px <= b.x + b.w && py >= b.y && py <= b.y + b.h) {
      st.drag = { mode: 'move', box: copyBox(b), px: px, py: py };
    } else {
      /* 空白处按下：从落点开始拖一个新框 */
      st.box = { x: px, y: py, w: 1, h: 1 };
      st.drag = { mode: 'resize', h: 'se', box: copyBox(st.box), px: px, py: py };
    }
    try { stage.setPointerCapture(e.pointerId); } catch (err) { }
  }

  function copyBox(b) { return { x: b.x, y: b.y, w: b.w, h: b.h }; }

  function onMove(e) {
    if (!st || !st.drag) return;
    var stage = el('icropStage');
    var rect = stage.getBoundingClientRect();
    var px = clamp(e.clientX - rect.left, 0, st.dispW);
    var py = clamp(e.clientY - rect.top, 0, st.dispH);
    var d = st.drag;
    if (d.mode === 'move') {
      st.box = {
        x: clamp(d.box.x + (px - d.px), 0, st.dispW - d.box.w),
        y: clamp(d.box.y + (py - d.py), 0, st.dispH - d.box.h),
        w: d.box.w, h: d.box.h
      };
    } else {
      st.box = resizeBox(d.box, d.h, px, py);
    }
    paintBox();
  }

  function onUp() { if (st) st.drag = null; }

  function resizeBox(b0, dir, px, py) {
    var W = st.dispW, H = st.dispH;
    var left = b0.x, top = b0.y, right = b0.x + b0.w, bottom = b0.y + b0.h;
    if (dir.indexOf('w') >= 0) left = clamp(px, 0, right - MIN_BOX);
    if (dir.indexOf('e') >= 0) right = clamp(px, left + MIN_BOX, W);
    if (dir.indexOf('n') >= 0) top = clamp(py, 0, bottom - MIN_BOX);
    if (dir.indexOf('s') >= 0) bottom = clamp(py, top + MIN_BOX, H);
    var ratio = ratioValue();
    var w = right - left, h = bottom - top;
    if (ratio) {
      if (dir === 'e' || dir === 'w') {
        h = w / ratio;
        var cy = b0.y + b0.h / 2;
        top = clamp(cy - h / 2, 0, Math.max(0, H - h));
        bottom = top + h;
      } else if (dir === 'n' || dir === 's') {
        w = h * ratio;
        var cx = b0.x + b0.w / 2;
        left = clamp(cx - w / 2, 0, Math.max(0, W - w));
        right = left + w;
      } else {
        if (w / h > ratio) h = w / ratio; else w = h * ratio;
        if (dir.indexOf('w') >= 0) left = right - w; else right = left + w;
        if (dir.indexOf('n') >= 0) top = bottom - h; else bottom = top + h;
        left = Math.max(0, left); top = Math.max(0, top);
        right = Math.min(W, right); bottom = Math.min(H, bottom);
      }
    }
    return {
      x: Math.round(left), y: Math.round(top),
      w: Math.max(1, Math.round(right - left)), h: Math.max(1, Math.round(bottom - top))
    };
  }

  function labelFor(rect) {
    var hit = RATIOS.find(function (r) { return r.k === st.ratio; });
    var name = hit && hit.k !== 'free' && hit.k !== 'origin' ? hit.label + ' ' : '';
    return '裁剪 ' + name + rect.w + '×' + rect.h;
  }

  function confirmCrop() {
    if (!st || !st.img || st.busy) return;
    var rect = cropRect();
    var btn = el('icropOk');
    st.busy = true;
    if (btn) { btn.disabled = true; btn.textContent = '正在生成…'; }
    /* 烘焙只有一份实现（__mt.bakeImage，media-tools 也走它）：
       这里只负责把「显示坐标」换算成「原图坐标」。以前这里自己画 canvas，
       两份 drawImage 口径迟早漂移。 */
    window.__mt.bakeImage(st.url, { rect: rect }).then(function (out) {
      return window.__mt.uploadBlob(out.blob, 'crop-' + Date.now() + '.png')
        .then(function (file) {
          return window.__mt.derive(st.node, file, labelFor(rect), { w: out.w, h: out.h });
        });
    }).then(function () {
      close();
    }, function (err) {
      st.busy = false;
      if (btn) { btn.disabled = false; btn.textContent = '裁剪并生成'; }
      toast('裁剪失败：' + (err && err.message ? err.message : err), true);
    });
  }

  function open(ref) {
    var n = window.__mt && window.__mt.nodeOf(ref);
    var url = n && window.__mt.finalUrl(n);
    if (!url) { toast('这个节点还没有图片', true); return; }
    build();
    st = {
      node: n, url: url, img: null, ratio: 'origin',
      dispW: 0, dispH: 0, box: { x: 0, y: 0, w: 0, h: 0 }, drag: null, busy: false
    };
    var ok = el('icropOk');
    ok.disabled = false;
    ok.textContent = '裁剪并生成';
    el('icropInfo').textContent = '正在加载图片…';
    el('icropStage').style.width = '360px';
    el('icropStage').style.height = '240px';
    modal.hidden = false;
    paintChips();
    window.__mt.loadImage(url).then(function (img) {
      if (!st) return;
      st.img = img;
      layout(img);
    }).catch(function (err) {
      toast(err.message || '图片加载失败', true);
      close();
    });
  }

  function close() {
    if (!modal) return;
    modal.hidden = true;
    st = null;
  }

  function boot() {
    if (window.__icrop) return;
    window.__icrop = {
      open: open,
      close: close,
      ratios: RATIOS.map(function (r) { return r.k; })
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
