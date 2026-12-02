/* 画布补丁：自定义节点（comfyui / http / plugin 驱动）的界面与执行。
 *
 * 基线只认内置的五种卡片，节点类型目录里的扩展类型它只按 cardKind 画个壳。
 * 这份补丁把「界面」和「怎么跑」两件事都挂回类型声明，不往基线里塞具体节点号：
 *   1. 参数区交给 canvas-node-fields.js（与展示型节点同一份实现），锚点它自己挑
 *      —— 坞优先、面板兜底，别再只认 #panel（坞一接管就永远不渲染）；
 *   2. 点生成时按 runtime.bind 组装请求（服务端 /api/canvas/resources/compose），
 *      具体发去那儿的动作在 RUNNERS 表里，加一种执行方式只加一行：
 *      comfyui 复用基线提交/轮询，http 打 endpoint，plugin 交给插件页（不跑别人的代码）；
 *   3. 缺参数如实报出来，不静默按默认值跑。
 *
 * 关掉：window.__customNode.off = true。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-custom-node.css?v=' + (window.__ASSET_V__ || '');
  var cn = {
    off: false,
    ready: false,
    types: {},          /* typeId -> 类型声明（只收带 runtime 的） */
    problems: [],
    running: {},
    describe: function (tid) { return cn.types[String(tid || '')] || null; },
    run: runNode,
    decorate: decorate,
    reload: load
  };
  window.__customNode = cn;

  function h3() { return window.__h3 || null; }
  function stateOf() { var x = h3(); return x && x.state ? x.state : null; }
  function nodeById(id) {
    var st = stateOf();
    if (!st || !Array.isArray(st.nodes)) return null;
    for (var i = 0; i < st.nodes.length; i += 1) {
      if (st.nodes[i] && String(st.nodes[i].id) === String(id)) return st.nodes[i];
    }
    return null;
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function toast(msg, bad) {
    var x = h3();
    if (x && x.toast) x.toast(msg, bad);
    else console.warn('[custom-node] ' + msg);
  }
  function post(url, body) {
    return fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (res.ok) return data;
        var detail = data.detail;
        var msg = (detail && detail.message) || detail || ('HTTP ' + res.status);
        var err = new Error(String(msg));
        err.code = detail && detail.code;
        throw err;
      });
    });
  }

  function injectCss() {
    if (document.querySelector('link[data-cn-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-cn-css', '1');
    document.head.appendChild(link);
  }

  /* ------------------------------------------------------------ 目录 */

  function load() {
    return fetch('/api/canvas/node-types')
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        if (!data || !Array.isArray(data.types)) return;
        var types = {};
        data.types.forEach(function (item) {
          if (item && item.id && item.runtime && item.runtime.driver) types[item.id] = item;
        });
        cn.types = types;
        cn.problems = data.problems || [];
        cn.ready = true;
        injectCss();
        decorate();
      })
      .catch(function () { /* 目录不可用：不接管，画布照旧 */ });
  }

  /* ------------------------------------------------------------ 参数界面
   * 控件与分组由 canvas-node-fields.js 统一渲染：这里只挑节点、交给它挂。
   * 以前这份文件自己写了一套 control()，与 ext-nodes 那份各支持一部分控件类型，
   * 同一个字段在两种节点里长相不同 —— 加控件要改两处，改漏一处就静默。
   */

  function fields() { return window.__nodeFields || null; }

  function decorate() {
    if (cn.off) return;
    var st = stateOf();
    if (!st) return;
    /* 坞模式下 state.panelId 是空的（面板被 syncPanelTakeover 收走），
       当前编辑对象只剩 selId —— 只看 panelId 会让参数区永远不出现。 */
    var n = nodeById(st.panelId || st.selId);
    var decl = n && cn.types[String(n.type || '')];
    var NF = fields();
    if (!NF) return;
    if (!decl) { NF.unmount('cnParams'); return; }
    NF.mount('cnParams', { decl: decl, node: n, className: 'cn-params' });
    /* 面板标题与胶囊只在面板可见时改：坞模式下这两处由坞自己画，改了看不到效果。 */
    var panel = document.getElementById('panel');
    if (!panel || panel.hidden) return;
    var title = document.getElementById('panelTitle');
    if (title) {
      title.textContent = decl.label || decl.id;
      title.title = decl.id + '（自定义节点）';
    }
    var pill = document.getElementById('modelPill');
    if (pill) {
      pill.innerHTML = '<b>' + esc(decl.label || decl.id) + '</b>'
        + '<span style="opacity:.55">' + esc(driverLabel((decl.runtime || {}).driver)) + '</span>';
      pill.title = '自定义节点：' + decl.id + '（' + driverLabel((decl.runtime || {}).driver) + '）';
    }
  }

  /* 执行方式的显示名也从 RUNNERS 取：加一种方式不用再回来补一处文案。 */
  function driverLabel(driver) {
    var spec = RUNNERS[String(driver || '')];
    return spec ? spec.label : String(driver || '');
  }

  /* ------------------------------------------------------------ 执行 */

  function canvasId() {
    var hit = String(location.pathname || '').match(/\/h3\/([0-9a-zA-Z_-]+)/);
    if (hit) return hit[1];
    return new URLSearchParams(location.search).get('id') || '';
  }

  var CLIENT_ID = 'cn-' + Math.random().toString(36).slice(2, 10);
  var LABEL = { image: '图片', video: '视频', audio: '音频', text: '文本' };

  /* 参考素材：上游连进来的（按 kind 分桶），节点自己的产物补位。
     comfyui 驱动下 bind 里 upload:true 的项要先传进 ComfyUI 拿文件名。 */
  async function collectRefs(n, rt) {
    var H = h3();
    var refs = { images: [], videos: [], audios: [] };
    var up = (H && H.upstreamMedia) ? (H.upstreamMedia(n.id) || {}) : {};
    ['images', 'videos', 'audios'].forEach(function (k) {
      refs[k] = (up[k] || []).map(function (m) { return m && m.url; }).filter(Boolean);
    });
    var own = (H && H.finalImageUrl) ? H.finalImageUrl(n) : '';
    if (!refs.images.length && own) refs.images.push(own);
    var bind = rt.bind || {};
    for (var key in bind) {
      if (!Object.prototype.hasOwnProperty.call(bind, key)) continue;
      var target = bind[key] || {};
      if (!target.upload || !H || !H.uploadToComfy) continue;
      var hit = String(key).match(/^refs\.([a-z_]+)\[(\d+)\]$/);
      if (!hit) continue;
      var seq = refs[hit[1]] || [];
      var index = Number(hit[2]);
      if (!seq[index]) continue;
      seq[index] = await H.uploadToComfy(seq[index]);
    }
    return refs;
  }

  function writeBack(n, decl, result) {
    var H = h3();
    if (!H) return;
    var kinds = (decl.runtime.outputs || []).map(function (o) { return o.kind; });
    var stamp = Date.now();
    var images = kinds.indexOf('image') >= 0 ? H.pickOutputs(result, 'image') : [];
    if (images.length) {
      n.images = Array.isArray(n.images) ? n.images : [];
      n.history = Array.isArray(n.history) ? n.history : [];
      images.forEach(function (url) {
        var name = (decl.label || decl.id) + ' · ' + LABEL.image;
        n.images.push({ url: url, kind: 'image', name: name, ts: stamp,
                        origin: 'gen', model: decl.label, prompt: n.prompt || '' });
        n.history.push({ url: url, prompt: n.prompt || '', model: decl.label, ts: stamp });
      });
      if (!n.finalPicked) n.finalUrl = images[images.length - 1];
      delete n.url;
    }
    var videos = kinds.indexOf('video') >= 0 ? H.pickOutputs(result, 'video') : [];
    if (videos.length) n.url = videos[0];
    var audios = kinds.indexOf('audio') >= 0 ? H.pickOutputs(result, 'audio') : [];
    if (audios.length && !n.url) n.url = audios[0];
    return images.length + videos.length + audios.length;
  }

  async function runNode(nodeOrId, declMaybe) {
    var H = h3();
    var st = stateOf();
    if (!H || !st) return;
    var n = typeof nodeOrId === 'object' ? nodeOrId : nodeById(nodeOrId);
    var decl = declMaybe || (n && cn.types[String(n.type || '')]);
    if (!n || !decl) return toast('这个节点没有自定义运行时声明', true);
    var rt = decl.runtime || {};
    var spec = RUNNERS[String(rt.driver || '')];
    if (!spec) return toast('这个节点的执行方式本机不支持：' + (rt.driver || '（未声明）'), true);
    if (spec.blocked) return toast(spec.blocked(n, rt), true);
    if (cn.running[n.id]) return toast('正在生成中');
    n.runError = '';
    cn.running[n.id] = true;
    if (H.setRunning) H.setRunning(n.id, true);
    try {
      var ctx = { H: H, n: n, decl: decl, rt: rt };
      /* 需要参数的执行方式先在服务端把请求体拼好（绑定关系只有后端那份声明说了算），
         各 driver 只管「拿到请求体之后怎么发」。 */
      if (spec.plan) {
        ctx.refs = await collectRefs(n, rt);
        ctx.plan = await post('/api/canvas/resources/compose',
          { 'class': 'custom', type_id: decl.id, node: n, refs: ctx.refs });
        if (ctx.plan.missing && ctx.plan.missing.length) {
          throw new Error('缺少参数：' + ctx.plan.missing.join('、'));
        }
      }
      var result = await spec.run(ctx);
      var count = writeBack(n, decl, result) || 0;
      if (!count) throw new Error('任务成功但没有产物（检查 runtime.outputs 的声明）');
      toast((decl.label || decl.id) + ' 完成 · ' + count + ' 个产物');
    } catch (err) {
      n.runError = err && err.message ? err.message : String(err);
      toast('生成失败：' + n.runError, true);
    } finally {
      cn.running[n.id] = false;
      if (H.setRunning) H.setRunning(n.id, false);
      if (H.render) H.render();
      if (H.scheduleSave) H.scheduleSave();
    }
  }

  /* ------------------------------------------------------------ 执行方式表
   * 加一种 driver：后端在 resource_spec 的 DRIVER_VALIDATORS / DRIVER_BODIES 各加一条，
   * 这里加一行 —— 不用再翻 runNode 里的 if/else 和界面文案。 */
  async function runHttp(ctx) {
    var payload = ctx.plan.body || {};
    var target = String(payload.url || '');
    /* 沙箱：只向同源相对路径发请求。外链 endpoint 会把本机素材 URL 与节点参数
       POST 到第三方服务器（CORS 挡读不挡发），恶意节点包可据此外泄数据。 */
    if (target && !/^\/[A-Za-z0-9._~/-]*$/.test(target)) {
      throw new Error('节点执行端点不是同源路径，已拦截：' + target.slice(0, 80));
    }
    var res = await fetch(target, {
      method: payload.method || 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload.json || {})
    });
    if (!res.ok) {
      /* 接口用 HTTPException(detail={code,message}) 回报时，裸状态码对用户没有信息量 */
      var why = '';
      try {
        var bad = await res.json();
        var detail = bad && bad.detail;
        why = String((detail && (detail.message || detail)) || (bad && bad.error) || '');
      } catch (e) { /* 不是 JSON 就只报状态码 */ }
      throw new Error('接口返回 ' + res.status + (why ? '：' + why : ''));
    }
    var info = await res.json().catch(function () { return {}; });
    /* after=task：这个接口是「提交异步任务」，回的是任务号不是产物。
       GPU 活儿（插帧/超分这类）同步等会把 HTTP 拖到超时，产物统一由任务中心取。 */
    if (ctx.rt && ctx.rt.after === 'task') {
      var taskId = String((info && (info.task_id || info.id)) || '');
      if (!taskId) throw new Error('接口没有返回任务号（声明里写了 after=task）');
      return ctx.H.waitTask(taskId);
    }
    return info;
  }

  async function runComfyui(ctx) {
    var H = ctx.H;
    var n = ctx.n;
    var body = Object.assign({}, ctx.plan.body, {
      client_id: CLIENT_ID,
      /* 自定义节点跟基线生成同一口径：节点钉的渠道随任务走，空 = 跟随全局默认 */
      channel_id: String(n.channelId || ''),
      snapshot: { canvas_id: canvasId(), node_id: n.id,
                  label: (H.nodeTitle && H.nodeTitle(n)) || ctx.decl.label }
    });
    var task = await post('/api/canvas-comfy-tasks', body);
    if (!task || !task.task_id) throw new Error('提交失败：没有拿到任务号');
    return H.waitTask(task.task_id);
  }

  var RUNNERS = {
    comfyui: { label: 'ComfyUI 工作流', plan: true, run: runComfyui },
    http: { label: '外部接口', plan: true, run: runHttp },
    /* 插件节点不在浏览器里跑别人的代码：有自己的一套宿主与权限，
       这里只把人指过去，免得看起来像「点了没反应」。 */
    plugin: {
      label: '插件页', plan: false,
      blocked: function (n, rt) { return '插件节点由插件页执行：' + (rt.handler || ''); }
    }
  };

  /* ------------------------------------------------------------ 接线 */

  /* 生成按钮：自定义节点的请求体基线拼不出来，这里在捕获阶段接管。
     只在节点类型带 runtime 时接管，内置节点完全不受影响。 */
  document.addEventListener('click', function (ev) {
    if (cn.off) return;
    var btn = ev.target && ev.target.closest ? ev.target.closest('#runBtn') : null;
    if (!btn) return;
    var st = stateOf();
    if (!st) return;
    var n = nodeById(st.panelId);
    var decl = n && cn.types[String(n.type || '')];
    if (!decl) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    runNode(n, decl);
  }, true);

  /* 面板每次重绘后补一次参数区（基线 renderPanel 会改 title / 胶囊文案，
     用它当「面板变了」的信号就够，不需要轮询）。 */
  var pending = 0;
  function schedule() {
    if (pending) return;
    pending = setTimeout(function () { pending = 0; decorate(); }, 40);
  }
  var observer = new MutationObserver(schedule);
  var panelEl = document.getElementById('panel');
  if (panelEl) {
    observer.observe(panelEl, {
      childList: true, subtree: true, attributes: true,
      attributeFilter: ['hidden', 'class'], characterData: true
    });
  }

  load();
})();
