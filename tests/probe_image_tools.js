/* 图片工具清单与请求组装的前端探针（node tests/probe_image_tools.js）。
 *
 * 为什么不写成浏览器测试：e2e 走标准库 HTTP，不跑前端；这里只验证几段纯逻辑，
 * 从 h3-canvas.js 里原样切出来执行，不复制实现（复制就会漂）：
 *   1. applyImageTools —— 目录条目 → 画布用的 IMAGE_MODELS（runnable 过滤、短名去重）
 *   2. buildImageBody  —— 只走 /resources/compose，没有目录条目就直接报错
 *   3. imageEmptyHint  —— 卡片空态文案跟着服务端算出的模式/冲突说，不按模型再猜一遍
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const FILE = path.join(__dirname, '..', 'static', 'js', 'h3-canvas.js');
const src = fs.readFileSync(FILE, 'utf8');

function slice(startMark, endMark) {
  const from = src.indexOf(startMark);
  const to = src.indexOf(endMark, from + startMark.length);
  if (from < 0 || to < 0) throw new Error('源码里找不到 ' + startMark + ' … ' + endMark);
  return src.slice(from, to);
}

/* 目录真实返回的字段（见 app/resource_spec.py tools_for）：两个 krea2 故意撞短名，
   其中 custom/krea2 没有 request（runnable=false），不该出现在画布下拉里。 */
const rows = [
  { id: 'img/krea2-t2i', key: 'krea2', name: 'Krea2 文生图 · 8 步',
    workflow: 'canvas/IMG-Krea2-t2i.json', modes: ['t2i'], needs_source: false,
    steps: 8, default: true, runnable: true, compatible: true,
    base_lora: true, base_lora_match: { unet: 'krea', lora: 'krea' } },
  { id: 'custom/krea2', key: 'krea2', name: '已接入的 Krea2',
    workflow: 'canvas/IMG-Krea2-t2i.json', modes: [], needs_source: false,
    steps: 0, default: false, runnable: false, compatible: true },
  { id: 'img/krea2-edit', key: 'krea2-edit', name: 'Krea2 单图编辑',
    workflow: 'canvas/WF-02-edit-single.json', modes: ['edit'], needs_source: true,
    steps: 10, default: false, runnable: true, compatible: true }
];

/* 画布启动前 IMAGE_MODELS 是空的 —— 没有内置兜底副本 */
const models = [];
const apply = new Function('IMAGE_MODELS', 'rows', slice('function applyImageTools', 'async function syncImageTools')
  + '\n return applyImageTools(rows);');
const ok = apply(models, rows);
assert.strictEqual(ok, true, '有可用条目时应返回 true');
assert.deepStrictEqual(models.map(m => m.key), ['krea2', 'krea2-edit'], '短名撞车时先到先得，runnable=false 的跳过');
assert.strictEqual(models[0].fromCatalog, true);
assert.strictEqual(models[0].catalogId, 'img/krea2-t2i');
assert.strictEqual(models[0].default, true);
assert.strictEqual(models[0].baseLora, true, '基座能力来自目录的 request.base_lora');
assert.deepStrictEqual(models[0].baseLoraMatch, { unet: 'krea', lora: 'krea' });
assert.strictEqual(models[1].mode, 'edit');
assert.strictEqual(models[1].needsSource, true);

/* 目录没有 runnable 条目：返回 false 且不碰 IMAGE_MODELS（启动链路据此 toast 报错） */
const kept = [{ key: 'stale', label: '不应被删掉或替换' }];
assert.strictEqual(apply(kept, [{ key: 'k', label: 'k', runnable: false }]), false,
  '目录没有 runnable 条目时返回 false');
assert.deepStrictEqual(kept.map(m => m.key), ['stale'], 'false 时不改写调用方的清单');

/* buildImageBody：一律调 compose，把 values 原样递过去 */
const calls = [];
const fakeFetch = (url, opt) => {
  calls.push({ url, body: JSON.parse(opt.body) });
  return Promise.resolve({
    ok: true, tool: { ops: ['base_lora'] },
    body: { workflow_json: 'canvas/IMG-Krea2-t2i.json', type: 'krea2',
            params: { '1': { text: '猫' } } },
    missing: []
  });
};
const noUpload = () => Promise.reject(new Error('不该上传'));
const build = new Function('jsonFetch', 'uploadToComfy', 'CLIENT_ID', 'needsSourceOf',
  slice('async function buildImageBody', 'async function runImage') + '\n return buildImageBody;');

