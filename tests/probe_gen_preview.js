/* 生成过程预览补丁层的探针（node tests/probe_gen_preview.js）。
 *
 * 只切 static/js/canvas-gen-preview.js 的整段 IIFE，套一层最小 DOM 桩跑：
 * 复制其中的判断逻辑就会漂，这里跑的是真源码。
 *
 * 钉三条：
 *   1. 任务响应里带 preview.url 且节点在屏上 → 卡片上出现 .cgp-layer，img.src 指向那一帧；
 *   2. 任务收尾（succeeded / failed）→ 图层撤掉，不能盖住正式产物；
 *   3. 没有 node_id（云端 / 第三方任务）或不认识的响应 → 一个节点都不建。
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const FILE = path.join(__dirname, '..', 'static', 'js', 'canvas-gen-preview.js');
const src = fs.readFileSync(FILE, 'utf8');

class El {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.className = '';
    this.children = [];
    this.parentNode = null;
    this.attrs = {};
    this.style = {};
    this.textContent = '';
    this.innerHTML = '';
    const self = this;
    this.classList = {
      add: (name) => {
        const set = new Set(String(self.className || '').split(/\s+/).filter(Boolean));
        set.add(name);
        self.className = Array.from(set).join(' ');
      },
      remove: (name) => {
        const set = new Set(String(self.className || '').split(/\s+/).filter(Boolean));
        set.delete(name);
        self.className = Array.from(set).join(' ');
      },
      contains: (name) => String(self.className || '').split(/\s+/).includes(name),
    };
  }
  appendChild(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  removeChild(child) {
    const at = this.children.indexOf(child);
    if (at >= 0) this.children.splice(at, 1);
    child.parentNode = null;
    return child;
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  removeAttribute(name) { delete this.attrs[name]; }
  querySelector(sel) {
    const want = String(sel).replace(/^\./, '');
    const walk = (node) => {
      for (const kid of node.children) {
        if ((kid.className || '').split(/\s+/).includes(want) || kid.tagName === want.toUpperCase()) return kid;
        const hit = walk(kid);
        if (hit) return hit;
      }
      return null;
    };
    return walk(this);
  }
  querySelectorAll() { return []; }
}

function boot() {
  const head = new El('head');
  const byId = Object.create(null);
  const document = {
    head,
    contains: (el) => {
      const walk = (node) => {
        if (node === el) return true;
        return node.children.some(walk);
      };
      return Object.values(byId).some(walk);
    },
    createElement: (tag) => new El(tag),
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => (sel.indexOf('data-cgp-css') >= 0 ? head.querySelector('link') : null),
    readyState: 'complete',
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  let responder = () => ({ ok: true, clone: () => ({ json: () => Promise.resolve({}) }) });
  const sandbox = {
    document,
    console,
    setInterval: () => 0,
    setTimeout,
    Promise,
    Object,
    String,
    Number,
    Math,
    Date,
    JSON,
  };
  sandbox.window = {
    fetch: (...args) => Promise.resolve(responder(...args)),
    __ASSET_V__: 'probe',
  };
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox, { filename: FILE });
  return {
    byId,
    head,
    win: () => sandbox.window,
    node(id) {
      const host = new El('div');
      host.className = 'h3-node';
      byId['n_' + id] = host;
      return host;
    },
    reply(payload) {
      responder = () => ({ ok: true, clone: () => ({ json: () => Promise.resolve(payload) }) });
      return sandbox.window.fetch('/api/gen/tasks/task_abcdef123456').then(() => new Promise((r) => setTimeout(r, 8)));
    },
    fetchUrl(url) {
      responder = () => ({ ok: true, clone: () => ({ json: () => Promise.resolve({}) }) });
      return sandbox.window.fetch(url);
    },
  };
}

function layerOf(host) { return host.querySelector('.cgp-layer'); }

(async function main() {
  const env = boot();
  assert.ok(env.head.querySelector('link'), '样式表要运行时注入（h3.html 只静态引两个补丁样式）');

  const host = env.node('node1');
  await env.reply({
    status: 'running',
    request: { snapshot: { node_id: 'node1' } },
    progress: { percent: 0.4, preview: { seq: 3, url: '/api/gen/preview/pid123456?v=3' } },
  });
  const layer = layerOf(host);
  assert.ok(layer, 'w 有帧就该在卡片上铺图层');
  assert.strictEqual(layer.querySelector('img').getAttribute('data-src'),
    '/api/gen/preview/pid123456?v=3', 'img 要指向当前那一帧（URL 上带 seq）');
  const bar = layer.querySelector('.cgp-bar');
  assert.strictEqual(bar.querySelector('span').textContent, '生成中 40%', '底部要写进度，别只说「生成中」');
  assert.strictEqual(bar.querySelector('i').style.width, '40%');

  // 第二帧：URL 变了要换图，不能复用旧 src
  await env.reply({
    status: 'running',
    request: { snapshot: { node_id: 'node1' } },
    progress: { percent: 0.7, preview: { seq: 9, url: '/api/gen/preview/pid123456?v=9' } },
  });
  assert.strictEqual(layerOf(host).querySelector('img').getAttribute('data-src'),
    '/api/gen/preview/pid123456?v=9', '帧号变了要换图');

  // 收尾：图层必须撤，否则会盖住正式产物
  await env.reply({
    status: 'succeeded',
    request: { snapshot: { node_id: 'node1' } },
    progress: { preview: { seq: 9, url: '/x' } },
  });
  assert.ok(!layerOf(host), '任务结束后图层要撤掉');

  // 没有 node_id（云端任务）→ 不建层
  const other = env.node('node2');
  await env.reply({
    status: 'running', request: { snapshot: {} },
    progress: { preview: { seq: 1, url: '/y' } },
  });
  assert.ok(!layerOf(other), '认不出节点就不该建图层');

  // running 但还没有图像帧 → 铺「百分比」层（bare），不是留白
  const third = env.node('node3');
  await env.reply({
    status: 'running', request: { snapshot: { node_id: 'node3' } },
    progress: { percent: 0.1 },
  });
  const bare = layerOf(third);
  assert.ok(bare, '没帧也要占位：把进度摆在卡片上，别让节点看着像死了');
  assert.ok(bare.classList.contains('cgp-bare'), 'bare 态要有自己的样式');
  assert.strictEqual(bare.getAttribute('data-pct'), '10%');
  assert.strictEqual(bare.querySelector('img').getAttribute('src'), null, 'bare 态不该挂图');

  // 外部登记（插帧那种「先占坑再跑」的派生节点）：还没拿到第一次轮询就要有东西可看
  const pending = env.node('node4');
  assert.ok(env.win().__cgp && typeof env.win().__cgp.watch === 'function',
    '要暴露 __cgp.watch：占位节点在第一次轮询之前也得把进度铺上');
  env.win().__cgp.watch('node4', '插帧 ×2');
  const pendLayer = layerOf(pending);
  assert.ok(pendLayer, 'watch() 之后立刻要有图层');
  assert.ok(pendLayer.classList.contains('cgp-bare'), '还没帧就是 bare 态');
  assert.strictEqual(pendLayer.querySelector('.cgp-bar').querySelector('span').textContent, '插帧 ×2 · 排队中',
    '标签要带任务名，用户才知道这张卡在跑什么');

  // 第一次轮询到了：仍是 running 但没有 percent（RIFE 不推采样步数）→ 念「执行中」
  await env.reply({
    status: 'running', request: { snapshot: { node_id: 'node4' } }, progress: {},
  });
  assert.strictEqual(layerOf(pending).querySelector('.cgp-bar').querySelector('span').textContent, '插帧 ×2 · 执行中',
    '没有百分比就说「执行中」，不编数字');

  // 收尾：图层撤掉，卡片交回正式产物
  env.win().__cgp.done('node4');
  assert.ok(!layerOf(pending), 'done() 要撤层');

  // percent 到 100 但任务还在跑（插帧实测要多等 8 秒合流/编码）→ 文案要说「收尾中」
  const tail = env.node('node5');
  await env.reply({
    status: 'running', request: { snapshot: { node_id: 'node5' } },
    progress: { percent: 1 },
  });
  const tailLabel = layerOf(tail).querySelector('.cgp-bar').querySelector('span').textContent;
  assert.ok(tailLabel.indexOf('收尾中 100%') === 0,
    '100% 之后还有编码，再写「采样中 100%」等于撒谎（实际是「' + tailLabel + '」）');

  // 不是任务轮询的请求：原样返回，不做任何事
  await env.fetchUrl('/api/gen/catalog');
  assert.ok(!env.byId['n_node1'].querySelector('.cgp-layer'));

  console.log('ok   gen_preview_layer_and_lifecycle');
  console.log('ok   gen_preview_ignores_unknown_targets');
  console.log('ok   gen_preview_watch_pending_node');
})().catch((err) => {
  console.error('FAIL', err && err.message ? err.message : err);
  process.exit(1);
});
