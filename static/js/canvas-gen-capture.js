/* 生成记录入画布（补丁层，不改 h3-canvas.js 基线）
 *
 * 一次生成结束后，基线的 apply*Result 只把 URL / 提示词 / 种子 / 模型名写进节点；
 * 「生成工具里选了什么」（resolution、output_route、比例档位、时长、seed…）和
 * 「这次到底出了几张、分别是一采还是二采」（result.items 的 label/route）都被丢掉了。
 *
 * 这里只拦任务轮询的 GET 响应：后端 task 里同时带着 request（含用户点选时的
 * ui_options / vars / params / snapshot）与 result（含全量 items）。拿到之后把两者
 * 合成一条 gen 记录写进画布节点对象，再借 __h3.scheduleSave 走基线那条整体 PUT 落盘。
 * 这样字段会一直留在画布 JSON 里，后续用户拖节点、改提示词触发的下一次保存不会把它冲掉。
 *
 * 不复制任何生成逻辑、不改基线 DOM；刷新页面后 resumePendingTasks 轮询到成功时同样会补记。
 */
(function () {
  'use strict';

  var TASK_URL = /\/api\/(?:gen\/tasks|canvas-comfy-tasks)\/([^/?#]+)(?:[?#].*)?$/;
  var HISTORY_MAX = 20;
  var seen = Object.create(null);
  var originalFetch = window.fetch;

  function clean(value, depth) {
    depth = depth || 0;
    if (value === null || typeof value === 'string' || typeof value === 'number' ||
        typeof value === 'boolean') return value;
    if (depth >= 2) return String(value);
    if (Array.isArray(value)) return value.slice(0, 12).map(function (item) {
      return clean(item, depth + 1);
    });
    if (value && typeof value === 'object') {
      var out = {};
      Object.keys(value).slice(0, 16).forEach(function (key) {
        out[key] = clean(value[key], depth + 1);
      });
      return out;
    }
    return String(value);
  }

  function optionsOf(req) {
    // ui_options 是用户点选时的原值（resolution='1344x768' 还没被展开成 width/height）；
    // vars 是后端归一化后的标准变量名，补上没有出现在原值里的那些。
    var out = clean(req.ui_options || {}) || {};
    var vars = clean(req.vars || {}) || {};
    Object.keys(vars).forEach(function (key) {
      if (!(key in out)) out[key] = vars[key];
    });
    if (req.output_route) out.output_route = req.output_route;
    return out;
  }

  function itemsOf(result) {
    var items = Array.isArray(result.items) ? result.items : [];
    var mapped = items.map(function (item) {
      return {
        url: item.url || '', kind: item.kind || '', name: item.name || '',
        label: item.label || '', route: item.route || '',
        node_id: item.node_id || '', class_type: item.class_type || ''
      };
    });
    if (mapped.length) return mapped;
    // 老任务/云端通道可能只回分桶 URL，没有 items
    ['images', 'videos', 'audios', 'texts'].forEach(function (bucket) {
      (result[bucket] || []).forEach(function (url) {
        mapped.push({ url: url, kind: bucket.replace(/s$/, ''), name: '', label: '',
                      route: '', node_id: '', class_type: '' });
      });
    });
    return mapped;
  }

  function recordOf(task, node) {
    var req = task.request || {};
    var result = task.result || {};
    var snap = req.snapshot || {};
    var items = itemsOf(result);
    return {
      schema: 'canvas-gen-record/v1',
      at: new Date().toISOString(),
      task_id: task.id || task.task_id || '',
      snapshot_id: task.snapshot_id || result.snapshot_id || '',
      prompt_id: task.prompt_id || '',
      canvas_id: snap.canvas_id || '',
      node_id: snap.node_id || '',
      segment_id: snap.segment_id || '',
      label: snap.label || '',
      model: {
        id: req.model_id || '',
        provider: req.provider || '',
        workflow: typeof req.workflow_json === 'string' ? req.workflow_json : '',
        label: (node.customModel &&
                (node.customModel.label || node.customModel.name || node.customModel.id)) || ''
      },
      prompt: req.prompt || result.prompt || '',
      options: optionsOf(req),
      vars: clean(req.vars || {}),
      params: clean(req.params || {}),
      output_route: req.output_route || (req.ui_options || {}).output_route || '',
      content: {
        items: items,
        images: (result.images || []).slice(0, 40),
        videos: (result.videos || []).slice(0, 40),
        audios: (result.audios || []).slice(0, 40),
        texts: (result.texts || []).slice(0, 40)
      },
      count: items.length
    };
  }

  function capture(task) {
    if (!task || task.status !== 'succeeded' || !task.result) return;
    var id = String(task.id || task.task_id || '');
    if (id && seen[id]) return;
    var h3 = window.__h3;
    if (!h3 || !h3.state || typeof h3.nodeById !== 'function') return;
    var snap = (task.request || {}).snapshot || {};
    var nodeId = snap.node_id;
    if (!nodeId) return;                      // 模型应用页没绑画布节点，不硬塞
    var doc = h3.state.canvas || {};
    if (snap.canvas_id && doc.id && String(doc.id) !== String(snap.canvas_id)) return;
    var node = h3.nodeById(nodeId);
    if (!node) return;
    var record = recordOf(task, node);
    node.gen = record;                        // 最后一次：工具选项 + 全部内容
    var history = (Array.isArray(node.genHistory) ? node.genHistory : []).filter(function (item) {
      return item && item.task_id !== record.task_id;
    });
    history.unshift(record);
    node.genHistory = history.slice(0, HISTORY_MAX);
    if (typeof h3.scheduleSave === 'function') h3.scheduleSave();
    if (id) seen[id] = true;
    window.dispatchEvent(new CustomEvent('canvas:gen-record', {
      detail: { node_id: nodeId, record: record }
    }));
  }

  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    var match = method === 'GET' && TASK_URL.test(url);
    var response = originalFetch.apply(this, arguments);
    if (!match) return response;
    // clone 后再读：基线 jsonFetch 还要对原 response 调一次 .json()
    return response.then(function (res) {
      if (!res || !res.ok || typeof res.clone !== 'function') return res;
      return res.clone().json().then(function (task) {
        try { capture(task); } catch (err) {
          console.warn('[canvas-gen-capture] 写画布失败', err);
        }
        return res;
      }, function () { return res; });
    });
  };

  // 排障 / 自动化测试：不改基线也能取到某节点最后一次生成记录
  window.__genCapture = {
    last: function (nodeId) {
      var h3 = window.__h3;
      var node = h3 && h3.nodeById && h3.nodeById(nodeId);
      return node ? (node.gen || null) : null;
    },
    record: recordOf,
    capture: capture
  };
})();
