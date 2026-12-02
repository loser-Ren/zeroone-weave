/* 段间接续源：在画布上给一段视频指定「接着上一段」的那条成片
 *
 * 要解决的问题：两段分开生成，接缝处画面一定会跳。原因是 H3 每一段都从纯噪声起步，
 * 上一段最后那 0.9 秒的姿态/光线/画质在下一段里没有任何东西钉住它。修法见
 * docs/技术文章_H3多分镜接缝.md：取上一段尾 22 帧编码成 temporal latent，写进新段的
 * latent 前 7 步且永不降噪，再裁掉前缀。这套接线在 workflows/canvas/WF-15 里，画布这边
 * 只需要回答一个问题：**这一段接的是哪条片子**。
 *
 * 约束（AGENTS.md R3）：h3-canvas.js 一行不动，全部走追加：
 *   - 只读 window.__h3.state / nodeById，不碰上游闭包；
 *   - 控件是往 `.h3-node` 里 append 一个绝对定位的小药丸（top:100%，不占布局、不改宽高，
 *     所以连线端点与选中框都不受影响）；
 *   - 选择记在节点自己的 `n.anchor` 上，跟着 state.nodes 一起存盘，刷新后还在。
 *
 * 为什么必须拦 fetch 而不是改 params：`runVideo` 自己拼 params，没有留插槽的位置，
 * 而它构造完就直接 POST 了。这里包一层 window.fetch，只改这一种请求的 body 里多一格
 * `params["900"] = {file: <comfy 文件名>}`（900 是 WF-15 模板里的 LoadVideo，吃文件名）。
 * 契约层已有单测钉住「900.file 必须保持文件名」，不会被槽位展开改写成图像批次。
 */
