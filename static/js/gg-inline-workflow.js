/* 补丁层 新增组件：画布节点自带工作流（内嵌工作流提交）
 *
 * 背景：画布的视频节点平时只存一个模板名（`n.workflow` 是个字符串），
 * 提交时把这个字符串发给 `/api/canvas-comfy-tasks`，由后端去读磁盘上的模板。
 * 「复刻画布」希望一张画布导出后自带工作流，不依赖 `workflows/canvas/` 里还有那份文件，
 * 于是把整份 API 图存在节点的 `workflowInline` 上。
 *
 * 做法：包一层 window.fetch，只拦 `/api/canvas-comfy-tasks` 的 POST：
 * 请求体里 `snapshot.node_id` 指向的节点如果有 `workflowInline`（对象），
 * 就把 `workflow_json` 从「模板名」换成「整份工作流」。
 * 后端 `app/workflows.py::build_workflow` 本来就支持 `workflow_json` 是 dict（inline），
 * 所以这里不动任何后端代码，也不动 h3-canvas.js 一行。
 *
 * 冲突处理：`h3-anchor-source.js` 也包了 fetch，两层是链式的，互不覆盖。
 * 关掉的办法：节点上删掉 `workflowInline`，或把 `window.__ggInlineWorkflow.off = true`。
 */
(function () {
  'use strict';

  const API = '/api/canvas-comfy-tasks';
  const api = { off: false, hits: 0, seedHits: 0, lastNode: '', lastSeedVia: '' };
  window.__ggInlineWorkflow = api;

  function isWorkflowObject(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    const keys = Object.keys(value);
    if (!keys.length) return false;
    const first = value[keys[0]];
    return !!(first && typeof first === 'object' && first.class_type);
  }

  function nodeById(id) {
    try {
      return (window.__h3 && window.__h3.nodeById) ? window.__h3.nodeById(id) : null;
    } catch (err) {
      return null;
    }
  }

  /* 前端把参数按「写死的节点号」发出来（h3-canvas.js 里 params['129'] 之类），
   * 内嵌图不一定用同一套节点，这里做两处对齐：
   *   1. 种子：RandomNoise(129) 出 NOISE，采样器要 INT。优先搬到 261.seed；
   *      换一份图、没有 261 时，退化为「扫所有带字面量 seed 的节点」逐个搬
   *      （值必须是数字/数字字符串——连线形式 ["129",0] 不能碰，那是 NOISE）。
   *   2. 尺寸：前端每次都发 115（ResolutionSelector）的 aspect/megapixels，
   *      复刻图的宽高是写死的，丢掉这条补丁。
   */
  function literalSeedNodes(workflow) {
    const out = [];
    Object.keys(workflow || {}).forEach(function (id) {
      const node = workflow[id];
      if (!node || node.class_type === 'RandomNoise') return;
      const value = (node.inputs || {}).seed;
      if (typeof value === 'number') { out.push(id); return; }
      if (typeof value === 'string' && value !== '' && Number.isFinite(Number(value))) out.push(id);
    });
    return out;
  }

  function alignParams(params, workflow) {
    if (!params || typeof params !== 'object') return;
    const seedPatch = params['129'];
    if (seedPatch && Number.isFinite(Number(seedPatch.noise_seed))) {
      const seed = Number(seedPatch.noise_seed);
      const targets = workflow['261'] ? ['261'] : literalSeedNodes(workflow);
      targets.forEach(function (id) {
        params[id] = Object.assign({}, params[id], { seed: seed });
        api.seedHits += 1;
      });
      if (targets.length && !workflow['261']) api.lastSeedVia = targets.join(',');
    }
    if (!workflow['115']) delete params['115'];
  }

  /* 只改这一种请求，别的一律原样放过 */
  function maybeRewrite(input, init) {
    if (api.off) return null;
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (!url || url.indexOf(API) < 0) return null;
    const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    if (method !== 'POST') return null;
    const raw = init && init.body;
    if (typeof raw !== 'string') return null;

    let body;
    try {
      body = JSON.parse(raw);
    } catch (err) {
      return null;
    }
    if (!body || typeof body !== 'object') return null;

    const nodeId = ((body.snapshot || {}).node_id) || '';
    const node = nodeId ? nodeById(nodeId) : null;
    if (!node || !isWorkflowObject(node.workflowInline)) return null;
    if (typeof body.workflow_json !== 'string') return null;   // 已经是 inline，别重复处理

    body.workflow_json = node.workflowInline;
    alignParams(body.params, node.workflowInline);
    api.hits += 1;
    api.lastNode = nodeId;
    console.info('[gg-inline-workflow] 用节点内嵌工作流提交：' + nodeId +
                 '（' + Object.keys(node.workflowInline).length + ' 个节点）');
    return JSON.stringify(body);
  }

  const original = window.fetch;
  if (typeof original !== 'function') return;

  window.fetch = function patchedFetch(input, init) {
    const rewritten = maybeRewrite(input, init);
    if (rewritten == null) return original.apply(this, arguments);
    const options = Object.assign({}, init, { body: rewritten });
    return original.call(this, input, options);
  };
})();
