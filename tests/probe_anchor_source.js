/* 接续源补丁层的探针（node tests/probe_anchor_source.js）。
 *
 * 只切 h3-anchor-source.js 里那段纯逻辑（锚点规格 / 节点读写 / 提交体注入），
 * 不复制实现 —— 复制就会漂。
 *
 * 钉的是 2026-11-21 真机踩到的那一条：`patchBody` 曾经只认 `body.type === 'minimax-h3'`，
 * 而画布走目录组装后提交体是 `builtin/h3-anchor`（builtin_apps 的 request 没写 type，
 * resource_spec 退回工具 id）。接续源因此整段没被注入，提交到契约校验才报
 * `缺少必填参数：接续源视频（context_video）`，报错位置离真因隔了整整一层。
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const FILE = path.join(__dirname, '..', 'static', 'js', 'h3-anchor-source.js');
const src = fs.readFileSync(FILE, 'utf8');

function slice(startMark, endMark) {
  const from = src.indexOf(startMark);
  const to = src.indexOf(endMark, from + startMark.length);
  if (from < 0 || to < 0) throw new Error('源码里找不到 ' + startMark + ' … ' + endMark);
  return src.slice(from, to);
}

const code = slice("'use strict';", '/* ------------------------------------------------------------ 提交体注入 */')
  + slice('const warned = new Set();', '/* 包一层 fetch。');

const TPL = 'canvas/WF-15-h3-anchor-continuation.json';

function boot(nodes) {
  const byId = {};
  nodes.forEach((n) => { byId[n.id] = n; });
  const win = {
    __h3: {
      state: { nodes },
      nodeById: (id) => byId[id] || null,
      scheduleSave: () => { win.__saved = (win.__saved || 0) + 1; },
      uiSpec: () => ({ defaults: { anchor: { workflow: TPL, label: '段间接续', slot: '900.file' } } })
    }
  };
  const doc = { getElementById: () => null };
  const api = new Function('window', 'document', 'fetch', 'location',
    code + '\n;return { patchBody, anchorSpec, anchorNode, anchorOf, setAnchor };')(
    win, doc, () => Promise.reject(new Error('探针不该真的发请求')),
    { origin: 'http://127.0.0.1:3200' });
  return { api, win, node: nodes[0] };
}

function body(type, over) {
  return JSON.stringify(Object.assign({
    type,
    workflow_json: TPL,
    params: { '138': { value: '续写镜头' } },
    snapshot: { canvas_id: 'cv', node_id: 'H3-C03', label: 'H3-C03' }
  }, over || {}));
}

