/* 生成任务的「取消」补丁
 *
 * 要解决的问题：节点在跑的时候只有一个「生成中 37s」角标，没有退路。ComfyUI 一旦卡住
 * （显存吃满、某个节点死循环、或者整个进程掉线），智能等后端轮询到
 * COMFY_HISTORY_TIMEOUT（默认一小时）。这一小时里前端什么都做不了。
 *
 * 约束（AGENTS.md R3）：`h3-canvas.js` 是上游原样复制的文件，一行不动。所以这里全部走追加：
 *   - 只读 `window.__h3.state`（上游自己暴露的），不碰它的内部作用域；
 *   - 按钮是往既有角标 / 进度条里 append，不新建容器、不改布局、不加新的 DOM 层级；
 *   - 任务号从 localStorage 的 `h3.pending.<canvasId>` 读——那是上游自己写的账本，
 *     我们不另外记一份，避免两处状态打架。
 *
 * 为什么既要 MutationObserver 又要 setInterval：`renderNodes()` 会整块重建节点内容，
 * append 进去的按钮会被冲掉；observer 负责"一变就补"，interval 负责兜底
 * （`updateRunBadge` 只改 textContent，不触发 childList）。
 */
(() => {
  'use strict';

  const POLL = 900;
  const PATCH_FLAG = 'data-tc';
  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" '
    + 'stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';

  const CSS = `
  .tc-x{position:absolute;right:7px;bottom:7px;width:20px;height:20px;padding:0;
    display:flex;align-items:center;justify-content:center;border:0;border-radius:50%;
    background:rgba(255,255,255,.16);color:#fff;cursor:pointer;opacity:.55;
    transition:opacity .12s,background .12s}
  .tc-x svg{width:11px;height:11px}
  .tc-x:hover{opacity:1;background:rgba(232,74,74,.92)}
  .tc-x[data-busy]{opacity:.4;cursor:progress;pointer-events:none}
  .tc-cancel{flex:none;height:19px;padding:0 7px;border:0;border-radius:4px;
    background:rgba(255,255,255,.1);color:var(--h3-text-3,#9a9aa2);cursor:pointer;
    font-size:10.5px;line-height:19px;white-space:nowrap;transition:background .12s,color .12s}
  .tc-cancel:hover{background:rgba(232,74,74,.9);color:#fff}
  .tc-cancel[data-busy]{opacity:.5;cursor:progress;pointer-events:none}
  `;

  const busy = new Set();          // 正在取消的 nodeId，防连点
  const canvasId = (() => {
    const q = new URLSearchParams(location.search).get('id');
    if (q) return q;
    const m = location.pathname.match(/^\/h3\/([^/?#]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  })();

  const toastEl = () => document.getElementById('toast');
  function toast(msg, isErr) {
    const el = toastEl();
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle('err', !!isErr);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 4200 : 2200);
  }

  function st() {
    return (window.__h3 && window.__h3.state) || null;
  }

  /* 上游把提交时的 taskId 记在这里；刷新后仍能读到，所以按钮在重载之后也敢点 */
  function taskIdOf(nodeId) {
    try {
      const raw = localStorage.getItem('h3.pending.' + (canvasId || 'none'));
      const map = raw ? JSON.parse(raw) : {};
      const hit = map && map[nodeId];
      return (hit && hit.taskId) || '';
    } catch (e) {
      return '';
    }
  }

  function pick(id) {
    // 节点 id 里可能有连字符等字符，querySelector 需要转义；getElementById 不需要，用它
    return document.getElementById('n_' + id);
  }

  async function fire(nodeId, btn) {
    if (busy.has(nodeId)) return;
    const taskId = taskIdOf(nodeId);
    if (!taskId) {
      toast('这一条没有任务号（可能是刷新前就提交的），去 ComfyUI 队列里清', true);
      return;
    }
    busy.add(nodeId);
    const label = btn.dataset.tc === 'panel' ? btn.textContent : '';
    btn.setAttribute('data-busy', '1');
    if (label) btn.textContent = '取消中…';

    try {
      const res = await fetch('/api/canvas-comfy-tasks/' + encodeURIComponent(taskId) + '/cancel',
        { method: 'POST' });
      if (res.status === 404) {
        toast('任务已经不在服务里了（可能服务重启过），直接关掉这个节点重来', true);
      } else if (!res.ok) {
        let detail = 'HTTP ' + res.status;
        try { detail = (await res.json()).detail || detail; } catch (e) { }
        toast('取消失败：' + detail, true);
      } else {
        toast('已取消');
      }
    } catch (err) {
      toast('取消失败：' + (err && err.message ? err.message : err), true);
    } finally {
      // 不立刻复原：后端收尾 + 前端下一轮轮询还要 1 秒左右，过早复原会被当成"没点上"再点一次
      setTimeout(() => {
        busy.delete(nodeId);
        btn.removeAttribute('data-busy');
        if (label) btn.textContent = label;
      }, 1500);
    }
  }

  function makeX(nodeId) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'tc-x';
    b.title = '取消这次生成';
    b.innerHTML = ICON;
    b.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();     // 别让点击穿透到节点，否则会顺带选中/拖动它
      fire(nodeId, b);
    });
    return b;
  }

  function makeCancel(nodeId) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'tc-cancel';
    b.dataset.tc = 'panel';
    b.textContent = '取消';
    b.title = '取消这次生成';
    b.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      fire(nodeId, b);
    });
    return b;
  }

  /* 节点上的角标：覆盖整块节点，右下角一个小叉 */
  function patchNode(id) {
    const el = pick(id);
    if (!el) return;
    const badge = el.querySelector('.h3-badge-run');
    if (!badge || badge.querySelector('.tc-x')) return;
    badge.appendChild(makeX(id));
  }

  /* 面板进度条：紧跟在「生成中 37s」后面，选中节点时最顺手 */
  function patchPanel() {
    const s = st();
    const row = document.getElementById('panelRun');
    if (!s || !row || row.hidden) return;
    const id = s.panelId;
    if (!id || !s.running || !s.running[id]) return;
    if (row.querySelector('.tc-cancel')) return;
    row.appendChild(makeCancel(id));
  }

  function sweep() {
    const s = st();
    if (!s) return;
    const ids = Object.keys(s.running || {});
    // 节点已经跑完：把孤儿按钮清掉，避免下次这一格复用时残留
    document.querySelectorAll('.tc-x').forEach((b) => {
      const host = b.closest('.h3-node');
      if (!host || !ids.includes(host.dataset.id)) b.remove();
    });
    ids.forEach(patchNode);
    patchPanel();
  }

  function boot() {
    if (document.querySelector('style[' + PATCH_FLAG + ']')) return;
    const style = document.createElement('style');
    style.setAttribute(PATCH_FLAG, '');
    style.textContent = CSS;
    document.head.appendChild(style);

    // 一变就补。只监听 childList：attributes 太吵（上游每秒都在改 style.width 与
    // textContent），而我们真正要跟的是 renderNodes 整块重建。面板显隐由 interval 兜底。
    const obs = new MutationObserver(() => { try { sweep(); } catch (e) { } });
    obs.observe(document.body, { childList: true, subtree: true });
    setInterval(() => { try { sweep(); } catch (e) { } }, POLL);
    sweep();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();

  // 给测试用的钩子：headless 起不来，只能靠 node + DOM stub 跑真脚本，
  // 而 sweep 是闭包内的，没有出口就没法断言"该补的时候补了没有"。
  window.__tc = { sweep, taskIdOf, canvasId, fire };
})();