(async () => {
  const body = await build(fakeFetch, noUpload, 'cid', m => !!m.needsSource)(
    { id: 'n1', imageModel: 'krea2' },
    { key: 'krea2', label: 'Krea2', catalogId: 'img/krea2-t2i', fromCatalog: true, needsSource: false },
    { prompt: '猫', seed: 7, d: { w: 512, h: 512 }, editSource: '' });
  assert.strictEqual(calls[0].url, '/api/canvas/resources/compose');
  assert.strictEqual(calls[0].body.tool, 'img/krea2-t2i');
  assert.strictEqual(calls[0].body.values.prompt, '猫');
  assert.strictEqual(calls[0].body.values.width, 512);
  assert.strictEqual(calls[0].body.values.source, undefined, '文生图不该带底图');
  assert.strictEqual(body.client_id, 'cid');

  /* 缺参：服务的 missing 要炸出来，不能静默丢；编辑类先上传底图再带上文件名 */
  const missFetch = (url, opt) => {
    const sent = JSON.parse(opt.body);
    assert.strictEqual(sent.values.source, 'comfy-1.png', '底图要先传到 ComfyUI 再递文件名');
    return Promise.resolve({ ok: true, body: { params: {} }, missing: ['source'] });
  };
  const upload = (u) => Promise.resolve('comfy-1.png');
  await assert.rejects(
    build(missFetch, upload, 'cid', () => true)(
      { id: 'n2' },
      { key: 'qwen21-edit', label: 'Qwen 编辑', catalogId: 'img/qwen21-edit', fromCatalog: true, needsSource: true },
      { prompt: '改', seed: 1, d: { w: 512, h: 512 }, editSource: 'http://x/a.png' }),
    /缺少参数：source/);

  /* 没有目录条目（fromCatalog 缺失）：明确报错，不再按工作流文件名拼一份请求体 */
  await assert.rejects(
    build(() => Promise.reject(new Error('不该调接口')), noUpload, 'cid', () => false)(
      { id: 'n3' },
      { key: 'krea2', label: '内置', workflow: 'canvas/IMG-Krea2-t2i.json', type: 'krea2', steps: 8 },
      { prompt: '离线', seed: 3, d: { w: 512, h: 288 }, editSource: '' }),
    /生成目录不可用/);

  /* imageEmptyHint：卡上的字必须和服务端算出的模式/冲突一致。
     以前这里只看「模型是不是编辑型」，于是出现「角标写文生图、卡上写待编辑」——
     截图里那个节点就是这么来的：选了只做编辑的模型、又没接底图。 */
  const hint = new Function('resolvedOf', 'isEditModel', 'imageModelOf',
    slice('function imageEmptyHint', 'function applyImageTools') + '\n return imageEmptyHint;');
  const model = m => m || {};
  const call = (res, im) => hint(() => res, x => !!(x && x.mode === 'edit'), () => model(im))({ id: 'n1' });

  assert.strictEqual(call(null, { mode: 'edit' }), '待编辑 · 需一张底图',
    '拿不到分析结果时退回按模型判断');
  assert.strictEqual(call(null, { mode: 't2i' }), '待生成图片');
  assert.strictEqual(
    call({ mode: 'edit', refs: { ready: { images: 1 } }, conflicts: [] }),
    '待编辑 · 底图已就绪', '接了底图就别再说「需一张底图」');
  assert.strictEqual(
    call({ mode: 'edit', refs: { ready: { images: 0 } }, conflicts: [] }),
    '待编辑 · 需一张底图', '连了但上游还没出图，仍是缺底图');
  assert.strictEqual(
    call({ mode: 't2i', conflicts: [{ code: 'tool_mode_unsupported' }], tool: { modes: ['edit'] } }),
    '先接一张底图 · 该模型只做编辑', '编辑模型 + 没底图：给可执行的下一步，别复述「待编辑」');
  assert.strictEqual(
    call({ mode: 't2i', conflicts: [{ code: 'tool_mode_unsupported' }], tool: { modes: ['t2i', 'edit'] } }),
    '换一个模型 · 它不支持文生图');
  assert.strictEqual(call({ mode: 't2i', conflicts: [], tool: { modes: ['t2i'] } }), '待生成图片');

  /* 卡片模板只调 imageEmptyHint，不许再内联一份 isEditModel 判断 */
  const card = slice('function nodeHTML', 'function portPoint');
  assert.ok(card.includes('imageEmptyHint(n)'), '卡片空态文案要读 imageEmptyHint');
  assert.ok(!/h3-ph.*isEditModel\(imageModelOf\(n\)\)/.test(card),
    '卡片里不许再按模型直接写「待编辑 · 需一张底图」');

  console.log('probe_image_tools: ok');
})().catch(err => { console.error(err); process.exit(1); });
