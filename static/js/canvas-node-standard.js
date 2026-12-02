/* 画布节点标准补丁层：外部节点角标 + 资源模式角标。
 *
 * 为什么不改 h3-canvas.js：它是与完整版共用的基线（AGENTS R3）。基线对未知 type
 * 走 cardKind 的默认分支，且完全不知道「这个节点现在是文生图还是图片编辑」。
 * 这份补丁只做三件事，不碰基线：
 *   1. 给非内置类型的节点打角标（纯 CSS 伪元素，不动 innerHTML 结构）；
 *   2. 把 /api/canvas/node-types 挂到 window.__nodeStd；
 *   3. 节点模式由后端算（/api/canvas/resources/resolve），这里只画结果 ——
 *      规则只在 app/resource_spec.py 实现一份，前端不复制一份会漂的实现。
 *
 * 关掉：window.__nodeStd.off = true。目录或试算拉不到时静默不做（画布照常可用）。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-node-standard.css?v=' + (window.__ASSET_V__ || '');
  var std = {
    off: false,
    ready: false,
    types: {},
    builtin: [],
    unknown: [],
    problems: [],
    resources: {},       /* nodeId -> {mode, label, refs, tool, conflicts} */
    resourceSummary: null,
    isKnown: isKnown,
    describe: describe,
    resourceOf: resourceOf,
    toolsOf: toolsOf,
    reload: load
  };
  window.__nodeStd = std;

  /* 这个节点能换哪些工具（按当前模式排序）。基线自己的下拉是硬编码的，
     参数面板 / 插件页要按契约渲染时调这里，别再造一份工具清单。 */
  function toolsOf(nodeId) {
    var st = stateOf();
    if (!st) return Promise.resolve(null);
    return fetch('/api/canvas/resources/tools', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ node_id: nodeId, nodes: st.nodes || [],
                             connections: st.connections || [] })
    }).then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; });
  }

  function injectCss() {
    if (document.querySelector('link[data-ns-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-ns-css', '1');
    document.head.appendChild(link);
  }

  function load() {
    return fetch('/api/canvas/node-types')
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        if (!data || !Array.isArray(data.types)) return;
        var types = {}, builtin = [];
        data.types.forEach(function (item) {
          if (!item || !item.id) return;
          types[item.id] = item;
          if (item.source === 'builtin') builtin.push(item.id);
        });
        std.types = types;
        std.builtin = builtin;
        std.problems = data.problems || [];
        std.ready = true;
        paint();
        scheduleResolve();
      })
      .catch(function () { /* 目录不可用：不装饰，画布照旧 */ });
  }

  function isKnown(typeId) { return !!std.types[String(typeId || '')]; }

  function describe(typeId) { return std.types[String(typeId || '')] || null; }

  function resourceOf(nodeId) { return std.resources[String(nodeId || '')] || null; }

  function nodeLayer() { return document.getElementById('nodeLayer'); }

  function stateOf() {
    var h3 = window.__h3;
    return h3 && h3.state ? h3.state : null;
  }

  function nodeOf(el) {
    var st = stateOf();
    if (!st || !Array.isArray(st.nodes)) return null;
    var id = el.getAttribute('data-id') || '';
    for (var i = 0; i < st.nodes.length; i += 1) {
      var n = st.nodes[i];
      if (n && n.id === id) return n;
    }
    return null;
  }

  /* 只标注，不改数据：节点仍然由基线渲染，双击/拖拽/连线行为一律不变。 */
  function paint() {
    if (std.off) return;
    var layer = nodeLayer();
    if (!layer) return;
    var missing = {};
    var els = layer.querySelectorAll('.h3-node');
    for (var i = 0; i < els.length; i += 1) {
      var el = els[i];
      var node = nodeOf(el);
      if (!node) continue;
      var type = String(node.type || '').trim();
      if (std.ready && type && !std.types[type]) {
        missing[type] = (missing[type] || 0) + 1;
        el.classList.add('h3-ext');
        el.setAttribute('data-ext-type', type);
        if (!el.dataset.extHint) {
          el.dataset.extHint = '1';
          el.title = '节点类型 ' + type + ' 在本机没有定义：数据会原样保存，导出时带上类型描述';
        }
      } else {
        el.classList.remove('h3-ext');
        el.removeAttribute('data-ext-type');
      }
      paintMode(el, node);
    }
    std.unknown = Object.keys(missing);
  }

  /* 模式角标只在「输入改变了行为」或「有冲突」时出现：
     文生图/文生视频这类默认态不标，否则满屏都是标签，谁也不看。
     角标文本 = 模式 · 工具 · 参考数：工具是「这个节点拿什么跑」，
     换模型、删连线都会让它变，所以跟模式一起现算，不落盘。 */
  function paintMode(el, node) {
    var res = std.resources[node.id];
    if (!res) {
      clearMode(el);
      return;
    }
    var refs = res.refs || {};
    var hasInput = Number(refs.total || 0) > 0;
    var problems = res.conflicts || [];
    if (!hasInput && !problems.length) {
      clearMode(el);
      return;
    }
    var tool = res.tool || {};
    el.setAttribute('data-res-mode', String(res.mode || ''));
    el.setAttribute('data-res-label', String(res.label || res.mode || ''));
    el.setAttribute('data-res-refs', hasInput ? String(refs.total) : '');
    if (tool.binding) {
      /* 工具在目录里查不到（内置模板下架 / 老短名断链）时，角标写「已下架」——
         直接把绑定值塞进角标就是一截文件路径（canvas/WF-13-h3-lossless…），
         用户读不出「要换模型」这个动作。完整值在 title 的 hint 里给排查用。 */
      el.setAttribute('data-res-tool', tool.found ? shortTool(tool.name || tool.binding) : '已下架');
      el.setAttribute('data-res-tool-ok', tool.compatible ? '1' : '0');
    } else {
      el.removeAttribute('data-res-tool');
      el.removeAttribute('data-res-tool-ok');
    }
    el.classList.toggle('h3-res-flag', true);
    el.classList.toggle('h3-res-error', problems.some(function (c) { return c.level === 'error'; }));
    el.classList.toggle('h3-res-warn', problems.some(function (c) { return c.level !== 'error'; }));
    var hint = (res.label || '') + ' · 参考 ' + (refs.total || 0) + ' 个';
    if (tool.binding) hint += '\n工具：' + (tool.found
      ? (tool.name || tool.binding) + (tool.id && tool.id !== tool.binding ? '（' + tool.id + '）' : '')
      : tool.binding + '（目录里已没有这个工具，点开「工具」换一个）')
      + (tool.modes && tool.modes.length ? '\n能力：' + tool.modes.join('/') : '')
      + (tool.compatible ? '' : '\n' + (tool.reason || '该工具不支持当前模式'));
    if (problems.length) hint += '\n' + problems.map(function (c) { return '· ' + c.message; }).join('\n');
    if (el.dataset.extHint) hint = '节点类型 ' + node.type + ' 在本机没有定义：数据会原样保存，导出时带上类型描述\n' + hint;
    if (el.getAttribute('data-res-hint') !== hint) {
      el.setAttribute('data-res-hint', hint);
      el.title = hint;
    }
  }

  function clearMode(el) {
    el.removeAttribute('data-res-mode');
    el.removeAttribute('data-res-label');
    el.removeAttribute('data-res-hint');
    el.removeAttribute('data-res-tool');
    el.removeAttribute('data-res-tool-ok');
    el.classList.remove('h3-res-flag');
  }

  /* 角标只有一行：工具名取第一段（「无损融合 · 单采满血 1.0MP」→「无损融合」），
     长于 12 字再截。全名与能力在 title 里，角标只负责「这是哪个工具」。 */
  function shortTool(name) {
    var text = String(name || '').trim().split('·')[0].trim() || String(name || '').trim();
    return text.length > 12 ? text.slice(0, 12) + '…' : text;
  }

  /* 拉模式结果：只在节点集合/连线/产物这些「会影响派生结果」的东西变了才请求。
     600ms 去抖 —— 拖线时基线会连续触发多次 render。 */
  var lastSig = '';
  var resolving = false;
  var timer = null;

  function signature() {
    var st = stateOf();
    if (!st) return '';
    var nodes = (st.nodes || []).map(function (n) {
      var imgs = Array.isArray(n.images) ? n.images.length : 0;
      var custom = n.customModel;
      return [n.id, n.type, n.imageModel || '', n.workflow || '',
        custom && typeof custom === 'object' ? JSON.stringify(custom) : (custom || ''),
        imgs, n.finalUrl || '', n.result || ''].join('~');
    }).join(',');
    var conns = (st.connections || []).map(function (c) {
      return (c.from || '') + '>' + (c.to || '');
    }).join(',');
    return nodes + '|' + conns;
  }

  function scheduleResolve() {
    if (std.off || timer) return;
    timer = setTimeout(function () {
      timer = null;
      resolveNow();
    }, 600);
  }

  function resolveNow() {
    var st = stateOf();
    if (!st || resolving) return;
    var sig = signature();
    if (!sig || sig === lastSig) return;
    resolving = true;
    lastSig = sig;
    var body = { nodes: st.nodes || [], connections: st.connections || [] };
    fetch('/api/canvas/resources/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        if (!data || !data.resources) return;
        std.resources = data.resources;
        std.resourceSummary = data.summary || null;
        paint();
      })
      .catch(function () { lastSig = ''; })
      .then(function () { resolving = false; });
  }

  var queued = false;
  function schedule() {
    if (queued) return;
    queued = true;
    var run = function () { queued = false; paint(); scheduleResolve(); };
    if (window.requestAnimationFrame) requestAnimationFrame(run);
    else setTimeout(run, 16);
  }

  /* 基线每次 renderNodes 都会重设 innerHTML，角标挂在节点根元素上，所以监听
     子树变动后重放一次即可（幂等：已经标过的元素只是 class 重复设置）。 */
  function watch() {
    var layer = nodeLayer();
    if (!layer) { setTimeout(watch, 300); return; }
    if (window.MutationObserver) {
      new MutationObserver(schedule).observe(layer, { childList: true, subtree: true });
    }
    schedule();
  }

  function boot() {
    if (!window.__h3) { setTimeout(boot, 200); return; }
    watch();
    load();
  }

  injectCss();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
