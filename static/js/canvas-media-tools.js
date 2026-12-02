/* hardcode-audit: ui-form —— 尺寸/质量按钮是界面形态；审计跳过，新增模型/模板清单不在此列 */
/* canvas-media-tools.js —— 本地媒体工具入口：图片裁剪 / 旋转 / 翻转，视频截帧
 *
 * 2026-11-12：用户口径「图片、视频的节点以及图片裁剪、视频截帧等手段，重新写」。
 * 这里只做「入口 + 公共动作」，两个工坊各自成文件：
 *   · canvas-image-crop.js  —— 裁剪（浏览器 canvas 烘焙，比例/自由，8 个把手）
 *   · canvas-frame-studio.js —— 视频截帧（时间轴选帧，浏览器抓帧 + 后端 ffmpeg 兜底）
 *
 * 约束：
 *   R3  不改 h3-canvas.js / h3-canvas.css：工具入口挂在补丁层 dock 与图片右键菜单上；
 *   R2  产物一律「新派生节点 + 连线」，原节点与版本池一个字节都不动；
 *   R8  图片走 canvas → Blob → /api/upload，视频只把时间点交给 /api/media/frame。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-media-tools.css?v=' + (window.__ASSET_V__ || '');
  var menu = null;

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

  function finalUrl(n) {
    var b = ab();
    if (n && b && b.nodeFinalUrl) return b.nodeFinalUrl(n) || '';
    return '';
  }

  function kindOf(n) {
    if (!n) return '';
    if (n.type === 'minimax') return 'video';
    if (n.type === 'image' || n.type === 'output') return 'image';
    return '';
  }

  /* ------------------------------- toast ------------------------------- */
  var toastEl = null, toastTimer = 0;
  function toast(msg, bad) {
    if (!toastEl) {
      toastEl = document.createElement('div');
      toastEl.className = 'mt-toast';
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.classList.toggle('bad', !!bad);
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, bad ? 3800 : 2200);
  }

  function injectCss() {
    if (document.querySelector('link[data-mt-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-mt-css', '1');
    document.head.appendChild(link);
  }

  /* --------------------------- 上传 / 派生节点 --------------------------- */
  function jsonFetch(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data && data.detail ? data.detail : 'HTTP ' + res.status);
        return data;
      });
    });
  }

  function uploadBlob(blob, filename) {
    var fd = new FormData();
    fd.append('files', blob, filename || ('image-' + Date.now() + '.png'));
    return fetch('/api/upload', { method: 'POST', body: fd }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data && data.detail ? data.detail : 'HTTP ' + res.status);
        var file = (data.files || [])[0];
        if (!file || !file.url) throw new Error('上传没有返回地址');
        return file;
      });
    });
  }

  /* 派生落点（2026-11-12 用户口径「从一个图片派生的排列要重新优化」）：
     旧实现按 332×244 默认卡占位，再把左上角目标硬加 +166/+122 当「中心」返回，
     竖版大图与旋转横版会整体往右下漂；链式派生（裁剪→旋转→翻转）一列参差、
     互相压线，只有最上面一张看得清。
     现在：以「图片祖先链的根」为锚，同根派生排在根右侧同一列——左缘对齐、
     卡高统一、自上而下顺延；占位尺寸按真实图片比例算，并在创建后写回
     cardW/cardH/w/h，渲染尺寸与占位一致，不再跳。
     at 是「节点中心」，addAssetNode 会按 332×244 减一半落左上角，
     所以返回前必须按真实整框尺寸换算中心（derive() 里再校正一次 x/y）。 */
  var SPOT_GAP = 24;
  var SPOT_TRIES = 60;
  var DERIVE_GAP_X = 72;     /* 派生列与根右缘的距离 */
  /* 派生卡的尺寸不再自己拍：一律读 canvas-media-fit.js 的尺寸规范（window.__nodeSpec），
     否则同一张画布上「拖出来的派生卡」和「普通素材卡」又会长得不一样。 */

  function spotTaken(others, x, y, w, h) {
    return others.some(function (n) {
      var nx = Number(n.x || 0), ny = Number(n.y || 0);
      var nw = Number(n.w || 332), nh = Number(n.h || 244);
      return x < nx + nw + SPOT_GAP && nx < x + w + SPOT_GAP &&
        y < ny + nh + SPOT_GAP && ny < y + h + SPOT_GAP;
    });
  }

  /* 直接上游里的图片类节点；没有就说明宿主自己是一段内容链的根 */
  function upstreamImage(s, id) {
    var nodes = s.nodes || [];
    var hit = (s.connections || []).filter(function (c) { return c.to === id; })
      .map(function (c) {
        return nodes.find(function (n) { return n.id === c.from; }) || null;
      })
      .find(function (n) { return n && (n.type === 'image' || n.type === 'output'); });
    return hit || null;
  }

  /* 沿图片→图片连线向上找根（防环、限深 12），找不到上游就停在宿主 */
  function deriveRoot(s, live) {
    var cur = live, seen = {};
    for (var i = 0; cur && i < 12; i++) {
      if (seen[cur.id]) break;
      seen[cur.id] = 1;
      var up = upstreamImage(s, cur.id);
      if (!up) break;
      cur = up;
    }
    return cur || live;
  }

  /* 按图片像素比例换算卡片尺寸：列内等高，宽度随横竖版走，限幅防极端比例 */
  function cardSizeFor(pxW, pxH) {
    var spec = window.__nodeSpec;
    if (!spec) return { w: 332, h: 187 };          /* 规范层还没起来：给同宽的横版档 */
    var pw = Number(pxW) || 0, ph = Number(pxH) || 0;
    var ar = (pw > 0 && ph > 0) ? pw / ph : 0;      /* 不知道原图比例就按空占位档 */
    var box = spec.box(ar);
    return { w: box.w, h: box.h };
  }

  /* 2026-11-15：旧避让只会一路向下推，遇到模板排好的整列节点（x 相交）时把新
     派生卡顶到画布最底下（d95feb08 实测裁剪节点 y=1886）。与 layoutDerivedColumn
     同口径：本列向下试 SPOT_ROWS 行仍挤，就整列右移再从头试，不再无限下沉。
     最终位置仍由生成后的 placeDerived() 按排版模板统一收拢，这里只保证兜底不荒谬。 */
  var SPOT_ROWS = 8;

  function deriveSpot(s, live, w, h) {
    var root = deriveRoot(s, live) || live;
    var rx = Number(root.x || 0), ry = Number(root.y || 0);
    var colX = Math.round(rx + Number(root.w || 332) + DERIVE_GAP_X);
    /* 同列兄弟（x 与列对齐）的最大下缘；用户手动拖走的不再算同列 */
    var bottom = ry;
    (s.nodes || []).forEach(function (n) {
      if (!n || n.id === live.id) return;
      var nx = Number(n.x || 0);
      if (Math.abs(nx - colX) < 40) {
        bottom = Math.max(bottom, Number(n.y || 0) + Number(n.h || 0));
      }
    });
    var y = Math.round(bottom > ry ? bottom + SPOT_GAP : ry);
    var others = (s.nodes || []).filter(function (n) { return n.id !== live.id; });
    var x = colX, row = 0, cols = 0;
    while (spotTaken(others, x, y, w, h) && cols < Math.ceil(SPOT_TRIES / SPOT_ROWS)) {
      row++;
      if (row >= SPOT_ROWS) { row = 0; cols++; x += w + DERIVE_GAP_X; y = ry; }
      else y += h + SPOT_GAP;
    }
    return { x: Math.round(x + w / 2), y: Math.round(y + h / 2) };
  }

  /* 一张图派生出的全部图片节点（沿连线向下收集，含链式；防环） */
  function descendantsOf(s, root) {
    var kids = {};
    (s.connections || []).forEach(function (c) {
      (kids[c.from] = kids[c.from] || []).push(c.to);
    });
    var out = [], seen = {}, stack = [root.id];
    var nodes = s.nodes || [];
    while (stack.length) {
      var id = stack.pop();
      (kids[id] || []).forEach(function (kid) {
        if (seen[kid]) return;
        seen[kid] = 1;
        var n = nodes.find(function (x) { return x.id === kid; });
        if (n && (n.type === 'image' || n.type === 'output')) {
          out.push(n);
          stack.push(kid);
        }
      });
    }
    return out;
  }

  /* 整理派生（2026-11-12 用户口径「几个排版都全乱了」）：存量画布上的派生节点是
     旧落点拖出来的，歪斜叠压不会自己变整齐。把一张图派生出的全部节点重排成
     根右侧整齐一列——保持上下相对顺序、左缘对齐、间距一致；整列先横向找到
     一块不压无关节点的空地再落，用户手动拖过的卡片尺寸仍然保留。
     入口在顶栏「排版模板」面板（canvas-layout-tidy.js 注入），不放图片菜单。 */
  function layoutDerivedColumn(s, root, rows) {
    if (!rows || !rows.length) return [];
    var sorted = rows.slice().sort(function (a, c) {
      return (Number(a.y) || 0) - (Number(c.y) || 0) ||
        String(a.id).localeCompare(String(c.id));
    });
    var frames = sorted.map(function (r) {
      var cw = Number(r.cardW) > 0 ? Number(r.cardW) : Number(r.w) || 332;
      var ch = Number(r.cardH) > 0 ? Number(r.cardH) : (Number(r.h) || 244) - 24;
      cw = Math.max(160, Math.min(900, Math.round(cw)));
      ch = Math.max(100, Math.min(900, Math.round(ch)));
      return { node: r, w: cw, h: ch + 24 };
    });
    var colW = Math.max.apply(null, frames.map(function (f) { return f.w; }));
    var colH = frames.reduce(function (acc, f) { return acc + f.h + SPOT_GAP; }, 0) - SPOT_GAP;
    var rootY = Math.round(Number(root.y || 0));
    var x0 = Math.round(Number(root.x || 0) + Number(root.w || 332) + DERIVE_GAP_X);
    var others = (s.nodes || []).filter(function (o) {
      return o.id !== root.id && !frames.some(function (f) { return f.node.id === o.id; });
    });
    for (var t = 0; t < 40; t++) {
      var clash = others.some(function (o) {
        var ox = Number(o.x || 0), oy = Number(o.y || 0);
        var ow = Number(o.w || 332), oh = Number(o.h || 244);
        return x0 < ox + ow + SPOT_GAP && ox < x0 + colW + SPOT_GAP &&
          rootY < oy + oh + SPOT_GAP && oy < rootY + colH + SPOT_GAP;
      });
      if (!clash) break;
      x0 += colW + DERIVE_GAP_X;
    }
    var y = rootY;
    frames.forEach(function (f) {
      f.node.x = x0;
      f.node.y = y;
      f.node.w = f.w;
      f.node.h = f.h;
      f.node.cardW = f.w;
      f.node.cardH = f.h - 24;
      y += f.h + SPOT_GAP;
    });
    return frames.map(function (f) { return f.node; });
  }

  function renderTouched(s, touched) {
    var b = ab();
    if (!b) return;
    touched.forEach(function (n) {
      try { b.renderNodeLocal(n.id); } catch (e) { }
    });
    if (window.__h3 && window.__h3.renderWires) {
      try { window.__h3.renderWires(); } catch (e) { }
    }
    try { window.__h3.scheduleSave && window.__h3.scheduleSave(); } catch (e) { }
  }

  function tidyDerived(ref, opts) {
    var quiet = !!(opts && opts.silent);
    var s = state(), n = nodeOf(ref);
    if (!s || !n) { if (!quiet) toast('画布还没准备好，稍后再试', true); return null; }
    var root = deriveRoot(s, n) || n;
    var touched = layoutDerivedColumn(s, root, descendantsOf(s, root));
    if (!touched.length) { if (!quiet) toast('这张图还没有派生节点'); return null; }
    renderTouched(s, touched);
    if (!quiet) toast('已整理 ' + touched.length + ' 个派生节点');
    return touched;
  }

  /* 全画布自动整理：排版模板面板的「整理派生排列」。找出每条派生链的根
     （无上游图片的图片节点），逐根把它的派生排成右侧整齐一列；
     先落位的列会被后处理的列自动避让，源图与无关节点一律不动。 */
  function tidyAllDerived(opts) {
    var quiet = !!(opts && opts.silent);
    var s = state();
    if (!s) { if (!quiet) toast('画布还没准备好，稍后再试', true); return null; }
    var roots = (s.nodes || []).filter(function (n) {
      return (n.type === 'image' || n.type === 'output') && !upstreamImage(s, n.id);
    });
    var touched = [];
    roots.forEach(function (root) {
      touched = touched.concat(
        layoutDerivedColumn(s, root, descendantsOf(s, root)));
    });
    if (!touched.length) { if (!quiet) toast('没有需要整理的派生节点'); return null; }
    renderTouched(s, touched);
    if (!quiet) toast('已整理 ' + touched.length + ' 个派生节点');
    return touched;
  }

  /* 新节点：按真实图片比例算卡片尺寸（同根派生等高、左缘对齐根右侧一列），
     布局尺寸写回节点，渲染不再跳；连线走 __ab.commit（它负责局部重画 + 存盘）

     `opts.pending`：占位节点。file.url 可以是空的，卡片先显示「待生成视频」，
     真正的进度由 canvas-gen-preview.js 那层盖上去（__cgp.watch）。插帧这种要等
     GPU 的操作必须这样：先让节点出现在画布上，用户才看得到「它在跑」。 */
  function derive(host, file, label, px, opts) {
    var b = ab(), h = h3(), s = state();
    var live = nodeOf(host);
    if (!b || !s || !live || !file) { toast('画布还没准备好，稍后再试', true); return null; }
    if (!file.url && !(opts && opts.pending)) { toast('画布还没准备好，稍后再试', true); return null; }
    var size = cardSizeFor(px && px.w, px && px.h);
    var frameH = size.h + 24;   /* 整框含标题栏（基线 n.h = cardH + 24） */
    var at = deriveSpot(s, live, size.w, frameH);
    var node = b.addAssetNode(s, {
      url: file.url || '', kind: file.kind || 'image', name: label
    }, at);
    if (node) {
      /* addAssetNode 按 332×244 的中心换算左上角；这里按真实整框尺寸校正占位 */
      node.cardW = size.w;
      node.cardH = size.h;
      node.w = size.w;
      node.h = frameH;
      node.x = Math.round(at.x - size.w / 2);
      node.y = Math.round(at.y - frameH / 2);
      if (node.images && node.images[0]) {
        node.images[0].name = label;
        node.images[0].ts = Date.now();
      }
      node.name = label;
      /* 占位标记：告诉刷新后的页面「这个节点还在跑」，resumePending 靠它续上轮询 */
      if (opts && opts.pending) {
        node.pending = { label: label, t0: Date.now() };
      }
    }
    b.commit(s, node, live.id);
    /* 2026-11-15 用户口径「裁剪的没有按照之前排版的模板来，搞到最底下了，
       需要遵循一样的规范」：裁剪 / 旋转 / 翻转 / 截帧 / 放大生成的新派生节点，
       一律按画布当前排版模板的同一套动作（模板 → 分类收紧 → 派生整理）归位；
       自由画布至少把本条派生链收拢成整齐一列。落点不再由 deriveSpot 定终局。 */
    if (node && window.__ltidy && window.__ltidy.placeDerived) {
      try { window.__ltidy.placeDerived(node.id); } catch (e) { }
    }
    if (node && h && h.focusNode) { try { h.focusNode(node.id); } catch (e) { } }
    toast(node && node.pending
      ? '已新建节点：' + label + '，等 GPU 出片'
      : '已生成新节点：' + label);
    return node;
  }

  /* ------------------------------ 图片处理 ------------------------------ */
  function loadImage(url) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () { resolve(img); };
      img.onerror = function () { reject(new Error('图片加载失败（路径失效或跨域）')); };
      img.src = url;
    });
  }

  function canvasToBlob(canvas) {
    return new Promise(function (resolve, reject) {
      canvas.toBlob(function (blob) {
        if (blob) resolve(blob);
        else reject(new Error('图片导出失败'));
      }, 'image/png');
    });
  }

  /* 旋转 / 翻转 /（可选）裁剪：一次性画到新 canvas，输出 PNG（不想为一次翻转引入服务端往返）。
     回传烘焙后的像素宽高，派生卡按它换算占位尺寸。
     ops.rect = { x, y, w, h }（原图像素坐标）时先裁后转：裁剪工坊与 agent 的
     media.crop 共用这一个烘焙入口，坐标换算只留一份。 */
  function bakeImage(url, ops) {
    ops = ops || {};
    return loadImage(url).then(function (img) {
      var iw = img.naturalWidth, ih = img.naturalHeight;
      var rect = ops.rect;
      var sx = 0, sy = 0, sw = iw, sh = ih;
      if (rect && Number(rect.w) > 0 && Number(rect.h) > 0) {
        /* 与 canvas-image-crop.cropRect 同口径：夹到原图内，宽高至少 1px */
        sx = Math.max(0, Math.min(Math.round(Number(rect.x) || 0), iw - 1));
        sy = Math.max(0, Math.min(Math.round(Number(rect.y) || 0), ih - 1));
        sw = Math.max(1, Math.min(Math.round(Number(rect.w)), iw - sx));
        sh = Math.max(1, Math.min(Math.round(Number(rect.h)), ih - sy));
      }
      var rot = ((Number(ops.rot) || 0) % 360 + 360) % 360;
      var swap = rot === 90 || rot === 270;
      var canvas = document.createElement('canvas');
      canvas.width = swap ? sh : sw;
      canvas.height = swap ? sw : sh;
      var ctx = canvas.getContext('2d');
      ctx.save();
      ctx.translate(canvas.width / 2, canvas.height / 2);
      ctx.rotate(rot * Math.PI / 180);
      var fx = ops.flipH ? -1 : 1, fy = ops.flipV ? -1 : 1;
      ctx.scale(fx, fy);
      ctx.drawImage(img, sx, sy, sw, sh, -sw / 2, -sh / 2, sw, sh);
      ctx.restore();
      return canvasToBlob(canvas).then(function (blob) {
        return { blob: blob, w: canvas.width, h: canvas.height };
      });
    });
  }

  var IMAGE_OPS = {
    'rot-l': { label: '向左旋转 90°', ops: { rot: -90 } },
    'rot-r': { label: '向右旋转 90°', ops: { rot: 90 } },
    'flip-h': { label: '水平翻转', ops: { flipH: true } },
    'flip-v': { label: '垂直翻转', ops: { flipV: true } }
  };

  function runImageOp(ref, op) {
    var n = nodeOf(ref);
    var spec = IMAGE_OPS[op];
    var url = finalUrl(n);
    if (!n || !spec) return Promise.resolve(null);
    if (!url) { toast('这个节点还没有图片', true); return Promise.resolve(null); }
    toast('正在处理图片…');
    /* 尺寸要跨 then 传下去：原来第二个 then 里直接读 `out`，那是上一个闭包的局部变量，
       运行时必抛 ReferenceError（被 catch 吞成「处理失败：out is not defined」），
       四个旋转/翻转动作在真实画布上一直是坏的 —— 探针桩掉了 __mt，才没暴露。 */
    var box = null;
    return bakeImage(url, spec.ops).then(function (out) {
      box = out;
      return uploadBlob(out.blob, 'edit-' + Date.now() + '.png');
    }).then(function (file) {
      return derive(n, file, spec.label, { w: box.w, h: box.h });
    }).catch(function (err) {
      toast('处理失败：' + (err && err.message ? err.message : err), true);
      return null;
    });
  }

  /* headless 裁剪（agent 通道）：rect 是原图像素坐标，烘焙与坐标换算都在
     bakeImage 一处；产物与菜单裁剪完全同形（新派生节点 + 连线，原图不动）。 */
  function runCropOp(ref, rect) {
    var n = nodeOf(ref);
    var url = finalUrl(n);
    if (!n || !url) { toast('这个节点还没有图片', true); return Promise.resolve(null); }
    if (!rect || !(Number(rect.w) > 0 && Number(rect.h) > 0)) {
      throw new Error('rect 必填，且 w / h 必须大于 0（原图像素坐标）');
    }
    toast('正在裁剪…');
    var box = null;
    return bakeImage(url, { rect: rect }).then(function (out) {
      box = out;
      return uploadBlob(out.blob, 'crop-' + Date.now() + '.png');
    }).then(function (file) {
      var label = '裁剪 ' + box.w + '×' + box.h;
      return derive(n, file, label, { w: box.w, h: box.h });
    }).catch(function (err) {
      toast('裁剪失败：' + (err && err.message ? err.message : err), true);
      return null;
    });
  }

  /* ------------------------------ 视频截帧 ------------------------------ */
  function frameOnServer(url, at, seconds) {
    return jsonFetch('/api/media/frame', { url: url, at: at, seconds: seconds || 0 });
  }

  /* 首帧 / 尾帧：交给后端 ffmpeg（浏览器 seek 到 duration 常常是黑帧） */
  function quickFrame(ref, at) {
    return runFrameOp(ref, at);
  }

  /* headless 截帧（agent / 菜单同一条通道）：at = first | last | time。
     time 时 seconds 必填（原片时间轴上的秒数）；产物一律新派生节点 + 连线。 */
  function runFrameOp(ref, at, seconds) {
    var n = nodeOf(ref);
    var url = finalUrl(n);
    var mode = (at === 'last' || at === 'time') ? at : 'first';
    if (!n || !url) { toast('这个节点还没有视频', true); return Promise.resolve(null); }
    if (mode === 'time' && !(Number(seconds) >= 0)) {
      throw new Error('at="time" 时必须给 seconds（原片时间轴上的秒数）');
    }
    toast(mode === 'last' ? '正在截取尾帧…' : '正在截取首帧…');
    return frameOnServer(url, mode, Number(seconds) || 0).then(function (file) {
      var label = mode === 'last' ? '尾帧' : mode === 'time'
        ? '截帧 ' + (Math.round(Number(seconds) * 100) / 100) + 's' : '首帧';
      return derive(n, file, label,
        file && file.w && file.h ? { w: file.w, h: file.h } : null);
    }).catch(function (err) {
      toast('截帧失败：' + (err && err.message ? err.message : err), true);
      return null;
    });
  }

  /* ------------------------------ 视频插帧（RIFE） ------------------------------
   * 帧率 ×2 / ×3：后端把三段固定图（LoadVideo → RIFE VFI → VideoCombine）提交进
   * ComfyUI，产物仍走统一任务通道。这里只负责「轮询 + 建派生节点」，原片一个字节
   * 都不动（R2），也不复制后端任何组装逻辑。
   */
  function waitTask(taskId, onProgress) {
    var tries = 0;
    return new Promise(function (resolve, reject) {
      function tick() {
        fetch('/api/gen/tasks/' + encodeURIComponent(taskId))
          .then(function (r) { return r.json().catch(function () { return {}; }); })
          .then(function (data) {
            var status = String((data && data.status) || '');
            if (status === 'succeeded') { resolve(data.result || {}); return; }
            if (status === 'failed' || status === 'cancelled') {
              reject(new Error(data.error || (status === 'cancelled' ? '插帧已取消' : '插帧失败')));
              return;
            }
            if (typeof onProgress === 'function') { try { onProgress(data); } catch (e) { } }
            if (++tries > 3600) { reject(new Error('插帧超时')); return; }
            setTimeout(tick, 1000);
          })
          .catch(function (err) {
            /* 服务抖一下不算失败（跟基线 waitTask 一个口径），连续太多次才放弃 */
            if (++tries > 3600) { reject(err); return; }
            setTimeout(tick, 1500);
          });
      }
      tick();
    });
  }

  /* 占位节点拿到源视频宽高后校正卡片尺寸（提交响应里带着，探不到就是 0） */
  function resizeDerived(n, w, h) {
    if (!n || !(Number(w) > 0 && Number(h) > 0)) return;
    var box = cardSizeFor(w, h);
    n.cardW = box.w;
    n.cardH = box.h;
    n.w = box.w;
    n.h = box.h + 24;
    var b = ab();
    if (b && b.renderNodeLocal) { try { b.renderNodeLocal(n.id); } catch (e) { } }
  }

  /* 产物落地：把占位节点换成真视频。不新建第二个节点——用户看到的就是他刚才
     点出来那个，进度和结果长在同一张卡上。 */
  function commitDerived(n, url, label) {
    var s = state(), b = ab(), h = h3();
    if (!s || !n) return;
    n.images = n.images || [];
    if (!n.images[0]) n.images[0] = { kind: 'video', name: label };
    n.images[0].url = url;
    n.images[0].kind = 'video';
    n.images[0].name = label;
    n.images[0].ts = Date.now();
    delete n.pending;
    var cgp = window.__cgp;
    if (cgp && cgp.done) { try { cgp.done(n.id); } catch (e) { } }
    if (b && b.refreshOne) { try { b.refreshOne(n.id); } catch (e) { } }
    /* refreshOne 只改已有 <video> 的 src；占位卡里没有播放器，就只能整页重画一次 */
    var el = document.getElementById('n_' + n.id);
    var v = el && el.querySelector('.h3-media video');
    if ((!v || !v.getAttribute('src')) && h && h.render) { try { h.render(); } catch (e) { } }
    if (h && h.scheduleSave) { try { h.scheduleSave(); } catch (e) { } }
    if (h && h.focusNode) { try { h.focusNode(n.id); } catch (e) { } }
    toast('已生成新节点：' + label);
  }

  /* 失败就把占位节点撤掉：留一个空壳在画布上只会让人以为还有戏 */
  function dropDerived(n) {
    var s = state(), h = h3();
    if (!s || !n) return;
    var cgp = window.__cgp;
    if (cgp && cgp.fail) { try { cgp.fail(n.id); } catch (e) { } }
    s.nodes = (s.nodes || []).filter(function (x) { return x.id !== n.id; });
    s.connections = (s.connections || []).filter(function (c) {
      return c.from !== n.id && c.to !== n.id;
    });
    if (s.selId === n.id) s.selId = '';
    if (h && h.render) { try { h.render(); } catch (e) { } }
    if (h && h.scheduleSave) { try { h.scheduleSave(); } catch (e) { } }
  }

  /* 一个占位节点正在跟着一个任务跑：进度铺在它自己身上，成功后回写产物。
     tracking 是内存里的去重表（不写进节点数据，免得跟着存盘）。 */
  var tracking = Object.create(null);

  function trackPending(n, taskId, label) {
    if (!n || !taskId || tracking[n.id]) return;
    tracking[n.id] = label || n.pending && n.pending.label || '插帧';
    var cgp = window.__cgp;
    if (cgp && cgp.watch) { try { cgp.watch(n.id, tracking[n.id]); } catch (e) { } }
    waitTask(taskId).then(function (result) {
      var out = (result && result.videos && result.videos[0]) || '';
      if (!out) throw new Error('插帧没有返回视频');
      commitDerived(n, out, tracking[n.id]);
    }).catch(function (err) {
      dropDerived(n);
      toast(tracking[n.id] + ' 失败：' + (err && err.message ? err.message : err), true);
    }).then(function () {
      delete tracking[n.id];
    });
  }

  /* 刷新后把还在跑的占位节点接回来：任务号写在 node.pending.taskId 里，
     半小时以内还算有效（再久的话 ComfyUI 那边早就没了，直接清标记）。 */
  function resumePending() {
    var s = state();
    if (!s) return;
    (s.nodes || []).slice().forEach(function (n) {
      var p = n.pending;
      if (!p || !p.taskId) return;
      if (Date.now() - Number(p.t0 || 0) > 30 * 60 * 1000) { delete n.pending; return; }
      trackPending(n, p.taskId, p.label);
    });
  }

  function interpolate(ref, multiplier) {
    var n = nodeOf(ref);
    var url = finalUrl(n);
    if (!n || !url) { toast('这个节点还没有视频', true); return Promise.resolve(null); }
    var mult = Number(multiplier) === 3 ? 3 : 2;
    var label = '插帧 ×' + mult;
    /* 先占坑：节点立刻出现在画布上（原节点不动），进度也长在它身上 */
    var ph = derive(n, { url: '', kind: 'video' }, label, null, { pending: true });
    if (!ph) return Promise.resolve(null);
    var cgp = window.__cgp;
    if (cgp && cgp.watch) { try { cgp.watch(ph.id, label); } catch (e) { } }
    return jsonFetch('/api/canvas/tools/interpolate', {
      video: url,
      multiplier: mult,
      snapshot: { node_id: ph.id }
    }).then(function (info) {
      if (!info || !info.task_id) throw new Error('插帧任务没起来');
      ph.pending = { label: label, taskId: info.task_id, t0: Date.now() };
      resizeDerived(ph, info.width, info.height);
      if (info.silent_added) toast('这个视频没有音轨，已补一条静音轨再插帧');
      else if (info.guessed_fps) toast('没探到源帧率，按 24fps 算输出帧率');
      trackPending(ph, info.task_id, label);
      return ph;
    }).catch(function (err) {
      dropDerived(ph);
      toast('插帧失败：' + (err && err.message ? err.message : err), true);
      return null;
    });
  }

  /* ------------------------------- 工具菜单 ------------------------------- */
  var IMAGE_ITEMS = [
    { k: 'crop', label: '裁剪图片…', tip: '拖框选区域，可锁 1:1 / 16:9 / 9:16 等比例' },
    { sep: true },
    { k: 'rot-l', label: '向左旋转 90°', tip: '生成一个新节点，原图不动' },
    { k: 'rot-r', label: '向右旋转 90°' },
    { k: 'flip-h', label: '水平翻转' },
    { k: 'flip-v', label: '垂直翻转' }
  ];
  var VIDEO_ITEMS = [
    { k: 'frame', label: '截帧工作室…', tip: '时间轴选帧、逐帧步进，可连续截多张' },
    { sep: true },
    { k: 'first', label: '截取首帧', tip: '后端 ffmpeg 抽第一帧（新节点 + 连线）' },
    { k: 'last', label: '截取尾帧', tip: '尾帧会往回收几帧，避开末帧不可解码' },
    { sep: true },
    { k: 'interp2', label: '插帧 ×2（帧率翻倍）', tip: 'RIFE 插帧，音轨原样保留；生成一个新节点，原片不动' },
    { k: 'interp3', label: '插帧 ×3', tip: '帧率变成原来的 3 倍（源 24fps → 72fps）' }
  ];

  function closeMenu() {
    if (!menu) return;
    menu.remove();
    menu = null;
    document.removeEventListener('pointerdown', onDocDown, true);
    document.removeEventListener('keydown', onDocEsc, true);
  }

  function onDocDown(e) {
    if (menu && !menu.contains(e.target)) closeMenu();
  }

  function onDocEsc(e) {
    if (e.key === 'Escape' && menu) { e.stopPropagation(); closeMenu(); }
  }

  function placeMenu(anchor) {
    var r = anchor.getBoundingClientRect();
    var w = menu.offsetWidth, h = menu.offsetHeight;
    var left = Math.min(Math.max(8, r.left), Math.max(8, innerWidth - w - 8));
    var top = (r.bottom + 6 + h > innerHeight) ? Math.max(8, r.top - h - 6) : r.bottom + 6;
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
  }

  function pick(n, item) {
    closeMenu();
    if (item.k === 'crop') {
      if (window.__icrop) window.__icrop.open(n);
      else toast('裁剪组件还没加载，刷新后再试', true);
    } else if (item.k === 'frame') {
      if (window.__fv) window.__fv.open(n);
      else toast('截帧组件还没加载，刷新后再试', true);
    } else if (item.k === 'first' || item.k === 'last') {
      quickFrame(n, item.k);
    } else if (item.k === 'interp2' || item.k === 'interp3') {
      interpolate(n, item.k === 'interp3' ? 3 : 2);
    } else {
      runImageOp(n, item.k);
    }
  }

  function openMenu(anchor, ref) {
    var n = nodeOf(ref);
    var kind = kindOf(n);
    if (!n || !kind) return;
    if (!finalUrl(n)) { toast('这个节点还没有可处理的' + (kind === 'video' ? '视频' : '图片'), true); return; }
    closeMenu();
    var items = kind === 'video' ? VIDEO_ITEMS : IMAGE_ITEMS;
    menu = document.createElement('div');
    menu.className = 'mt-menu';
    menu.innerHTML = '<div class="mt-menu-head">' + (kind === 'video' ? '视频工具' : '图片工具') + '</div>';
    items.forEach(function (item) {
      if (item.sep) {
        var sep = document.createElement('div');
        sep.className = 'mt-menu-sep';
        menu.appendChild(sep);
        return;
      }
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'mt-menu-item';
      btn.textContent = item.label;
      if (item.tip) btn.title = item.tip;
      btn.addEventListener('click', function () { pick(n, item); });
      menu.appendChild(btn);
    });
    document.body.appendChild(menu);
    placeMenu(anchor);
    setTimeout(function () {
      document.addEventListener('pointerdown', onDocDown, true);
      document.addEventListener('keydown', onDocEsc, true);
    }, 0);
  }

  /* 画布 state 是异步灌进来的（__h3 先有、nodes 后到）：轮询到有节点再续跑占位任务 */
  function bootResume() {
    var tries = 0;
    (function tick() {
      var s = state();
      if (s && (s.nodes || []).length) { resumePending(); return; }
      if (++tries < 40) setTimeout(tick, 300);
    })();
  }

  function boot() {
    if (window.__mt) return;
    injectCss();
    window.__mt = {
      openMenu: openMenu,
      crop: function (ref) { var n = nodeOf(ref); if (n && window.__icrop) window.__icrop.open(n); },
      frame: function (ref) { var n = nodeOf(ref); if (n && window.__fv) window.__fv.open(n); },
      runImageOp: runImageOp,
      /* headless 入口（agent / 实时桥）：与菜单同一套 derive / upload / bake，
         产物形状完全一致——不要在这里另写一份「AI 版裁剪」。 */
      runCropOp: runCropOp,
      runFrameOp: runFrameOp,
      quickFrame: quickFrame,
      frameOnServer: frameOnServer,
      interpolate: interpolate,
      waitTask: waitTask,
      derive: derive,
      commitDerived: commitDerived,
      dropDerived: dropDerived,
      resumePending: resumePending,
      deriveSpot: deriveSpot,
      deriveRoot: deriveRoot,
      cardSizeFor: cardSizeFor,
      tidyDerived: tidyDerived,
      tidyAllDerived: tidyAllDerived,
      descendantsOf: descendantsOf,
      bakeImage: bakeImage,
      uploadBlob: uploadBlob,
      loadImage: loadImage,
      canvasToBlob: canvasToBlob,
      toast: toast,
      nodeOf: nodeOf,
      finalUrl: finalUrl,
      kindOf: kindOf
    };
    bootResume();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
