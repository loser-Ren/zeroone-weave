/* 执行端组件的「生成并发」控件探针（node tests/probe_exec_conc.js）。
 *
 * 为什么不用浏览器测：e2e 走标准库 HTTP，不跑前端；而这段控件最容易出的错
 * 是「HTML 拼错 / 状态文案算错 / 打了错接口」——这三样都不需要真浏览器就能钉住。
 * 做法是把 exec-pool.js 整个丢进假 DOM 里跑 mount，喂一份两节点的执行端数据，
 * 然后看它渲染出来的那行字对不对：
 *   1. 控件骨架（模式 / 数量 / 状态 / 说明）真的拼进了挂载点；
 *   2. 并发 3 条 + 2 个执行端 → 提示「最多同时往 2 个执行端压 3 条」；
 *   3. 只有一个执行端时 → 必须出现 OOM 警告（这是这功能唯一的真实风险）；
 *   4. 串行时数量框禁用、显示 1，且说明改成「一次只跑一条」。
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const vm = require('vm');

const FILE = path.join(__dirname, '..', 'static', 'js', 'exec-pool.js');
const src = fs.readFileSync(FILE, 'utf8');

function el(extra) {
  const node = {
    className: '', textContent: '', value: '', max: '', disabled: false,
    classList: { add() {}, remove() {}, contains() { return false; } },
    getAttribute() { return null; }, setAttribute() {}, hasAttribute() { return false; },
    addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; },
  };
  return Object.assign(node, extra || {});
}

function build(conc, nodes) {
  const nodesOut = [];   // 记录 fetch 打了哪些路由
  const concNum = el({ value: '1' });
  const concState = el();
  const concNote = el();
  const modes = [
    el({ getAttribute: (k) => (k === 'data-conc-mode' ? 'serial' : null) }),
    el({ getAttribute: (k) => (k === 'data-conc-mode' ? 'parallel' : null) }),
  ];
  const host = el({
    innerHTML: '',
    querySelector(sel) {
      if (sel === '[data-conc-num]') return concNum;
      if (sel === '[data-conc-state]') return concState;
      if (sel === '[data-conc-note]') return concNote;
      return null;
    },
    querySelectorAll(sel) {
      return sel === '[data-conc-mode]' ? modes : [];
    },
  });

  const sandbox = {
    console, setTimeout, clearTimeout, Promise, JSON, Number, String, Array, Object,
    Math, URL, encodeURIComponent, Date,
    setInterval: () => 0, clearInterval: () => {},
    document: {
      body: { contains: () => true },
      hidden: false,
      activeElement: null,
      createElement: () => el(),
      head: { appendChild() {} },
    },
    fetch: async (url) => {
      nodesOut.push(url);
      const body = url.indexOf('/api/gen-concurrency') === 0
        ? Object.assign({ mode: 'serial', limit: 1, last_parallel_limit: 1,
                          max_limit: 32, running: 0, waiting: 0 }, conc || {})
        : { channels: [], nodes: nodes || [], default_name: '本机 ComfyUI' };
      return { ok: true, status: 200, text: async () => JSON.stringify(body) };
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);
  assert.ok(sandbox.__execPool, 'exec-pool.js 没挂到 window.__execPool');
  sandbox.__execPool.mount(host, {});
  return { host, concNum, concState, concNote, modes, urls: nodesOut };
}

(async function main() {
  // ① 骨架：并发控件必须出现在挂载点里，两处挂载都靠它
  const a = build({ mode: 'parallel', limit: 3 }, [{}, {}]);
  for (const token of ('data-conc-mode="serial"', 'data-conc-mode="parallel"',
                       'data-conc-num', 'data-conc-state', 'data-conc-note', '生成并发')) {
    assert.ok(a.host.innerHTML.indexOf(token) >= 0, '控件骨架缺 ' + token);
  }
  await new Promise((r) => setTimeout(r, 30));
  assert.ok(a.urls.indexOf('/api/gen-concurrency') >= 0, '没去读并发配置：' + a.urls.join(', '));

  // ② 并发 3 条 + 2 台机器：说明要同时说清「压几条」和「几台」
  assert.strictEqual(a.concNum.value, '3', '数量框要显示 3');
  assert.strictEqual(a.concNum.disabled, false, '并发模式下数量框必须可编辑');
  assert.strictEqual(a.concState.textContent, '在跑 0/3');
  assert.ok(a.concNote.textContent.indexOf('2 个执行端压 3 条') >= 0,
    '说明没算对：' + a.concNote.textContent);
  assert.ok(a.modes[1].className.indexOf('on') >= 0, '并发按钮没有选中态');

  // ③ 只有一台机器：必须警告会一起 OOM
  const b = build({ mode: 'parallel', limit: 4 }, [{}]);
  await new Promise((r) => setTimeout(r, 30));
  assert.ok(b.concNote.textContent.indexOf('OOM') >= 0,
    '单执行端开多条没提显存风险：' + b.concNote.textContent);

  // ④ 串行：数量锁成 1、说明换成「一次只跑一条」
  const c = build({ mode: 'serial', limit: 1, last_parallel_limit: 5 }, [{}, {}]);
  await new Promise((r) => setTimeout(r, 30));
  assert.strictEqual(c.concNum.value, '1');
  assert.strictEqual(c.concNum.disabled, true, '串行时数量框该禁用');
  assert.ok(c.concNote.textContent.indexOf('一次只跑一条') >= 0, c.concNote.textContent);
  assert.ok(c.modes[0].className.indexOf('on') >= 0, '串行按钮没有选中态');

  console.log('exec-pool 并发控件 OK');
})().catch((err) => { console.error(err); process.exit(1); });
