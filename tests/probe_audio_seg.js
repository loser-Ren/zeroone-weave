/* 音频自动分段的前端探针（node tests/probe_audio_seg.js）。
 *
 * 从 canvas-audio-tools.js 里原样切出纯逻辑段执行，不复制实现（复制就会漂）：
 *   1. segsFrom        —— 切点 → 段落边界（拖完切点后列表和提交体都靠它）
 *   2. nearestSilence  —— 拖切点时的闭口吸附（只在半径内吸，不乱跳）
 *
 * 再钉一遍接线：菜单入口、两个接口、导出、产物派生通道。后端算法本身由
 * tests/test_core.py::AudioSegmentTests 覆盖，两边各管一半。
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const FILE = path.join(__dirname, '..', 'static', 'js', 'canvas-audio-tools.js');
const src = fs.readFileSync(FILE, 'utf8');

function slice(startMark, endMark) {
  const from = src.indexOf(startMark);
  const to = src.indexOf(endMark, from + startMark.length);
  if (from < 0 || to < 0) throw new Error('源码里找不到 ' + startMark + ' … ' + endMark);
  return src.slice(from, to);
}

const api = new Function(
  slice('function segsFrom(', 'function segsOf(') +
  '\n' + slice('  /* 吸附半径 0.25s', 'function _clamp(') +
  '\n;return { segsFrom, nearestSilence };')();

// ---- 1. 切点 → 段落 ----
{
  const one = api.segsFrom([], 10);
  assert.strictEqual(one.length, 1, '没有切点就是一段');
  assert.deepStrictEqual([one[0].start, one[0].end, one[0].cut_kind], [0, 10, 'edge']);

  const cuts = [{ t: 10, span: 0.4, kind: 'silence' },
                { t: 20, span: 0.5, kind: 'silence' }];
  const three = api.segsFrom(cuts, 30);
  assert.strictEqual(three.length, 3, '两刀切三段');
  assert.deepStrictEqual(three.map(s => s.start), [0, 10, 20]);
  assert.deepStrictEqual(three.map(s => s.end), [10, 20, 30]);
  assert.deepStrictEqual(three.map(s => s.cut_kind), ['silence', 'silence', 'edge']);
  assert.deepStrictEqual(three.map(s => s.span), [10, 10, 10]);
  assert.strictEqual(three[0].cut_span, 0.4);
  assert.strictEqual(three[2].cut_span, null, '最后一段没有切点，不该编一个宽度出来');

  // 拖到不等长之后，段长必须跟着变（列表里显示的就是这个）
  const uneven = api.segsFrom([{ t: 4.5, span: 0.3, kind: 'silence' }], 13);
  assert.deepStrictEqual(uneven.map(s => s.span), [4.5, 8.5]);
}

// ---- 2. 闭口吸附 ----
{
  const sils = [{ at: 10.0, span: 0.4 }, { at: 20.0, span: 0.5 }];
  assert.strictEqual(api.nearestSilence(sils, 10.2, 0.25).at, 10.0, '0.2s 内应吸住');
  assert.strictEqual(api.nearestSilence(sils, 10.4, 0.25), null, '超出半径不许吸');
  assert.strictEqual(api.nearestSilence(sils, 19.8, 0.25).at, 20.0, '两边都近时取更近的');
  assert.strictEqual(api.nearestSilence([], 5, 0.25), null, '没有闭口就返回 null');
  assert.strictEqual(api.nearestSilence(sils, 19.9, 0.25).span, 0.5);
}

// ---- 3. 接线 ----
for (const token of ['/api/media/audio-segment', '/api/media/audio-split',
  '自动分段…', '__at = { open: open, openSeg: openSeg',
  'data-as="go"', 'segNearestSilence', 'window.__mt.derive', 'SEG_MIN_GAP',
  'asCount', 'segSyncCount']) {
  assert.ok(src.indexOf(token) >= 0, '接线缺 ' + token);
}

// ---- 4. 指定段数 ----
// 段数是创作决策，请求体里只能有一个意图：指定了段数就不发目标段长
const analyzeBody = slice('function segAnalyze(', '/* 把服务端的 segments');
assert.ok(analyzeBody.indexOf('body.count = sst.count') >= 0, '指定段数没进请求体');
assert.ok(/if \(sst\.count\) body\.count = sst\.count;\s*(\/\*[\s\S]*?\*\/\s*)?else if \(sst\.targetSec\)/
  .test(analyzeBody), '指定段数时不该同时发 target_sec');
// 不可行要能退回自动，不能把用户卡在一个 400 上
assert.ok(analyzeBody.indexOf('allowFallback') >= 0 && analyzeBody.indexOf('target.count = 0') >= 0,
  '指定段数不可行时没有退回自动推荐');

// 下拉选项必须吃服务端的可行区间，前端不另算一套（否则「能选但报不可行」）
const countsBody = slice('function segRebuildCounts(', 'function segSyncCount(');
assert.ok(countsBody.indexOf('count_range') >= 0, '段数下拉没吃服务端的 count_range');
assert.ok(countsBody.indexOf('SEG_COUNT_CAP') >= 0, '段数下拉没有上限，长音频会列几百项');
// 段数钉死时目标段长要禁用：两个一起开着只会互相打
assert.ok(/tgt\.disabled = fixed/.test(src), '指定段数时没禁用目标段长');
// 生成入口不能用裁剪那个接口：批量切盘只认 audio-split
const splitBody = slice('function segSplit(', '/* ------------------------- 字段动作');
assert.ok(splitBody.indexOf('/api/media/audio-split') >= 0, 'segSplit 没调 audio-split');
assert.ok(splitBody.indexOf('audio-trim') < 0, 'segSplit 不该走单段裁剪接口');

// 弹窗外壳挂在 body 上，且和裁剪工坊用同一套 .mt-modal
assert.ok(/segModal\.className = 'h3-modal mt-modal'/.test(src), '分段弹窗外壳不对');

console.log('音频分段前端探针 OK');