(() => {
  'use strict';

  /* 接续模板与源视频落点都从 __h3 拿（目录 + canvas_ui 规格）：
   * 以前这里写死 'canvas/WF-15-h3-anchor-continuation.json' 和节点 900，
   * 换模板 / 换节点号就要改这个补丁层。 */
  function anchorSpec() {
    const h = window.__h3;
    const ui = (h && h.uiSpec && h.uiSpec()) || {};
    const a = (ui.defaults && ui.defaults.anchor) || {};
    const slot = String(a.slot || '');
    return { workflow: String(a.workflow || ''), label: String(a.label || '接续帧'),
             slot, node: slot.split('.')[0] || '' };
  }
  function anchorTpl() { return anchorSpec().workflow; }
  function anchorNode() { return anchorSpec().node; }
  function tplShort() { return anchorSpec().label; }
  const PATCH_FLAG = 'data-anc';
  const POLL = 900;
  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
    + 'stroke-linecap="round" stroke-linejoin="round"><path d="M4 12h9"/><path d="M9 7l5 5-5 5"/>'
    + '<path d="M18 5v14"/></svg>';

  const CSS = `
  .anc-wrap{position:absolute;left:0;top:100%;margin-top:6px;display:flex;align-items:center;gap:4px;
    opacity:0;transition:opacity .14s;pointer-events:none;z-index:4}
  .h3-node:hover .anc-wrap,.h3-node.sel .anc-wrap,.anc-wrap[data-on]{opacity:1;pointer-events:auto}
  .anc-btn{display:inline-flex;align-items:center;gap:5px;height:20px;padding:0 8px;border:0;
    border-radius:10px;background:rgba(255,255,255,.1);color:var(--h3-text-3,#9a9aa2);
    font-size:10.5px;line-height:20px;white-space:nowrap;cursor:pointer;max-width:190px;
    overflow:hidden;text-overflow:ellipsis}
  .anc-btn svg{width:10px;height:10px;flex:none;opacity:.85}
  .anc-btn:hover{background:rgba(91,140,255,.22);color:var(--tone-info)}
  .anc-wrap[data-on] .anc-btn{background:rgba(99,226,198,.16);color:#8ff0dc}
  .anc-wrap[data-on] .anc-btn:hover{background:rgba(99,226,198,.26)}
  .anc-x{width:20px;height:20px;padding:0;display:grid;place-items:center;border:0;border-radius:10px;
    background:rgba(255,255,255,.1);color:var(--h3-text-3,#9a9aa2);cursor:pointer;
    font-size:11px;line-height:1}
  .anc-x:hover{background:rgba(232,74,74,.9);color:#fff}

  .anc-menu{position:fixed;z-index:120;min-width:250px;max-width:380px;max-height:min(58vh,440px);
    overflow:auto;padding:6px;border-radius:12px;border:1px solid var(--h3-line-2,rgba(255,255,255,.14));
    background:var(--h3-panel,#17171c);box-shadow:0 22px 60px rgba(0,0,0,.6);display:flex;
    flex-direction:column;gap:2px;font-size:12px;color:var(--h3-text-2,#c9c9d1)}
  .anc-menu .anc-head{padding:5px 8px 7px;font-size:11px;color:var(--h3-text-3,#9a9aa2);
    border-bottom:1px solid rgba(255,255,255,.07);margin-bottom:4px}
  .anc-menu .anc-head b{color:var(--h3-text,#eee);font-weight:600}
  .anc-item{display:flex;flex-direction:column;gap:2px;padding:6px 8px;border:0;border-radius:8px;
    background:transparent;color:inherit;text-align:left;cursor:pointer;font:inherit}
  .anc-item:hover{background:rgba(255,255,255,.07)}
  .anc-item[data-cur]{background:rgba(99,226,198,.14)}
  .anc-item span{font-size:10px;color:var(--h3-text-3,#9a9aa2);
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .anc-empty{padding:10px 8px;font-size:11.5px;line-height:1.6;color:var(--h3-text-3,#9a9aa2)}

  /* 接续线：固定层铺满视口，坐标直接用节点的 clientRect（视口坐标），
   * 这样画布平移/缩放/节点拖动都不用自己算变换矩阵 —— 每 100ms 重读一次位置即可。
   * pointer-events:none 保证不吃画布的点击与拖拽。 */
  .anc-lines{position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;
    z-index:65;overflow:visible}
  .anc-line{fill:none;stroke:#63e2c6;stroke-width:2;stroke-linecap:round;
    stroke-dasharray:7 6;opacity:.8;animation:anc-flow 1.05s linear infinite}
  .anc-line-hit{fill:none;stroke:transparent;stroke-width:14;pointer-events:stroke;cursor:pointer}
  .anc-dot{fill:#63e2c6;opacity:.9}
  @keyframes anc-flow{to{stroke-dashoffset:-13}}
  `;

  /* --------------------------------------------------------------- 基础工具 */

  const st = () => (window.__h3 && window.__h3.state) || null;
  const nodeById = id => (window.__h3 && window.__h3.nodeById ? window.__h3.nodeById(id) : null) || null;

  function toast(msg, isErr) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle('err', !!isErr);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 4600 : 2400);
  }

  const titleOf = n => String((n && (n.title || n.id)) || '未命名').slice(0, 28);
  const mediaUrlOf = r => String((r && (r.url || r.path)) || '');
  const isVideoFile = u => /\.(mp4|webm|mov|mkv|avi)(\?|$)/i.test(String(u || ''));

  /* ------------------------------------------------- 候选源：画布上已有的成片 */

  /* 按画布的阅读顺序（先上后下、再左到右）排：分镜台里上一段几乎总在上面，
   * 排完之后最近的前一段自然落在列表前几行，不用用户去一串文件里翻。 */
  function pickCandidates(s) {
    const out = [];
    const seen = new Set();
    const nodes = ((s && s.nodes) || []).slice().sort(
      (a, b) => (Number(a.y || 0) - Number(b.y || 0)) || (Number(a.x || 0) - Number(b.x || 0)));
    const push = (url, nodeId, name) => {
      if (!url || seen.has(url)) return;
      seen.add(url);
      out.push({ url, nodeId, name });
    };
    nodes.forEach(n => {
      const label = titleOf(n);
      // 生成节点：每一条历史版本都单独列出，接错版本是这套方案最常见的错
      (n.segments || []).forEach(seg => {
        const list = (seg && Array.isArray(seg.results) ? seg.results : []).slice();
        if (seg && seg.result) list.push(seg.result);
        const total = list.length;
        list.forEach((r, i) => {
          const u = mediaUrlOf(r);
          if (!u) return;
          const ver = total > 1 ? ' v' + (total - i) : '';
          const secs = Number((r && r.duration) || seg.duration || 0);
          push(u, n.id, label + ver + (secs ? ' · ' + secs.toFixed(1) + 's' : ''));
        });
      });
      // 素材 / 输出节点：只有确实是视频的才列
      (n.images || []).forEach(i => {
        const u = mediaUrlOf(i);
        if (!u) return;
        if (i.kind && i.kind !== 'video') return;
        if (!i.kind && !isVideoFile(u)) return;
        push(u, n.id, label + (i.name ? ' · ' + String(i.name).slice(0, 16) : ''));
      });
    });
    return out;
  }

  /* ---------------------------------------------------------------- 模板可用性 */

  let tplReady = null;
  function ensureTemplate() {
    if (tplReady) return tplReady;
    tplReady = fetch('/api/workflows')
      .then(r => (r.ok ? r.json() : null))
      .then(d => {
        const names = ((d && d.workflows) || []).map(w => String(w.name || ''));
        const tpl = anchorTpl();
        return !tpl || !names.length || names.includes(tpl);
      })
      .catch(() => true);   // 接口挂了别挡路：真缺模板时提交会给出 404，比这里猜错好
    return tplReady;
  }

  /* ------------------------------------------------ 接续源的读写（存在节点上） */

  function anchorOf(n) {
    const a = n && n.anchor;
    return a && a.url ? a : null;
  }

  function setAnchor(n, cand) {
    if (!n) return;
    if (!cand) {
      delete n.anchor;
      const prev = String(n.anchorPrevWorkflow || '');
      // 自带锚点链的模板（MT-B4 这类）workflow 不归这里管，删掉会把模板名一起抹了
      if (n.anchorBuiltin) {
        /* 保持原模板 */
      } else if (prev && prev !== anchorTpl()) {
        n.workflow = prev;
        delete n.anchorPrevWorkflow;
      } else {
        // 没有可回去的模板，或「上一个模板」本来就是接续模板（用户先选了段间接续、
        // 再挂接续源）。后一种情况把 WF-15 还回去，卡片就变成「接续模板 + 没有
        // 接续源」，点生成必被契约拦下「缺少必填参数：接续源视频（context_video）」。
        // 删掉 node.workflow 会回到画布默认模板（h3-canvas 的 VIDEO_TPL）。
        delete n.anchorPrevWorkflow;
        delete n.workflow;
      }
    } else {
      // 模板自带锚点链时**不能**改成 WF-15：两套图的节点链不是一回事，换过去等于整张图换掉，
      // 画出来的是另一条片子。这类模板只记接续源，900 LoadVideo 由模板自己带着。
      if (!n.anchorBuiltin && n.workflow !== anchorTpl()) {
        n.anchorPrevWorkflow = n.workflow || '';
        n.workflow = anchorTpl();
      }
      n.anchor = { url: cand.url, nodeId: cand.nodeId || '', name: cand.name || '' };
    }
    if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave();
  }

  /* ---------------------------------------------------------- 上传：url → 文件名 */

  /* 复用 upstream 的同款判断：/api/view?filename=X&type=input 说明文件已经在 ComfyUI
   * 的 input 里了，直接用文件名，别再传一遍。 */
  function comfyNameOf(url) {
    try {
      const u = new URL(url, location.origin);
      if (u.pathname === '/api/view') {
        const fn = u.searchParams.get('filename') || '';
        const type = u.searchParams.get('type') || 'input';
        if (fn && type === 'input') return fn;
      }
    } catch (e) { /* 相对路径解析失败就当需要上传 */ }
    return '';
  }

  const uploadCache = new Map();   // url -> Promise<comfy 文件名>

  function uploadSource(url) {
    const known = comfyNameOf(url);
    if (known) return Promise.resolve(known);
    if (uploadCache.has(url)) return uploadCache.get(url);
    const task = fetch(url)
      .then(r => { if (!r.ok) throw new Error('接续源读取失败'); return r.blob(); })
      .then(blob => {
        const name = decodeURIComponent(((url.split('?')[0].split('/').pop()) || 'context.mp4'));
        const fd = new FormData();
        fd.append('files', blob, name);
        return fetch('/api/upload', { method: 'POST', body: fd });
      })
      .then(r => (r.ok ? r.json() : Promise.reject(new Error('接续源上传失败 HTTP ' + r.status))))
      .then(d => {
        const got = ((d && d.files) || [])[0] || {};
        if (!got.comfy_name) throw new Error('接续源上传失败：服务没回文件名');
        return String(got.comfy_name);
      })
      .catch(err => { uploadCache.delete(url); throw err; });
    uploadCache.set(url, task);
    return task;
  }

  /* ------------------------------------------------------------ 提交体注入 */

  const warned = new Set();

  /* 把接续源写进提交体：只动 params["900"]，workflow_json 原样。
   * 返回 null 表示这条请求不用改（不是 H3、没有接续源、或模板不对）。
   *
   * 这里刻意**不按 body.type 认人**。早先只认 `minimax-h3`（旧的内置引擎通道），
   * 但画布现在走目录组装（/api/canvas/resources/compose）：`builtin_apps.json` 的
   * request 没写 type，resource_spec 就退回工具 id，于是提交体是 `builtin/h3-anchor`。
   * 两道门一撞，接续源整段被丢掉，一路走到契约校验才报
   * 「缺少必填参数：接续源视频（context_video）」—— 用户完全看不出是补丁层没生效。
   * 判断交给下面两步（节点上有没有接续源、模板是不是接续模板）就够了，type 只描述
   * 走哪条执行通道，与「这一段接的是哪条片子」无关。 */
  async function patchBody(text) {
    let body;
    try { body = JSON.parse(text); } catch (e) { return null; }
    if (!body || typeof body !== 'object') return null;
    const nodeId = String((body.snapshot && body.snapshot.node_id) || '');
    if (!nodeId) return null;
    const n = nodeById(nodeId);
    const rec = anchorOf(n);
    if (!rec) return null;
    // 自带锚点链的模板：900/901/902/910/920 已经烘在图里，只需要把 900 的源文件换掉，
    // 不需要也不应该切到 WF-15。这类模板不报警告（旧逻辑会误报「按普通生成跑」）。
    const builtin = !!(n && n.anchorBuiltin);
    if (!builtin && String(body.workflow_json || '') !== anchorTpl()) {
      // 模板被手动换掉了：注入 900 号节点会被 apply_params 静默忽略（节点不存在就 continue），
      // 用户会以为钉住了、其实没钉。宁可拦下来报清楚。
      if (!warned.has(nodeId)) {
        warned.add(nodeId);
        toast('这一段设了接续源，但模板不是 ' + tplShort() + '，这次按普通生成跑', true);
      }
      return null;
    }
    const name = await uploadSource(rec.url);
    body.params = body.params || {};
    body.params[anchorNode()] = { file: name };
    return JSON.stringify(body);
  }

  /* 包一层 fetch。只认「提交 H3 任务」这一条：取消接口是 /api/canvas-comfy-tasks/<id>/cancel，
   * 正则里用结尾锚点把它排除掉，否则取消也会被当成提交去改写。 */
  const origFetch = window.fetch ? window.fetch.bind(window) : null;
  if (origFetch) {
    window.fetch = function (input, init) {
      try {
        const url = typeof input === 'string' ? input : String((input && input.url) || input || '');
        const isSubmit = /\/api\/canvas-comfy-tasks(?:\?|$)/.test(url);
        if (!isSubmit || !init || typeof init.body !== 'string') return origFetch(input, init);
        return patchBody(init.body).then(next => {
          if (!next) return origFetch(input, init);
          return origFetch(input, Object.assign({}, init, { body: next }));
        });
      } catch (e) {
        return origFetch(input, init);
      }
    };
  }

  /* --------------------------------------------------------------- 画布控件 */

  function makeChip(n, rec) {
    const wrap = document.createElement('div');
    wrap.className = 'anc-wrap';
    if (rec) wrap.setAttribute('data-on', '');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'anc-btn';
    btn.innerHTML = ICON + '<span></span>';
    btn.querySelector('span').textContent = rec ? ('接续 ← ' + (rec.name || '已选片段')) : '接续源';
    btn.title = rec
      ? '这一段接着「' + (rec.name || rec.url) + '」的尾帧长；点一下换一条，或清除'
      : '指定这一段接着哪条成片（取它的尾 22 帧钉 latent，接缝处不跳）';
    btn.addEventListener('mousedown', (e) => e.stopPropagation());
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      openMenu(n, btn);
    });
    wrap.appendChild(btn);
    if (rec) {
      const x = document.createElement('button');
      x.type = 'button';
      x.className = 'anc-x';
      x.title = '清除接续源（这一恢复原样，自己从噪声起步）';
      x.textContent = '✕';
      x.addEventListener('mousedown', (e) => e.stopPropagation());
      x.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        setAnchor(n, null);
        closeMenu();
        sweep();
        toast('已清除接续源');
      });
      wrap.appendChild(x);
    }
    return wrap;
  }

  let menu = null;
  function closeMenu() {
    if (menu) { menu.remove(); menu = null; }
  }

  function openMenu(n, anchorEl) {
    closeMenu();
    const s = st();
    const list = pickCandidates(s);
    const cur = anchorOf(n);

    const box = document.createElement('div');
    box.className = 'anc-menu';
    const head = document.createElement('div');
    head.className = 'anc-head';
    head.innerHTML = '<b>接续源</b>：取这条片子的尾 22 帧钉进 latent，'
      + '这一段的首帧就接得上。用 ' + tplShort() + ' 模板。';
    box.appendChild(head);

    if (!list.length) {
      const empty = document.createElement('div');
      empty.className = 'anc-empty';
      empty.textContent = '画布上还没有出过片的视频节点。先让上一段出片，再回来给它接。';
      box.appendChild(empty);
    }
    list.forEach(cand => {
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'anc-item';
      if (cur && cur.url === cand.url) item.setAttribute('data-cur', '');
      const t = document.createElement('b');
      t.textContent = (cur && cur.url === cand.url ? '✓ ' : '') + cand.name;
      const sub = document.createElement('span');
      sub.textContent = cand.url;
      item.appendChild(t);
      item.appendChild(sub);
      item.addEventListener('mousedown', (e) => e.stopPropagation());
      item.addEventListener('click', async (e) => {
        e.preventDefault();
        e.stopPropagation();
        closeMenu();
        const ok = await ensureTemplate();
        if (!ok) { toast('这台机器上没有 ' + tplShort() + ' 模板（workflows/' + anchorTpl() + '）', true); return; }
        const fresh = nodeById(n.id) || n;
        setAnchor(fresh, cand);
        sweep();
        toast('接续源：' + cand.name);
      });
      box.appendChild(item);
    });

    document.body.appendChild(box);
    menu = box;
    // 贴着药丸下方展开；超出视口就往上翻
    const r = anchorEl.getBoundingClientRect();
    const h = box.offsetHeight;
    const top = (r.bottom + 6 + h > window.innerHeight) ? Math.max(8, r.top - h - 6) : r.bottom + 6;
    box.style.left = Math.max(8, Math.min(r.left, window.innerWidth - box.offsetWidth - 8)) + 'px';
    box.style.top = top + 'px';
  }

  const onDown = (e) => { if (menu && !menu.contains(e.target)) closeMenu(); };
  const onKey = (e) => { if (e.key === 'Escape') closeMenu(); };

  /* 每个视频节点的药丸。renderNodes() 会在 html 变化时整块重建 innerHTML，药丸会被冲掉，
   * 所以用「签名比对」重建：签名没变就别动 DOM（否则 observer 自己会把自己叫醒，无限循环）。 */
  function patchNode(id) {
    const el = document.getElementById('n_' + id);
    const n = nodeById(id);
    if (!el || !n) return;
    const rec = anchorOf(n);
    const sig = rec ? rec.url + '|' + (rec.name || '') : '';
    const have = el.querySelector('.anc-wrap');
    if (have && have.dataset.sig === sig) return;
    if (have) have.remove();
    const wrap = makeChip(n, rec);
    wrap.dataset.sig = sig;
    el.appendChild(wrap);
  }

  function sweep() {
    const s = st();
    if (!s) return;
    const ids = (s.nodes || []).filter(n => n && n.type === 'minimax').map(n => n.id);
    ids.forEach(id => { try { patchNode(id); } catch (e) { /* 单个节点出错不影响其它 */ } });
    document.querySelectorAll('.anc-wrap').forEach(el => {
      const host = el.closest('.h3-node');
      if (!host || !ids.includes(host.dataset.id)) el.remove();
    });
    try { drawLines(); } catch (e) { /* 画线失败不该挡住药丸 */ }
  }

  /* ------------------------------------------------------ 画布上的接续虚线 */

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const LINE_FOR = 'data-anc-for';

  /* 覆盖层挂在 body 上、用 position:fixed + 视口坐标：节点的 getBoundingClientRect
   * 已经是变换后的屏幕位置，所以画布平移/缩放/拖节点全都自动跟上，
   * 不需要（也不允许，AGENTS.md R3）去读画布内部的 transform 矩阵。 */
  function lineLayer() {
    let svg = document.querySelector('svg.anc-lines');
    if (svg) return svg;
    svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'anc-lines');
    svg.setAttribute('aria-hidden', 'true');
    document.body.appendChild(svg);
    return svg;
  }

  function drawLines() {
    const s = st();
    if (!s) return;
    const svg = lineLayer();
    const want = new Map();
    (s.nodes || []).forEach(n => {
      const rec = anchorOf(n);
      if (!rec || !rec.nodeId || rec.nodeId === n.id) return;   // 自己接自己没意义
      const srcEl = document.getElementById('n_' + rec.nodeId);
      const dstEl = document.getElementById('n_' + n.id);
      if (!srcEl || !dstEl) return;                              // 源节点被删了就不画
      const a = srcEl.getBoundingClientRect();
      const b = dstEl.getBoundingClientRect();
      if (!a.width || !b.width) return;                          // 被折叠/隐藏
      if (a.right < -400 || a.left > window.innerWidth + 400) return;
      want.set(n.id, { a, b });
    });

    // 复用已有 path：每次重建 DOM 会让 dash 动画从 0 重来，看着像抽筋
    svg.querySelectorAll('g[' + LINE_FOR + ']').forEach(g => {
      if (!want.has(g.getAttribute(LINE_FOR))) g.remove();
    });

    want.forEach((pair, id) => {
      const a = pair.a;
      const b = pair.b;
      // 端点跟着相对位置走：上下摞着就连底边→顶边（竖 S），左右并排才连右缘→左缘。
      // 固定用左右缘的话，分镜台里最常见的「上一个镜在正上方」会绕出一个大 S 形，
      // 横穿两张卡片边缘，看不出是谁接谁。
      const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      const stacked = overlapX > overlapY;      // 水平重叠更多 ⇒ 垂直排列
      let x1, y1, x2, y2, c1x, c1y, c2x, c2y;
      if (stacked) {
        const down = b.top >= a.top;
        x1 = a.left + a.width / 2;
        y1 = down ? a.bottom + 4 : a.top - 4;
        x2 = b.left + b.width / 2;
        y2 = down ? b.top - 4 : b.bottom + 4;
        const bend = Math.max(30, Math.min(120, Math.abs(y2 - y1) * 0.5));
        c1x = x1; c1y = down ? y1 + bend : y1 - bend;
        c2x = x2; c2y = down ? y2 - bend : y2 + bend;
      } else {
        const right = b.left >= a.left;
        x1 = right ? a.right + 4 : a.left - 4;
        y1 = a.top + a.height / 2;
        x2 = right ? b.left - 4 : b.right + 4;
        y2 = b.top + b.height / 2;
        const bend = Math.max(40, Math.min(200, Math.abs(x2 - x1) * 0.5));
        c1x = right ? x1 + bend : x1 - bend; c1y = y1;
        c2x = right ? x2 - bend : x2 + bend; c2y = y2;
      }
      const d = 'M' + x1 + ' ' + y1
        + ' C' + c1x + ' ' + c1y + ', ' + c2x + ' ' + c2y
        + ', ' + x2 + ' ' + y2;

      let g = svg.querySelector('g[' + LINE_FOR + '="' + id + '"]');
      if (!g) {
        g = document.createElementNS(SVG_NS, 'g');
        g.setAttribute(LINE_FOR, id);
        const hit = document.createElementNS(SVG_NS, 'path');   // 加粗的透明命中区，方便点
        hit.setAttribute('class', 'anc-line-hit');
        const path = document.createElementNS(SVG_NS, 'path');
        path.setAttribute('class', 'anc-line');
        g.appendChild(hit);
        g.appendChild(path);
        svg.appendChild(g);
      }
      const hit = g.firstChild;
      const path = g.lastChild;
      path.setAttribute('d', d);
      hit.setAttribute('d', d);
      g.setAttribute('data-anc-name', (anchorOf((s.nodes || []).find(x => x.id === id)) || {}).name || '');
    });
  }


  function boot() {
    if (document.querySelector('style[' + PATCH_FLAG + ']')) return;
    const style = document.createElement('style');
    style.setAttribute(PATCH_FLAG, '');
    style.textContent = CSS;
    document.head.appendChild(style);
    document.addEventListener('mousedown', onDown, true);
    document.addEventListener('keydown', onKey);
    // 一变就补（renderNodes 整块重建）；interval 兜底（只改 textContent 的那种更新不触发 childList）
    const obs = new MutationObserver(() => { try { sweep(); } catch (e) { } });
    obs.observe(document.body, { childList: true, subtree: true });
    setInterval(() => { try { sweep(); } catch (e) { } }, POLL);
    // 线要跟手：100ms 只重画虚线（只改 d 属性，不重建 DOM），比 900ms 的 sweep 轻
    setInterval(() => { try { drawLines(); } catch (e) { } }, 100);
    window.addEventListener('resize', () => { try { drawLines(); } catch (e) { } });
    sweep();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();

  // 测试钩子：headless 起不来，只能 node + DOM stub 跑真脚本，
  // 没有出口就断言不了「该注入的时候注入了没有 / 模板不对时有没有拦住」。
  window.__anc = {
    anchorTpl, anchorNode, sweep, patchNode, pickCandidates, patchBody, uploadSource,
    comfyNameOf, anchorOf, setAnchor, boot, closeMenu, drawLines, lineLayer
  };
})();
