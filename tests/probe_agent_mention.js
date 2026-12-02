/* 聊天框 `@` 引用的前端探针（node tests/probe_agent_mention.js）。
 *
 * 从 global-agent.js 里原样切出纯逻辑段执行，不复制实现（复制就会漂）：
 *   1. mentionQueryAt —— 什么时候算「正在 @ 输入」，邮箱/换行不弹
 *   2. matchMentions  —— 候选排序与前缀优先
 *   3. liveRefs       —— 正文删掉 token 后引用必须失效（不留鬼影）
 *   4. mentionSummary —— 文案与 app/agent_mentions.py 的 digest() 对齐
 *
 * 第 4 条是最容易漂的一处：本轮输入由服务端拼，历史正文由浏览器写，
 * 两边格式一旦分叉，模型读同一段指代会得到两种说法。这里钉死一段样例，
 * Python 侧 tests/test_agent_mentions.py 钉同一段。
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const FILE = path.join(__dirname, '..', 'static', 'js', 'global-agent.js');
const src = fs.readFileSync(FILE, 'utf8');

function slice(startMark, endMark) {
  const from = src.indexOf(startMark);
  const to = src.indexOf(endMark, from + startMark.length);
  if (from < 0 || to < 0) throw new Error('源码里找不到 ' + startMark + ' … ' + endMark);
  return src.slice(from, to);
}

const api = new Function(slice('var MENTION_MAX', 'function kindOfFile(') +
  '\n;return { mentionQueryAt, matchMentions, liveRefs, mentionSummary, MENTION_MAX };')();

// nodeImage 在候选面板那一段（不在上面这个切片里），单独切出来测。
const nodeImage = new Function(slice('function nodeImage(', '/* 画布节点：选中节点排最前') +
  '\n;return nodeImage;')();

// ---- 1. 触发时机 ----
assert.deepStrictEqual(api.mentionQueryAt('@', 1), { start: 0, query: '' });
assert.deepStrictEqual(api.mentionQueryAt('你好 @视频', 7), { start: 3, query: '视频' });
assert.deepStrictEqual(api.mentionQueryAt('（@图）', 3), { start: 1, query: '图' },
  '中文标点后也该认');
assert.strictEqual(api.mentionQueryAt('a@b.com', 7), null, '邮箱不该弹面板');
assert.strictEqual(api.mentionQueryAt('obj@x', 5), null, '标识符里的 @ 不该弹面板');
assert.strictEqual(api.mentionQueryAt('@首帧\n第二行', 6), null, '查询跨行就按普通文字处理');
assert.strictEqual(api.mentionQueryAt('@首帧参考图 换成夜景', 12), null,
  '名字后面已经有空格 / 接着写句子：不许再弹（否则 query 会把整句吞进去）');
assert.strictEqual(api.mentionQueryAt('@首帧参考图 ', 7), null, '候选选完补了空格也该收起');
assert.deepStrictEqual(api.mentionQueryAt('第一行\n@第二行', 8), { start: 4, query: '第二行' },
  '行首的 @ 该触发（不是跨行）');
assert.strictEqual(api.mentionQueryAt('@' + 'x'.repeat(30), 31), null, '超长当作普通文字');
assert.deepStrictEqual(api.mentionQueryAt('@ab', 1), { start: 0, query: '' },
  '光标刚落在 @ 后面时 query 是空的（还没输入字符）');
assert.deepStrictEqual(api.mentionQueryAt('@ab', 2), { start: 0, query: 'a' },
  'query 只取光标之前那一段，别把后面的字也算进候选过滤');
assert.strictEqual(api.mentionQueryAt('', 0), null);
assert.strictEqual(api.mentionQueryAt(null, null), null);

// ---- 2. 候选排序 ----
const nodes = [
  { kind: 'node', id: 'n1', type: 'video', name: '视频合成台', prompt: '把两段接起来' },
  { kind: 'node', id: 'n2', type: 'image', name: '首帧参考图', prompt: '红衣背影' },
  { kind: 'node', id: 'n3', type: 'prompt', name: '提示词', prompt: '视频风格：胶片' }
];
let hits = api.matchMentions(nodes, '视频');
assert.deepStrictEqual(hits.map((x) => x.id), ['n1', 'n3'], '名称前缀命中要排在提示词命中前');
hits = api.matchMentions(nodes, '参考');
assert.deepStrictEqual(hits.map((x) => x.id), ['n2']);
hits = api.matchMentions(nodes, 'n3');
assert.deepStrictEqual(hits.map((x) => x.id), ['n3'], 'id 也要能搜');
assert.deepStrictEqual(api.matchMentions(nodes, '不存在的').length, 0);
assert.strictEqual(api.matchMentions(nodes, '').length, 3);
const many = Array.from({ length: 20 }, (_, i) => ({ kind: 'node', id: 'n' + i, name: '节点' + i }));
assert.strictEqual(api.matchMentions(many, '').length, api.MENTION_MAX, '空查询也要封顶');

// ---- 3. 引用跟着正文走 ----
const refs = [
  { kind: 'node', id: 'n1', name: '视频合成台', token: '@视频合成台' },
  { kind: 'node', id: 'n1', name: '视频合成台', token: '@视频合成台' },
  { kind: 'asset', id: 'a1', name: '街景.png', token: '@街景.png', url: '/assets/a1.png' }
];
let live = api.liveRefs(refs, '把 @视频合成台 的参考图换掉');
assert.deepStrictEqual(live.map((x) => x.id), ['n1'], '同一对象只留一条，且没 @ 的素材被丢掉');
live = api.liveRefs(refs, '@视频合成台 @街景.png 都用上');
assert.deepStrictEqual(live.map((x) => x.id), ['n1', 'a1']);
assert.deepStrictEqual(api.liveRefs(refs, '正文里没提任何对象'), []);
assert.deepStrictEqual(api.liveRefs(null, '@x'), []);

// ---- 4. 文案与服务端一致 ----
const summary = api.mentionSummary([
  { kind: 'node', id: 'node_ab12', name: '首帧参考图', type: 'image',
    xy: '120,340', prompt: '红衣背影，\n 街景' },
  { kind: 'asset', id: 'asset_9f8', name: '街景.png', assetKind: 'image',
    url: '/assets/img/x.png' }
]);
const EXPECT = [
  '【用户 @ 点名的对象】（工具参数里的 node_id / asset_id 直接用这里的 id，不要猜）',
  '- 节点 node_ab12 [image]「首帧参考图」 坐标(120,340) 提示词：红衣背影， 街景',
  '- 素材 asset_9f8（image）街景.png 地址：/assets/img/x.png'
].join('\n');
assert.strictEqual(summary, EXPECT, '文案必须与 app/agent_mentions.py 的 digest() 一致');
assert.strictEqual(api.mentionSummary([]), '');
assert.strictEqual(api.mentionSummary(null), '');

// ---- 5. 引用图片节点：图地址必须跟着 ref 走 ----
/* 用户实测：@ 了一个图片节点，助手回「我看不到图片内容，工具只返回元数据」。
   那不是模型推脱：@ 只发了 id + 文字，`node.get` 也不返像素。图地址必须在
   ref 里带上去，后端才有东西可编码。取图优先级和画布本身保持一致。 */
