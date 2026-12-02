/* 生成过程预览（补丁层，不改 h3-canvas.js / h3-canvas.css 基线）
 *
 * 为什么要这层：
 *   一条 H3 视频跑几分钟，生成中的节点一直是空的（或上一版旧图），用户只知道
 *   「还在跑」。后端其实每拿到一帧采样预览图就落一次盘（app/preview_frames.py），
 *   任务轮询的响应里带着 preview.url（缓存版本号在 URL 上）。这里只做一件事：
 *   把那张图铺在对应节点的卡片上，任务一结束就撤掉。
 *
 * 约束（AGENTS.md R3）：
 *   · 不复制生成逻辑、不改基线 DOM 语义：图层是节点内追加的独立 div，随节点移动；
 *   · 只包一层 window.fetch 读任务轮询的 GET 响应，不消费也不改写响应体；
 *   · 没有帧就不占位——基线自己的「生成中 12s」角标还在，别做第二条进度条。
 *
 * 认领方式：响应里的 node_id（画布提交时写在 request.snapshot 里，后端原样回吐）。
 * 云端 / 第三方任务没有这一路帧，拿不到 preview 就当没这回事。
 */
(function () {
  'use strict';

  injectCss();

  var TASK_URL = /\/api\/(?:gen\/tasks|canvas-comfy-tasks)\/([A-Za-z0-9_-]{6,64})(?:$|[?#])/;
  var RUNNING = { queued: 1, submitting: 1, running: 1 };
  var layers = Object.create(null);
  /* 外部登记的运行中节点：{ tag, t0 }。tag 是个前缀（比如「插帧 ×2」），
     t0 用来在没有真实百分比时把「执行中 12s」念出来——插帧那种没有采样步数的
     任务，靠一个诚实的计时比编一个假百分比有用。 */
  var tags = Object.create(null);
  var lastData = Object.create(null);
  var ticker = 0;
  var originalFetch = window.fetch;

  /* 样式运行时注入（h3.html 只静态引两个补丁样式表，其余按这个惯例走） */
  function injectCss() {
    if (document.querySelector('link[data-cgp-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/css/canvas-gen-preview.css?v=' + (window.__ASSET_V__ || '');
    link.setAttribute('data-cgp-css', '1');
    document.head.appendChild(link);
  }

  function nodeEl(id) {
    return document.getElementById('n_' + id);
  }

  function drop(nodeId) {
    var el = layers[nodeId];
    if (el && el.parentNode) el.parentNode.removeChild(el);
    delete layers[nodeId];
  }

  function elapsedOf(nodeId) {
    var t = tags[nodeId];
    if (!t || !t.t0) return 0;
    return Math.max(0, Math.round((Date.now() - t.t0) / 1000));
  }

  /* 标签文案：有 tag 就加前缀（「插帧 ×2 · 执行中 12s」），没有就沿用生成节点那套。
     排队也把秒数念出来——队列阶段没有 percent，数字在动至少说明没卡死。 */
  function labelOf(nodeId, status, pct, hasFrame) {
    var tag = (tags[nodeId] && tags[nodeId].tag) || '';
    var secs = elapsedOf(nodeId);
    var tick = secs > 0 ? ' ' + secs + 's' : '';
    var base;
    if (status === 'running') {
      if (pct >= 100) {
        /* 100% 之后还有编码/合流那一段（插帧实测要多等 10 秒）：这时候再写
           「采样中 100%」等于撒谎，用户会以为卡死。带上秒数，数字在动才不慌。 */
        base = '收尾中 100%' + tick;
      } else if (pct > 0) {
        base = (hasFrame ? '生成中 ' : '采样中 ') + pct + '%';
      } else {
        base = '执行中' + tick;
      }
    } else {
      base = '排队中' + tick;
    }
    return tag ? tag + ' · ' + base : base;
  }

  /* 还没有图像帧：铺一层「进度」而不是留白。采样逐帧预览依赖 ComfyUI 自己的
     preview 推送（--preview-method），拿不到时这里至少把进度摆上，别让节点看着像死了。 */
  function paintBare(el, pct, text) {
    el.classList.add('cgp-bare');
    var img = el.querySelector('img');
    if (img.getAttribute('data-src')) {
      img.removeAttribute('data-src');
      img.removeAttribute('src');
    }
    el.setAttribute('data-pct', pct > 0 ? pct + '%' : '');
    var bar = el.querySelector('.cgp-bar');
    if (!bar) return;
    var span = bar.querySelector('span');
    if (span && span.textContent !== text) span.textContent = text;
    var fill = bar.querySelector('i');
    if (fill) fill.style.width = (pct > 0 ? pct : 6) + '%';
  }

  function build(nodeId) {
    var host = nodeEl(nodeId);
    if (!host) return null;
    var el = document.createElement('div');
    el.className = 'cgp-layer';
    var img = document.createElement('img');
    img.alt = '';
    img.decoding = 'async';
    el.appendChild(img);
    var bar = document.createElement('div');
    bar.className = 'cgp-bar';
    bar.appendChild(document.createElement('i'));
    bar.appendChild(document.createElement('span'));
    el.appendChild(bar);
    layers[nodeId] = el;
    host.appendChild(el);
    return el;
  }

  /* 节点每次 renderNodeLocal 会重建 innerHTML，图层会被冲掉：
     所以每来一次轮询都确认它还挂在原地，不在就重挂一份（图 URL 记在 data-src 上，
     重挂后能立刻命中缓存，不会闪）。 */
  function ensure(nodeId) {
    var el = layers[nodeId];
    var host = nodeEl(nodeId);
    if (!host) return null;
    if (el && el.parentNode === host) return el;
    var src = el ? (el.querySelector('img').getAttribute('data-src') || '') : '';
    if (el && el.parentNode) el.parentNode.removeChild(el);
    var fresh = build(nodeId);
    if (fresh && src) {
      var img = fresh.querySelector('img');
      img.setAttribute('data-src', src);
      img.src = src;
    }
    return fresh;
  }

  function paint(nodeId, data) {
    var status = String(data && data.status || '');
    if (!RUNNING[status]) { drop(nodeId); return; }
    lastData[nodeId] = data;
    var progress = (data && data.progress) || {};
    /* 帧在 progress.preview 里（comfy.progress 合并 tick 时顺手带的），不是任务顶层 */
    var preview = progress.preview || (data && data.preview);
    var pct = Number(progress.percent) > 0 ? Math.round(Number(progress.percent) * 100) : 0;
    var el = ensure(nodeId);
    if (!el) return;                                // 节点不在当前视图/画布上
    var img = el.querySelector('img');
    var label = labelOf(nodeId, status, pct, !!(preview && preview.url));
    if (preview && preview.url) {
      el.classList.remove('cgp-bare');
      if (img.getAttribute('data-src') !== preview.url) {
        img.setAttribute('data-src', preview.url);
        img.src = preview.url;
      }
      el.setAttribute('data-pct', '');
      var bar = el.querySelector('.cgp-bar');
      var span = bar && bar.querySelector('span');
      if (span && span.textContent !== label) span.textContent = label;
      var fill = bar && bar.querySelector('i');
      if (fill) fill.style.width = (pct > 0 ? pct : 6) + '%';
    } else {
      paintBare(el, pct, label);
    }
  }

  function handle(data) {
    if (!data || typeof data !== 'object') return;
    /* 轮询响应是任务原样 dict：节点号在 request.snapshot 里（列表行才拍平到顶层 node_id） */
    var snap = (data.request && data.request.snapshot) || {};
    var nodeId = String(data.node_id || snap.node_id || '');
    if (!nodeId) return;
    try { paint(nodeId, data); } catch (e) { /* 预览是装饰，出错不影响生成 */ }
  }

  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : ((input && input.url) || '');
    var promise = originalFetch.apply(this, arguments);
    if (!TASK_URL.test(url)) return promise;
    return promise.then(function (res) {
      try {
        if (res && res.ok) {
          res.clone().json().then(handle).catch(function () { });
        }
      } catch (e) { /* clone 失败就算了 */ }
      return res;
    });
  };

  /* 每秒重刷一次「执行中 Ns / 收尾中 100% Ns」：没有 percent 的任务（插帧/RIFE、
     VHS 合流）不会推采样步数，只有计时是真话。真实在爬升的百分比交给轮询自己更新。 */
  function startTicker() {
    if (ticker) return;
    ticker = setInterval(function () {
      var ids = Object.keys(tags);
      if (!ids.length) { clearInterval(ticker); ticker = 0; return; }
      ids.forEach(function (id) {
        var d = lastData[id];
        if (!d) return;
        var pct = Number((d.progress || {}).percent) || 0;
        /* 百分比还在爬的时候文案会自己变；只有「没百分比」和「已经 100% 但没结束」
           这两种需要每秒重算，否则秒数永远停在 0。 */
        if (pct > 0 && pct < 1) return;
        try { paint(id, d); } catch (e) { /* 装饰层，出错不影响生成 */ }
      });
    }, 1000);
  }

  /* 外部登记入口（派生节点的「先占坑再跑」用它）：
     watch(id, '插帧 ×2') 立刻在节点上铺一层带计时的进度，done(id) 撤掉。
     登记之后照样走轮询那条路——第一次响应到达会把它换成真实状态。 */
  function watch(nodeId, tag) {
    nodeId = String(nodeId || '');
    if (!nodeId) return;
    tags[nodeId] = { tag: String(tag || ''), t0: Date.now() };
    startTicker();
    try { paint(nodeId, lastData[nodeId] || { status: 'queued' }); } catch (e) { }
    /* 卡片 DOM 可能比登记晚一拍（刚 commit 完还在渲染队列里），补几次重挂 */
    var tries = 0;
    (function attach() {
      if (!tags[nodeId]) return;
      if (ensure(nodeId)) {
        try { paint(nodeId, lastData[nodeId] || { status: 'queued' }); } catch (e) { }
        return;
      }
      if (++tries < 60) setTimeout(attach, 150);
    })();
  }

  function finish(nodeId) {
    nodeId = String(nodeId || '');
    delete tags[nodeId];
    delete lastData[nodeId];
    drop(nodeId);
  }

  /* 节点被删 / 切画布后图层缓存会留壳：每隔一会儿扫一遍，不在文档里的丢掉 */
  setInterval(function () {
    Object.keys(layers).forEach(function (id) {
      var el = layers[id];
      if (!el || !document.contains(el)) drop(id);
    });
  }, 10000);

  window.__cgp = { watch: watch, done: finish, fail: finish, paint: paint };
})();
