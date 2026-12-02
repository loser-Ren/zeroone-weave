/* 全局 AI 助手消息渲染的前端探针（node tests/probe_agent_md.js）。
 *
 * 为什么不写成浏览器测试：e2e 走标准库 HTTP，不跑前端；这里只验证纯文本逻辑，
 * 从 global-agent.js 里原样切出渲染段执行，不复制实现（复制就会漂）：
 *   1. md            —— 表格 / 段落边界 / 代码块 / 列表 / 行内标记
 *   2. splitConclusion —— 尾部问句、表格、列表都不许抬进「结论」卡
 *
 * 样本一是用户实拍故障原文（data/agents.json 里那条 lipsync 报错复盘）：
 * 表格整块漏成 `| 任务 | 类型 | 耗时 |` 一行行竖线，长行还被气泡切掉，
 * 用户的原话就是「这个格式都是乱的」。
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

// 渲染段是自洽的纯函数区（esc → splitConclusion → notConclusion），切出来就能跑。
const code = slice('function esc(', 'function kindOfFile(');
const api = new Function(code + '\n;return { md: md, splitConclusion: splitConclusion };')();
const md = api.md;
const split = api.splitConclusion;

const FAIL_SAMPLE = [
  '最近任务里确实有失败，集中在 h3-lipsync 的音频输入配置上，报错都是同一句：Audio mode lock_source requires drive_audio。',
  '',
  '最近 30 条里能抓到的失败（3 条，均 lipsync 类）：',
  '| 任务 | 类型 | 耗时 | 报错 |',
  '|---|---|---|---|',
  '| task_4b5b1518... | builtin/h3-lipsync | 6s | Audio mode lock_source requires drive_audio |',
  '| task_73b45258... | comfy (h3-lipsync-anchor) | 8s | 同上 |',
  '| task_8fcd37ad... | comfy (h3-lipsync) | 5s | 同上 |',
  '',
  '成功的任务（同一批）：',
  '- task_5432ff5a... builtin/h3-anchor, 216s ✅',
  '- task_37a7df98... builtin/h3-lipsync, 322s ✅',
  '',
  '画布上现在正好有 tsr_xxr1_drive（驱动音 p1，14.4s）这个节点，但画布连线数是 0。',
  '要不要我先把它连到对应的 lipsync 节点上，再重新触发一次生成？'
].join('\n');

/* ---------------- 1. 表格必须渲染成真表格 ---------------- */
const html = md(FAIL_SAMPLE);
assert.ok(html.includes('<div class="ga-table"><table>'), '表格没被识别成表格');
assert.ok(html.includes('<th>任务</th>') && html.includes('<th>报错</th>'), '表头格没渲染');
assert.strictEqual((html.match(/<tr>/g) || []).length, 4, '应为 1 行表头 + 3 行数据，实得 ' +
  (html.match(/<tr>/g) || []).length);
assert.ok(html.includes('<td>task_8fcd37ad...</td>'), '数据格内容丢了');
// 分隔行不能被当成内容渲染出来
assert.ok(!html.includes('---'), '表格分隔行漏到了正文里：还在渲染 |---|');
assert.ok(!/<p>\s*\|/.test(html), '竖线表格行还是被当段落渲染');

/* ---------------- 2. 段落边界：表格不吃掉上下段 ---------------- */
assert.ok(html.includes('<p>最近 30 条里能抓到的失败（3 条，均 lipsync 类）：</p>'),
  '表格前的引导句没独立成段');
assert.ok(html.includes('<p>成功的任务（同一批）：</p>'), '表格后的段落被表格吞掉或粘在一起');
assert.ok(html.indexOf('<p>最近 30 条') < html.indexOf('ga-table'), '表格出现在引导句之前，顺序乱了');

/* ---------------- 3. 列分隔符 / 转义 / 空格的边界 ---------------- */
const edge = md([
  '|a|b|',
  '| :-- | --: |',
  '|1|2|',
  '|带 \\| 竖线|x|'
].join('\n'));
assert.ok(edge.includes('<th>a</th>') && edge.includes('<th>b</th>'), '无空格表格没解析');
assert.strictEqual((edge.match(/<td>/g) || []).length, 4, '转义竖线被误当列分隔');
assert.ok(edge.includes('带 | 竖线'), '\\| 没还原成字面竖线');

/* ---------------- 4. 代码块里的竖线不许触发表格 ---------------- */
const fenced = md(['```bash', 'ps aux | grep node', '```'].join('\n'));
assert.ok(fenced.includes('<pre class="ga-code"') && !fenced.includes('ga-table'),
  '代码块里的管道符被当成了表格');

/* ---------------- 5. 单元格里的 HTML 必须转义 ---------------- */
const xss = md(['| 名字 |', '|---|', '| <img src=x onerror=alert(1)> |'].join('\n'));
assert.ok(!xss.includes('<img src=x'), '单元格 HTML 没转义，存在注入面');
assert.ok(xss.includes('&lt;img'), '转义结果不对');

/* ---------------- 6. 只有表头没有数据行也不塌 ---------------- */
const headOnly = md(['| 任务 |', '|---|'].join('\n'));
assert.ok(headOnly.includes('<th>任务</th>') && headOnly.includes('<tbody></tbody>'), '空表塌了');

/* 7. 分隔行缺失时（模型偶尔只给表头）不许误判成表格 */
const noSep = md(['| 任务 | 类型 |', '下一句普通正文'].join('\n'));
assert.ok(!noSep.includes('ga-table'), '没有分隔行也当表格了');
assert.ok(noSep.includes('<br>') || noSep.includes('下一句普通正文'), '缺分隔行的两行正文丢了');

/* ---------------- 8. 结论卡：问句 / 表格 / 列表都不许抬进结论 ---------------- */
const failed = split(FAIL_SAMPLE);
assert.strictEqual(failed.conclusion, '', '尾部问句被抬进结论卡：' + JSON.stringify(failed.conclusion.slice(0, 40)));
assert.ok(failed.body.indexOf('要不要我先') >= 0, '问句应该留在正文里');

const tableTail = split(['前面几句说明。', '', '中间一句判断。', '',
  '| 任务 | 耗时 |', '|---|---|', '| a | 1s |'].join('\n'));
assert.strictEqual(tableTail.conclusion, '', '表格被抬进结论卡了');

const listTail = split(['先做了两件事。', '', '后面还要看：', '', '- 队列积压', '- 模型缺失'].join('\n'));
assert.strictEqual(listTail.conclusion, '', '列表被抬进结论卡了');

const realConclusion = split([
  '先读画布，再跑到执行端看队列。',
  '',
  '执行端在线，队列里积压 3 条，全部卡在 lipsync 的音频输入上。'
].join('\n'));
assert.ok(realConclusion.conclusion.indexOf('积压 3 条') >= 0, '真正的断言没被当结论');
assert.ok(realConclusion.body.indexOf('先读画布') >= 0, '正文应该只留过程');

// 模型自己写了「结论：」小节时，照小节走
const explicit = split(['过程一段。', '', '## 结论', '缺 drive_audio，先补连线。', '', '## 下一步', '重跑一次。'].join('\n'));
assert.strictEqual(explicit.conclusion, '缺 drive_audio，先补连线。', '显式结论小节没取对');
assert.ok(explicit.body.indexOf('重跑一次') >= 0, '结论小节之后的内容应该回到正文');

console.log('probe_agent_md ok');
