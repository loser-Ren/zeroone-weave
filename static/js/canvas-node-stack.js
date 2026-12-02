/* 多图节点「叠片」标记（2026-11-21）
 *
 * 缘起（用户口径）：让生成一张图，结果出来好几个；卡片上只有最终版露脸，
 * 其余几张藏在「N 版 ›」角标后面，看着跟只出了一张没区别。
 *
 * 实测成因不是连点了几次，而是**一次任务出一批**：
 * data/canvases/55f5200f….json 里 img_mwkko3pcuorf 的 4 张图 ts 与 seed 完全相同
 * （1794912911122 / 2896837095567958）—— 前端 for 循环只跑了一轮（imgCount=1），
 * 是工作流自己 batch_size>1 吐了 4 张回来，h3-canvas.js 的 imgs.forEach 全收进了版本池。
 * 前端这边不改生成行为（那是 R3 基线 + 工作流参数的事），这里只把「藏着几张」说清楚。
 *
 * 做法：
 *   1. 图片卡后面铺最多两层真实缩略图，错位 7px / 13px —— 一眼就是「一叠片子」；
 *      悬停时两层再往外让一点，露出更多内容（比单纯加个数字好认）。
 *   2. .h3-ver-badge 前面补一枚叠片小图标，把「N 版」从纯文字变成可辨识的记号。
 *
 * 约束（AGENTS.md R3）：基线 h3-canvas.js / h3-canvas.css 一行不改。
 *   - 只读 window.__h3.imageVersions / state（公开钩子）；
 *   - DOM 只往 .h3-node 里**追加** .nstack-layer（排在 .h3-card 之前，天然在其下层），
 *     基线 renderNodes 重建节点时我们被一起清掉，观察器再补回来；
 *   - 用 data-nstack 存「已铺哪几张」的签名，签名没变就不碰 DOM（防观察器自激）。
 */
(() => {
  'use strict';

  const MAX_LAYERS = 2;          // 卡片后面最多铺两层；再多就糊成一片边缘了
  const THUMB_W = 280;           // 只露一条边，用不着 640 的缩略图

  const h3 = () => window.__h3 || null;

  /* 与基线 thumbUrlFor 同口径（h3-canvas.js:592）：只有本机资产才走预览缩略图 */
  function thumb(url) {
    if (!url) return '';
    return /^\/assets\//.test(url) || /^\/api\/view(\b|$)/.test(url)
      ? '/api/media-preview?url=' + encodeURIComponent(url) + '&w=' + THUMB_W
      : url;
  }

  /* 这张卡背后还藏着几张？返回 { layers:[url…], total }
   * 只认图片卡：视频用 <video>（合成封面同样是 img，但没有 data-full，不会误判），
   * 音频卡没有版本池语义。 */
  function planOf(el, n) {
    if (!n || !el) return null;
    const shown = el.querySelector('.h3-card > .h3-media > img[data-full]');
    if (!shown) return null;
    const api = h3();
    const vers = (api && api.imageVersions && api.imageVersions(n)) || [];
    if (vers.length < 2) return null;
    const cur = shown.dataset.full || '';
    /* 卡片显示最终版（多半是最新一张），背后就从「除它以外最新的」往下铺 */
    const rest = vers.filter(v => v.url !== cur).reverse();
    return { layers: rest.slice(0, MAX_LAYERS).map(v => thumb(v.url)), total: vers.length };
  }

  function decorate(el, plan) {
    const sig = plan ? plan.layers.join('|') : '';
    const want = plan ? plan.layers.length : 0;
    /* 签名只说明「该铺哪几张」，说明不了「DOM 还在不在」：基线 renderNodes 一旦重建
       这块节点，我们铺的层会被 innerHTML 一起清掉，而 data-nstack 还留着 —— 只比签名
       就会永远补不回来。所以还要数一下实际还剩几层。 */
    const have = el.querySelectorAll(':scope > .nstack-layer').length;
    if (el.dataset.nstack === sig && have === want) return;
    el.dataset.nstack = sig;
    el.classList.toggle('nstack', !!plan);
    el.querySelectorAll(':scope > .nstack-layer').forEach(x => x.remove());
    if (!plan || !plan.layers.length) return;

    const card = el.querySelector('.h3-card');
    if (!card) return;
    /* 图片卡角标基线写的是「4 版 ›」，而 .h3-ver-badge::after 又补一个「›」，
       文字里那个是多余的一个：这里只留 CSS 那一个，不碰基线。 */
    const badge = card.querySelector('.h3-ver-badge');
    if (badge && /\s*›\s*$/.test(badge.textContent)) {
      badge.textContent = badge.textContent.replace(/\s*›\s*$/, '');
    }
    /* 对齐卡片外框：.h3-node-head 的高度是 24px，但不写死 —— 按实测值贴，
       以后头部高度改了这里不用跟着改。 */
    const top = card.offsetTop;
    const hgt = card.offsetHeight;
    const frag = document.createDocumentFragment();
    /* 先铺深的、再铺浅的：DOM 越靠后画得越上，浅的那层要盖住深的 */
    plan.layers.slice().reverse().forEach((src, k) => {
      const d = document.createElement('div');
      d.className = 'nstack-layer';
      d.dataset.i = String(plan.layers.length - k);      // 1 = 最里层
      d.style.top = top + 'px';
      d.style.height = hgt + 'px';
      const im = document.createElement('img');
      im.src = src;
      im.alt = '';
      im.decoding = 'async';
      im.draggable = false;
      d.appendChild(im);
      frag.appendChild(d);
    });
    card.before(frag);
  }

  function sweep() {
    const api = h3();
    const layer = document.getElementById('nodeLayer');
    if (!api || !api.state || !layer) return;
    const byId = new Map();
    (api.state.nodes || []).forEach(n => { if (n && n.id) byId.set(String(n.id), n); });
    layer.querySelectorAll('.h3-node').forEach(el => {
      /* 元素 id = 'n_' + 节点 id（h3-canvas.js:1519）；老数据靠 dataset.id 兜底 */
      const id = el.dataset.id || String(el.id || '').replace(/^n_/, '');
      const n = byId.get(String(id));
      decorate(el, planOf(el, n));
    });
  }

  let queued = false;
  let running = false;
  function schedule() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (running) return;
      running = true;
      try { sweep(); } catch (e) { /* 画布没就绪时静默，下一次 DOM 变动再来 */ }
      running = false;
    });
  }

  function boot() {
    if (!document.getElementById('nodeLayer')) return;
    /* 节点内容由基线 renderNodes 重建：只在**新增子树**和节点增删时重铺。
       自己的注入也会触发一次观察器，但 data-nstack 签名没变 → 直接 return，不会自激。 */
    const obs = new MutationObserver(muts => {
      for (const m of muts) {
        if (m.type === 'childList' && (m.addedNodes.length || m.removedNodes.length)) {
          schedule();
          return;
        }
      }
    });
    obs.observe(document.getElementById('nodeLayer'), { childList: true, subtree: true });
    /* 首帧：drawer 里可能有几十个节点，等基线 renderNodes 铺完再扫一遍 */
    schedule();
    setTimeout(schedule, 300);
  }

  /* 测试钩子（headless 起不来，靠 node + DOM stub 跑真脚本断言行为） */
  window.__nstack = { sweep, planOf, thumb, MAX_LAYERS };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
