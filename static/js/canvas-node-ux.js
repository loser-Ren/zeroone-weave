/* 节点交互增强（补丁层追加，不改基线 h3-canvas.js 一行）
 *
 * 交互机制：
 *   1. 选中即显示的节点工具条 —— 下载（取版本池最终版）、复制素材链接、预览放大、设为粘贴位置；
 *   2. Ctrl+V 系统剪贴板贴图 —— 截图直接进画布（上游 Ctrl+V 只处理节点剪贴板）；
 *   3. 全画布任意位置拖入文件 —— 上游 drop 只绑在参考条 #panelRefs 上。
 *
 * 约束（AGENTS.md R3 / docs/PLAN.md 1.3）：
 *   - 只读 window.__h3 暴露的 state / scheduleSave / setFinalImage / imageVersions；
 *   - 落点、连线、存盘复用上游已有约定（见 h3-canvas.js:4613 uploadFiles 的落位与连线规则）；
 *   - DOM 只追加：工具条是挂 body 的独立浮层（跟随 .h3-node.sel 位置），CSS 走独立文件；
 *   - 不包装 window.fetch，不与 gg-inline-workflow / h3-anchor-source 的 fetch 链打架。
 *
 * 与上游 Ctrl+V 的分工：keydown 抢不过上游（它 addEventListener 在前且 preventDefault），
 * 所以贴图走 document 'paste' 事件——读 clipboardData.files；只有剪贴板里真有图片文件
 * 才拦截，纯文本 / 节点剪贴板照旧走上游 pasteNodeAt（h3-canvas.js:3658）。
 */