assert.strictEqual(nodeImage({ finalUrl: '/assets/output/a.png',
  images: ['/assets/output/b.png'] }), '/assets/output/a.png',
  'finalUrl 是用户选定的成片，优先于版本池里的历史图');
assert.strictEqual(nodeImage({ images: ['/assets/a.png', { url: '/assets/b.png' }] }),
  '/assets/b.png', '没有 finalUrl 就取版本池最后一张，元素可能是对象');
assert.strictEqual(nodeImage({ images: [{ path: '/assets/c.png' }] }), '/assets/c.png');
assert.strictEqual(nodeImage({}), '');
assert.strictEqual(nodeImage(null), '');

// ---- 6. 接线：面板/胶囊真的挂上了 ----
for (const token of ['gaMention', 'gaRefs', 'data-mi', 'data-locate', 'data-rref-rm',
  'syncMention', 'pickMention', "mentions: opts.refs", 'liveRefs(state.refs',
  'asset-manager.html#asset=', 'node.focus',
  'IMAGE_NODE_TYPES', 'image: pic ? nodeImage(n)', "image: item.image || ''",
  /* 候选名必须跟画布卡片同源（nodeTitle）：自己拼 n.name||n.title 会把
     comfy_xxx.png 这种裸文件名顶到用户改的标题前面，按卡片名打 @ 搜不到 */
  'window.__h3.nodeTitle', 'extra: raw && raw !== name']) {
  assert.ok(src.indexOf(token) >= 0, '接线缺 ' + token);
}
const css = fs.readFileSync(path.join(__dirname, '..', 'static', 'css', 'global-agent.css'), 'utf8');
for (const token of ['.ga-mention', '.ga-mi.on', '.ga-mi-locate', '.ga-ref', '.ga-ref-rm']) {
  assert.ok(css.indexOf(token) >= 0, '样式缺 ' + token);
}

console.log('probe_agent_mention ok');
