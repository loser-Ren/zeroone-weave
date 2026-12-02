/* canvas-img-compare.js —— 选中两张同类媒体 → 滑动对比（擦除式）：图片 + 视频
 *
 * 背景（2026-11-21，用户：「选中两个图片后，支持对比，对比支持滑动显示，方便看出是否有移动」）：
 *   生成链上相邻两步（原图 → 编辑后一张 / 疑似平移过的一对帧）想肉眼确认
 *   「动没动、动了多少」，现在只能分别点开灯箱来回切。这里补一个擦除式对比：
 *   两张图叠在同一舞台，拖中间的分割线，左边是 A、右边露出 B，位移一眼可见。
 *   2026-11-22（用户：「视频和图片都要支持」）：同一套舞台再接一层视频 —— 两路
 *   <video> 各占一层，同样用 clip-path 擦除；区别是要「同一时刻」才比得出东西，
 *   所以加了一路时钟：主时钟固定是画布上左边那个（交换左右不换时钟），另一路
 *   每帧校准（漂移 > 0.12s 才 seek，否则每次都 seek 会卡）。两路都 loop，短的
 *   那路按自己的时长取模对齐，时长不一致也不会各播各的。
 *
 * 入口（2026-11-22 定稿，用户：「对比是选中了两个节点或素材才出现，然后自动生成，
 *   视频还可以同步播放」）：
 *   ① 选中恰好 2 个「带最终媒体」的同类节点 → **直接生成对比**（msel:change 里自动
 *      open，不用再点一次）。画布上左边那个当主时钟，视频两路同步开播；
 *   ② 关掉之后，选中框下方留一个「滑动对比」胶囊，点它叫回来；右键这两个节点之一
 *      也有一条同样的入口。**只选一个不出现** —— 对比的前提就是「有两个东西可比」。
 *      菜单侧在 canvas-img-context.js，实现仍在这一份（对外 compare/pairOf/mediaOf）。
 *
 * 自动弹的三条刹车（不然会显得关不掉）：
 *   · 用户按 Esc 关掉的那一对，只要还选着就不再自动弹（dismissedKey）；
 *   · 选中集换了（哪怕又换回同一对）才重新允许；
 *   · #panel（全屏预览）开着时不抢屏。
 * 2026-11-24 追加第四条：Ctrl/⌘ 多选手势（msel:change 的 detail.multi）延迟 900ms 再弹，
 * 且任一 mousedown / 选中集再变就撤销。否则 Ctrl+点第二张图立刻被全屏浮层盖住，
 * 第三张点不到——用户看到的就是「Ctrl 多选没了」。停手看两图时仍会自动弹，
 * 保留 11-22 定的「选中两个同类就生成对比」。
 *
 * 与基线 / 其它补丁的分工（关键）：
 *   · 媒体口径走 __ab.nodeFinalUrl（素材池最新一版 / 生成节点的成片），素材卡与
 *     生成节点统一；拿不到再退回基线 finalImageUrl。音频不参与对比。
 *   · 只有同类才比：图片比图片、视频比视频。图片和视频混比没有意义（一个动一个不
 *     动、时长也没有），pairOf 直接回 null，调用方据此提示。
 *   · 选中集只读 window.__msel.selection()（msel:change 触发刷新），基线单选字段不碰；
 *   · 浮层自建 .cmp-mask 挂 body —— 不借上游 #lightbox（一开 dock 就被 hostOf 藏掉，
 *     见 canvas-node-dock.js 的自建预览先例）；
 *   · 按钮属性一律 data-c：分组浮条 onClick 在捕获阶段拦 [data-a]，同名会被它吃掉；
 *   · 分割线拖动走 Pointer Events，监听挂在 document 上（不 setPointerCapture 到
 *     document：currentTarget 会变成 document、拿不到元素；直接全局 move/up 就够），
 *     不与画布拖拽 / 框选争事件（msel / groups 的 document 捕获 onDown 对 board
 *     子树外的 target 一律早退）；
 *   · 键盘：Esc 只关浮层（msel 的 Esc 是清空选中，这里在 window 捕获阶段先吃掉），
 *     ←/→ 微调分割线，A / B 整幅对照，S 交换左右；视频另有空格播放/暂停、
 *     , / . 逐帧退进（同帧比对用）。
 *
 * 约束（AGENTS.md R3 / R10）：h3-canvas.js / css 一行不改；原生 ES，无构建链、无 CDN。
 * 样式在 canvas-img-compare.css（运行时注入，带版本查询串）。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.24.1';

  var bar = null;            /* 入口胶囊（选中框下方） */
  var mask = null;           /* 对比浮层（全屏） */
  var els = null;            /* 浮层内部引用 */
  var cur = null;            /* 当前对比对 [{id,url,name,kind,w,h}]，按画布 x 从左到右 */
  var swapped = false;       /* true = B 在左、A 在右 */
  var pct = 50;              /* 分割线位置 1-99（左边露 A 的比例） */
  var dragging = false;
  var clock = 0;             /* 视频同步用的 rAF 句柄 */
  var pendingPlay = false;   /* 打开时就要求同步播放，等两路视频都拿到元数据再起播 */
  var selKey = '';           /* 上一次见到的选中集（两个 id 拼串），用来识别「换了一对」 */
  var dismissedKey = '';     /* 用户 Esc 关掉的那一对：还选着它就不再自动弹 */
  var autoTimer = 0;         /* 多选手势的延迟自动开：后续点选/拖拽会撤销它 */
  var ctrlHeld = false;      /* Ctrl/⌘ 还按着：浮层点穿，别吞掉后续多选点击 */

  /* ------------------------------- 基础工具 ------------------------------- */
  function st() {
    var h = window.__h3;
    if (!h || !h.state) return null;
    return typeof h.state === 'function' ? h.state() : h.state;
  }
  function nodeById(id) {
    var s = st();
    var list = (s && s.nodes) || [];
    for (var i = 0; i < list.length; i += 1) if (list[i] && list[i].id === id) return list[i];
    return null;
  }
  function nodeEl(id) { return document.getElementById('n_' + id); }
  function clamp(v, a, b) { return Math.min(b, Math.max(a, v)); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function toast(msg, isErr) {
    var h = window.__h3;
    if (h && typeof h.toast === 'function') h.toast(msg, !!isErr);
  }
  function kindByUrl(u) {
    u = String(u || '').split('?')[0].toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
    if (/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(u)) return 'audio';
    return 'image';
  }

  /* 节点的「当前最终媒体」：素材卡与生成节点统一走资产桥 nodeFinalUrl
     （素材池最新一版 / 生成节点的成片），拿不到再退回基线 finalImageUrl。
     音频不参与对比，直接回 null；既没图也没视频也回 null。 */
  function mediaOf(n) {
    if (!n) return null;
    var u = '';
    try {
      var ab = window.__ab;
      if (ab && typeof ab.nodeFinalUrl === 'function') u = ab.nodeFinalUrl(n) || '';
    } catch (e) { u = ''; }
    if (!u) {
      try {
        var h = window.__h3;
        u = (h && typeof h.finalImageUrl === 'function') ? (h.finalImageUrl(n) || '') : '';
      } catch (e) { u = ''; }
    }
    if (!u) u = String(n.finalUrl || (Array.isArray(n.images) && n.images[0] && n.images[0].url) || '');
    if (!u) return null;
    var k = kindByUrl(u);
    if (k !== 'image' && k !== 'video') return null;
    return { url: u, kind: k };
  }

  /* 只要图片的旧口径：图片右键菜单的候选列表还按它筛（视频不进图片对比） */
  function imageUrlOf(n) {
    var m = mediaOf(n);
    return (m && m.kind === 'image') ? m.url : '';
  }
  function videoUrlOf(n) {
    var m = mediaOf(n);
    return (m && m.kind === 'video') ? m.url : '';
  }
  function nameOf(n) {
    return String(n.title || n.name || n.id || '节点');
  }

  /* 两个指定 id → [{id,url,name,x,kind}]（左=A 右=B）。
     要求两个都有媒体、且**同类**：图片比图片、视频比视频。混比回 null。
     右键菜单的「滑动对比」走这里：它不要求这两个节点在选中集里。 */
  function pairOf(ida, idb) {
    if (!ida || !idb || ida === idb) return null;
    var a = nodeById(ida), b = nodeById(idb);
    if (!a || !b) return null;
    var ma = mediaOf(a), mb = mediaOf(b);
    if (!ma || !mb || ma.kind !== mb.kind) return null;
    var pair = [
      { id: a.id, url: ma.url, name: nameOf(a), x: Number(a.x) || 0, kind: ma.kind },
      { id: b.id, url: mb.url, name: nameOf(b), x: Number(b.x) || 0, kind: mb.kind }
    ];
    pair.sort(function (p, q) { return (p.x - q.x) || (p.id < q.id ? -1 : 1); });
    return pair;
  }

  /* 恰好 2 个选中节点都是同类媒体 → 同款结构（左=A 右=B），否则 null */
  function mediaPair() {
    if (!window.__msel || typeof window.__msel.selection !== 'function') return null;
    var ids = window.__msel.selection();
    if (!ids || ids.length !== 2) return null;
    return pairOf(ids[0], ids[1]);
  }

  /* 一对节点的稳定标识：交换左右、先后点选都不改变它 */
  function keyOf(pairs) {
    if (!pairs || pairs.length !== 2) return '';
    return [String(pairs[0].id), String(pairs[1].id)].sort().join('|');
  }

  function cancelAuto() {
    if (!autoTimer) return;
    clearTimeout(autoTimer);
    autoTimer = 0;
  }

  /* Ctrl/⌘ 没松手时浮层只做背景：用户还在 Ctrl+点选 / 框选，
     点击必须穿过遮罩落到画布节点上（否则第 3 次点选就没了）。 */
  function setPassthrough(on) {
    if (!mask || !mask.classList) return;
    mask.classList.toggle('cmp-passthrough', !!on);
  }

  /* 选中两个同类媒体就直接生成对比，不用再点一次胶囊。
     用户按 Esc 关掉后，只要还选着这一对就不再自动弹（否则每动一下画布
     又被弹回来，等于关不掉）；换过一对（选中集变了）才重新允许。 */
  function autoOpen(pair, key) {
    if (!pair || !key || key === dismissedKey) return;
    if (isOpen()) return;
    var panel = document.getElementById('panel');
    if (panel && !panel.hidden) return;      /* 全屏预览开着时不抢屏 */
    open(pair);
  }

  /* 两个选中节点的屏幕包围盒（与 canvas-groups.js selRect 同款） */
  function selRect() {
    if (!window.__msel || typeof window.__msel.selection !== 'function') return null;
    var left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity, any = false;
    window.__msel.selection().forEach(function (id) {
      var el = nodeEl(id);
      if (!el) return;
      var r = el.getBoundingClientRect();
      if (!r.width || !r.height) return;
      any = true;
      left = Math.min(left, r.left); top = Math.min(top, r.top);
      right = Math.max(right, r.right); bottom = Math.max(bottom, r.bottom);
    });
    return any ? { left: left, top: top, right: right, bottom: bottom } : null;
  }

  /* ------------------------------- 入口胶囊 ------------------------------- */
  function ensureBar() {
    if (bar && bar.isConnected) return bar;
    bar = document.createElement('div');
    bar.className = 'cmp-bar';
    bar.hidden = true;
    bar.innerHTML = '<button type="button" data-c="compare" title="滑动对比：两层媒体叠放，拖分割线擦除查看">'
      + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">'
      + '<rect x="3" y="4.5" width="18" height="15" rx="2.4"/>'
      + '<path d="M12 4.5v15"/><path d="M8.6 10.4 6.4 12l2.2 1.6"/><path d="M15.4 10.4 17.6 12l-2.2 1.6"/>'
      + '</svg><b>滑动对比</b></button>';
    document.body.appendChild(bar);
    return bar;
  }

  function paintBar() {
    var b = ensureBar();
    var pair = mediaPair();
    var panel = document.getElementById('panel');
    var busyOverlay = !!(panel && !panel.hidden);
    if (!pair || busyOverlay || isOpen()) {
      if (!b.hidden) b.hidden = true;
      return;
    }
    var btn = b.querySelector('[data-c="compare"]');
    if (btn) {
      btn.title = pair[0].kind === 'video'
        ? '滑动对比：两段视频叠放同步播放，拖分割线擦除查看差异'
        : '滑动对比：两张图叠放，拖分割线擦除查看';
    }
    var r = selRect();
    if (!r) {
      if (!b.hidden) b.hidden = true;
      return;
    }
    b.hidden = false;
    var bw = b.offsetWidth || 120;
    var left = clamp(r.left + (r.right - r.left) / 2 - bw / 2, 8, Math.max(8, innerWidth - bw - 8));
    var top = r.bottom + 10;
    if (top + 44 > innerHeight - 8) top = Math.max(64, r.top - 46);
    if (bar.style.left !== left + 'px') bar.style.left = left + 'px';
    if (bar.style.top !== top + 'px') bar.style.top = top + 'px';
  }

  /* ------------------------------- 对比浮层 ------------------------------- */
  function ensureMask() {
    if (mask && mask.isConnected) return mask;
    mask = document.createElement('div');
    mask.className = 'cmp-mask';
    mask.hidden = true;
    /* 四层媒体：图片两层 + 视频两层，按当前对比的 kind 只显示其中一对。
       都留在 DOM 里是为了交换左右 / 换一对再比时不用重建节点（重建会让正在
       播的那一路重新 load，位置回到 0）。 */
    mask.innerHTML = ''
      + '<div class="cmp-topbar">'
      + '<span class="cmp-title"></span>'
      + '<button type="button" class="cmp-play" data-c="play" title="播放 / 暂停（空格）">▶ 播放</button>'
      + '<span class="cmp-time"></span>'
      + '<span class="cmp-flex"></span>'
      + '<button type="button" class="cmp-swap" data-c="swap" title="交换左右（A ⇄ B）">交换左右</button>'
      + '<button type="button" class="cmp-close" data-c="close" title="关闭（Esc）">✕</button>'
      + '</div>'
      + '<div class="cmp-stage">'
      + '<img class="cmp-media cmp-img cmp-imga" alt="" draggable="false">'
      + '<video class="cmp-media cmp-vida" preload="auto" playsinline></video>'
      + '<img class="cmp-media cmp-img cmp-imgb" alt="" draggable="false">'
      + '<video class="cmp-media cmp-vidb" preload="auto" playsinline muted></video>'
      + '<div class="cmp-line"><button type="button" class="cmp-handle" data-c="handle" title="左右拖动对比">⇔</button></div>'
      + '<span class="cmp-tag cmp-taga"></span>'
      + '<span class="cmp-tag cmp-tagb"></span>'
      + '</div>'
      + '<div class="cmp-hint"></div>';
    document.body.appendChild(mask);
    els = {
      stage: mask.querySelector('.cmp-stage'),
      imgA: mask.querySelector('.cmp-imga'),
      imgB: mask.querySelector('.cmp-imgb'),
      vidA: mask.querySelector('.cmp-vida'),
      vidB: mask.querySelector('.cmp-vidb'),
      line: mask.querySelector('.cmp-line'),
      tagA: mask.querySelector('.cmp-taga'),
      tagB: mask.querySelector('.cmp-tagb'),
      title: mask.querySelector('.cmp-title'),
      play: mask.querySelector('.cmp-play'),
      time: mask.querySelector('.cmp-time'),
      hint: mask.querySelector('.cmp-hint')
    };
    /* 视频播完自己回绕：两路都 loop，短的按自己时长取模对齐（见 syncTick） */
    [els.vidA, els.vidB].forEach(function (v) {
      v.loop = true;
      v.addEventListener('loadedmetadata', onVidMeta);
      v.addEventListener('timeupdate', paintTime);
      v.addEventListener('play', paintPlayBtn);
      v.addEventListener('pause', paintPlayBtn);
    });
    return mask;
  }

  function isOpen() { return !!(mask && !mask.hidden); }
  function isVideo() { return !!(cur && cur[0] && cur[0].kind === 'video'); }

  /* 舞台尺寸：以 A 的自然比例铺满视口的 86%×74%（允许放大，看位移更清楚） */
  function fitStage() {
    if (!cur || !els) return;
    var a = cur[swapped ? 1 : 0];
    var w = (a.w && a.h) ? a.w : (a.natW || 1024);
    var h = (a.w && a.h) ? a.h : (a.natH || 1024);
    if (!w || !h) return;
    var k = Math.min((innerWidth * 0.86) / w, (innerHeight * 0.72) / h);
    els.stage.style.width = Math.round(w * k) + 'px';
    els.stage.style.height = Math.round(h * k) + 'px';
  }

  /* ---------------------------- 视频：主时钟 / 同步 ----------------------------
     主时钟固定是 cur[0]（画布上左边那个）。交换左右只改显示层，不换时钟——
     换时钟就得把相位搬过去，两边时长不一致时搬不干净，交换瞬间会跳一下。
     slave 每帧对齐；漂移阈值 0.12s 是「看得出的错位」下限，比它小的不动，
     否则每帧 seek 会让解码器一直重来，反而卡。 */
  function masterVid() { return swapped ? els.vidB : els.vidA; }
  function slaveVid() { return swapped ? els.vidA : els.vidB; }
  function inRange(t, d) { return isFinite(t) && t >= 0 && (!d || t <= d); }

  function alignSlave(force) {
    if (!isOpen() || !isVideo() || !els) return;
    var m = masterVid(), s = slaveVid();
    if (!m || !s) return;
    var sd = s.duration || 0;
    if (!isFinite(sd) || sd <= 0) return;
    var want = m.currentTime % sd;          /* 短的那路按自己时长取模，不会各播各的 */
    if (force || Math.abs(s.currentTime - want) > 0.12) {
      if (inRange(want, sd)) { try { s.currentTime = want; } catch (e) { } }
    }
  }

  function syncTick() {
    clock = 0;
    if (!isOpen() || !isVideo() || !els) return;
    alignSlave(false);
    var m = masterVid();
    if (m && !m.paused && !m.ended) clock = requestAnimationFrame(syncTick);
  }

  function playing() {
    var m = isVideo() && els ? masterVid() : null;
    return !!(m && !m.paused && !m.ended);
  }
  function paintPlayBtn() {
    if (!els || !els.play) return;
    els.play.textContent = playing() ? '❚❚ 暂停' : '▶ 播放';
  }
  function playBoth() {
    if (!isVideo() || !els) return;
    var a = els.vidA, b = els.vidB;
    a.loop = b.loop = true;
    var p1 = a.play(), p2 = b.play();
    /* 带声音的自动播放被浏览器拦下时（无用户手势的路径），静音后重试一次：
       先把画面动起来，用户再按「播放」要声音。 */
    var rescue = function (p, v) {
      if (!p || !p.catch) return;
      p.catch(function () {
        v.muted = true;
        var r = v.play();
        if (r && r.catch) r.catch(function () { });
        paintPlayBtn();
      });
    };
    rescue(p1, a);
    rescue(p2, b);
    if (!clock) clock = requestAnimationFrame(syncTick);
    paintPlayBtn();
  }
  function pauseBoth() {
    if (els) {
      [els.vidA, els.vidB].forEach(function (v) { try { v.pause(); } catch (e) { } });
    }
    if (clock) { cancelAnimationFrame(clock); clock = 0; }
    paintPlayBtn();
  }
  function togglePlay() { if (playing()) pauseBoth(); else playBoth(); }

  function fmtTime(t) {
    if (!isFinite(t) || t < 0) t = 0;
    var m = Math.floor(t / 60), s = t - m * 60;
    return m + ':' + (s < 10 ? '0' : '') + s.toFixed(1);
  }
  function paintTime() {
    if (!els || !isVideo()) return;
    var m = masterVid();
    if (!m) return;
    els.time.textContent = fmtTime(m.currentTime) + ' / ' + fmtTime(m.duration || 0);
  }

  /* 逐帧退进（, / .）：同帧比对用。步长按 24fps 取（H3 出片是 24fps；
     源片 30fps 时这一步会跨过去一帧，看差异仍然够用）。 */
  var FRAME_STEP = 1 / 24;
  function nudge(sec) {
    if (!isVideo() || !els) return;
    var m = masterVid();
    if (!m) return;
    var d = m.duration || 0;
    var t = m.currentTime + sec;
    if (d > 0) t = Math.min(t, Math.max(0, d - 0.001));
    try { m.currentTime = Math.max(0, t); } catch (e) { }
    alignSlave(true);
    paintTime();
  }

  /* 视频元数据回来：补上真实像素尺寸，舞台按 A 的比例贴合一次 */
  function onVidMeta(e) {
    if (!isVideo() || !cur) return;
    var v = e.currentTarget;
    if (!(v && v.videoWidth && v.videoHeight)) return;
    var idx = (v === els.vidA) ? (swapped ? 1 : 0) : (swapped ? 0 : 1);
    var it = cur[idx];
    if (it) {
      it.w = v.videoWidth;
      it.h = v.videoHeight;
      it.dur = v.duration || 0;
    }
    fitStage();
    paintLayer();
    paintTime();
    maybeAutoPlay();
  }

  /* 两路视频都拿到元数据（videoWidth 非 0）才开始同步播放，
     否则先起播的那一路会自己往前跑，另一路后到就错位。 */
  function maybeAutoPlay() {
    if (!pendingPlay || !isVideo() || !els) return;
    var a = els.vidA, b = els.vidB;
    if (!a || !b || !a.videoWidth || !b.videoWidth) return;
    pendingPlay = false;
    playBoth();
  }

  function setSrc(el, url, kind) {
    if (!el) return;
    if (el.dataset.src === url) return;
    el.dataset.src = url;
    if (kind === 'video') {
      el.src = url;
      try { el.load(); } catch (e) { }
    } else {
      el.src = url;
    }
  }

  function paintLayer() {
    if (!cur || !els) return;
    var a = cur[swapped ? 1 : 0];
    var b = cur[swapped ? 0 : 1];
    var vid = a.kind === 'video';
    if (mask) mask.classList.toggle('is-video', vid);
    els.imgA.style.display = vid ? 'none' : '';
    els.imgB.style.display = vid ? 'none' : '';
    els.vidA.style.display = vid ? '' : 'none';
    els.vidB.style.display = vid ? '' : 'none';
    if (vid) {
      /* 音频：两路同时出声只会互相盖住，右路静音（左路是主时钟，声音跟着它走） */
      els.vidB.muted = true;
      els.vidA.muted = false;
      setSrc(els.vidA, a.url, 'video');
      setSrc(els.vidB, b.url, 'video');
    } else {
      setSrc(els.imgA, a.url, 'image');
      setSrc(els.imgB, b.url, 'image');
    }
    var clip = 'inset(0 ' + (100 - pct) + '% 0 0)';
    /* clip 加在「右边那层」上：图片对比加给 imgB，视频对比加给 vidB */
    els.imgB.style.clipPath = vid ? '' : clip;
    els.vidB.style.clipPath = vid ? clip : '';
    els.line.style.left = pct + '%';
    /* 标签带分辨率和时长：超分前后（1024×1824 vs 4168×7424）这类对比，光看画面
       看不出倍数；视频再补时长，两段不一样长时一眼知道差在哪。 */
    var size = function (x) {
      var s = (x.w && x.h) ? (x.w + '×' + x.h) : '';
      if (x.kind === 'video' && x.dur > 0) s += (s ? ' · ' : '') + x.dur.toFixed(1) + 's';
      return s;
    };
    els.tagA.textContent = a.name + (size(a) ? ' · ' + size(a) : '');
    els.tagB.textContent = b.name + (size(b) ? ' · ' + size(b) : '');
    els.title.innerHTML = esc(a.name) + (size(a) ? ' <i>' + size(a) + '</i>' : '')
      + ' <em>⇄</em> ' + esc(b.name) + (size(b) ? ' <i>' + size(b) + '</i>' : '');
    if (els.play) els.play.hidden = !vid;
    if (els.time) els.time.hidden = !vid;
    if (els.hint) {
      els.hint.textContent = vid
        ? '空格 播放/暂停 · 拖动分割线滑动对比 · ←/→ 微调 · , / . 逐帧退进 · A / B 整幅对照 · Esc 关闭'
        : '拖动分割线滑动对比 · ←/→ 微调（Shift 大步）· A / B 整幅对照 · Esc 关闭';
    }
    paintPlayBtn();
  }

  /* 预载拿自然尺寸（舞台贴合比例 + 标题显示分辨率）。视频走 hidden video 的
     loadedmetadata —— 同一个解码器，拿到的尺寸就是真实播放尺寸。 */
  function probeSize(item, done) {
    if (item.w && item.h) { done(); return; }
    if (item.kind === 'video') {
      var v = document.createElement('video');
      v.preload = 'metadata';
      v.onloadedmetadata = function () {
        item.w = v.videoWidth || 0;
        item.h = v.videoHeight || 0;
        item.dur = v.duration || 0;
        done();
      };
      v.onerror = function () { done(); };
      v.src = item.url;
      return;
    }
    var im = new Image();
    im.onload = function () {
      item.natW = im.naturalWidth;
      item.natH = im.naturalHeight;
      if (!item.w) item.w = im.naturalWidth;
      if (!item.h) item.h = im.naturalHeight;
      done();
    };
    im.onerror = function () { done(); };
    im.src = item.url;
  }

  function open(pairs) {
    if (!pairs || pairs.length !== 2) return;
    pauseBoth();                      /* 上一对如果还在播，先停掉 */
    cur = pairs;
    swapped = false;
    pct = 50;
    /* 视频对比一打开就同步播放（用户：「视频还可以同步播放」）。两路元数据
       都回来才起播 —— 先播的那一路会自己往前跑，另一路后到就错位了。 */
    pendingPlay = pairs[0].kind === 'video';
    ensureMask();
    mask.hidden = false;
    setPassthrough(ctrlHeld);
    paintLayer();                     /* 先按 kind 摆好四层的显隐，再贴合尺寸 */
    probeSize(cur[0], function () {
      probeSize(cur[1], function () {
        if (!cur) return;             /* 期间被关掉了 */
        fitStage();
        paintLayer();
        paintTime();
      });
    });
    fitStage();                       /* 尺寸没回来前先按兜底比例摆好，不闪跳 */
    paintTime();
    maybeAutoPlay();                  /* 两路已经缓存过（同一对再打开）时元数据不会重发 */
    paintBar();
  }

  function close() {
    cancelAuto();                 /* 关掉时把还没弹的自动对比一并撤掉 */
    if (!mask) return;
    /* 记下这一对：还选着它就别再自动弹（用户是主动关掉的） */
    dismissedKey = keyOf(cur);
    pendingPlay = false;
    pauseBoth();
    mask.hidden = true;
    cur = null;
    swapped = false;
    dragging = false;
    paintBar();
  }

  function setPct(clientX) {
    if (!cur || !els) return;
    var r = els.stage.getBoundingClientRect();
    if (!r.width) return;
    pct = clamp(((clientX - r.left) / r.width) * 100, 1, 99);
    paintLayer();
  }

  /* ------------------------------- 事件 ------------------------------- */
  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    /* 浮层内：按钮 / 点空白关闭 */
    if (isOpen() && (t === mask || t.closest('.cmp-mask'))) {
      var act = t.closest('[data-c]');
      if (act) {
        e.preventDefault();
        e.stopPropagation();
        var what = act.dataset.c;
        if (what === 'close') close();
        else if (what === 'swap') {
          /* 交换只改显示层，时钟不变；对齐一次免得上一步的漂移被带过去 */
          swapped = !swapped;
          paintLayer();
          alignSlave(true);
        }
        else if (what === 'play') togglePlay();
        /* handle 的 pointerdown 才启动拖动，click 不另作处理 */
        return;
      }
      if (t === mask) { close(); }       /* 只有点到遮罩空白才关，点舞台不关 */
      return;
    }
    /* 入口胶囊 */
    var btn = t.closest('.cmp-bar [data-c="compare"]');
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      var pair = mediaPair();
      if (!pair) { toast('选中里没有两张同类的媒体（都是图 / 都是视频）', true); return; }
      open(pair);
    }
  }

  function onLineDown(e) {
    if (!isOpen() || e.button !== 0) return;
    if (!e.target.closest || !e.target.closest('.cmp-line')) return;
    e.preventDefault();
    e.stopPropagation();
    dragging = true;
    setPct(e.clientX);
  }
  function onLineMove(e) {
    if (!dragging) return;
    e.preventDefault();
    setPct(e.clientX);
  }
  function onLineUp() {
    dragging = false;
  }

  function onKeyDown(e) {
    var k = e.key;
    if (k === 'Control' || k === 'Meta') {
      ctrlHeld = true;
      cancelAuto();               /* 又开始多选手势：还没弹的对比撤销 */
      setPassthrough(true);
      return;
    }
    if ((k === 'Escape' || k === 'Esc') && autoTimer) cancelAuto();
    if (!isOpen()) return;
    if (k === 'Escape' || k === 'Esc') {
      /* 只关浮层，不让 msel 的 Esc 顺手把选中集清空 —— 关掉还能再点开看，
         真要取消选中再按一次 Esc（浮层已关，这里直接早退，交回 msel）。 */
      e.preventDefault();
      e.stopPropagation();
      close();
      return;
    }
    if (!cur || !els) return;
    /* 视频：空格播放/暂停，, / . 逐帧退进（同帧比对靠这两个键；Shift 走 10 帧） */
    if (isVideo()) {
      if (k === ' ' || k === 'Spacebar') {
        e.preventDefault();
        e.stopPropagation();
        togglePlay();
        return;
      }
      if (k === ',' || k === '<' || k === '.' || k === '>') {
        e.preventDefault();
        e.stopPropagation();
        var n = e.shiftKey ? 10 : 1;
        nudge((k === ',' || k === '<' ? -1 : 1) * FRAME_STEP * n);
        return;
      }
    }
    if (k === 'ArrowLeft' || k === 'ArrowRight') {
      e.preventDefault();
      e.stopPropagation();
      var step = e.shiftKey ? 10 : 1;
      pct = clamp(pct + (k === 'ArrowRight' ? step : -step), 0, 100);
      paintLayer();
      return;
    }
    /* A / B：整幅看 A 或 B（反复按 A、B 就是原图对照，位移最容易被眼睛抓住） */
    if (k === 'a' || k === 'A' || k === 'b' || k === 'B') {
      e.preventDefault();
      e.stopPropagation();
      pct = (k === 'a' || k === 'A') ? 0 : 100;
      paintLayer();
      return;
    }
    if (k === 's' || k === 'S') {
      e.preventDefault();
      e.stopPropagation();
      swapped = !swapped;
      paintLayer();
      alignSlave(true);
    }
  }

  /* 选中集变化：两个同类就自动开对比；换了一对才允许再自动开。
     Ctrl/⌘ 多选手势延后一点：让用户来得及点第三张 / 起手拖批量，
     期间任何 mousedown 或新的选中集变化都撤销，避免浮层抢走画布。
     paintBar 顺带把胶囊的显隐与位置跟上（撤销后还可手动点它对比）。 */
  function onSelChange(e) {
    var pair = mediaPair();
    var key = keyOf(pair);
    if (key !== selKey) {          /* 选中集真的变了（不是 autoOpen 自己引起的刷新） */
      selKey = key;
      dismissedKey = '';
    }
    /* 选中集换了、已经不是浮层里那一对：收掉，否则屏幕上留着一对「已经没选中」的图 */
    if (isOpen() && (!pair || keyOf(cur) !== key)) close();
    paintBar();
    cancelAuto();
    if (!pair || !key || key === dismissedKey || isOpen()) return;
    var panel = document.getElementById('panel');
    if (panel && !panel.hidden) return;
    var multi = !!(e && e.detail && e.detail.multi);
    if (!multi) { autoOpen(pair, key); return; }
    autoTimer = setTimeout(function () {
      autoTimer = 0;
      var now = mediaPair();
      autoOpen(now, keyOf(now));
    }, 900);
  }

  function onKeyUp(e) {
    if (e.key !== 'Control' && e.key !== 'Meta') return;
    ctrlHeld = false;
    setPassthrough(false);        /* 松手才恢复实体浮层，这时多选已经结束 */
  }

  function onWinMove() { if (!isOpen()) paintBar(); }
  function onResize() {
    if (isOpen()) { fitStage(); paintLayer(); }
    else paintBar();
  }

  /* ------------------------------- 启动 ------------------------------- */
  function injectCss() {
    if (document.querySelector('link[data-cmp-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('data-cmp-css', '1');
    link.href = '/static/css/canvas-img-compare.css?v=' + (window.__ASSET_V__ || VERSION);
    (document.head || document.body).appendChild(link);
  }

  function boot() {
    if (window.__cmp2) return;
    injectCss();
    document.addEventListener('click', onClick, true);
    /* 延迟期间又有鼠标动作 = 用户还在多选/拖拽，撤销自动对比，别抢画布 */
    document.addEventListener('mousedown', function (e) {
      if (e.button === 0) cancelAuto();
    }, true);
    /* Esc / 方向键挂在 window 捕获阶段：msel 的 Esc（清空选中）挂在 document 捕获，
       同元素同阶段按注册顺序，这里必须抢在它前面，否则关浮层会顺手清掉选中集。 */
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('keyup', onKeyUp, true);
    window.addEventListener('mousemove', onWinMove, true);
    window.addEventListener('wheel', onWinMove, { capture: true, passive: true });
    window.addEventListener('resize', onResize);
    window.addEventListener('msel:change', onSelChange);
    /* line 的事件绑在浮层容器上（委托）：ensureMask 重建也不丢 */
    document.addEventListener('pointerdown', function (e) { onLineDown(e); }, true);
    document.addEventListener('pointermove', onLineMove, true);
    document.addEventListener('pointerup', onLineUp, true);
    document.addEventListener('pointercancel', onLineUp, true);

    paintBar();

    window.__cmp2 = {
      version: VERSION,
      open: function () {
        var p = mediaPair();
        if (p) open(p);
        else toast('选中里没有两张同类的媒体（都是图 / 都是视频）', true);
      },
      /* 右键菜单入口：按两个 id 直接比，不要求它们在选中集里。
         任一没媒体、或两者不同类，就回 false，由调用方决定提示什么。 */
      compare: function (ida, idb) {
        var p = pairOf(ida, idb);
        if (!p) return false;
        open(p);
        return true;
      },
      pairOf: pairOf,
      mediaOf: mediaOf,
      imageUrlOf: imageUrlOf,
      videoUrlOf: videoUrlOf,
      /* 一个 id 的媒体类型（'image' / 'video' / ''）：菜单侧用它筛候选 */
      kindOf: function (id) {
        var m = mediaOf(nodeById(id));
        return m ? m.kind : '';
      },
      close: close,
      isOpen: isOpen,
      pair: mediaPair,
      /* 视频调试口：探针要读两路是否同步 / 是否在播 */
      videoState: function () {
        if (!isVideo() || !els) return null;
        return {
          a: { t: els.vidA.currentTime, d: els.vidA.duration || 0, paused: els.vidA.paused },
          b: { t: els.vidB.currentTime, d: els.vidB.duration || 0, paused: els.vidB.paused },
          playing: playing(),
          swapped: swapped
        };
      },
      togglePlay: togglePlay
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