(() => {
  'use strict';

  /* ----------------------------- 基础工具 ----------------------------- */

  const st = () => (window.__h3 && window.__h3.state) || null;

  function toast(msg, isErr) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle('err', !!isErr);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 4200 : 2200);
  }

  const esc = s => String(s ?? '').replace(/[&<>"]/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  /* UUIDv4：旧的时间戳+4 位随机在批量建节点时会撞（2026-11-22 画布断头线事故） */
  function uid(p) {
    const c = window.crypto || {};
    const head = p ? p + '_' : '';
    if (typeof c.randomUUID === 'function') return head + c.randomUUID().replace(/-/g, '');
    const b = new Uint8Array(16);
    if (typeof c.getRandomValues === 'function') c.getRandomValues(b);
    else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    return head + Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
  }

  function fileKindOf(file) {
    if (!file) return '';
    const type = String(file.type || '').toLowerCase();
    const name = String(file.name || '').toLowerCase();
    if (type.startsWith('video/') || /\.(mp4|webm|mov|m4v)$/.test(name)) return 'video';
    if (type.startsWith('audio/') || /\.(mp3|wav|m4a|aac|ogg|flac)$/.test(name)) return 'audio';
    if (type.startsWith('image/') || /\.(png|jpe?g|webp|gif|bmp|avif)$/.test(name)) return 'image';
    return '';
  }

  function guessKind(url) {
    const u = String(url || '').split('?')[0].toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
    if (/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(u)) return 'audio';
    return 'image';
  }

  /* 与上游同款：节点元素 id = 'n_' + 节点 id（h3-canvas.js:1242） */
  const pickEl = id => document.getElementById('n_' + id);

  /* 屏幕坐标 → 世界坐标：上游没暴露 screenToWorld，按它的实现（h3-canvas.js:2516）
     反推 —— #world 的 translate3d(x,y) scale(s)，boardRect 缓存失效不影响近似值 */
  function screenToWorld(cx, cy) {
    const s = st();
    const world = document.getElementById('world');
    const board = document.getElementById('board');
    if (!s || !world || !board) return { x: 0, y: 0 };
    const b = board.getBoundingClientRect();
    const v = s.view || { x: 0, y: 0, s: 1 };
    return { x: (cx - b.left - v.x) / v.s, y: (cy - b.top - v.y) / v.s };
  }

  function nodeTitle(n) {
    if (!n) return '节点';
    const custom = String(n.title || '').trim();
    if (custom) return custom.slice(0, 24);
    const name = String(n.name || '').trim();
    if (name) return name.slice(0, 24);
    /* 读上游节点头上那行（「图片节点 3」）。此前回退到裸 id，
       悬浮条上写着 img_mw8hfc6ksujq，和画布上的标题对不上。 */
    try {
      const el = pickEl(n.id);
      const head = el && el.querySelector('.h3-node-head > b');
      const text = head ? head.textContent.trim() : '';
      if (text) return text.slice(0, 24);
    } catch (e) { /* 节点还没渲染：退回 id */ }
    return String(n.id || '');
  }

  /* 版本池真源：优先最终版，回落第一张（与 primaryMedia 同口径，但自己读 __h3 能拿到的字段） */
  function finalMediaOf(n) {
    if (!n) return null;
    const list = Array.isArray(n.images) ? n.images : [];
    if (!list.length) return null;
    const urlOf = it => (typeof it === 'string' ? it : (it && (it.url || it.path || it.src)) || '');
    if (n.finalUrl) {
      const hit = list.find(it => urlOf(it) === n.finalUrl);
      if (hit) return { url: urlOf(hit), kind: hit.kind || guessKind(urlOf(hit)), name: hit.name || '' };
    }
    const first = list[0];
    return { url: urlOf(first), kind: first.kind || guessKind(urlOf(first)), name: first.name || '' };
  }

  /* --------------------------- 媒体下载 --------------------------- */

  function fileNameFromUrl(url, fallbackExt) {
    const raw = decodeURIComponent(String(url || '').split('?')[0].split('/').pop() || '');
    const base = raw.replace(/\.[a-z0-9]{2,5}$/i, '') || 'media';
    return base + (fallbackExt || '');
  }

  async function downloadMedia(url, name) {
    if (window.TingyinSave) { window.TingyinSave.url(url, name); return; }
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const blob = await res.blob();
      const a = document.createElement('a');
      const objUrl = URL.createObjectURL(blob);
      a.href = objUrl;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(objUrl), 4000);
      toast('已开始下载');
    } catch (err) {
      toast('下载失败：' + (err && err.message ? err.message : err), true);
    }
  }

  /* ------------------------ 选中态浮动工具条 ------------------------ */

  /* 记录上一个工具条宿主：选中切换时只挪位置，不反复建删 */
  const bar = document.createElement('div');
  bar.className = 'nux-bar';
  bar.hidden = true;
  let barFor = '';           // 当前工具条对应的 nodeId
  let barHideTimer = 0;

  const ICONS = {
    download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 4v11m0 0l-4.5-4.5M12 15l4.5-4.5M4.5 19.5h15"/></svg>',
    link: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M10.5 13.5a4 4 0 0 0 5.66 0l3-3a4 4 0 1 0-5.66-5.66l-1.5 1.5m1.5 7.66a4 4 0 0 1-5.66 0l-3 3a4 4 0 1 0 5.66 5.66l1.5-1.5" stroke-linecap="round"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/></svg>'
  };

  /* 工具条宽度只在内容重建后量一次；每帧读 offsetWidth 会强制同步布局，
     156 节点 / 356 连线的画布上这是最贵的一处只读操作。 */
  let barW = 0;
  function setBarHidden(v) {
    if (bar.hidden !== v) bar.hidden = v;
  }
  function setBarNode(nodeId) {
    if (bar.dataset.node !== nodeId) bar.dataset.node = nodeId;
  }
  function placeBar(nodeId) {
    const s = st();
    if (!s) return;
    const n = (s.nodes || []).find(x => x.id === nodeId);
    const el = pickEl(nodeId);
    if (!n || !el) { hideBar(); return; }
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) { hideBar(); return; }
    setBarHidden(false);
    setBarNode(nodeId);
    if (!barW) barW = bar.offsetWidth || 150;
    const bw = barW;
    const left = Math.min(Math.max(8, r.left + r.width / 2 - bw / 2), innerWidth - bw - 8);
    const top = Math.max(8, r.top - 40);
    /* 变了才写：每帧无条件写 style 会喂给 observer（自己触发自己），拖动时开销翻倍 */
    if (bar.style.left !== left + 'px') bar.style.left = left + 'px';
    if (bar.style.top !== top + 'px') bar.style.top = top + 'px';
  }

  function hideBar() {
    setBarHidden(true);
    setBarNode('');
  }

  /* 节点在跑（有 .running 角标）时工具条让位，避免叠在角标上；
     完整面板 / 灯箱（双击预览）开着时也让位（同一套遮挡判定）。
     2026-11-28：节点浮框 dock 也加入让位——dock z-index 117，本条 118，
     dock 翻到节点上方时本条正好压住它底部的参数行（「名字挡住提示词框」）。
     dock 显隐不派发自定义事件，但每 500ms 的 wakeBar + 显隐时的 pointer 事件
     都会触发 syncBar，所以这里读 DOM 就能及时藏住。 */
  function overlayOpen() {
    const panel = document.getElementById('panel');
    if (panel && !panel.hidden) return true;
    const lb = document.getElementById('lightbox');
    if (lb && !lb.hidden) return true;
    const dock = document.querySelector('.nd-dock');
    return !!(dock && !dock.hidden);
  }

  function syncBar() {
    const s = st();
    if (!s) return;
    const id = s.selId || '';
    if (!id) { if (bar.dataset.node) hideBar(); return; }
    if (overlayOpen()) { hideBar(); return; }
    const el = pickEl(id);
    if (!el) { hideBar(); return; }
    if (barFor !== id) {
      barFor = id;
      buildBarButtons(id);
    }
    if (el.classList.contains('running')) { bar.hidden = true; return; }
    placeBar(id);
  }

  function buildBarButtons(nodeId) {
    const s = st();
    const n = s && (s.nodes || []).find(x => x.id === nodeId);
    if (!n) { hideBar(); return; }
    /* 文本节点没有媒体，不显示下载/预览，只保留「贴图落点」 */
    const isText = n.type === 'prompt';
    const m = isText ? null : finalMediaOf(n);
    const title = nodeTitle(n);
    bar.innerHTML =
      `<span class="nux-bar-title" title="${esc(title)}">${esc(title)}</span>`
      + (m && m.url ? `<button data-nux="download" title="下载${m.kind === 'video' ? '视频' : '图片'}（最终版）">${ICONS.download}</button>` : '')
      + (m && m.url ? `<button data-nux="copy" title="复制素材链接">${ICONS.link}</button>` : '')
      + (m && m.url ? `<button data-nux="preview" title="预览放大">${ICONS.eye}</button>` : '');
    bar.style.display = '';
    barW = 0;              // 内容变了，宽度要重新量一次
  }

  bar.addEventListener('mousedown', e => e.stopPropagation());
  bar.addEventListener('click', async e => {
    const b = e.target.closest('[data-nux]');
    if (!b) return;
    e.preventDefault();
    e.stopPropagation();
    const s = st();
    const n = s && (s.nodes || []).find(x => x.id === bar.dataset.node);
    if (!n) { hideBar(); return; }
    const act = b.dataset.nux;
    const m = finalMediaOf(n);
    if (act === 'download' && m && m.url) {
      const kind = m.kind || guessKind(m.url);
      const ext = kind === 'video' ? '.mp4' : kind === 'audio' ? '.mp3' : '.png';
      downloadMedia(m.url, fileNameFromUrl(m.url, ext));
    } else if (act === 'copy' && m && m.url) {
      const url = location.origin + m.url;
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(url).then(() => toast('素材链接已复制'), () => toast('复制失败', true));
      }
    } else if (act === 'preview' && m && m.url) {
      /* 复用上游灯箱（h3.html 固定 id） */
      const lb = document.getElementById('lightbox');
      const inner = document.getElementById('lbInner');
      const kind = m.kind || guessKind(m.url);
      if (lb && inner) {
        inner.innerHTML = kind === 'video'
          ? `<video src="${esc(m.url)}" controls autoplay loop playsinline></video>`
          : kind === 'audio'
            ? `<audio src="${esc(m.url)}" controls autoplay></audio>`
            : `<img src="${esc(m.url)}" alt="">`;
        lb.hidden = false;
      }
    }
  });
  /* 鼠标在工具条上时挂起自动隐藏；离开后 1.2s 无宿主再藏 */
  bar.addEventListener('mouseenter', () => { clearTimeout(barHideTimer); });
  bar.addEventListener('mouseleave', () => {
    clearTimeout(barHideTimer);
    barHideTimer = setTimeout(() => { const s = st(); if (!s || !s.selId) hideBar(); }, 1200);
  });

  /* 事件驱动跟随（2026-11-08 性能实测）：原 rAF 每帧无条件 syncBar，
     加上 dock / asset-bridge 两套循环，静止时也每帧 3 次强制布局。
     现在只有交互帧或状态变化帧才同步，空闲帧零 DOM 读写。 */
  let barWakeFrames = 2;
  function wakeBar(n) { const v = n || 2; if (barWakeFrames < v) barWakeFrames = v; }
  function scheduleFollow() { wakeBar(2); }

  /* --------------------- Ctrl+V 贴图 / 全画布拖文件 --------------------- */

  /* 剪贴板重复去重：Windows 截图会在 files 与 items 各出现一次同一张 PNG
     （名字可能不同：files 里叫 Screenshot.png、items 里叫 image.png）。
     两级口径：严格键 name|size|type|lastModified 精确去重；宽松键 size|type 拦
     「同一文件双源登记」——size 与 mime 都相同的两份几乎必是同一张截图，
     而 size 完全相同的两张不同图片现实中遇不到。 */
  function collectImageFiles(dt) {
    const out = [];
    const seen = new Set();
    const seenLoose = new Set();
    const push = (f, loose) => {
      if (!f || !fileKindOf(f)) return;
      const key = `${f.name || ''}|${f.size}|${f.type}|${f.lastModified}`;
      if (seen.has(key)) return;
      const looseKey = `${f.size}|${f.type}`;
      if (seenLoose.has(looseKey)) return;
      seen.add(key);
      seenLoose.add(looseKey);
      out.push(f);
    };
    if (dt.files) [...dt.files].forEach(f => push(f, false));
    if (dt.items) {
      [...dt.items].forEach(it => {
        if (it.kind === 'file') {
          const f = it.getAsFile && it.getAsFile();
          if (f) push(f, true);
        }
        /* 网页上复制的 <img>：剪贴板只有 text/html，挖出 <img src> 转 dataURL */
        if (it.kind === 'string' && it.type === 'text/html' && it.getAsString) {
          it.getAsString(html => {
            const hit = String(html || '').match(/<img[^>]+src=["']?([^"'\s>]+)/i);
            const src = hit && hit[1];
            if (src && /^data:image\//i.test(src)) {
              dataUrlToFile(src).then(f => { if (f) importExternal([f], lastPointerWorld()); })
                .catch(() => { });
            }
          });
        }
      });
    }
    return out;
  }

  async function dataUrlToFile(dataUrl) {
    const res = await fetch(dataUrl);
    const blob = await res.blob();
    const ext = (blob.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
    return new File([blob], `paste_${Date.now()}.${ext}`, { type: blob.type });
  }

  function lastPointerWorld() {
    const s = st();
    if (!s) return { x: 0, y: 0 };
    const board = document.getElementById('board');
    if (!board) return { x: 0, y: 0 };
    const b = board.getBoundingClientRect();
    /* 上游 lastWorld 没暴露；用「最后指针事件」近似 —— 记在本组件里 */
    const p = nux.lastPointer || { clientX: b.left + b.width / 2, clientY: b.top + b.height / 2 };
    return screenToWorld(p.clientX, p.clientY);
  }

  const nux = { lastPointer: null };
  document.addEventListener('pointermove', e => { nux.lastPointer = { clientX: e.clientX, clientY: e.clientY }; }, { passive: true });

  /* 节点卡片里的 <img> 没带 draggable="false"（上游只给面板参考缩略图加了，
     h3-canvas.js:1390 节点卡上的没加）——浏览器原生图片拖拽：拖节点时从图上
     起手就变成拖图片，松手 drop 到画布被我们的 drop 分支接住 → 建了一个新节点
     =「拖动一下复制了一个」（2026-11-08 用户实测）。
     修：节点卡片内的 img 一律 draggable=false + 数据落点在本节点的 drop 不建新节点。 */
  function disableNodeImgDrag() {
    /* 节点卡片 + dock 提示词条 + 资产面板的媒体缩略图一起禁（都是同一类事故源） */
    document.querySelectorAll('#nodeLayer .h3-media img, .nd-dock img, .ab-panel img, .ab-menu img')
      .forEach(img => {
        if (img.getAttribute('draggable') !== 'false') img.setAttribute('draggable', 'false');
      });
  }

  /* drop 的是「来自本画布节点/面板的图片」时（原生拖拽 dataTransfer 只有 URL/HTML，
     没有文件），不当作新素材导入 */
  function dropIsInternalMedia(dt) {
    if (!dt) return false;
    if (dt.files && dt.files.length) return false;   // 真文件拖拽（资源管理器/桌面）照常导入
    const types = [...(dt.types || [])];
    if (types.includes('Files')) return false;
    return types.includes('text/uri-list') || types.includes('text/html');
  }

  const pending = new Map();   // nodeId -> { blobUrl }

  function releasePending(nodeId) {
    const p = pending.get(nodeId);
    if (p) {
      try { URL.revokeObjectURL(p.blobUrl); } catch (e) { }
      pending.delete(nodeId);
    }
  }

  /* 上传一个文件并建节点；有选中节点时自动连线（对齐 uploadFiles 的 linkTo 规则） */
  async function importExternal(files, at) {
    const s = st();
    if (!s || !files || !files.length) return;
    const linkTo = s.selId && (s.nodes || []).some(x => x.id === s.selId) ? s.selId : '';
    const cx = at && Number.isFinite(at.x) ? at.x : 0;
    const cy = at && Number.isFinite(at.y) ? at.y : 0;
    let lastId = '';
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      const fk = fileKindOf(f) || 'image';
      /* 1. 先建 blob 占位节点，立刻出现在画布上（落点以鼠标为中心） */
      const blobUrl = fk === 'image' ? URL.createObjectURL(f) : '';
      const node = {
        id: uid(fk === 'video' ? 'vid' : fk === 'audio' ? 'aud' : 'img'),
        type: 'image',
        x: Math.round(cx - 166 + i * 340), y: Math.round(cy - 122),
        w: 332, h: 244,
        nodeKind: 'asset',   // 拖进来的文件是素材，不是生成节点
        images: [{ url: blobUrl || '', kind: fk, name: f.name, _pending: true }],
        name: f.name
      };
      s.nodes.push(node);
      lastId = node.id;
      if (blobUrl) pending.set(node.id, { blobUrl });
      if (linkTo) s.connections.push({ id: uid('conn'), from: node.id, to: linkTo });
      /* 先铺占位卡面 + 补渲染（新节点要立刻可见），连线下轮上游 render 时一起画 */
      renderBridgeSafe();
      repaintPendingNodes();
      /* 2. 后台上传，成功回填真实 URL；失败把占位图删掉留节点（可重传或手动删） */
      try {
        const fd = new FormData();
        fd.append('files', f, f.name);
        const res = await fetch('/api/upload', { method: 'POST', body: fd });
        if (!res.ok) {
          let detail = 'HTTP ' + res.status;
          try { const d = await res.json(); detail = d.detail || detail; } catch (e) { }
          throw new Error(detail);
        }
        const data = await res.json();
        const name = data.files?.[0]?.comfy_name;
        if (!name) throw new Error('上传失败');
        const url = `/api/view?filename=${encodeURIComponent(name)}&type=input`;
        const live = (st().nodes || []).find(x => x.id === node.id);
        if (!live) continue;   // 上传期间节点被删了
        releasePending(node.id);
        live.images = [{ url, kind: fk, name: f.name }];
        delete live._html;     // 逼 renderNodes 重建这一块
        renderBridgeSafe();    // 立即按真图重铺（否则占位卡面挂到下次交互）
        forceRepaintNode(node.id);
        scheduleSaveSafe();      } catch (err) {
        const live = (st().nodes || []).find(x => x.id === node.id);
        if (live) {
          live.images = [];
          delete live._html;
          renderBridgeSafe();
          forceRepaintNode(node.id);
        }
        releasePending(node.id);
        toast(`「${f.name}」导入失败：${err && err.message ? err.message : err}`, true);
      }
    }
    scheduleSaveSafe();
    /* 选中最后一个（与 uploadFiles 完成后的行为一致） */
    if (lastId && !linkTo) {
      const last = (st().nodes || []).find(x => x.id === lastId);
      if (last) { s.selId = last.id; forceRepaintNode(lastId); }
    }
    renderBridgeSafe();
  }

  function scheduleSaveSafe() {
    try { window.__h3.scheduleSave && window.__h3.scheduleSave(); } catch (e) { }
  }

  /* 渲染补丁：上游 render() 不在 __h3 钩子里，push 节点后上游不会重绘。
     优先用资产桥（canvas-asset-bridge.js）的 renderBridge——它按上游 renderNodes
     的增量口径铺 DOM；桥还没加载时这里退化为「什么都不铺」，等上游下一次
     render（用户任何一次点击/拖拽都会触发）校正，占位卡面由 repaintPendingNodes 兜。 */
  function renderBridgeSafe() {
    try {
      if (window.__ab && window.__ab.renderBridge) window.__ab.renderBridge();
    } catch (e) { }
  }

  /* 上游 renderNodes 只在 el._html !== html 时重建；占位图换真图靠改 _html 触发。
     __h3 没暴露 renderNodes，所以占位卡面由 repaintPendingNodes 手动铺，
     上传完成后清掉 _html 标记，下一次上游 render()（连线/存盘后都会触发）
     自然按真数据重建这块卡。 */
  function forceRepaintNode(nodeId) {
    const el = pickEl(nodeId);
    if (!el) return;
    delete el._html;
    el.dataset.nuxTouch = String(Date.now());   // 触发 observer 的 sweep
  }

  /* 按上游 nodeHTML 的口径重建占位/真图：只处理本组件创建的 _pending 节点，
     其它节点一律不碰（那是上游 renderNodes 的领地） */
  function repaintPendingNodes() {
    const s = st();
    if (!s) return;
    (s.nodes || []).forEach(n => {
      if (!n || !Array.isArray(n.images) || !n.images.length) return;
      const it = n.images[0];
      const isPending = it && it._pending && /^blob:/.test(it.url || '');
      const el = pickEl(n.id);
      if (!el) return;
      if (isPending) {
        /* 占位期：直接把 .h3-media 里的图换成 blob 图（上游渲染的 img src 是 blob url，
           本身就能显示；这里只保证标题/角标正常） */
        if (!el._html) {
          /* 上游还没渲染过这块（节点刚加），手动铺一个最小卡面，等上游 render 接管 */
          el.innerHTML = `<div class="h3-node-head"><b>${esc(nodeTitle(n))}</b></div>`
            + `<div class="h3-card"><div class="h3-media" style="width:${Number(n.w || 332)}px;height:${Number(n.h || 244)}px">`
            + (it.url ? `<img src="${esc(it.url)}" alt="" style="object-fit:contain">` : `<div class="h3-ph"><span>上传中…</span></div>`)
            + `<span class="nux-up-tag">导入中…</span></div></div>`;
          el._html = 'nux-pending:' + it.url;
        }
      } else if (el._html && String(el._html).startsWith('nux-pending:')) {
        /* 上传完成：清掉占位标记，让上游 renderNodes 下一次按真数据重建 */
        delete el._html;
        el.dataset.nuxTouch = String(Date.now());
      }
    });
  }

  /* --------------------------- 事件绑定 --------------------------- */

  function boot() {
    if (document.querySelector('style[data-nux]')) return;
    /* CSS 走独立文件（h3.html 已引入）；这里只挂 DOM 与事件 */
    document.body.appendChild(bar);

    /* 1. 拖文件进画布：capture 阶段挂在 document 上，不与参考条 #panelRefs
          的既有 drop 打架（参考条自己 stopPropagation 与否都先到我这）。
          dragenter/leave 配对在快速移出窗口 / Esc 取消时会漏（overlay 永挂、
          画面像卡死），所以类名由「dragover 心跳」维持：250ms 内没有 dragover
          就撤提示层，drop/blur/Esc 兜底清零 */
    let dragDepth = 0;
    let dragHeartbeat = 0;
    const hasFiles = dt => dt && [...(dt.types || [])].includes('Files');
    const clearDragUi = () => {
      dragDepth = 0;
      clearTimeout(dragHeartbeat);
      dragHeartbeat = 0;
      document.body.classList.remove('nux-file-drag');
    };
    document.addEventListener('dragenter', e => {
      if (!hasFiles(e.dataTransfer)) return;
      dragDepth++;
      document.body.classList.add('nux-file-drag');
    });
    document.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) clearDragUi();
    });
    document.addEventListener('dragover', e => {
      if (!hasFiles(e.dataTransfer)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
      /* 心跳：拖动进行中每几十毫秒就有一次 dragover；停了就说明拖拽已断 */
      clearTimeout(dragHeartbeat);
      dragHeartbeat = setTimeout(clearDragUi, 250);
    });
    document.addEventListener('drop', e => {
      if (!hasFiles(e.dataTransfer)) return;
      /* 拖的是本画布卡片里的图片（原生 img 拖拽，没有 Files）→ 不导入，
         这就是「拖动节点结果复制出一个新节点」的源头 */
      if (dropIsInternalMedia(e.dataTransfer)) { clearDragUi(); e.preventDefault(); return; }
      e.preventDefault();
      clearDragUi();
      const s = st();
      if (!s || !s.canvas) return;
      const files = collectImageFiles(e.dataTransfer);
      if (!files.length) return;
      const at = screenToWorld(e.clientX, e.clientY);
      importExternal(files, at);
    });
    /* 拖拽被 Esc 取消 / 切窗口：dragleave 不一定来，兜底 */
    window.addEventListener('blur', clearDragUi);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') clearDragUi(); });

    /* 1b. 节点卡片 img 禁用原生拖拽（双保险：drop 分流之外从源头禁）。
         观察器只处理「本次新增的子树」：原实现每次 DOM 变动都全文档
         querySelectorAll 一遍所有 img，上游一次 renderNodes 就被放大成全画布扫描。 */
    disableNodeImgDrag();
    function forbidImgDrag(img) {
      if (img && img.getAttribute && img.getAttribute('draggable') !== 'false') img.setAttribute('draggable', 'false');
    }
    const imgObs = new MutationObserver(muts => {
      try {
        for (const m of muts) {
          if (!m.addedNodes || !m.addedNodes.length) continue;
          for (const node of m.addedNodes) {
            if (!node || node.nodeType !== 1) continue;
            if (String(node.tagName).toUpperCase() === 'IMG') forbidImgDrag(node);
            if (node.querySelectorAll) node.querySelectorAll('img').forEach(forbidImgDrag);
          }
        }
      } catch (e) { }
    });
    imgObs.observe(document.getElementById('nodeLayer') || document.body, { childList: true, subtree: true });

    /* 2. Ctrl+V 分流（2026-11-28 修「复制的图片粘贴后成猫」）：
       上游 h3-canvas.js 的 window keydown 对 Ctrl+V 无条件 preventDefault +
       pasteNodeAt。Chromium 里 keydown 一旦 preventDefault，paste 事件就不再派发
       （本机 playwright 实测：拦下后 paste 监听一次都不触发），于是系统剪贴板里的
       图片永远走不到下面的贴图分支，粘贴的一直是节点剪贴板里上一次复制的节点
       （现场是「黑色的猫站在墙头上」那张）。
       修法：window capture 抢在基线 keydown 前拦 Ctrl+V（只拦、不 preventDefault），
       让 paste 事件能正常到达；输入框里一律放行，保持浏览器原生粘贴文本。
       合成事件带 __nuxNodePaste 标记，避免被自己再次拦下。 */
    window.addEventListener('keydown', e => {
      if (e.__nuxNodePaste) return;
      if (!(e.ctrlKey || e.metaKey) || String(e.key || '').toLowerCase() !== 'v') return;
      const ae = document.activeElement;
      if (ae && (/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName || '')
        || ae.isContentEditable || ae.closest?.('[contenteditable="true"], .h3-prompt-editor'))) return;
      e.stopImmediatePropagation();
    }, true);

    /* 没有媒体文件时，合成一次 keydown 把节点粘贴交还给上游 pasteNodeAt。
       基线 keydown 绑在 window 冒泡，合成事件能到（实测）；标记防自拦。 */
    function forwardNodePaste() {
      const ev = new KeyboardEvent('keydown', { key: 'v', ctrlKey: true, bubbles: true, cancelable: true });
      ev.__nuxNodePaste = true;
      window.dispatchEvent(ev);
    }

    /* 2b. Ctrl+V 贴图：paste 事件里分流——有媒体文件建节点，没有则转发节点粘贴 */
    document.addEventListener('paste', e => {
      const cd = e.clipboardData;
      if (!cd) return;
      const ae = document.activeElement;
      const inField = !!ae && (/^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName || '') || ae.isContentEditable);
      if (inField) return;         // 输入框里粘贴不建节点，交给浏览器原生
      const files = collectImageFiles(cd);
      if (!files.length) { forwardNodePaste(); return; }  // 节点剪贴板（Ctrl+C 复制的节点）
      /* 单文件 + 选中可替换媒体节点：让给 canvas-asset-bridge 的「替换」分支
         （它 register 在本组件之后，两个 paste 监听同在 document capture，
          stopPropagation 挡不住同节点后续监听器，不避让就会「新建 + 替换」双动作）。 */
      const s = st();
      const canReplace = s && s.selId && (s.nodes || []).some(n => n.id === s.selId
        && (n.type === 'minimax' || (n.type === 'image' && Array.isArray(n.images))));
      if (files.length === 1 && canReplace) return;
      e.preventDefault();
      e.stopPropagation();
      importExternal(files, lastPointerWorld());
    }, true);

    /* 3. 指针落下时记位置（粘贴落点用） */
    document.addEventListener('pointerdown', e => { nux.lastPointer = { clientX: e.clientX, clientY: e.clientY }; }, { passive: true });

    /* 4. 工具条跟随：只认「节点卡自身」的 class 变化。
         上游选中节点时 renderWires 会一次性给 347 条连线 path 改 class，
         原观察器挂在 body 上会收到 347 条 record 并顺手遍历全画布节点 ——
         点一个节点却把整张画布扫一遍，正是「相互影响」的放大器。 */
    const obs = new MutationObserver(muts => {
      const nodeClass = muts.some(m => m.type === 'attributes' && m.attributeName === 'class'
        && m.target && m.target.classList && m.target.classList.contains('h3-node'));
      const childChange = pending.size && muts.some(m => m.type === 'childList');
      if (!nodeClass && !childChange) return;
      try {
        if (nodeClass) wakeBar(2);
        if (childChange) repaintPendingNodes();
      } catch (e) { }
    });
    obs.observe(document.getElementById('nodeLayer') || document.body,
      { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    ['pointerover', 'pointerout', 'pointermove', 'pointerdown', 'pointerup',
      'mousemove', 'wheel', 'click', 'keydown', 'scroll', 'blur'].forEach(t =>
      document.addEventListener(t, () => wakeBar(2), { capture: true, passive: true }));
    window.addEventListener('resize', () => { barW = 0; wakeBar(3); });
    (function loop() {
      if (barWakeFrames > 0) {
        barWakeFrames -= 1;
        try { syncBar(); } catch (e) { }
      }
      requestAnimationFrame(loop);
    })();

    /* 5. 画布切换/面板打开时工具条立刻藏（上游没给钩子，按 selId 变化兜） */
    setInterval(() => { wakeBar(1); }, 500);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();

  /* 测试钩子：headless 起不来，靠 node + DOM stub 跑真脚本断言行为 */
  window.__nux = {
    bar, syncBar, buildBarButtons, hideBar, placeBar,
    collectImageFiles, importExternal, finalMediaOf, fileKindOf,
    dropIsInternalMedia, disableNodeImgDrag,
    repaintPendingNodes, state: () => st(), _internal: nux
  };
})();