(async () => {
  const anchorNode = {
    id: 'H3-C03', type: 'minimax', workflow: TPL,
    anchor: { url: '/api/view?filename=prev.mp4&type=input', nodeId: 'H3-C02', name: '笑看人生-现代1' }
  };

  // ---- 1. 目录组装通道（builtin/h3-anchor）：本轮真机 400 的那条 ----
  {
    const { api } = boot([anchorNode]);
    const out = await api.patchBody(body('builtin/h3-anchor'));
    assert.ok(out, 'builtin/h3-anchor 提交体必须被注入（否则契约校验报缺 context_video）');
    const got = JSON.parse(out);
    assert.deepStrictEqual(got.params['900'], { file: 'prev.mp4' },
      '接续源要写进 900.file');
    assert.deepStrictEqual(got.params['138'], { value: '续写镜头' }, '原有参数不能被动');
    assert.strictEqual(got.workflow_json, TPL, '模板不能被改');
  }

  // ---- 2. 旧引擎通道（minimax-h3）仍然要认 ----
  {
    const { api } = boot([anchorNode]);
    const out = await api.patchBody(body('minimax-h3'));
    assert.ok(out, 'minimax-h3 通道不能因为放宽判断而失效');
    assert.deepStrictEqual(JSON.parse(out).params['900'], { file: 'prev.mp4' });
  }

  // ---- 3. 以后自定义上传的 H3 工具（custom/xxx）也不该因为 type 不同被丢掉 ----
  {
    const { api } = boot([anchorNode]);
    const out = await api.patchBody(body('custom/my-h3-anchor'));
    assert.ok(out, 'type 只描述执行通道，不该决定接续源注不注入');
  }

  // ---- 4. 没有接续源：一个字都不改 ----
  {
    const plain = { id: 'H3-C04', type: 'minimax', workflow: TPL };
    const { api } = boot([plain]);
    assert.strictEqual(await api.patchBody(body('builtin/h3-anchor')), null,
      '节点上没设接续源就不该注入');
  }

  // ---- 5. 模板被手动换掉：不注入（注入 900 会被 apply_params 静默丢弃）----
  {
    const wrong = { id: 'H3-C03', type: 'minimax', workflow: 'canvas/WF-14-h3-lipsync-canvas.json',
                    anchor: anchorNode.anchor };
    const { api } = boot([wrong]);
    const out = await api.patchBody(body('builtin/h3-anchor',
      { workflow_json: 'canvas/WF-14-h3-lipsync-canvas.json' }));
    assert.strictEqual(out, null, '模板不是接续模板时要拦住（否则用户以为钉住了）');
  }

  // ---- 6. 不是 JSON / 没有 node_id：直接放过 ----
  {
    const { api } = boot([anchorNode]);
    assert.strictEqual(await api.patchBody('not json'), null);
    assert.strictEqual(await api.patchBody(JSON.stringify({ type: 'builtin/h3-anchor' })), null,
      'snapshot 里没有 node_id 就认不出是哪个节点');
  }

  // ---- 7. 锚点规格仍从 __h3 的 uiSpec 读，不写死节点号 ----
  {
    const { api } = boot([anchorNode]);
    assert.strictEqual(api.anchorSpec().node, '900');
    assert.strictEqual(api.anchorNode(), '900');
    assert.strictEqual(api.anchorSpec().workflow, TPL);
  }

  // ---- 8. 清除接续源：不能把节点留在「接续模板 + 没有接续源」这种必错状态 ----
  {
    // 用户先选了段间接续模板，再挂接续源：anchorPrevWorkflow 就是接续模板本身
    const stuck = { id: 'H3-C03', type: 'minimax', workflow: TPL,
                    anchorPrevWorkflow: TPL, anchor: anchorNode.anchor };
    const { api } = boot([stuck]);
    api.setAnchor(stuck, null);
    assert.strictEqual(stuck.anchor, undefined, '接续源要清掉');
    assert.strictEqual(stuck.workflow, undefined,
      '回不去的模板别硬塞回去（留着 WF-15 一定报缺 context_video），交给画布默认模板');
    assert.strictEqual(stuck.anchorPrevWorkflow, undefined);
  }
  {
    // 从普通模板切过来的：清掉接续源要回到原来那条模板
    const normal = { id: 'H3-C05', type: 'minimax', workflow: 'canvas/WF-14-h3-lipsync-canvas.json' };
    const { api } = boot([normal]);
    api.setAnchor(normal, { url: '/api/view?filename=a.mp4&type=input', nodeId: 'H3-C02', name: 'A' });
    assert.strictEqual(normal.workflow, TPL, '挂接续源要切到接续模板');
    assert.strictEqual(normal.anchorPrevWorkflow, 'canvas/WF-14-h3-lipsync-canvas.json');
    api.setAnchor(normal, null);
    assert.strictEqual(normal.workflow, 'canvas/WF-14-h3-lipsync-canvas.json',
      '清掉接续源要还原成原来那条模板');
  }
  {
    // 模板自带锚点链：workflow 归模板管，清接续源不许动它
    const builtin = { id: 'H3-C06', type: 'minimax', workflow: 'canvas/MT-B4.json',
                      anchorBuiltin: true, anchor: anchorNode.anchor };
    const { api } = boot([builtin]);
    api.setAnchor(builtin, null);
    assert.strictEqual(builtin.workflow, 'canvas/MT-B4.json', '内置锚点链模板不能被改');
  }

  console.log('接续源补丁层 OK（builtin/h3-anchor 注入 / 旧通道 / 无锚点 / 模板不符）');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
