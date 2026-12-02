/* 节点正下方的轻提示词条 + 视频 hover 自动播放（补丁层 追加，不改基线一行）
 *
 * 参考 LibTV 的选中态布局（用户 2026-11-07 截图）：点开节点提示词在正下方，
 * 带「上传 / 画布参考 / 风格」按钮、右下角放大；视频节点鼠标悬停自动播放、
 * 生成有管控（进度 + 取消）。
 *
 * 2026-11-08 第九轮（用户：放大版和缩小版内容基本相同，只改大小框就好）：
 *   ⤢ / ⤡ 不再打开上游完整面板，只是在**同一个 dock DOM** 上切 .nd-large，
 *   大小两态的 DOM、按钮、事件、数据源完全相同，只由 CSS 改宽高/缩略图尺寸。
 *
 * 2026-11-10（用户：提示词框简单模式和高级模式交互合并，只不过可以放大缩小而已）：
 *   工具行不再有「高级面板」——画布上只有这一个提示词框，⤢ 只改大小。
 *   原先只在完整面板里的两件提示词事搬进本框（两态同源，不随大小出现/消失）：
 *   · 「模板」= 六段式骨架（原来面板的 六段式 / 提示词模板）；
 *   · 「版本」= 自建生成历史浮层（缩略图 / 换最终版 / 「文」看这一版提示词），
 *     不再借道 #panel；面板的「文」仍由 canvas-version-prompt.js 接管。
 *   完整面板只剩「参数 N」这一个入口（点开带 nd-params-only，只显示模型参数，
 *   提示词/历史/工具/生成条全部收起），从视觉上不再算「第二种提示词模式」。
 *
 * 交互统一（用户：点击缩略图默认放大，shift+点击默认加到框里）：
 *   - dock 参考条：点击 → 自建大图预览浮层；Shift+点击 → 把 <Picture N> /
 *     <Video N> / <Audio N> 插进 textarea 光标处（"加到框里"）。
 *   - 上游完整面板 #panelRefs 的 .h3-ref 由 canvas-ref-click.js 反转点击语义，
 *     口徑与 dock 一致；两处的缩略图都不再被 flex 压成扁条。
 *
 * 2026-11-12（用户：dock「模板」的替换确认别弹系统框）：
 *   「模板」在提示词已有内容时先确认再整体替换，原来调 window.confirm——浅色系统框
 *   压在深色画布上很割裂。改走 canvas-dialog.js 的 window.__dlg.confirm（站内深色
 *   弹层），弹层没加载时回退原生 confirm，不会「点了没反应」。函数变 async，回来
 *   再校验提示词没被别人改过，避免把骨架盖到换过的节点上。
 *
 * 2026-11-12（用户：版本不再放到节点的框里面，而是弹窗的部分）：
 *   参考条原来在末尾挂一排版本缩略图（最新/次新/最终 + 「终」角标），生成节点和
 *   素材卡都靠它在框内切换。现在条里只放参考素材；版本统一走「版本」按钮的弹窗
 *   ——图片/视频开生成历史大弹窗（canvas-gen-history），音色开框旁历史浮层。
 *   素材卡不再藏「版本」按钮：≥2 版才出现，点了同样开弹窗换最终版；
 *   只有一版按钮不出，素材卡保持「替换 / 工具」。取版本缩略图的函数与对应的
 *   角标样式一并移除（不膨胀，R11）。
 *   同日稍后（素材卡右上角是替换和版本）：素材的替换/版本入口
 *   最终落在卡片右上角圆钮（canvas-asset-bridge.js 的 ab-card-tools），dock 的
 *   「版本」按钮对素材卡重新藏起，素材卡还是「替换 / 工具」两个 dock 入口。
 *
 * 2026-11-15（用户：「这个素材的底下工具和替换完全没必要，图片中已经有替换」）：
 *   素材卡不再出浮框（hostOf 直接返回空）。浮框里本来没有提示词——素材卡只剩
 *   「替换 / 工具」两颗按钮和一行文件名，而替换已经在卡片右上角的 ⇄ 圆钮上、
 *   裁剪/旋转/翻转在右键菜单里（canvas-img-context）、视频截帧也补进了右键，
 *   一个入口都不少。生成节点（图片/视频/音色）的浮框行为完全不变。
 *
 * 与上游面板的分工（R3：不改 openPanel——单击节点弹完整面板是上游固定行为）：
 *   - 完整面板（h3-panel）开着时，dock 隐藏；用户关掉面板后节点仍选中，dock 在
 *     节点正下方接管轻量编辑。参数面板（nd-params-only）同理：只借它的参数表单。
 *   - 提示词：dock 用纯文本 textarea，写回 __h3.setPromptOf（视频节点写当前段的
 *     prompt，与面板同数据源，不会分叉）；富文本 <Picture n> chip 的渲染仍只在
 *     完整面板里，token 本身两边等价（textarea 里直接写 <Picture 1> 也能生成）。
 *   - 生成：state.panelId = selId 后触发 #runBtn 的 click——runCurrent 是上游
 *     面板按钮的既有监听（h3-canvas.js:3967），我们只借用入口不复制逻辑；
 *     进度读 state.running[id]（waitTask 的 onProgress 账本），取消读上游自己写的
 *     localStorage: h3.pending.<canvasId>（与 task-cancel.js 同一份账，不另记）。
 *   - 上次失败原因（n.runError）在框下留一行可点击复制的记录（原来只在面板里）。
 *   - 上传/替换：媒体节点（image / minimax）走资产桥的版本池替换（__ab.replaceImage
 *     / replaceVideo）；音色/提示词/待生成节点走「上传为参考并连线」（__ab.addAssetNode
 *     + connectBridge），选中态保持不变。
 *   - 视频 hover 自动播放：事件委托，muted 预览播放；用户点过播放键（上游 playInline）
 *     之后交还控制权（有声，hover 不再抢暂停）。
 */
(() => {
  'use strict';

  /* ----------------------------- 基础工具 ----------------------------- */

  const st = () => (window.__h3 && window.__h3.state) || null;

  /* 拿画布状态里**最新的**那份节点。
     别用 nodeById：那是各模块自己 IIFE 里的内部函数，跨模块根本拿不到——参数条
     回调里调它一次抛一次 ReferenceError，pill 与弹层就停在旧值上（实测 2026-11-28，
     控制台 `nodeById is not defined`）。 */
  function liveNode(n) {
    const rows = (st() || {}).nodes || [];
    return rows.find(x => x.id === (n && n.id)) || n;
  }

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

  const pickEl = id => document.getElementById('n_' + id);

  /* 字数后面跟一句「· 引用 N 处」：这张卡是用户真正打字的地方，
     光在右侧面板报数不够 —— 用户看不到「这几处会被改写成 <Picture N>」，
     就会以为 {{Mixed 1}} 是白写的。计数走 __h3.promptTokens（与面板同一份分词）。 */
  function countLabel(text, n) {
    const s = typeof text === 'string' ? text : '';
    const u = refUsage(n, s);
    const refs = u.list.reduce((a, x) => a + x.n, 0);
    return s.length + ' 字'
      + (refs ? ` · 引用 ${refs} 处` : '')
      + (u.lack ? ` · 缺 ${u.lack} 份` : '');
  }

  /* 旧画布的两种写法（{{Mixed 1}} / (Mixed 1)）：不管开关关没关都要能数出来，
     否则「关掉转换」时引用条整个消失，用户连开关都点不回来了。 */
  const LIBTV_REF_RE = /\{\{\s*(?:mixed|image|img|picture|ref|video|audio|voice)\s*\d{1,3}\s*\}\}|[（(]\s*(?:mixed|image|img|picture|ref|video|audio|voice)\s*\d{1,3}\s*[)）]/gi;
  function libtvCount(text) {
    const s = typeof text === 'string' ? text : '';
    return (s.match(LIBTV_REF_RE) || []).length;
  }

  /* 正文里到底引用了哪几份素材 —— textarea 塞不进 chip，这是「体现」的唯一位置。
     逐条对上本节点实际接到的素材：有 = 缩略图 + 次数；没有 = 虚线「缺」。
     编号口径与提交时同一份（__h3.promptRefUrls 的 P1..Pn 顺序）。 */
  function refUsage(n, text) {
    const s = typeof text === 'string' ? text : '';
    const out = { list: [], lack: 0 };
    const H = window.__h3 || {};
    if (!H.promptTokens) return out;
    const pool = { picture: [], video: [], audio: [] };
    if (n) {
      try {
        pool.picture = (H.promptRefUrls ? H.promptRefUrls(n, 'picture') : []) || [];
        pool.video = (H.promptRefUrls ? H.promptRefUrls(n, 'video') : []) || [];
        pool.audio = (H.promptRefUrls ? H.promptRefUrls(n, 'audio') : []) || [];
      } catch (e) { }
    }
    const map = new Map();
    let toks = [];
    try { toks = H.promptTokens(s) || []; } catch (e) { toks = []; }
    toks.forEach(tk => {
      if (!tk || tk.text != null) return;
      const key = tk.ref + ':' + tk.idx;
      let hit = map.get(key);
      if (!hit) {
        const url = (pool[tk.ref] || [])[tk.idx - 1] || '';
        hit = {
          kind: tk.ref, idx: tk.idx, url,
          code: (tk.ref === 'audio' ? 'A' : tk.ref === 'video' ? 'V' : 'P') + tk.idx,
          n: 0
        };
        map.set(key, hit);
      }
      hit.n++;
    });
    out.list = [...map.values()];
    out.lack = out.list.filter(x => !x.url).length;
    return out;
  }

  /* 引用预览条：`引用 [P1 ×4] [A1 ×8] [缺 1 份]            libtv 转换 开`
     点 chip → 在正文里选中那处引用；虚线 chip 说明编号超过实际素材数。 */
  let lastBarSig = null;
  function paintRefBar(n, text) {
    const bar = dock.querySelector('.nd-refbar');
    if (!bar) return;
    const s = typeof text === 'string' ? text
      : ((dock.querySelector('.nd-prompt') || {}).value || '');
    const H = window.__h3 || {};
    const on = !!(H.refConvertOn && H.refConvertOn());
    const raw = libtvCount(s);
    const u = refUsage(n, s);
    const sig = (n ? n.id : '') + '|' + (on ? 1 : 0) + '|' + raw + '|'
      + u.list.map(x => x.code + 'x' + x.n + (x.url ? '' : '!')).join(',');
    const show = u.list.length > 0 || raw > 0;
    if (sig === lastBarSig) { setHidden(bar, !show); return; }
    lastBarSig = sig;
    setHidden(bar, !show);
    if (!show) { bar.innerHTML = ''; return; }
    const chips = u.list.map(x => {
      const missing = !x.url;
      const kindName = x.kind === 'audio' ? '参考音频' : x.kind === 'video' ? '参考视频' : '参考图';
      const title = missing
        ? `${x.code} 缺${kindName.slice(-1)}：正文引用了第 ${x.idx} 份${kindName}，这个节点没接够`
        : `点击插入到光标处 · Shift+点击在正文里定位（共 ${x.n} 处）`;
      let inner;
      if (missing) inner = '<span class="nd-rb-ico">?</span>';
      else if (x.kind === 'picture') {
        inner = `<img src="${esc(thumbUrl(x.url, 96))}" data-src="${esc(x.url)}" alt="" draggable="false"`
          + ` onerror="this.onerror=null;this.src=this.dataset.src">`;
      } else {
        inner = `<span class="nd-rb-ico">${x.kind === 'audio' ? '♪' : '▶'}</span>`;
      }
      return `<span class="nd-rb${missing ? ' is-missing' : ''}" data-nd="refhit"`
        + ` data-kind="${x.kind}" data-idx="${x.idx}" data-code="${x.code}"`
        + ` title="${esc(title)}">${inner}<em>${x.code}</em><b>×${x.n}</b></span>`;
    }).join('');
    bar.innerHTML = '<span class="nd-rb-label">引用</span>' + chips
      + (u.lack ? `<span class="nd-rb-warn">缺 ${u.lack} 份</span>` : '')
      + `<button class="nd-rb-conv${on ? ' on' : ''}" data-nd="refconv"`
      + ` title="开：{{Mixed 1}} / (Mixed 1) 当作 <Picture 1>，提交前自动改写；关：原文一个字不动">`
      + `libtv 转换 ${on ? '开' : '关'}</button>`;
  }

  /* 点引用 chip：把正文里对应那处选中（textarea 会自动滚过去）。
     旧写法两种都要认，否则「开关开着、chip 是 P2、正文写着 (Mixed 2)」时定位不到。 */
  function focusRefInPrompt(n, kind, idx) {
    const ta = dock.querySelector('.nd-prompt');
    if (!ta || !idx) return;
    const tag = kind === 'audio' ? 'Audio' : kind === 'video' ? 'Video' : 'Picture';
    const nums = String(idx);
    const pats = [
      new RegExp(`<${tag}\\s+${nums}>`, 'i'),
      new RegExp(`\\{\\{\\s*(?:mixed|image|img|picture|ref|video|audio|voice)\\s*${nums}\\s*\\}\\}`, 'i'),
      new RegExp(`[（(]\\s*(?:mixed|image|img|picture|ref|video|audio|voice)\\s*${nums}\\s*[)）]`, 'i')
    ];
    for (const re of pats) {
      const m = re.exec(ta.value || '');
      if (!m) continue;
      ta.focus();
      if (ta.setSelectionRange) ta.setSelectionRange(m.index, m.index + m[0].length);
      return;
    }
    toast('正文里找不到这条引用');
  }

  /* 字数 + 引用计数一起刷（缺图时数字转琥珀色） */
  function paintCount(n, text) {
    const cnt = dock.querySelector('.nd-count');
    const s = typeof text === 'string' ? text : '';
    if (cnt) {
      const label = countLabel(s, n);
      if (cnt.textContent !== label) cnt.textContent = label;
      cnt.classList.toggle('warn', / 缺 \d+ 份/.test(label));
    }
    paintRefBar(n, s);
    schedulePromptChips(n, s);
  }

  /* ---------------- 正文里的引用缩略图（覆盖层） ----------------
     textarea 里塞不进带图的 chip：正文写了 {{Mixed 3}} 就只能是这七个字，
     用户看不出它指哪一张（2026-11-15 截图反馈「增加了没有缩略图」）。
     做法：正文一个字都不改，在框上面盖一层只读覆盖层 ——
       1) 用一份与 textarea 同宽、同字体、同内边距的「镜像」量出每处引用
          在文本流里的确切矩形（同一处折行，量出来的位置才对得上）；
       2) 把胶囊（缩略图 + P3）画在那个矩形上，正好盖住原来那串文字。
     编辑、输入法、Ctrl+Z 仍然全部走原生 textarea，不碰选中与撤销栈。 */
  let ovlMirror = null;
  let ovlTimer = 0;
  /* 每颗胶囊在 textarea「内容盒」里的位置，供 hover 放大做命中测试：
     覆盖层是 pointer-events:none（点击/输入必须落到 textarea），
     覆盖层里的 <img> 收不到 :hover，只能按坐标自己算。 */
  let ndChipHits = [];
  /* 悬停放大浮层状态（提前声明：paintPromptChips 的 clear 分支会调 hideZoom） */
  const zoom = { el: null, url: '', x: 0, y: 0 };

  function paintPromptChips(n, text) {
    const ta = dock.querySelector('.nd-prompt');
    const layer = dock.querySelector('.nd-ovl');
    if (!ta || !layer) return;
    const H = window.__h3 || {};
    const s = typeof text === 'string' ? text : (ta.value || '');
    const clear = () => {
      layer.hidden = true;
      if (layer.innerHTML) layer.innerHTML = '';
      ndChipHits = [];
      hideZoom();
    };
    if (!H.promptTokens) return clear();
    let toks = [];
    try { toks = H.promptTokens(s) || []; } catch (e) { return clear(); }
    if (!toks.some(t => t && t.text == null)) return clear();

    if (!ovlMirror) {
      ovlMirror = document.createElement('div');
      ovlMirror.className = 'nd-ovl-mirror';
      document.body.appendChild(ovlMirror);
    }
    /* 字体/内边距/宽度全部从 textarea 现场抄过来：改过 dock 样式也不会量偏 */
    const cs = getComputedStyle(ta);
    ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'lineHeight',
      'letterSpacing', 'wordSpacing', 'textIndent', 'tabSize', 'textTransform']
      .forEach(k => { ovlMirror.style[k] = cs[k]; });
    ovlMirror.style.padding = cs.padding;
    ovlMirror.style.width = ta.clientWidth + 'px';
    ovlMirror.innerHTML = toks.map(t => (t.text != null ? esc(t.text) : `<span class="pm-tk">${esc(t.raw)}</span>`)).join('');

    const mr = ovlMirror.getBoundingClientRect();
    const sb = ta.scrollTop || 0;
    const viewH = ta.clientHeight;
    const CH = 16;                       // 胶囊高（行高 20，留 2px 上下气）
    const spans = ovlMirror.querySelectorAll('.pm-tk');
    let k = 0;
    let html = '';
    const hits = [];
    toks.forEach(t => {
      if (t.text != null) return;
      const sp = spans[k++];
      if (!sp) return;
      const rects = sp.getClientRects();
      if (rects.length !== 1) return;    // 跨行的引用不画：会遮住邻行文字
      const r = rects[0];
      const left = r.left - mr.left;
      /* 行的右边缘：镜像与 textarea 的折行偶尔差半个字，会把胶囊画到框外被切成半截 */
      if (left < 0 || left + r.width > ta.clientWidth + 1) return;
      const top = r.top - mr.top - sb + (r.height - CH) / 2;
      if (top + CH < 0 || top > viewH) return;
      const url = (t.ref && H.promptRefUrls ? (H.promptRefUrls(n, t.ref) || [])[t.idx - 1] : '') || '';
      const code = (t.ref === 'audio' ? 'A' : t.ref === 'video' ? 'V' : 'P') + t.idx;
      const missing = !url;
      let inner;
      if (missing) inner = '<i>?</i>';
      else if (t.ref === 'picture') {
        inner = `<img src="${esc(thumbUrl(url, 48))}" data-src="${esc(url)}" alt="" draggable="false"`
          + ` onerror="this.onerror=null;this.src=this.dataset.src">`;
      } else inner = `<i>${t.ref === 'audio' ? '♪' : '▶'}</i>`;
      const hi = hits.length;
      hits.push({ left, top, w: r.width, h: CH, url, code, kind: t.ref });
      html += `<span class="nd-oc${missing ? ' is-missing' : ''}" data-i="${hi}"`
        + ` style="left:${left.toFixed(1)}px;top:${top.toFixed(1)}px;`
        + `width:${r.width.toFixed(1)}px;height:${CH}px">${inner}<b>${code}</b></span>`;
    });
    ndChipHits = hits;
    hideZoom();                        // 胶囊整批重建，旧的悬停高亮/浮层都失效了
    layer.style.left = ta.offsetLeft + 'px';
    layer.style.top = ta.offsetTop + 'px';
    layer.style.width = ta.clientWidth + 'px';
    layer.style.height = viewH + 'px';
    layer.hidden = false;
    layer.innerHTML = html;
    if (!html) layer.hidden = true;
  }

  /* 一次输入只要一帧：镜像测量要触发布局，逐键同步量会把长提示词拖卡 */
  function schedulePromptChips(n, text) {
    const id = n ? n.id : ndState.host;
    clearTimeout(ovlTimer);
    ovlTimer = setTimeout(() => {
      const s = st();
      const host = s && (s.nodes || []).find(x => x.id === (id || ndState.host));
      paintPromptChips(host, typeof text === 'string' ? text : undefined);
    }, 0);
  }


  /* --------------------------- 悬停放大参考图 ---------------------------
     用户口径（2026-11-15）：「鼠标放到图片的时候有放大效果」。
     三处缩略图统一走同一个浮层：
       · 正文胶囊 .nd-oc（13px）—— 覆盖层 pointer-events:none，收不到 :hover，
         改成在 textarea 上做命中测试（ndChipHits 是 paintPromptChips 量的矩形）；
       · 引用条 .nd-rb（14px）与参考素材条 .nd-ref —— 真实 DOM，事件委托；
       · @ 候选行 .nd-mi —— 同上，选之前先看清是哪一张。
     浮层 fixed + pointer-events:none：不吃点击、不挡光标，跟手一次定位后不再
     跟着鼠标抖（原图尺寸差异大，跟随会让浮层在贴边时来回跳）。 */
  function zoomEnsure() {
    if (zoom.el) return zoom.el;
    const el = document.createElement('div');
    el.className = 'nd-zoom';
    el.hidden = true;
    el.setAttribute('aria-hidden', 'true');
    el.innerHTML = '<img alt="" draggable="false"><span class="nd-zoom-tag"></span>';
    document.body.appendChild(el);
    zoom.el = el;
    return el;
  }

  function placeZoom() {
    const el = zoom.el;
    if (!el || el.hidden) return;
    const W = el.offsetWidth || 0;
    const H = el.offsetHeight || 0;
    const vw = window.innerWidth || 1024;
    const vh = window.innerHeight || 768;
    let px = zoom.x + 18;
    let py = zoom.y + 18;
    if (px + W > vw - 8) px = Math.max(8, zoom.x - W - 18);
    if (py + H > vh - 8) py = Math.max(8, vh - H - 8);
    el.style.left = Math.round(px) + 'px';
    el.style.top = Math.round(py) + 'px';
  }

  function hideZoom() {
    const el = zoom.el;
    const wasOpen = !!el && !el.hidden;
    zoom.url = '';
    if (!wasOpen) return;              // 没开着就什么都不动（syncHost 每帧都会喊一次）
    el.hidden = true;
    if (!dock) return;
    const hov = dock.querySelector('.nd-oc.is-hover');
    if (hov) hov.classList.remove('is-hover');
  }

  function showZoom(url, code, kind, x, y, hoverEl) {
    if (!url || (kind && kind !== 'image' && kind !== 'picture')) return hideZoom();
    const el = zoomEnsure();
    const img = el.querySelector('img');
    const tag = el.querySelector('.nd-zoom-tag');
    const fresh = el.hidden || zoom.url !== url;
    zoom.x = x;
    zoom.y = y;
    if (zoom.url !== url) {
      zoom.url = url;
      img.src = url;                    // 用原图，不用 48px 的预览图
      img.onload = () => { if (!el.hidden && zoom.url === url) placeZoom(); };
    }
    const label = (code ? code + ' · ' : '') + '参考图';
    if (tag.textContent !== label) tag.textContent = label;
    el.hidden = false;
    if (fresh) placeZoom();             // 首次出现贴着鼠标；之后只更新内容不挪位
    if (dock) {
      dock.querySelectorAll('.nd-oc.is-hover').forEach(x2 => { if (x2 !== hoverEl) x2.classList.remove('is-hover'); });
      if (hoverEl) hoverEl.classList.add('is-hover');
    }
  }

  /* 正文胶囊命中测试：坐标换算到 textarea 内容盒，每次实时取 rect，
     dock 被拖动 / 画布缩放后也不用重新量。 */
  function chipAt(x, y) {
    const ta = dock && dock.querySelector('.nd-prompt');
    if (!ta || !ndChipHits.length) return null;
    const tr = ta.getBoundingClientRect();
    const lx = x - tr.left - (ta.clientLeft || 0);
    const ly = y - tr.top - (ta.clientTop || 0);
    if (lx < 0 || ly < 0 || lx > ta.clientWidth || ly > ta.clientHeight) return null;
    for (let i = 0; i < ndChipHits.length; i++) {
      const h = ndChipHits[i];
      if (lx >= h.left - 2 && lx <= h.left + h.w + 2 && ly >= h.top - 1 && ly <= h.top + h.h + 1) return h;
    }
    return null;
  }


  /* ------------------------- @ 选素材（提示词内插引用） -------------------------
     用户口径（2026-11-15）：「@ 会自动可选资源，并且里面有预览图」。
     候选取本节点**上游实际接到的素材**，编号口径与提交完全同一份（refListOf：
     图片 9 / 视频 3 / 音频 3，组内从 1 编号），所以列表里写 P2，插进去的就是
     提交时会变成 <Picture 2> 的那一张，不会出现「选的是第二张、生成用的是第三张」。
     插入写法跟「libtv 转换」开关一致：开 → {{Mixed 2}}（提交前再改写）；
     关 → <Picture 2>（原文即最终文本）。关着开关还塞 {{}} 会原样送进工作流。 */
  const mention = { open: false, start: -1, query: '', items: [], sel: 0, dismissed: -1 };
  let mentionEl = null;

  const MENTION_CN = { image: '参考图', video: '参考视频', audio: '参考音频' };
  const MENTION_SHORT = { image: '图', video: '视频', audio: '音频' };

  function refTokenOf(kind, idx) {
    const on = !!(window.__h3 && window.__h3.refConvertOn && window.__h3.refConvertOn());
    const tag = kind === 'audio' ? 'Audio' : kind === 'video' ? 'Video' : 'Picture';
    if (!on) return `<${tag} ${idx}>`;
    /* 图片走 libtv 的 Mixed 写法（用户手写的也是这个）；refListOf 的 kind 是 image */
    return (kind === 'image' || kind === 'picture') ? `{{Mixed ${idx}}}` : `{{${tag} ${idx}}}`;
  }

  function mentionPool(n) {
    if (!n) return [];
    return refListOf(n.id).map(r => ({ ...r, token: refTokenOf(r.kind, r.index) }));
  }

  function mentionMatch(it, q) {
    if (!q) return true;
    const s = q.toLowerCase();
    return [it.code.toLowerCase(), String(it.index),
      String(it.name || '').toLowerCase(),
      MENTION_CN[it.kind], MENTION_SHORT[it.kind]].join(' ').indexOf(s) >= 0;
  }

  function mentionEnsure() {
    if (mentionEl) return mentionEl;
    mentionEl = document.createElement('div');
    mentionEl.className = 'nd-mention';
    mentionEl.hidden = true;
    /* 点候选时别让 textarea 先失焦（失焦会关掉弹层，点击就落空了） */
    mentionEl.addEventListener('pointerdown', e => { e.stopPropagation(); e.preventDefault(); });
    /* 候选行的缩略图悬停放大：弹层挂在 body 上，不在 dock 的委托范围内 */
    mentionEl.addEventListener('mousemove', e => {
      const row = e.target && e.target.closest ? e.target.closest('.nd-mi') : null;
      const img = row && row.querySelector('img[data-src]');
      if (!img) return hideZoom();
      const code = ((row.querySelector('.nd-mi-code') || {}).textContent || '').trim();
      showZoom(img.getAttribute('data-src') || img.getAttribute('src'), code, 'image', e.clientX, e.clientY);
    });
    mentionEl.addEventListener('mouseleave', () => hideZoom());
    mentionEl.addEventListener('click', e => {
      e.stopPropagation();
      const pick = e.target.closest && e.target.closest('[data-mention-pick]');
      if (pick) {
        const s = st();
        const n = s && (s.nodes || []).find(x => x.id === ndState.host);
        mention.sel = Math.max(0, mention.items.findIndex(
          it => it.kind === pick.dataset.kind && String(it.index) === pick.dataset.idx));
        if (n) pickMention(n);
        return;
      }
      if (e.target.closest && e.target.closest('[data-mention-upload]')) {
        const s = st();
        const n = s && (s.nodes || []).find(x => x.id === ndState.host);
        closeMention();
        if (n) { pickRefFile(n); toast('上传后会自动连成这个节点的参考，再输入 @ 就能选到'); }
      }
    });
    mentionEl.addEventListener('wheel', e => e.stopPropagation());
    document.body.appendChild(mentionEl);
    return mentionEl;
  }

  function mentionRowsHtml(items, sel) {
    return items.map((it, i) => {
      const th = it.kind === 'image'
        ? `<img src="${esc(thumbUrl(it.url, 96))}" data-src="${esc(it.url)}" alt="" draggable="false"`
          + ` onerror="this.onerror=null;this.src=this.dataset.src">`
        : `<span class="nd-mi-ico">${it.kind === 'audio' ? '♪' : '▶'}</span>`;
      return `<div class="nd-mi${i === sel ? ' sel' : ''}${it.kind === 'video' ? ' is-v' : it.kind === 'audio' ? ' is-a' : ''}"`
        + ` data-mention-pick="1" data-kind="${it.kind}" data-idx="${it.index}"`
        + ` title="插入 ${esc(it.token)}">`
        + `<span class="nd-mi-th">${th}</span>`
        + `<b class="nd-mi-code">${it.code}</b>`
        + `<span class="nd-mi-name">${esc(it.name || MENTION_CN[it.kind])}</span>`
        + `<code class="nd-mi-tok">${esc(it.token)}</code></div>`;
    }).join('');
  }

  function placeMention() {
    const box = mentionEnsure();
    const ta = dock.querySelector('.nd-prompt');
    if (!ta || box.hidden) return;
    const r = ta.getBoundingClientRect();
    const w = Math.min(Math.max(292, Math.round(r.width * 0.66)), 392);
    box.style.width = w + 'px';
    const h = box.offsetHeight || 220;
    const left = Math.min(Math.max(8, r.left), Math.max(8, window.innerWidth - w - 8));
    let top = r.top - h - 8;
    if (top < 8) top = Math.min(window.innerHeight - h - 8, r.bottom + 8);
    box.style.left = Math.round(left) + 'px';
    box.style.top = Math.round(Math.max(8, top)) + 'px';
  }

  function openMention(n, start, query) {
    const all = mentionPool(n);
    const items = all.filter(it => mentionMatch(it, query));
    const box = mentionEnsure();
    mention.open = true;
    mention.start = start;
    mention.query = query;
    mention.items = items;
    if (mention.sel >= items.length) mention.sel = 0;
    const count = `<span>${items.length === all.length ? all.length + ' 份' : items.length + ' / ' + all.length + ' 份'}</span>`;
    const head = items.length
      ? `<div class="nd-mh">插入参考素材${query ? ` · 匹配「${esc(query)}」` : ''}${count}</div>`
      : `<div class="nd-mh">${all.length ? '没有匹配的素材' : '这个节点还没接素材'}${count}</div>`;
    const body = items.length
      ? `<div class="nd-ml">${mentionRowsHtml(items, mention.sel)}</div>`
      : all.length
        ? `<div class="nd-me">没有匹配「${esc(query)}」的素材，换个关键词，或直接删掉 @ 后重选</div>`
        : `<div class="nd-me">先用顶部「上传」加素材，或在画布上把图片 / 视频连到本节点<br>接好的素材会按 P1、V1、A1 编号出现在这里</div>`;
    box.innerHTML = head + body
      + `<div class="nd-mf"><span>↑↓ 选择 · Enter 插入 · Esc 关闭</span>`
      + `<button type="button" data-mention-upload="1">＋ 上传素材</button></div>`;
    box.hidden = false;
    placeMention();
  }

  function closeMention(dismissAt) {
    mention.open = false;
    mention.items = [];
    mention.sel = 0;
    if (typeof dismissAt === 'number') mention.dismissed = dismissAt;
    if (mentionEl) { mentionEl.hidden = true; mentionEl.innerHTML = ''; }
  }

  /* 光标前是不是一个 `@词`：只在同一「词」内找 @，遇到空白就断了
     （正文里写邮箱、写「@某人」都不会误弹）。Esc 关掉的同一处不再弹回来。 */
  function mentionSync(n) {
    const ta = dock.querySelector('.nd-prompt');
    if (!ta) return;
    const text = ta.value || '';
    const caret = ta.selectionStart == null ? text.length : ta.selectionStart;
    if (caret !== (ta.selectionEnd == null ? caret : ta.selectionEnd)) { closeMention(); return; }
    let i = caret - 1;
    let q = '';
    let found = -1;
    while (i >= 0 && caret - i <= 24) {
      const ch = text[i];
      if (ch === '@' || ch === '＠') { found = i; break; }
      if (/[\s\u3000]/.test(ch)) break;
      q = ch + q;
      i--;
    }
    if (found < 0) {
      if (mention.dismissed !== -1) mention.dismissed = -1;
      closeMention();
      return;
    }
    if (mention.dismissed === found) return;
    if (mention.open && mention.start === found && mention.query === q) return;
    openMention(n, found, q);
  }

  /* 把 `@词` 整段换成引用写法（前后补空格，贴着汉字也不会黏住） */
  /* 把 `@词` 整段换成引用写法（前后补空格，贴着汉字也不会黏住）。
     走 execCommand('insertText') 而不是直接改 value：前者保留 Ctrl+Z 撤销栈，
     插错了还能一键退回；不可用时再退回直接赋值（行为一致，只是没有撤销）。 */
  function pickMention(n) {
    const it = mention.items[mention.sel];
    const ta = dock.querySelector('.nd-prompt');
    if (!it || !ta) return;
    const text = ta.value || '';
    const caret = ta.selectionEnd == null ? text.length : ta.selectionEnd;
    const start = mention.start >= 0 ? mention.start : caret;
    closeMention();
    /* 把 @ 起点到光标的这段先选中，插入通道按选区替换 —— 与手打引用同一条路 */
    if (ta.setSelectionRange) ta.setSelectionRange(start, caret);
    insertAtCaret(ta, n, it.token, it.code);
  }

  /* 站内深色确认框：走 canvas-dialog.js 的 __dlg（弹层没加载时回退原生 confirm，
     保证任何情况下都不会「点了没反应」）。dock 里的替换确认原先直接弹原生
     confirm——浅色系统框压在深色画布上，与整站的浮层观感割裂。 */
  function dlgConfirm(opts) {
    if (window.__dlg && window.__dlg.confirm) return window.__dlg.confirm(opts);
    return Promise.resolve(window.confirm(String(opts && opts.message || '')));
  }

  /* 六段式骨架：与上游 SIX_SECTION（h3-canvas.js:160）逐字一致。
     上游工具行「六段式 / 提示词模板」插的就是这一份，搬进 dock 后两处输出相同。 */
  const SIX_SECTION = `subject_definitions:
<Subject 1>（角色名）：外貌、年龄、发型、服装、体态与标志物。
<Subject 2>（角色名）：同上；没有第二主体就删掉这一行。

summary:
一句话：任务类型 + 主体锁定 + 镜头流。

retention_analysis:
<Subject 1>（出现在 [镜头 1]、[镜头 2]）：完全保留 - 哪些特征必须跨镜一致。
<Subject 2>（出现在 [镜头 2]）：完全保留 - ...

detailed_description:
镜头 1（0.0–2.5s）：景别、机位、人物动作、场景细节、光线。
镜头 2（2.5–5.0s）：...

overall_soundscape:
环境声、动作音效、对白与语气，按时间顺序写。

non_diegetic_music:
无配乐，或写明乐器、节奏、情绪与进出点。`;

  const KIND_LABEL = { video: '视频节点', image: '图片节点', audio: '音频生成', text: '提示词' };
  /* 与上游 cardKind（h3-canvas.js:811）同口径：素材节点按内容判断——
     type:'image' 但装着视频/音频的素材卡（如导入的 mp4），要标成视频/音频，
     否则 dock 右下角会出现「卡片在放视频、标签写图片节点」的错位 */
  function guessKindUrl(url) {
    const u = String(url || '').split('?')[0].toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
    if (/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(u)) return 'audio';
    return 'image';
  }
  function kindOf(n) {
    if (!n) return 'image';
    if (n.type === 'minimax') return 'video';
    if (n.type === 'voice') return 'audio';
    if (n.type === 'prompt') return 'text';
    const pool = Array.isArray(n.images) ? n.images : [];
    const it = pool[0];
    const url = typeof it === 'string' ? it : (it && (it.url || it.path || it.src)) || '';
    const k = it && typeof it === 'object' && it.kind ? String(it.kind).toLowerCase() : '';
    if (k === 'video' || (!k && guessKindUrl(url) === 'video')) return 'video';
    if (k === 'audio' || (!k && guessKindUrl(url) === 'audio')) return 'audio';
    return 'image';
  }
  /* 纯素材卡：type:'image' 只装上传/导入的媒体（无提示词生成语义）。
     用户口径（2026-11-08）：上传的图片/音乐/视频都是素材，提示词生成的才是节点。
     优先用上游统一的 nodeKindOf（n.nodeKind 字段 + 启发式，随画布迁移落盘）；
     钩子缺失时退回本地同口径推断。dock 对素材卡不显示「生成」按钮、
     标签写「素材·图片/视频/音频」，标题写文件名而不是裸 id。 */
  /* 纯展示的扩展节点（笔记卡 / 参数表之类）：坞是它唯一的正文编辑入口，
     按素材卡藏起来就等于这个节点没法编辑了（2026-11-15 实测：md 卡 nodeKind 标成
     asset 后坞不出现、面板又被 syncPanelTakeover 自动关掉，正文无处可写）。
     判据来自补丁层 canvas-ext-nodes.js：无 runtime.driver 且 caps 不含 generate。 */
  function isPlainExtNode(n) {
    try {
      var ext = window.__extNodes;
      return !!(n && ext && ext.isPlain && ext.isPlain(n.type));
    } catch (e) { return false; }
  }

  /* 工具型自定义节点（合成台这类：有 driver、没有提示词语义）。
     坞对它们只留「参数区 + 运行」：以前底下一律按图片节点兜底画，
     于是合成台下方顶着「这一镜要发生什么…」和 Krea2 / 16:9 / 1K / 1×。 */
  function isToolNode(n) {
    try {
      var ext = window.__extNodes;
      return !!(n && ext && ext.isTool && ext.isTool(n.type));
    } catch (e) { return false; }
  }

  function isAssetCard(n) {
    if (!n) return false;
    if (n.type === 'minimax' || n.type === 'voice' || n.type === 'prompt') return false;
    if (isPlainExtNode(n)) return false;
    try { if (window.__h3 && window.__h3.isAssetNode) return window.__h3.isAssetNode(n); } catch (e) { }
    if (n.nodeKind === 'asset') return true;
    if (n.nodeKind === 'gen') return false;
    if (n.imageModel) return false;      // 图片生成/编辑节点有模型，是生成节点
    if (String(n.prompt || n.text || '').trim()) return false;   // 带正文的算生成节点
    return Array.isArray(n.images) && n.images.length > 0;
  }
  function nodeTitle(n) {
    if (!n) return '节点';
    const custom = String(n.title || '').trim();
    if (custom) return custom.slice(0, 24);
    /* 素材卡：显示文件名而不是裸 id（vid_mw756e… 这种 id 对用户没意义） */
    if (isAssetCard(n)) {
      const pool = Array.isArray(n.images) ? n.images : [];
      const it = pool[0];
      const name = String((it && (typeof it === 'object' ? it.name : '')) || n.name || '').trim();
      if (name) return name.slice(0, 24);
    }
    /* 生成节点：读上游节点头上那行（「图片节点 3」）。此前回退到裸 id，
       dock 底部就写着 img_mw8hfc6ksujq，和画布上看到的标题对不上。 */
    try {
      const el = pickEl(n.id);
      const head = el && el.querySelector('.h3-node-head > b');
      const text = head ? head.textContent.trim() : '';
      if (text) return text.slice(0, 24);
    } catch (e) { /* 节点还没渲染：退回 id */ }
    return String(n.id || '');
  }

  const canvasId = (() => {
    const q = new URLSearchParams(location.search).get('id');
    if (q) return q;
    const m = location.pathname.match(/^\/h3\/([^/?#]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  })();

  /* 上游提交时写的任务号账本（与 task-cancel.js 同一份） */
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

  function scheduleSaveSafe() {
    try { window.__h3.scheduleSave && window.__h3.scheduleSave(); } catch (e) { }
  }

  /* --------------------------- dock DOM --------------------------- */

  const dock = document.createElement('div');
  dock.className = 'nd-dock';
  dock.hidden = true;
  const fileInput = document.createElement('input');
  fileInput.type = 'file';
  fileInput.accept = 'image/*,video/*,audio/*';
  fileInput.hidden = true;

  const ndState = { host: '', progTimer: 0, saveTimer: 0, large: false, addRefOnly: false,
                    farNear: undefined, taTouched: false };

  /* 缩略图大图预览：自建浮层，不借上游 #lightbox
     （hostOf() 在 lightbox 开着时会把 dock 藏掉，点一下图框就没了；自建浮层
      还能保证大小两态、dock 与完整面板的预览行为完全一致） */
  const preview = document.createElement('div');
  preview.className = 'nd-preview';
  preview.hidden = true;

  function build() {
    dock.innerHTML = `
      <button class="nd-expand" data-nd="size" title="放大提示词框（内容与交互不变）">
        <svg class="nd-ico-max" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>
        <svg class="nd-ico-min" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/></svg>
      </button>
      <div class="nd-tools">
        <button data-nd="upload" title="媒体节点：替换内容（走版本池）&#10;生成/提示词节点：上传为参考并连线">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4.5 19.5h15"/></svg>
          <span>上传</span>
        </button>
        <button data-nd="save" title="把当前最终版存进资产库（带这一版的提示词与生成参数）"
          hidden>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M4 16v4h16v-4"/><path d="M12 4v10m0 0l-4-4m4 4l4-4"/></svg>
          <span>存资产</span>
        </button>
        <button data-nd="template" title="插入六段式骨架（主题 / 摘要 / 一致性 / 分镜 / 声音 / 配乐），两种大小都有">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M6 3.5h8.5L19 8v12.5H6z"/><path d="M14.5 3.5V8H19M9 12h7M9 15.5h7M9 8.5h3"/></svg>
          <span>模板</span>
        </button>
        <button data-nd="media" title="图片：裁剪 / 旋转 / 翻转&#10;视频：截帧工作室（时间轴选帧）/ 首尾帧&#10;产物都是新节点 + 连线，不动原素材">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="6" cy="6" r="2.2"/><circle cx="6" cy="18" r="2.2"/><path d="M7.8 7.2L20 18M7.8 16.8L20 6"/></svg>
          <span>工具</span>
        </button>
        <span class="nd-prog" hidden>
          <span class="nd-prog-track"><i></i></span>
          <em class="nd-prog-text"></em>
          <button data-nd="cancel" title="取消这次生成">×</button>
        </span>
        <!-- 节点标题：用户 2026-11-15「最下面的文字占用了参数的位置，放到第一行工具那里」
             原来在底栏，会把「参数 (6)」挤到左边、自己占掉右半行；挪到工具行靠右，
             底栏只剩「生成 / 版本 / 参数 / 类型」，位置不再被标题吃掉。 -->
        <span class="nd-title"></span>
      </div>
      <div class="nd-prompt-wrap">
        <div class="nd-refstrip" hidden></div>
        <textarea class="nd-prompt" placeholder="这一镜要发生什么：人物、动作、情绪、镜头运动、光影与声音…（输入 @ 选参考素材）"></textarea>
        <div class="nd-ovl" hidden aria-hidden="true"></div>
        <span class="nd-count"></span>
      </div>
      <div class="nd-refbar" hidden></div>
      <div class="nd-error" hidden>
        <span class="nd-error-text"></span>
        <button type="button" title="复制错误信息">复制</button>
      </div>
      <div class="nd-foot">
        <button data-nd="run" title="生成（Ctrl+Enter）">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 19V5M6 11l6-6 6 6"/></svg>
          <span>生成</span>
        </button>
        <button data-nd="hist" title="版本记录（生成历史 / 换最终版）" hidden>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>
          <span class="nd-hist-label">版本</span>
        </button>
        <span class="nd-params"></span>
        <span class="nd-spacer"></span>
        <span class="nd-kind"></span>
      </div>`;
    document.body.appendChild(dock);
    document.body.appendChild(fileInput);
    document.body.appendChild(preview);
    document.body.appendChild(paramPop);
    preview.addEventListener('click', () => closePreview());

    /* 事件不穿透到画布（防拖动节点/取消选中） */
    dock.addEventListener('pointerdown', e => e.stopPropagation());
    dock.addEventListener('click', e => e.stopPropagation());
    /* 2026-11-15：dock 挂在 body 上（不是 #board 的子节点），滚轮落在它上面时
       board 的 wheel 监听根本收不到 —— 用户点完节点想「放大缩小」会毫无反应
       （真浏览器实测 view.s 一动不动）。这里把非滚动区域的滚轮原样转派给 board，
       缩放锚点仍是鼠标位置；文本域 / 可滚动列表自己滚，不抢。 */
    dock.addEventListener('wheel', e => {
      if (e.target && e.target.closest && e.target.closest(
        'textarea, .nd-prompt, .ndpp-list, [data-nd-scroll]')) return;
      const board = document.getElementById('board');
      if (!board || typeof WheelEvent === 'undefined') return;
      e.preventDefault();
      try {
        board.dispatchEvent(new WheelEvent('wheel', {
          bubbles: true, cancelable: true,
          clientX: e.clientX, clientY: e.clientY,
          deltaX: e.deltaX, deltaY: e.deltaY, deltaMode: e.deltaMode,
          ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, altKey: e.altKey, metaKey: e.metaKey
        }));
      } catch (err) { }
    }, { passive: false });
    /* 失败行整行可点：与 title「点击复制错误信息」一致（复制按钮是给鼠标明确落点） */
    const errRow = dock.querySelector('.nd-error');
    if (errRow) {
      errRow.addEventListener('click', () => {
        const s = st();
        const n = s && (s.nodes || []).find(x => x.id === ndState.host);
        if (n) copyRunError(n);
      });
    }
    paramPop.addEventListener('pointerdown', e => e.stopPropagation());
    paramPop.addEventListener('click', e => e.stopPropagation());

    /* 参数弹层：点外面 / Esc 关（capture 截住 Esc，别漏给画布快捷键） */
    document.addEventListener('click', e => {
      if (paramPop.hidden) return;
      if (e.target.closest('.nd-param-pop') || e.target.closest('.nd-nd[data-act]')) return;
      closeParamPop();
    });
    document.addEventListener('keydown', ev => {
      if (ev.key === 'Escape' && !paramPop.hidden) {
        closeParamPop();
        ev.stopPropagation();
      }
    }, true);

    dock.addEventListener('click', async e => {
      /* 参数 pill：点开对应弹层（pill 不带 data-nd，走 data-act） */
      const pill = e.target.closest('.nd-nd[data-act]');
      if (pill) {
        e.stopPropagation();
        const s2 = st();
        const n2 = s2 && (s2.nodes || []).find(x => x.id === ndState.host);
        if (!n2) return;
        const act2 = pill.dataset.act;
        /* 模型只有一个入口：pill「模型 / 工作流」开统一菜单（内置模板与已接入模型
           同一列表），不再另开只列内置几项的小弹层；「参数」开模型参数面板。 */
        if (act2 === 'style') {
          closeParamPop();
          if (window.__styleKit && window.__styleKit.openNode) window.__styleKit.openNode(n2);
          return;
        }
        if (act2 === 'model' || act2 === 'wf') {
          closeParamPop();
          if (!openModelMenu(pill)) {
            paramPop.dataset.act = act2;
            openParamPop(pill, n2, act2);
          }
          return;
        }
        if (act2 === 'params') {
          closeParamPop();
          try { if (window.__cmm) window.__cmm.openParams(); } catch (err) { }
          return;
        }
        /* 静音出片：单开关，点击直接翻转（不开弹层），状态刷回 pill */
        if (act2 === 'mute') {
          closeParamPop();
          openParamPop(pill, n2, act2);
          return;
        }
        /* 合并参数卡：比例 / 清晰度 / 时长（数量）全在里面，点开一次连着调 */
        if (act2 === 'all') {
          if (paramPop.hidden || paramPop.dataset.act !== 'all') openAllParamPop(pill, n2);
          else closeParamPop();
          return;
        }
        if (paramPop.hidden || paramPop.dataset.act !== act2) {
          paramPop.dataset.act = act2;
          openParamPop(pill, n2, act2);
        } else closeParamPop();
        return;
      }
      const b = e.target.closest('[data-nd]');
      if (!b) return;
      const act = b.dataset.nd;
      /* 尺寸切换不依赖宿主节点，也不该碰画布状态 */
      if (act === 'size') { setLarge(!ndState.large); return; }
      const s = st();
      const n = s && (s.nodes || []).find(x => x.id === ndState.host);
      if (!n) return;
      if (act === 'ref') {
        /* 统一口径：点击 = 放大预览；Shift+点击 = 加到提示词框 */
        if (e.shiftKey) insertRefToPrompt(n, b.dataset.kind, Number(b.dataset.idx), b.dataset.code);
        else previewRef(b.dataset.url, b.dataset.kind);
      }
      else if (act === 'addref') { pickRefFile(n); }
      /* 引用条 chip：点击 = 把这条引用插到光标处（用户 2026-11-15：
         「点击这个引用图片的时候没有快速引用到框里」）；
         Shift+点击 = 在正文里选中那处引用（原来的定位入口，留着）。 */
      else if (act === 'refhit') {
        /* 缺素材的那颗（虚线）：插进正文也没图可用，点了就带用户去看是哪一处 */
        if (!e.shiftKey && !b.classList.contains('is-missing')) {
          insertRefToPrompt(n, b.dataset.kind, Number(b.dataset.idx), b.dataset.code);
        } else {
          focusRefInPrompt(n, b.dataset.kind, Number(b.dataset.idx));
        }
      }
      /* libtv 转换开关：与右侧面板共用同一个 localStorage 键，
         关掉 = 提交时 {{Mixed 1}} / (Mixed 1) 原样送进工作流 */
      else if (act === 'refconv') {
        const H = window.__h3 || {};
        const on = !(H.refConvertOn && H.refConvertOn());
        if (H.setRefConvert) H.setRefConvert(on);
        lastBarSig = null;
        paintCount(n, (dock.querySelector('.nd-prompt') || {}).value || '');
        toast(on ? 'libtv 引用转换 开：提交时 {{Mixed 1}} → <Picture 1>'
          : 'libtv 引用转换 关：提示词原文一字不改地提交');
      }
      else if (act === 'upload') { pickFile(n); }
      else if (act === 'run') { runHost(n); }
      else if (act === 'cancel') { cancelHost(n, b); }
      else if (act === 'template') { await insertTemplate(n); }
      else if (act === 'media') {
        if (window.__mt) window.__mt.openMenu(b, n);
        else toast('媒体工具还没加载，刷新后再试', true);
      }
      else if (act === 'save') { saveHost(n); }
      else if (act === 'hist') { openHistPop(b, n); }
    });

    /* 提示词编辑：写回节点数据（与面板同源），防抖存盘；Ctrl+Enter 直接生成 */
    const ta = dock.querySelector('.nd-prompt');
    ta.addEventListener('focus', () => { ndState.taTouched = true; });
    ta.addEventListener('input', () => {
      const s = st();
      const n = s && (s.nodes || []).find(x => x.id === ndState.host);
      if (!n) return;
      const text = ta.value;
      try { window.__h3.setPromptOf(n, text); } catch (e) { }
      ta.dataset.sig = text;   // 自己编辑的值就是最新签名，rAF 不会再打回
      paintCount(n, text);
      mentionSync(n);          // 输入 @（或继续打过滤词）时挂出素材弹层
      clearTimeout(ndState.saveTimer);
      ndState.saveTimer = setTimeout(scheduleSaveSafe, 650);
    });
    ta.addEventListener('keydown', e => {
      /* 弹层开着时先把方向键 / Enter / Esc 吃掉：Enter 不能变成换行，
         Esc 更不能漏给画布（画布 Esc 会把整个 dock 关掉）。 */
      if (mention.open) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault(); e.stopPropagation();
          const len = mention.items.length;
          if (len) {
            mention.sel = (mention.sel + (e.key === 'ArrowDown' ? 1 : len - 1)) % len;
            const rows = mentionEnsure().querySelectorAll('.nd-mi');
            rows.forEach((r, i) => r.classList.toggle('sel', i === mention.sel));
            const cur = rows[mention.sel];
            if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
          }
          return;
        }
        if ((e.key === 'Enter' || e.key === 'Tab') && mention.items.length) {
          e.preventDefault(); e.stopPropagation();
          const s = st();
          const n = s && (s.nodes || []).find(x => x.id === ndState.host);
          if (n) pickMention(n);
          return;
        }
        if (e.key === 'Escape') {
          e.preventDefault(); e.stopPropagation();
          closeMention(mention.start);
          return;
        }
      }
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
        e.preventDefault();
        const s = st();
        const n = s && (s.nodes || []).find(x => x.id === ndState.host);
        if (n) runHost(n);
      }
      e.stopPropagation();   // Delete/输入别漏给上游的画布快捷键
    });
    /* 点到别处就收：dock 内部自己维护（点候选时 pointerdown 已 preventDefault，
       textarea 不会失焦），画布 / 页面其它地方一点就关，免得弹层悬在半空。 */
    ta.addEventListener('blur', () => closeMention());
    /* 正文滚动 / 窗口缩放：覆盖层的胶囊是按行位置画死的，滚了就要重画 */
    ta.addEventListener('scroll', () => { hideZoom(); schedulePromptChips(); });
    /* 悬停正文胶囊 → 描边高亮 + 旁边浮出大图（覆盖层不可点，只能按坐标判定） */
    ta.addEventListener('mousemove', e => {
      const hit = chipAt(e.clientX, e.clientY);
      if (!hit) return hideZoom();
      const oc = dock.querySelector(`.nd-oc[data-i="${ndChipHits.indexOf(hit)}"]`);
      showZoom(hit.url, hit.code, hit.kind, e.clientX, e.clientY, oc);
    });
    ta.addEventListener('mouseleave', () => hideZoom());
    /* 引用条 / 参考素材条 / @ 候选行的缩略图：真实 DOM，委托一次就够。
       capture 是因为 textarea 自己的 mousemove 要先生效，这里遇到 ta 直接让开。 */
    dock.addEventListener('mousemove', e => {
      if (e.target === ta) return;
      const chip = e.target && e.target.closest ? e.target.closest('.nd-rb, .nd-mi, .nd-ref') : null;
      if (!chip) return hideZoom();
      const img = chip.querySelector('img[data-src]');
      if (!img) return hideZoom();
      const code = chip.getAttribute('data-code')
        || ((chip.querySelector('em, .nd-mi-code') || {}).textContent || '').trim();
      showZoom(img.getAttribute('data-src') || img.getAttribute('src'), code, 'image', e.clientX, e.clientY);
    }, true);
    dock.addEventListener('mouseleave', () => hideZoom());
    document.addEventListener('pointerdown', e => {
      if (!mention.open) return;
      if (mentionEl && mentionEl.contains(e.target)) return;
      if (dock.contains(e.target)) return;
      closeMention();
    }, true);
    window.addEventListener('resize', () => { if (mention.open) placeMention(); schedulePromptChips(); });

    fileInput.addEventListener('change', async () => {
      const files = [...(fileInput.files || [])];
      fileInput.value = '';
      const s = st();
      const n = s && (s.nodes || []).find(x => x.id === ndState.host);
      const forceRef = ndState.addRefOnly;
      ndState.addRefOnly = false;
      if (!files.length || !n) return;
      await ingestFor(n, files[0], { forceRef });
    });

    /* 预览浮层：Esc / 点击空白关闭（capture 截住，别把 Esc 漏给画布快捷键） */
    document.addEventListener('keydown', ev => {
      if (ev.key === 'Escape' && !preview.hidden) {
        closePreview();
        ev.stopPropagation();
      }
    }, true);
  }

  /* --------------------------- 上传 / 替换 --------------------------- */

  /* 媒体节点（图片/素材、视频）→ 版本池替换；其它 → 上传为参考并连线 */
  function pickFile(n) {
    const canReplace = n.type === 'image' || n.type === 'minimax';
    if (canReplace && window.__ab && window.__ab.replaceTarget) {
      fileInput.click();
      return;
    }
    /* 音色/提示词/生成节点：上传的文件作为参考素材连到本节点 */
    if (window.__ab && window.__ab.uploadOne) {
      fileInput.click();
      return;
    }
    toast('资产桥组件未加载，无法上传', true);
  }

  async function ingestFor(n, f, opts) {
    const s = st();
    if (!s) return;
    const fk = (f.type || '').split('/')[0] || 'image';
    /* forceRef：参考条末尾「+」传进来的文件一律新建素材节点并连线，
       即使宿主是图片节点也不走「替换自身内容」 */
    const canReplace = !(opts && opts.forceRef)
      && ((n.type === 'image' && fk === 'image') || (n.type === 'minimax' && fk === 'video'));
    try {
      if (canReplace && window.__ab) {
        /* 替换：版本池追加 + 设为最终版（__ab 内部会 render + 存盘 + toast） */
        if (n.type === 'image') await window.__ab.replaceImage(n, f);
        else await window.__ab.replaceVideo(n, f);
        return;
      }
      /* 参考连线：上传 → 建素材节点 → 连到本节点输入端（选中态保持在本节点） */
      if (!window.__ab || !window.__ab.uploadOne) throw new Error('资产桥组件未加载');
      const up = await window.__ab.uploadOne(f);
      const live = (s.nodes || []).find(x => x.id === n.id);
      if (!live) return;
      const asset = { url: up.url, kind: fk === 'audio' ? 'audio' : fk === 'video' ? 'video' : 'image', name: f.name };
      const node = window.__ab.addAssetNode(s, asset, { x: Number(live.x || 0) + 60, y: Number(live.y || 0) - 300 });
      window.__ab.connectBridge(s, node.id, live.id);
      /* 宿主卡片与连线一起重画：只重绘新素材卡的话，宿主卡还停在「需一张底图」，
         dock 参考条已经有了 P1 —— 同一件事两个说法。render() 内部按 _html 比对，
         没变的卡不写 DOM，代价只有一次遍历。 */
      if (window.__h3 && typeof window.__h3.render === 'function') window.__h3.render();
      else if (window.__ab.renderBridge) window.__ab.renderBridge();
      scheduleSaveSafe();
      if (window.__ndWake) window.__ndWake(3);
      toast(`已上传并连线为参考：${f.name}`);
    } catch (err) {
      toast('上传失败：' + (err && err.message ? err.message : err), true);
    }
  }

  /* 六段式：与上游 insertTemplate（h3-canvas.js:4291）同语义——空了直接填，
     有内容先确认再整体替换，不做「追加」，免得骨架混在旧文案里。
     确认框走站内弹层（异步）；弹层期间 dock 可能被切走，await 回来要再校验一次
     ta 还在、内容没被用户改过，避免把骨架盖到别的节点上。 */
  async function insertTemplate(n) {
    const ta = dock.querySelector('.nd-prompt');
    if (!ta) return;
    const before = ta.value;
    if (before.trim()) {
      const ok = await dlgConfirm({
        title: '替换提示词',
        message: '提示词框里已有内容，用六段式骨架替换吗？\n原本文案不会保留，替换前想留就自己先复制出去。',
        okText: '替换',
        cancelText: '保留原文',
        danger: true
      });
      if (!ok) return;
      if (!ta.isConnected || ta.value !== before) return;
    }
    ta.value = SIX_SECTION;
    ta.dataset.sig = SIX_SECTION;
    try { window.__h3.setPromptOf(n, SIX_SECTION); } catch (e) { }
    paintCount(n, SIX_SECTION);
    scheduleSaveSafe();
    ta.focus();
    try { ta.setSelectionRange(0, 0); ta.scrollTop = 0; } catch (e) { }
    toast('已插入六段式骨架（没用的段落直接删）');
  }

  /* 上次失败原因：原来只在完整面板里能看到，合并后挪到提示词框下面一行 */
  function copyRunError(n) {
    const text = String((n && n.runError) || '');
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => toast('错误信息已复制'),
        () => toast('复制失败，请手动选中', true));
    } else toast('复制失败，请手动选中', true);
  }

  /* --------------------------- 生成 / 进度 / 取消 --------------------------- */

  /* 存资产：复用上游同一条 capture 通道（提示词 + 生成参数一起入库） */
  function saveHost(n) {
    var fn = window.__h3 && window.__h3.saveNodeToAssets;
    if (typeof fn !== 'function') { toast('保存入口还没加载，刷新后再试', true); return; }
    fn(n.id);
  }

  /* 借上游面板的 run 按钮触发 runCurrent（runCurrent 未暴露，监听在 #runBtn 上） */
  /* 上游提示词草稿卡 → 生成节点的「自动带入」。
     项目约定（canvas-agent.js:1143）：草稿卡只是文本、不参与生成，连线只传素材。
     所以用户把词写在草稿卡、连到图片节点后点生成，节点自己的提示词框还是空的，
     生成出来自然「没体现」。这里在提交前兜一层：生成节点自己有词就尊重原样；
     自己为空、且上游连着草稿卡时，把草稿卡的词拷进来再生成。
     只写节点数据 + dock 文本域（完整面板打开时 hostOf() 为 ''，dock 不显示，
     那条路走面板自己的 promptBox，这里无需也不该碰）。 */
  function autofillFromPromptCard(n) {
    const s = st();
    if (!s || !n || isAssetCard(n) || isToolNode(n)) return false;
    /* 已有词就不动：用户可能特意在这里写了与草稿不同的短提示词 */
    const own = String(promptSig(n) || '').trim();
    if (own) return false;
    const cards = (s.connections || []).reduce((acc, c) => {
      if (c.to !== n.id) return acc;
      const src = (s.nodes || []).find(x => x.id === c.from);
      if (src && src.type === 'prompt' && String(src.text || src.prompt || '').trim()) acc.push(src);
      return acc;
    }, []);
    if (!cards.length) return false;
    const text = String(cards[0].text || cards[0].prompt || '').trim();
    try {
      if (window.__h3 && window.__h3.setPromptOf) window.__h3.setPromptOf(n, text);
      else if (n.type === 'prompt') n.text = text;
      else n.prompt = text;
      scheduleSaveSafe();
      const ta = dock.querySelector('.nd-prompt');
      if (ta && ndState.host === n.id) {
        ta.value = text;
        ta.dataset.sig = text;
        paintCount(n, text);
      }
      toast('已带入上游草稿卡的提示词（' + text.length + ' 字）');
      return true;
    } catch (e) {
      return false;
    }
  }

  function runHost(n) {
    const s = st();
    if (!s) return;
    /* 提示词草稿卡没有生成链路：按钮已隐藏，但 Ctrl+Enter 还能走到这里，
       给一句明确指引，别让快捷键又变成「按了没反应」。 */
    if (n.type === 'prompt') { toast('这是提示词草稿卡，不直接生成；把词填到下游图片/视频节点再生成', false); return; }
    /* 素材卡没有生成链路（用户口径：上传的都是资产，不是生成节点） */
    if (isAssetCard(n)) { toast('这是素材资产，没有生成入口；连线到视频/图片节点即可当参考', false); return; }
    if (s.running && s.running[n.id]) { toast('这一条已经在跑了'); return; }
    autofillFromPromptCard(n);   // 自己空 + 上游有草稿卡 → 先带词，再生成
    s.panelId = n.id;          // runCurrent 读 panelId
    const btn = document.getElementById('runBtn');
    if (!btn) { toast('找不到生成入口', true); return; }
    btn.click();
  }

  async function cancelHost(n, btn) {
    const taskId = taskIdOf(n.id);
    if (!taskId) { toast('这一条没有任务号（可能刷新前提交的），去 ComfyUI 队列清', true); return; }
    btn.disabled = true;
    try {
      const res = await fetch('/api/canvas-comfy-tasks/' + encodeURIComponent(taskId) + '/cancel', { method: 'POST' });
      if (!res.ok) {
        let detail = 'HTTP ' + res.status;
        try { detail = (await res.json()).detail || detail; } catch (e) { }
        toast('取消失败：' + detail, true);
      } else {
        toast('已取消');
      }
    } catch (err) {
      toast('取消失败：' + (err && err.message ? err.message : err), true);
    } finally {
      setTimeout(() => { btn.disabled = false; }, 1500);
    }
  }

  function fmtClock(sec) {
    const v = Math.max(0, Math.round(Number(sec) || 0));
    return Math.floor(v / 60) + ':' + String(v % 60).padStart(2, '0');
  }

  /* 进度文案：与上游 paintPanelRun 同一份数据源（state.running[id].progress） */
  function progText(id) {
    const s = st();
    const r = s && s.running && s.running[id];
    if (!r) return null;
    const wall = (Date.now() - r.startedAt) / 1000;
    const p = r.progress || null;
    if (p && p.state === 'queued') {
      return { w: 6, t: p.queue_position > 0 ? `排队中 · 前面 ${Math.max(0, p.queue_position - 1)} 个` : '排队中' };
    }
    if (p && p.state === 'running') {
      const used = Number(p.elapsed) || 0;
      const est = lastEstOf(id);
      return { w: est > 0 ? Math.min(98, (used / est) * 100) : 48, t: `${fmtClock(used)}${est > 0 ? ' / ' + fmtClock(est) : ''}` };
    }
    if (p && p.state === 'finished') return { w: 100, t: '收尾中…' };
    return { w: 32, t: `已提交 · ${fmtClock(wall)}` };
  }

  /* 上次耗时估算：节点段上的 lastRunSecs（上游 paintPanelRun 同款） */
  function lastEstOf(id) {
    const s = st();
    const n = s && (s.nodes || []).find(x => x.id === id);
    const seg = n && Array.isArray(n.segments) && n.segments.length
      ? (n.segments.find(x => x.id === n.selectedSegmentId) || n.segments[0]) : null;
    return Number(seg && seg.lastRunSecs || 0);
  }

  let lastProgTxt = '';
  let lastProgState = '';
  /* 布尔型反射属性（hidden）即使赋同值也会产生 attribute mutation；
     rAF 每帧写一次就是每秒 60 条噪声，还会喂给画布上的 MutationObserver。 */
  function setHidden(el, v) {
    if (el && el.hidden !== v) el.hidden = v;
  }
  function paintProgress() {
    const id = ndState.host;
    if (!id) return;
    const s = st();
    const n = s && (s.nodes || []).find(x => x.id === id);
    const running = n && s.running && s.running[id];
    const runBtn = dock.querySelector('[data-nd="run"]');
    const prog = dock.querySelector('.nd-prog');
    if (!runBtn || !prog) return;
    if (running) {
      if (lastProgState !== 'run') {
        lastProgState = 'run';
        setHidden(runBtn, true);
        setHidden(prog, false);
      }
      const p = progText(id) || { w: 10, t: '…' };
      /* 文案没变就不写 DOM（每帧写 textContent 会喂 observer，拖动时开销叠加） */
      if (p.t !== lastProgTxt) {
        lastProgTxt = p.t;
        const bar = prog.querySelector('.nd-prog-track i');
        const txt = prog.querySelector('.nd-prog-text');
        if (bar) bar.style.width = p.w + '%';
        if (txt) txt.textContent = p.t;
      }
    } else if (lastProgState !== 'idle') {
      lastProgState = 'idle';
      lastProgTxt = '';
      /* 跑完：进度条收起、「生成」按钮回来（浮框里只会是生成节点，素材卡不出框）。
         提示词草稿卡例外：它没有生成能力，按钮由 paintToolChrome 常隐，这里别又放出来。 */
      setHidden(runBtn, !!(n && n.type === 'prompt'));
      setHidden(prog, true);
    }
  }

  /* ------------------- 双尺寸态：只改大小，内容与交互完全同源 ------------------- */

  function setLarge(v) {
    const next = !!v;
    if (ndState.large === next) return;
    ndState.large = next;
    dock.classList.toggle('nd-large', next);
    const btn = dock.querySelector('[data-nd="size"]');
    if (btn) btn.title = next ? '缩回小框（内容与交互不变）' : '放大提示词框（内容与交互不变）';
    if (window.__ndWake) window.__ndWake(3);
    place();                 // 宽度变了，left/top 要按新宽度重算一次
    schedulePromptChips();   // 宽度变了，正文的折行也变了，覆盖层要重新量
  }

  /* ------------------ 参考缩略图：点击放大 / Shift 加到框里 ------------------ */

  /* 与上游 thumbUrlFor 同口径：只有本地素材 / ComfyUI 图走 webp 预览，
     外部 http 图原样返回（一律塞进 media-preview 会让部分外链缩略图裂开）。 */
  function thumbUrl(url, w) {
    if (!url) return '';
    return /^\/assets\//.test(url) || /^\/api\/view(\b|$)/.test(url)
      ? `/api/media-preview?url=${encodeURIComponent(url)}&w=${w}` : url;
  }

  function closePreview() {
    if (preview.hidden) return;
    setHidden(preview, true);
    preview.innerHTML = '';      // 立刻停掉预览里的视频/音频
  }

  /* 自建大图预览：不用上游 #lightbox——它一开 hostOf() 就把 dock 藏了，
     点缩略图会「框突然没了」；自建浮层两态一致，也不影响画布选中态。 */
  function previewRef(url, kind) {
    if (!url) { toast('这张参考没有可预览的地址', true); return; }
    const k = kind === 'video' ? 'video' : kind === 'audio' ? 'audio' : 'image';
    const body = k === 'video'
      ? `<video src="${esc(url)}" controls autoplay loop playsinline></video>`
      : k === 'audio'
        ? `<audio src="${esc(url)}" controls autoplay></audio>`
        : `<img src="${esc(url)}" alt="">`;
    preview.innerHTML = body + '<span class="nd-preview-hint">点击空白或按 Esc 关闭</span>';
    setHidden(preview, false);
  }

  /* 参考条末尾「+」：上传一张/一段并连为本节点的参考，不替换宿主自身内容 */
  function pickRefFile() {
    if (!window.__ab || !window.__ab.uploadOne) {
      toast('资产桥组件未加载，无法添加参考', true);
      return;
    }
    ndState.addRefOnly = true;
    fileInput.click();
  }

  /* 「存资产」只在真有产物时出现：空节点点了也只会报「还没有可保存的媒体」。
     素材卡根本不出浮框（hostOf），入库走它的右键菜单。 */
  function paintSaveBtn(n) {
    const btn = dock.querySelector('[data-nd="save"]');
    if (!btn) return;
    setHidden(btn, versionCountOf(n) < 1);
  }

  /* 本地媒体工具（裁剪 / 旋转 / 翻转；视频截帧）：图片、视频节点都出现。
     只按「有没有可处理的最终媒体」判断，不看 nodeKind。
     2026-11-15：素材卡不再进浮框，所以这里也只剩生成节点会走到。 */
  function paintMediaBtn(n) {
    const btn = dock.querySelector('[data-nd="media"]');
    if (!btn) return;
    const kind = kindOf(n);
    const url = window.__ab && window.__ab.nodeFinalUrl ? window.__ab.nodeFinalUrl(n) : '';
    setHidden(btn, !(url && (kind === 'image' || kind === 'video')));
  }

  /* 在光标处插一段 token —— 引用条点击 / @ 选中 / 素材条 Shift+点击 共用一条通道。
     优先 execCommand('insertText')：它走浏览器的输入管道，Ctrl+Z 能一步撤回，
     input 事件也会自己把 value 写回节点并重画胶囊；失败再退回直接改 value。
     ins 的写法由调用方给（引用要跟「libtv 转换」开关，见 refTokenOf）。 */
  function insertAtCaret(ta, n, ins, code) {
    if (!ta || !ins) return;
    const text = ta.value || '';
    const start = ta.selectionStart == null ? text.length : ta.selectionStart;
    const end = ta.selectionEnd == null ? start : ta.selectionEnd;
    const before = text.slice(0, start);
    const pad = before && !/[\s\u3000]$/.test(before) ? ' ' : '';
    const payload = pad + ins;
    ta.focus();
    let done = false;
    if (ta.setSelectionRange && typeof document.execCommand === 'function') {
      try {
        ta.setSelectionRange(start, end);
        done = document.execCommand('insertText', false, payload);
      } catch (e) { done = false; }
    }
    if (!done || ta.value === text) {
      const next = text.slice(0, start) + payload + text.slice(end);
      const pos = start + payload.length;
      ta.value = next;
      if (ta.setSelectionRange) ta.setSelectionRange(pos, pos);
      ta.dataset.sig = next;     // 自己写的值就是最新签名，syncHost 不打回
      try { window.__h3.setPromptOf(n, next); } catch (e) { }
      paintCount(n, next);
      scheduleSaveSafe();
    }
    toast(`已插入 ${code ? code + ' → ' : ''}${ins}`);
  }

  /* 引用条 chip / 参考素材条 Shift+点击：把这条引用插到光标处。
     写法跟 @ 选素材、跟「libtv 转换」开关同一份（refTokenOf）：
     开 → {{Mixed 2}}（提交前改写），关 → <Picture 2>（原文即最终文本）。 */
  function insertRefToPrompt(n, kind, idx, code) {
    if (!idx) return;
    const ta = dock.querySelector('.nd-prompt');
    if (!ta) return;
    /* 从没在框里点过光标（selectionStart 默认在 0）：接在末尾。
       否则用户「点一下引用条」会把引用插到正文第一句前面，看着像没插进去。 */
    if (!ndState.taTouched && ta.setSelectionRange) {
      const len = (ta.value || '').length;
      ta.setSelectionRange(len, len);
    }
    const k = kind === 'picture' ? 'image' : kind;
    insertAtCaret(ta, n, refTokenOf(k, idx), code);
  }

  /* ----------------- 完整面板：只剩「模型参数」一个用途 ----------------- */

  /* 参数面板（不再是「高级模式」）：openPanel 未暴露，打开 = 对节点元素派发 click
     （上游 nodeLayer click 委托 → openPanel，h3-canvas.js:3150）。
     面板加 nd-params-only（见 canvas-node-dock.css）：提示词 / 工具 / 历史 / 失败行 /
     生成条全部收起，只留模型参数表单——画布上永远只有一个提示词框。
     自动弹出的面板由 closePanelBridge 直接收起，不走上游 closePanel。 */
  function openFullPanel(n) {
    const el = pickEl(n.id);
    if (!el) return;
    const panel = document.getElementById('panel');
    if (panel) panel.classList.add('nd-params-only');
    keepPanelOnce = true;                 // 用户主动要参数：不被自动收回
    el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
  }

  /* ------------------------- 生成历史（dock 自带） ------------------------- */
  /* 用户 2026-11-10：简单/高级两种模式交互合并，只在「放大缩小」上有差别。
     原先图片节点的「版本」要借道完整面板看历史；现在浮层就长在提示词框上：
     缩略图预览 / ★ 换最终版 / 「文」看这一版提示词（复用 canvas-version-prompt）。
     视频换最终版仍走上游对比弹窗（那套逻辑会连下游输出一起重画）。 */

  function mediaUrlOf(it) {
    if (typeof it === 'string') return it;
    return (it && (it.url || it.path || it.src)) || '';
  }

  function timeText(ts) {
    if (!ts) return '';
    const d = new Date(ts);
    return isNaN(d.getTime()) ? '' : d.toLocaleString('zh-CN', { hour12: false });
  }

  /* 历史条目：新的在前；vN 与上游 versionName / versionLabel 同口径 */
  function histItemsOf(n) {
    if (!n) return [];
    if (n.type === 'minimax') {
      const seg = Array.isArray(n.segments) && n.segments.length
        ? (n.segments.find(x => x.id === n.selectedSegmentId) || n.segments[0]) : null;
      const raw = seg && Array.isArray(seg.results) ? seg.results.filter(r => r && mediaUrlOf(r)) : [];
      const list = raw.length ? raw : (seg && mediaUrlOf(seg.result) ? [seg.result] : []);
      const fin = seg ? mediaUrlOf(seg.result) : '';
      return list.map((r, i) => ({
        kind: 'video', url: mediaUrlOf(r), prompt: String(r.prompt || ''),
        label: 'v' + (list.length - i),
        meta: [Number(r.duration) ? Number(r.duration).toFixed(1) + 's' : '',
          r.seed !== undefined && r.seed !== '' ? 'seed ' + r.seed : '',
          timeText(r.createdAt || r.ts)].filter(Boolean).join(' · '),
        final: !!fin && mediaUrlOf(r) === fin
      }));
    }
    if (n.type === 'voice') {
      const list = (Array.isArray(n.history) ? n.history : []).filter(h => h && mediaUrlOf(h));
      const cur = mediaUrlOf((Array.isArray(n.images) ? n.images : [])[0] || '');
      /* 上游 applyVoiceResult 是 push：history 老 → 新。先按原序编 vN 再倒序展示，
         不依赖「数组一定是从旧到新」以外的假设（与图片池 / 视频 results 同口径）。 */
      return list.map((h, i) => ({
        kind: 'audio', url: mediaUrlOf(h), prompt: String(h.prompt || ''),
        name: h.name || '语音',
        label: 'v' + (i + 1),
        meta: [h.name || '语音', timeText(h.ts)].filter(Boolean).join(' · '),
        final: mediaUrlOf(h) === cur
      })).reverse();
    }
    const hv = (window.__h3 && window.__h3.imageVersions) ? (window.__h3.imageVersions(n) || []) : [];
    const fin = (window.__h3 && window.__h3.finalImageUrl) ? window.__h3.finalImageUrl(n) : (n.finalUrl || '');
    return hv.slice().reverse().map((v, i) => ({
      kind: 'image', url: v.url, prompt: String(v.prompt || ''),
      label: 'v' + (hv.length - i),
      meta: [v.model, v.seed !== '' && v.seed != null ? 'seed ' + v.seed : '', timeText(v.ts)]
        .filter(Boolean).join(' · '),
      final: v.url === fin
    }));
  }

  function histRowHtml(it, i) {
    const ico = it.kind === 'video' ? '▶' : it.kind === 'audio' ? '♪' : '';
    const thumb = it.kind === 'image'
      ? '<img src="' + esc(thumbUrl(it.url, 240)) + '" alt="">'
      : '<span class="ndpp-hico">' + ico + '</span>';
    const finalBtn = it.final || it.kind === 'video' ? ''
      : '<button class="ndpp-hbtn" data-hist-final="' + i + '" title="'
        + (it.kind === 'audio' ? '切到这一版语音' : '画布显示与下游连线都换成这一版') + '">'
        + (it.kind === 'audio' ? '设为当前' : '设为最终') + '</button>';
    const wenBtn = it.prompt
      ? '<button class="ndpp-hbtn wen" data-hist-wen="' + i + '" title="看这一版提示词（可复制 / 复用）">文</button>'
      : '';
    return '<div class="ndpp-hrow' + (it.final ? ' on' : '') + '">'
      + '<button class="ndpp-hthumb" data-hist-thumb="' + i + '" title="看大图 / 播放">' + thumb + '</button>'
      + '<div class="ndpp-hmain"><b>' + esc(it.label)
      + (it.final ? ' <i class="ndpp-final">最终</i>' : '') + '</b>'
      + '<span>' + esc(it.meta || '') + '</span></div>'
      + '<span class="ndpp-hacts">' + finalBtn + wenBtn + '</span></div>';
  }

  function openHistPop(anchorEl, n) {
    const items = histItemsOf(n);
    if (!items.length) { toast('这个节点还没有生成结果'); return; }
    const video = n.type === 'minimax' && items.length > 1;
    paramPop.dataset.act = 'hist';
    paramPop.innerHTML = '<div class="ndpp-sec"><label>生成历史 · 共 ' + items.length + ' 版'
      + (n.type === 'voice' ? '（选一条设为当前）' : '') + '</label>'
      + '<div class="ndpp-hist">' + items.map(histRowHtml).join('') + '</div>'
      + (video ? '<button class="ndpp-hbtn wide" data-hist-cmp title="并排播放，顺便换最终版">'
        + '并排对比 / 换最终版</button>' : '')
      + '<div class="ndpp-note">点缩略图看大图；「文」= 这一版的提示词（可复制 / 复用），'
      + '打开只读，不改输入框。</div></div>';
    popFrame(anchorEl);
    bindHistPop(n, items);
  }

  function bindHistPop(n, items) {
    paramPop.querySelectorAll('[data-hist-thumb]').forEach(b => {
      b.onclick = e => {
        e.stopPropagation();
        const it = items[+b.dataset.histThumb];
        if (it) previewRef(it.url, it.kind);
      };
    });
    paramPop.querySelectorAll('[data-hist-wen]').forEach(b => {
      b.onclick = e => {
        e.stopPropagation();
        const it = items[+b.dataset.histWen];
        if (!it) return;
        closeParamPop();
        const api = window.__cvp;
        if (api && api.openVersion) api.openVersion(n.id, it.url, it.kind);
        else toast('版本提示词弹窗还没加载，刷新后再试', true);
      };
    });
    paramPop.querySelectorAll('[data-hist-final]').forEach(b => {
      b.onclick = e => {
        e.stopPropagation();
        const it = items[+b.dataset.histFinal];
        if (!it) return;
        closeParamPop();
        if (it.kind === 'image') { window.__h3.setFinalImage(n, it.url); return; }
        n.images = [{ url: it.url, kind: 'audio', name: it.name || '语音' }];
        refreshNodeView(n.id);
        toast('已切到这一版语音');
      };
    });
    const cmp = paramPop.querySelector('[data-hist-cmp]');
    if (cmp) cmp.onclick = e => {
      e.stopPropagation();
      closeParamPop();
      const el = pickEl(n.id);
      const badge = el && el.querySelector('[data-hist]');
      if (badge) badge.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    };
  }

  function openVersions(n) {
    openHistPop(dock.querySelector('[data-nd="hist"]') || dock, n);
  }

  /* 改了 state 但没有 render 可用（render 未挂 __h3）：派发一次节点 click，
     上游会 render() 再 openPanel，面板由 syncPanelTakeover 立刻收回。 */
  function refreshNodeView(id) {
    const el = pickEl(id);
    if (!el) return;
    el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    scheduleSaveSafe();
  }

  /* 版本数：视频 = 段池（segVersions 同口径 h3-canvas.js:855），
     图片/音色 = images 池 / history；0 或 1 版时按钮隐藏 */
  function versionCountOf(n) {
    if (!n) return 0;
    if (n.type === 'minimax') {
      const seg = Array.isArray(n.segments) && n.segments.length
        ? (n.segments.find(x => x.id === n.selectedSegmentId) || n.segments[0]) : null;
      if (!seg) return 0;
      const list = Array.isArray(seg.results) ? seg.results.filter(r => r && (r.url || r.path)) : [];
      if (!list.length && seg.result && (seg.result.url || seg.result.path)) return 1;
      return list.length;
    }
    if (n.type === 'voice') return Array.isArray(n.history) ? n.history.length : 0;
    return Array.isArray(n.images) ? n.images.filter(i => i && (typeof i === 'string' || i.url)).length : 0;
  }

  function closePanelBridge() {
    const panel = document.getElementById('panel');
    if (!panel) return;
    panel.classList.remove('nd-params-only');
    if (panel.hidden) return;
    /* 不再借 #panelClose.click() 走上游 closePanel：它会 paintSelection()→renderWires()，
       选中态一变就把 356 条连线的 lit/dim 全量重算一遍（实测一次点击 347 条 path
       同时改 class），视觉上就是「我只点了一个节点，整张画布跟着闪」。
       追加组件只收起浮层 + 清 panelId，连线和其它节点一行不动。 */
    panel.hidden = true;
    const pop = document.getElementById('popover');
    if (pop) pop.hidden = true;
    const s = st();
    if (s) s.panelId = '';
  }

  /* 面板分工（对齐 LibTV：选中节点默认是正下方固定提示框，大小由 ⤢ 在本框内切换）：
     上游单击节点会自动 openPanel——dock 检测到面板自动弹出就立即关掉、自己接管；
     只有「模型参数」入口（keepPanelOnce，带 nd-params-only）才让面板留住。 */
  let keepPanelOnce = false;
  let panelWasOpen = false;

  function syncPanelTakeover() {
    const panel = document.getElementById('panel');
    if (!panel) return;
    const open = !panel.hidden;
    /* 素材卡（上传/导入的图·视频·音频）：面板里没有一个能写的东西——提示词、
       模型、生成按钮全无意义。上游 openPanel 对所有节点一视同仁，只要面板已经
       开着（比如刚用过「参数」入口，panelWasOpen=true），点素材卡就只是把面板
       重渲染成它，下面那套「刚弹开才收」的判定永远不会触发，于是「音频素材带
       一个提示词框」就露出来了（2026-11-20 用户实测反馈）。
       所以素材卡这条判据不看 panelWasOpen，见到就收。 */
    if (open) {
      const s0 = st();
      const cur = s0 && (s0.nodes || []).find(x => x.id === s0.panelId);
      if (cur && isAssetCard(cur)) {
        closePanelBridge();
        panelWasOpen = false;
        return;
      }
    }
    if (open && !panelWasOpen) {
      /* 刚弹开：参数入口主动打开的留给用户；上游自动弹的收回去，dock 接管。
         判定用 state.selId 而不是 ndState.host——hostOf() 在面板开着时返回空、
         syncHost 会先把 host 清掉，等不到这一帧（真浏览器「没生效」的根因）。 */
      const s = st();
      if (keepPanelOnce) {
        keepPanelOnce = false;
      } else if (s && s.selId) {
        closePanelBridge();
      }
    }
    /* 面板被 #panelClose / Esc 关掉时把参数模式摘掉，下次打开还是完整面板 */
    if (!open && panel.classList.contains('nd-params-only')) panel.classList.remove('nd-params-only');
    panelWasOpen = open;
  }

  /* --------------------------- 显隐与定位 --------------------------- */

  function hostOf() {
    const s = st();
    if (!s || !s.selId) return '';
    /* 完整面板 / 灯箱（双击节点的大图预览）开着时 dock 藏（避免压住预览） */
    const panel = document.getElementById('panel');
    if (panel && !panel.hidden) return '';
    const lb = document.getElementById('lightbox');
    if (lb && !lb.hidden) return '';
    const n = (s.nodes || []).find(x => x.id === s.selId);
    if (!n) return '';
    /* 素材卡不出浮框（2026-11-15 用户：底下的「替换 / 工具」完全没必要）：
       卡上没有提示词，框里只剩这两颗重复入口 + 一行文件名。替换在卡片右上角
       ⇄ 圆钮（canvas-asset-bridge 的 ab-card-tools），裁剪/旋转/翻转与视频截帧
       都在右键菜单（canvas-img-context.js）。 */
    if (isAssetCard(n)) return '';
    return n.id;
  }

  /* 提示词签名：面板里改完、或 runImage 适配后，dock 要跟上（host 不变也要刷新）。
     上游 __h3 没暴露 promptOf（视频节点提示词存在 segments[].prompt 上，h3-canvas.js:401），
     本地按同口径复刻：视频读当前段 → n.prompt → n.text。 */
  function promptSig(n) {
    if (!n) return '';
    if (n.type === 'minimax') {
      const seg = Array.isArray(n.segments) && n.segments.length
        ? (n.segments.find(x => x.id === n.selectedSegmentId) || n.segments[0]) : null;
      return String((seg && seg.prompt) || n.prompt || '');
    }
    return String(n.prompt || n.text || '');
  }

  /* 参考素材列表（与上游 upstreamRefList / renderRefStrip 同口径，h3-canvas.js:887/1789：
     连线 to=本节点、源节点取最终版只有一张、否则全池；按 图片→视频→音频 分桶、
     组内从 1 编号，P1/V1/A1 才和提示词里的 <Picture 1> 指到同一张图。
     截断与上游上限同语义（9图/3视频/3音频）：早先「全局 slice(0,12)」会在图片多时
     把音频静默挤掉——视频节点明明连了驱动音频，参考条上却看不到（第十五轮实测）。 */
  function refListOf(nodeId) {
    const s = st();
    if (!s) return [];
    const raw = [];
    const urlOf = it => (typeof it === 'string' ? it : (it && (it.url || it.path || it.src)) || '');
    (s.connections || []).forEach(c => {
      if (c.to !== nodeId) return;
      const src = (s.nodes || []).find(x => x.id === c.from);
      if (!src) return;
      const pool = Array.isArray(src.images) ? src.images : [];
      if (!pool.length) return;
      const picked = src.finalUrl ? pool.filter(m => urlOf(m) === src.finalUrl) : [];
      (picked.length ? picked : pool).forEach(m => {
        const url = urlOf(m);
        if (!url) return;
        let kind = String((m && m.kind) || '').toLowerCase();
        if (kind !== 'video' && kind !== 'audio') {
          /* 上游 guessKind 的扩展名兜底：老画布素材常缺 kind */
          kind = /\.(mp4|webm|mov|m4v|avi)(\?|$)/i.test(url) ? 'video'
            : /\.(mp3|wav|m4a|aac|flac|ogg)(\?|$)/i.test(url) ? 'audio' : 'image';
        }
        raw.push({ url, kind, name: (m && (m.name || m.label)) || '' });
      });
    });
    const CAP = { image: 9, video: 3, audio: 3 };
    const out = [];
    ['image', 'video', 'audio'].forEach(k => {
      raw.filter(r => r.kind === k).slice(0, CAP[k]).forEach((r, i) => {
        const code = (k === 'image' ? 'P' : k === 'video' ? 'V' : 'A') + (i + 1);
        out.push({ url: r.url, kind: k, index: i + 1, code, name: r.name });
      });
    });
    return out;
  }

  /* 音频/视频时长探测（与上游 audioDurationOf 同语义，h3-canvas.js:4786）：
     Promise 全局缓存，同一 url 只探一次；8s 超时 / 加载失败按 0 处理（不显示角标）。
     只服务参考条角标——LibTV 的音频槽是「♪ 音频4 · 7.2s」，时长一眼可见。 */
  const durCache = new Map();
  function mediaDuration(url, kind) {
    if (!url) return Promise.resolve(0);
    let p = durCache.get(url);
    if (p) return p;
    p = new Promise(resolve => {
      const el = document.createElement(kind === 'video' ? 'video' : 'audio');
      let done = false;
      const finish = v => { if (!done) { done = true; resolve(Number(v) || 0); } };
      el.preload = 'metadata';
      el.onloadedmetadata = () => finish(el.duration);
      el.onerror = () => finish(0);
      setTimeout(() => finish(0), 8000);
      el.src = url;
    });
    durCache.set(url, p);
    return p;
  }
  function fmtDur(sec) {
    if (!sec || sec <= 0) return '';
    return (Number.isInteger(sec) ? sec : sec.toFixed(1)) + 's';
  }

  /* 回填时长角标：rAF 里跑（不在渲染路径上），探测完成只写角标文本（值比对），
     不重建参考条 DOM。同一批 url 只排一帧。 */
  let lastDurSig = '';
  function scheduleDurFill() {
    const id = ndState.host;
    const refs = id ? refListOf(id) : [];
    const avs = refs.filter(r => r.kind === 'audio' || r.kind === 'video');
    const sig = avs.map(r => r.kind + ':' + r.url).join('|');
    if (!avs.length || sig === lastDurSig) return;
    lastDurSig = sig;
    (window.requestAnimationFrame || function (f) { setTimeout(f, 16); })(fillDurBadges);
  }
  function fillDurBadges() {
    const strip = dock.querySelector('.nd-refstrip');
    if (!strip || strip.hidden) return;
    strip.querySelectorAll('[data-nd="ref"][data-kind="audio"],[data-nd="ref"][data-kind="video"]').forEach(chip => {
      const url = chip.dataset.url;
      if (!url || chip.dataset.durDone === '1') return;
      chip.dataset.durDone = '1';
      mediaDuration(url, chip.dataset.kind).then(sec => {
        const t = fmtDur(sec);
        if (!t) return;
        /* strip 可能已被重建（换宿主/连线变化）：按 url 重找，找不到就放弃 */
        const cur = strip.querySelector('[data-nd="ref"][data-url="' + url.replace(/"/g, '\\"') + '"] .nd-ref-dur');
        if (cur && cur.textContent !== t) cur.textContent = t;
      });
    });
  }

  /* null = 还没画过。用 '' 当哨兵会漏掉「新宿主也没有参考」这一种：
     换节点时哨兵重置成 ''，而空参考列表的签名也是 ''，`sig === lastRefSig` 直接
     提前返回 —— 上一个节点的 P1 缩略图就留在条上，看起来像「这个节点缓存了别人的图」
     （用户 2026-11-14 实测：从连着素材的节点切到无参考节点，猫一直挂着）。 */
  let lastRefSig = null;
  function paintRefStrip() {
    const strip = dock.querySelector('.nd-refstrip');
    if (!strip) return;
    const id = ndState.host;
    const refs = id ? refListOf(id) : [];
    /* 这个条只放参考素材。版本缩略图不再进节点框（用户 2026-11-12：版本不摆进
       框里，看弹窗）——统一走「版本」按钮：图片/视频开生成历史大弹窗，音色开
       框旁的历史浮层。素材卡也走同一条路（按钮随版本数出现）。 */
    const sig = refs.map(r => r.code + ':' + r.url).join('|');
    if (sig === lastRefSig) return;
    lastRefSig = sig;
    if (!refs.length) { setHidden(strip, true); strip.innerHTML = ''; return; }
    setHidden(strip, false);
    strip.innerHTML = refs.map(r => {
      /* 图片/视频出缩略图（视频走 media-preview 的首帧 poster，与上游面板同源）；
         音频没有画面，保持 ♪ 图标。视频加载失败退回图标。 */
      let inner;
      if (r.kind === 'image') {
        inner = `<img src="${esc(thumbUrl(r.url, 192))}" data-src="${esc(r.url)}" alt="" draggable="false" onerror="this.onerror=null;this.src=this.dataset.src">`;
      } else if (r.kind === 'video') {
        inner = `<img src="${esc(thumbUrl(r.url, 192))}" alt="" draggable="false"`
          + ` onerror="this.style.display='none';this.nextElementSibling.style.display='flex'">`
          + `<span class="nd-ref-ico" style="display:none">▶</span>`;
      } else {
        inner = `<span class="nd-ref-ico">♪</span>`;
      }
      const title = `点击放大预览 · Shift+点击加进提示词框（${r.code}）${r.name ? ' · ' + r.name : ''}`;
      const dur = (r.kind === 'audio' || r.kind === 'video') ? '<i class="nd-ref-dur"></i>' : '';
      return `<span class="nd-ref nd-ref-${r.kind}" data-nd="ref" data-url="${esc(r.url)}" data-kind="${r.kind}"`
        + ` data-idx="${r.index}" data-code="${r.code}" title="${esc(title)}">${inner}<em>${r.code}</em>${dur}</span>`;
    }).join('')
      + '<button class="nd-ref-add" data-nd="addref" title="添加参考：上传一张/一段并连到本节点">+</button>';
    scheduleDurFill();
  }

  /* 版本按钮显隐 + 计数（变了才写，避免每帧 DOM 写入）。
     只有一版时没有可换的，不开版本弹窗（用户 2026-11-12）：按钮 <2 版直接不出。
     素材卡不出浮框（hostOf 挡掉），它的版本入口在卡片右上角的圆钮。 */
  let lastHistSig = '';
  function paintHistBtn(n) {
    const btn = dock.querySelector('[data-nd="hist"]');
    if (!btn) return;
    const cnt = versionCountOf(n);
    const sig = cnt + '';
    if (sig === lastHistSig) return;
    lastHistSig = sig;
    btn.hidden = cnt < 2;
    const label = btn.querySelector('.nd-hist-label');
    if (label) label.textContent = cnt + ' 版';
    btn.title = cnt + ' 个版本 · 点开生成历史可换最终版';
  }

  /* 上次失败原因：原来只在完整面板里可见（paintPanelError），合并后补到本框下 */
  let lastErrSig = '';
  function paintError(n) {
    const box = dock.querySelector('.nd-error');
    if (!box) return;
    const text = String((n && n.runError) || '');
    const sig = text ? '1|' + text : '0';
    if (sig === lastErrSig) return;
    lastErrSig = sig;
    setHidden(box, !text);
    const span = box.querySelector('.nd-error-text');
    if (span) span.textContent = text ? '生成失败：' + text : '';
    box.title = text ? '点击复制错误信息' : '';
  }

  /* ------------------- 生成参数栏（用户 2026-11-08：基本的东西必须包含） -------------------
     视频节点：工作流 / 比例 / 分辨率 / 时长 / 接续源 五个 pill，点开弹层改。
     图片节点：模型 / 比例 / 分辨率。素材卡与提示词节点不显示（没有生成参数）。 */

  /* 生成参数栏的候选全部来自 __h3（目录 + workflows/_spec/canvas_ui.json）。
     dock 是独立 IIFE，以前把 H3 模板、图片模型、画幅档位各抄了一份；抄本一旦和
     上游不一致，用户就会遇到「dock 里有的模型画布跑不了」。 */
  function ndSpec() {
    const h = window.__h3 || {};
    const a = (h.aspects && h.aspects()) || {};
    return {
      aspects: a.list || [], imageAspects: a.image || [], aspectLabel: a.label || {},
      aspectIcon: a.icon || {},       mp: a.megapixels || [], longEdges: a.longEdges || [],
      counts: a.counts || [1],
      // 标准生视频档位表：来自 /api/canvas/resources/ui，与 H3 面板同一份数据
      videoTiers: ((h.uiSpec && h.uiSpec()) || {}).video_standard_tiers || [],
      defaults: (h.defaults && h.defaults()) || {},
      videoTools: (h.videoTools && h.videoTools()) || [],
      limits: (h.limits && h.limits()) || {},
      imageModels: (h.imageModels && h.imageModels.length) ? h.imageModels : []
    };
  }
  function ndVideoTpl() { return ndSpec().defaults.video || ''; }
  function ndAnchorTpl() {
    const hit = ndSpec().videoTools.find(w => w.purpose === 'anchor');
    return (hit && hit.name) || '';
  }
  function ndImageModels() { return ndSpec().imageModels; }
  function ndAspectIcon(a) { return ndSpec().aspectIcon[a] || [28, 16]; }
  function ndFramePlan(sec) {
    const fps = Number(ndSpec().limits.fps || 24);
    const target = Math.max(5, Math.round((Number(sec) || 5) * fps));
    const frames = 17 * Math.round((target - 5) / 17) + 5;
    return { frames, seconds: +(frames / fps).toFixed(2) };
  }

  /* 上游 h3WorkflowList 只在闭包里：这里再查一次 /api/workflows，把不存在本机的模板置灰 */
  let ndWfAvailable = null;   // null=未探测，Set=可用名单
  async function ndWorkflowAvailable() {
    if (ndWfAvailable) return ndWfAvailable;
    try {
      const r = await fetch('/api/workflows');
      const d = await r.json();
      const names = ((d && d.workflows) || []).map(w => String(w.name || ''));
      ndWfAvailable = names.length ? new Set(names) : null;
    } catch (e) { ndWfAvailable = null; }
    return ndWfAvailable;
  }

  function videoParamsOf(n) {
    const seg = Array.isArray(n.segments) && n.segments.length
      ? (n.segments.find(x => x.id === n.selectedSegmentId) || n.segments[0]) : null;
    return {
      workflow: n.workflow || ndVideoTpl(),
      aspect: (seg && seg.aspectRatio) || n.aspectRatio || '16:9',
      mp: Number((seg && seg.megapixels) || n.megapixels || 0.7) || 0.7,
      dur: Number((seg && seg.duration) || n.duration || 5) || 5,
      anchor: (n.anchor && n.anchor.url) ? n.anchor : null,
      anchorBuiltin: !!n.anchorBuiltin
    };
  }
  function imageParamsOf(n) {
    return {
      model: n.imageModel || 'krea2',
      aspect: n.aspectRatio || '16:9',
      /* 0 = 清晰度也跟随底图（原图档）；不能用 `|| 1024`，0 会被吞成 1024 */
      long: (n.imgLong === 0 || n.imgLong === '0') ? 0 : Number(n.imgLong || 1024),
      count: Number(n.imgCount || 1)
    };
  }
  function ndSetVideo(n, patch) {
    const seg = Array.isArray(n.segments) && n.segments.length
      ? (n.segments.find(x => x.id === n.selectedSegmentId) || n.segments[0]) : null;
    if (patch.workflow !== undefined) {
      /* 换模板先把上一条模板独有的自定义参数清掉：参数条按新模板的能力重画，
         参数区却还挂着旧模板的「已填」，用户会以为它在生效。 */
      dropForeignParams(n, patch.workflow);
      n.workflow = patch.workflow;
    }
    if (patch.aspect !== undefined) { n.aspectRatio = patch.aspect; if (seg) seg.aspectRatio = patch.aspect; }
    if (patch.mp !== undefined) { n.megapixels = patch.mp; if (seg) seg.megapixels = patch.mp; }
    if (patch.dur !== undefined) { n.duration = patch.dur; if (seg) { seg.duration = patch.dur; seg.trimOut = patch.dur; } }
    scheduleSaveSafe();
  }

  /* ---------------- 模板能力面：哪些参数真的能写进去 ----------------
     画布原来按「节点类型」写死参数条：视频永远是比例·清晰度·时长三颗。
     可工作流各有各的变量：VREV 竖屏把比例写死在模板里、大闹天宫没有时长变量，
     这两类模板上那颗 pill 改了不生效 —— 比不显示更糟。
     能力面来自目录条目的 `writes`（= request.params 的键名，真落了点的才算），
     后端 gen_api._attach_writes 算好，前端只照着渲染。 */
  function tplRowOf(n) {
    if (!window.__cmm || !window.__cmm.spec) return null;
    const cm = n && n.customModel && n.customModel.id;
    if (cm) { const row = window.__cmm.spec(cm); if (row) return row; }
    const wf = String((n && n.workflow) || '');
    return wf ? window.__cmm.spec(wf) : null;
  }
  /* 没有能力面（老接口 / 云端条目）就当全支持：宁可多留一颗能用的控件，
     也不要把功能藏起来。 */
  function tplHasWriter(row) {
    const writes = row && Array.isArray(row.writes) && row.writes.length ? row.writes : null;
    return key => !writes || writes.indexOf(key) >= 0;
  }
  function tplExtras(n) {
    try { return (window.__cmm && window.__cmm.extras) ? window.__cmm.extras(n) : []; } catch (e) { return []; }
  }
  /* 参数条/参数卡摆哪几颗（能力面）：补丁没加载时返回 null，调用方按「全摆」兜底。 */
  function tplPills(n) {
    try {
      const info = (window.__cmm && window.__cmm.info) ? window.__cmm.info(n) : null;
      return (info && info.pills) || null;
    } catch (e) { return null; }
  }
  function dropForeignParams(n, workflow) {
    if (!n || !n.customParams || !window.__cmm || !window.__cmm.spec) return;
    const row = window.__cmm.spec(workflow);
    if (!row) return;
    const decls = row.params || {};
    const writes = Array.isArray(row.writes) && row.writes.length ? row.writes : null;
    Object.keys(n.customParams).forEach(key => {
      const valueName = (key === 'duration_seconds') ? 'duration' : key;
      const known = Object.prototype.hasOwnProperty.call(decls, key)
        && (!writes || writes.indexOf(valueName) >= 0);
      if (!known) delete n.customParams[key];
    });
  }
  function ndSetImage(n, patch) {
    if (patch.model !== undefined) {
      if (n.imageModel !== patch.model) {
        delete n.baseModel; delete n.loraName; delete n.loraStrength;
        alignAspectToModelFamily(n, patch.model);
      }
      n.imageModel = patch.model;
      /* 这一列只有画布工具（IMAGE_MODELS）：选了它就代表「这个节点用这套模板跑」。
         留着旧的 customModel 会让补丁层继续把请求改写成接入模型，参数按另一套
         契约翻译，两边对不上的那部分被静默丢掉（2026-11-22：提示词、宽高全丢）。 */
      delete n.customModel;
      delete n.workflow;
    }
    if (patch.aspect !== undefined) n.aspectRatio = patch.aspect;
    if (patch.long !== undefined) n.imgLong = patch.long;
    if (patch.count !== undefined) n.imgCount = patch.count;
    scheduleSaveSafe();
  }
  /* 切模型族时把画幅/清晰度重置成该族默认：编辑保持底图比例 + 原图分辨率，
     文生图回到 16:9 / 1024。同族内切换不动用户已选的
     （2026-11-28 用户：「比例和清晰度默认都是原图」）。 */
  function alignAspectToModelFamily(n, toKey) {
    const h = window.__h3 || {};
    const list = h.imageModels || [];
    const ns = typeof h.needsSourceOf === 'function' ? h.needsSourceOf : null;
    if (!ns) return;
    const fromEdit = !!ns(list.find(x => x.key === n.imageModel));
    const toEdit = !!ns(list.find(x => x.key === toKey));
    if (fromEdit === toEdit) return;
    n.aspectRatio = toEdit ? '原图' : '16:9';
    n.imgLong = toEdit ? 0 : 1024;
  }

  /* ---------------- 参数：一张卡里连着调（2026-11-15） ----------------
     用户要求参数优先用「一张卡全铺开」的交互（截图：比例 / 清晰度 / 时长 / 数量 竖排）。
     旧交互是一个 pill 一个弹层、选完就关，改三样要点开三次；现在 pill 只当入口：
     点开把全部档位铺在同一张卡里，选完不关、就地刷新选中态与底部 pill。 */
  function ndMpLabel(mp) {
    const spec = ndSpec();
    const hit = spec.mp.find(o => Math.abs(Number(o.v) - Number(mp)) < 0.001);
    if (hit && hit.t) return hit.t;
    const tier = spec.videoTiers.find(o => Math.abs(Number(o.mp) - Number(mp)) < 0.001);
    return (tier && tier.label) || Math.round(Number(mp) * 1000) + 'P';
  }
  function ndLongLabel(v) {
    /* 0 是「清晰度原图」：出图时按底图真实长边现算，不是固定档位 */
    if (Number(v) === 0) return '原图';
    const hit = ndSpec().longEdges.find(o => Math.abs(Number(o.v) - Number(v)) < 1);
    if (hit) return hit.t;
    const n = Number(v) || 1024;
    return n >= 1000 ? (n / 1024).toFixed(1).replace('.0', '') + 'K' : String(n);
  }
  /* 汇总 pill：一段话把当前值全写出来（点开才是编辑面板） */
  function ndAllPill(parts, tip) {
    const body = parts.map(p => p[0] + ' ' + esc(p[1])).join('<i class="nd-sep">·</i>');
    return '<span class="nd-nd nd-main" data-act="all" title="' + esc(tip) + '">' + body + '</span>';
  }
  function ndAspectGrid(cur) {
    /* 「保持原图比例」是前端专用档，不进服务端的数值画幅白名单：出图时量底图
       真实宽高按清晰度档等比换算，仍走 445 latent。图标用虚线框示意「同上」。 */
    const sourceOpt = '<button class="ndpp-opt' + (cur === '原图' ? ' on' : '')
      + '" data-aspect="原图" title="保持底图宽高比，只改长边不裁切">'
      + '<i style="width:16px;height:13px;border:1px dashed currentColor;background:none"></i>'
      + '<span>原图</span></button>';
    return '<div class="ndpp-grid g4">' + sourceOpt + ndSpec().aspects.map(a => {
      /* 按比例缩到 18×18 的框里：9:16 得是竖条、21:9 得是扁条，
         一律压成正方形就看不出画幅差别了 */
      const ic = ndAspectIcon(a);
      const iw = Math.max(6, Number(ic[0]) || 28);
      const ih = Math.max(6, Number(ic[1]) || 16);
      const k = Math.min(18 / iw, 18 / ih, 1);
      return '<button class="ndpp-opt' + (a === cur ? ' on' : '') + '" data-aspect="' + esc(a) + '">'
        + '<i style="width:' + (iw * k).toFixed(1) + 'px;height:' + (ih * k).toFixed(1) + 'px"></i>'
        + '<span>' + esc(a) + '</span></button>';
    }).join('') + '</div>';
  }
  function ndDurBounds() {
    const d = ((ndSpec().limits || {}).duration) || {};
    const lo = Number.isFinite(Number(d.min)) ? Number(d.min) : 1;
    const hi = Number.isFinite(Number(d.max)) ? Number(d.max) : 30;
    return { lo, hi, step: Number(d.step) || 1 };
  }
  /* 标准时长档 5s / 10s / 15s 来自数据层；滑块与数字框负责 1–30s 的自定义值，
     H3 按帧对齐后实际秒数可能略短（17k+5 网格），帧数写在下面那行注里。 */
  function ndDurationOptions() {
    const spec = ((window.__h3 && window.__h3.uiSpec && window.__h3.uiSpec()) || {});
    const rows = ((spec.video || {}).duration || {}).options || [5, 10, 15];
    const b = ndDurBounds();
    return rows.map(Number).filter(v => Number.isFinite(v) && v >= b.lo && v <= b.hi);
  }
  /* 执行端是不是本地 H3：外部模型（vendor='external'）自己声明时长档，
     超 15s 不能按 H3 的边界去提示 */
  function ndIsLocalH3(n) {
    if (n && String(n.vendor || '') === 'external') return false;
    const wf = String((n && n.workflow) || ndVideoTpl() || '');
    return /h3/i.test(wf);
  }
  /* 时长区的唯一读数值文案，三处（档位/滑块/数字框）共用一份，别各写一套 */
  function ndDurNote(sec, n) {
    const b = ndDurBounds();
    const plan = ndFramePlan(sec);
    let text = '自定义 ' + b.lo + '–' + b.hi + 's · H3 实际 ' + plan.frames + ' 帧 · ' + plan.seconds + 's';
    /* H3 官方单段是 4–15s：放开到 30s 是给外部模型留的余地，本地超了要说明白，
       不然用户拖到 25s 只会收到一次莫名其妙的失败 */
    if (Number(sec) > 15 && ndIsLocalH3(n)) text += ' · 超过 H3 单条 15s 上限，可能跑不动';
    return text;
  }
  /* 外部 API 的那张卡：比例 / 清晰度 / 画质 / 张数。四块都写 customParams
     （resolution 仍然是 "1024x1024" 这种上游要的值），所以卡上给的是人话，
     存下去的仍是契约字段。档位清单全部来自模型声明，不另存一份白名单 ——
     Image 2 只有 high/max，摆出 auto 就是假档。 */
  function virtualAllPopHtml(vs) {
    const cur = vs.groups.find(g => g.value === vs.aspect) || vs.groups[0];
    const tiers = (cur && cur.tiers) || [];
    return '<div class="ndpp-all">'
      + (vs.groups.length
        ? '<div class="ndpp-sec"><div class="ndpp-h">比例</div><div class="ndpp-grid g4">'
          + vs.groups.map(g => {
            /* 比例图标按数字现算：uiSpec.aspectIcon 只有内置模板那几种比例，
               外部 API 还有 21:9 / 3:2，查不到会一律退成横条，看不出差别 */
            const m = /^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$/.exec(g.value);
            const rw = m ? Number(m[1]) : 28;
            const rh = m ? Number(m[2]) : 16;
            const k = Math.min(18 / (rw || 28), 18 / (rh || 16), 1);
            const iw = Math.max(6, (rw || 28) * k);
            const ih = Math.max(6, (rh || 16) * k);
            return '<button class="ndpp-opt' + (g.value === vs.aspect ? ' on' : '')
              + '" data-vaspect="' + esc(g.value) + '" title="' + esc(g.label) + '">'
              + '<i style="width:' + iw.toFixed(1) + 'px;height:' + ih.toFixed(1) + 'px"></i>'
              + '<span>' + esc(g.value) + '</span></button>';
          }).join('')
          + '</div></div>' : '')
      + (tiers.length
        ? '<div class="ndpp-sec"><div class="ndpp-h">清晰度 <small>上游计费档 · 实际像素</small></div>'
          + '<div class="ndpp-grid g3">'
          + tiers.map(t => '<button class="ndpp-opt' + (t.value === vs.value ? ' on' : '')
            + '" data-vtier="' + esc(t.tier || t.value) + '"'
            + ' title="' + esc((t.mp_label ? t.mp_label + ' · ' : '') + t.pixels) + '">'
            + '<b>' + esc(t.tier || t.pixels) + '</b>'
            + '<em>' + esc(t.pixels) + '</em></button>').join('')
          + '</div></div>' : '')
      + (vs.qualityOptions.length
        ? '<div class="ndpp-sec"><div class="ndpp-h">' + esc(vs.qualityLabel) + '</div>'
          + '<div class="ndpp-grid g3">'
          + vs.qualityOptions.map(q => '<button class="ndpp-opt' + (String(q) === vs.quality ? ' on' : '')
            + '" data-vquality="' + esc(String(q)) + '"><span>' + esc(String(q)) + '</span></button>').join('')
          + '</div></div>' : '')
      + (vs.countOptions.length
        ? '<div class="ndpp-sec"><div class="ndpp-h">生成数量 <small>按张数计费</small></div>'
          + '<div class="ndpp-grid g3">'
          + vs.countOptions.map(c => '<button class="ndpp-opt' + (Number(c) === Number(vs.count) ? ' on' : '')
            + '" data-vcount="' + esc(String(c)) + '"><span>' + esc(String(c)) + ' 张</span></button>').join('')
          + '</div></div>' : '')
      /* 参数区被这三件占满之后，「恢复默认」不能没有落点：清掉三个显式值，
         回到契约声明的默认档（不是把默认值写进节点，那样再也分不出改没改过） */
      + '<div class="ndpp-sec"><button class="ndpp-opt wide" data-vreset="1"'
      + ' title="清掉显式值，比例/清晰度/画质/张数都回到模型声明默认">恢复默认</button></div>'
      + '</div>';
  }

  function allPopHtml(n) {
    /* 外部 API 模型（声明了虚拟 resolution）：一张卡管四件，参数区不再重复摆。
       视频节点不走这张卡 —— 它那几颗档位由 H3 模板的 writes 决定（时长/分辨率
       不是同一套语义），混进来会把视频参数按图片的口径写。 */
    const vsize = (n.type === 'minimax' || !window.__cmm || !window.__cmm.size)
      ? null : window.__cmm.size(n);
    if (vsize) return virtualAllPopHtml(vsize);
    if (n.type === 'minimax') {
      const p = videoParamsOf(n);
      /* 视频也走同一份能力面（参数条摆哪颗，卡里就铺哪个区）：接了云端视频模型时
         tplRowOf 拿到的是该模型的条目，writes 为空会「全支持」，卡里就铺出三颗假档位 */
      const vis = tplPills(n) || { aspect: true, size: true, duration: true };
      const b = ndDurBounds();
      return '<div class="ndpp-all">'
        + (vis.aspect
          ? '<div class="ndpp-sec"><div class="ndpp-h">比例</div>' + ndAspectGrid(p.aspect) + '</div>' : '')
        + (vis.size
          ? '<div class="ndpp-sec"><div class="ndpp-h">分辨率 <small>标准档 · MP 真值</small></div><div class="ndpp-grid g2">'
            + ndSpec().mp.map(o => '<button class="ndpp-opt' + (Math.abs(o.v - p.mp) < 0.001 ? ' on' : '')
              + '" data-mp="' + o.v + '"><span>' + esc(o.t) + '</span></button>').join('')
            + '</div></div>' : '')
        + (vis.duration
          ? '<div class="ndpp-sec"><div class="ndpp-h">视频时长<b data-dur-val>' + p.dur + 's</b></div>'
            + '<div class="ndpp-grid g3">'
            + ndDurationOptions().map(v => '<button class="ndpp-opt' + (Math.abs(v - p.dur) < 0.001 ? ' on' : '')
              + '" data-dur-preset="' + v + '"><span>' + v + 's</span></button>').join('')
            + '</div>'
            + '<div class="ndpp-dur-row">'
            + '<input class="ndpp-slider" type="range" min="' + b.lo + '" max="' + b.hi + '" step="' + b.step
            + '" value="' + p.dur + '" data-dur>'
            + '<input class="ndpp-dur-num" type="number" min="' + b.lo + '" max="' + b.hi + '" step="' + b.step
            + '" value="' + p.dur + '" data-dur-num title="自定义 ' + b.lo + '–' + b.hi + ' 秒，回车或失焦生效">'
            + '<span class="ndpp-dur-unit">s</span></div>'
            + '<div class="ndpp-note" data-frame-note>' + ndDurNote(p.dur, n) + '</div></div>' : '')
        + '</div>';
    }
    const p = imageParamsOf(n);
    /* 4K 超档提示：与画布弹层同一份 over_cap 表，按当前比例换算真实 WxH 后查 */
    const cap = ((ndImageModels().find(m => m.key === p.model) || {}).sizeOverCap) || {};
    const longOver = v => {
      const h = window.__h3 || {};
      const d = typeof h.imgDims === 'function'
        ? h.imgDims(p.aspect, Number(v)) : { w: Number(v), h: Number(v) };
      return !!cap[d.w + 'x' + d.h];
    };
    /* 与参数条同一份能力面：模板没写死的档位才铺，铺了改它不生效更糟 */
    const vis = tplPills(n) || { aspect: true, size: true, count: true };
    return '<div class="ndpp-all">'
      + (vis.aspect
        ? '<div class="ndpp-sec"><div class="ndpp-h">比例</div>' + ndAspectGrid(p.aspect) + '</div>' : '')
      + (vis.size
        ? '<div class="ndpp-sec"><div class="ndpp-h">清晰度</div><div class="ndpp-grid g4">'
          + '<button class="ndpp-opt' + (Number(p.long) === 0 ? ' on' : '') + '" data-long="0"'
          + ' title="按底图原始分辨率出图（长边跟随底图，最多 4096）"><span>原图</span></button>'
          + ndSpec().longEdges.map(o => {
            const over = longOver(o.v);
            return '<button class="ndpp-opt' + (Math.abs(Number(o.v) - p.long) < 1 ? ' on' : '')
              + (over ? ' is-overcap' : '') + '" data-long="' + esc(o.v) + '"'
              + (over ? ' title="超出这个模型声明的档位：更吃显存，可能失败或画质下降"' : '')
              + '><span>' + esc(o.t) + '</span></button>';
          }).join('')
          + (Number(p.long) >= 4096 ? '<div class="ndpp-note">4K 长边 4096，耗时和显存明显增加</div>' : '')
          + '</div></div>' : '')
      + (vis.count
        ? '<div class="ndpp-sec"><div class="ndpp-h">生成数量</div><div class="ndpp-grid g3">'
          + ndSpec().counts.map(c => '<button class="ndpp-opt' + (Number(c) === p.count ? ' on' : '')
            + '" data-count="' + c + '"><span>' + c + ' 张</span></button>').join('')
          + '</div></div>' : '')
      + '</div>';
  }
  /* 合并参数卡的位置：横向对齐 pill 中线（照参考图那样「从参数 pill 长出来」），
     纵向优先整块浮到 dock 之上——pill 常驻底栏，向下必然出屏；而且压在提示词框上
     会把正在写的正文盖住，所以先找 dock 上方的空间，不够再退回紧贴 pill。 */
  function popFrameAll(anchorEl) {
    setHidden(paramPop, false);
    const r = anchorEl.getBoundingClientRect();
    const w = paramPop.offsetWidth;
    const h = paramPop.offsetHeight;
    const left = clampNum(r.left + r.width / 2 - w / 2, 8, Math.max(8, innerWidth - w - 8));
    const dockTop = dock ? dock.getBoundingClientRect().top : r.top;
    let top;
    if (dockTop - h - 8 >= 8) top = dockTop - h - 8;                    // 整块浮在框上方
    else if (r.bottom + 8 + h <= innerHeight) top = r.bottom + 8;        // 下方还放得下
    else top = clampNum(r.top - h - 8, 8, Math.max(8, innerHeight - h - 8));
    paramPop.style.left = left + 'px';
    paramPop.style.top = top + 'px';
  }
  function openAllParamPop(anchorEl, n) {
    paramPop.classList.add('nd-pop-all');
    paramPop.dataset.act = 'all';
    paramPop.innerHTML = allPopHtml(n);
    popFrameAll(anchorEl);
    bindAllPop(n);
  }
  function bindVirtualPop(n) {
    /* 换比例会改三档各自的真实像素（1K 在 1:1 是 1024²、在 16:9 是 1536×864），
       所以每次改完整张重画，比逐个改文案可靠；重画后重新绑一次。 */
    const apply = patch => {
      if (!window.__cmm || !window.__cmm.setSize) return;
      window.__cmm.setSize(n, patch);
      paramPop.innerHTML = allPopHtml(n);
      bindVirtualPop(n);
      paintParams(liveNode(n));
      const anchor = dock.querySelector('.nd-nd[data-act="all"]');
      if (anchor && !paramPop.hidden) popFrameAll(anchor);
    };
    paramPop.querySelectorAll('[data-vaspect]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); apply({ aspect: b.dataset.vaspect }); };
    });
    paramPop.querySelectorAll('[data-vtier]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); apply({ tier: b.dataset.vtier }); };
    });
    paramPop.querySelectorAll('[data-vquality]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); apply({ quality: b.dataset.vquality }); };
    });
    paramPop.querySelectorAll('[data-vcount]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); apply({ n: Number(b.dataset.vcount) }); };
    });
    const reset = paramPop.querySelector('[data-vreset]');
    if (reset) reset.onclick = e => { e.stopPropagation(); apply({ reset: true }); };
  }

  /* 选完不关面板：就地刷新选中态 / 滑块读数 / 底部 pill，再按新 pill 校一次位置 */
  function bindAllPop(n) {
    const vsize = (n.type === 'minimax' || !window.__cmm || !window.__cmm.size)
      ? null : window.__cmm.size(n);
    if (vsize) { bindVirtualPop(n); return; }
    const isVideo = n.type === 'minimax';
    /* 时长只有一个存值点（节点/段的 duration）：档位、滑块、数字框都调它，
       谁也别自己算夹取范围 —— 三处各写一套就会出现「滑块 30 数字框 15」。 */
    const applyDur = (raw, live) => {
      const b2 = ndDurBounds();
      const v = Math.max(b2.lo, Math.min(b2.hi, Math.round(Number(raw) || b2.lo)));
      ndSetVideo(n, { dur: v });
      const val = paramPop.querySelector('[data-dur-val]');
      if (val) val.textContent = v + 's';
      const sl2 = paramPop.querySelector('[data-dur]');
      if (sl2 && Number(sl2.value) !== v) sl2.value = v;
      const num2 = paramPop.querySelector('[data-dur-num]');
      if (num2 && Number(num2.value) !== v) num2.value = v;
      const note = paramPop.querySelector('[data-frame-note]');
      if (note) note.textContent = ndDurNote(v, n);
      paramPop.querySelectorAll('[data-dur-preset]').forEach(b =>
        b.classList.toggle('on', Math.abs(Number(b.dataset.durPreset) - v) < 0.001));
      /* live=false 用在数字框正在输入的场合：只改读数不重画 pill，
         否则 paintParams 换掉底部那颗按钮，用户的光标会被打断 */
      if (live !== false) {
        paintParams(liveNode(n));
        /* 跨 15s 时注会多出一行（超限提示），卡高变了就得重贴 pill，
           否则弹层底部会盖住 pill 或顶上出屏 */
        const anchor = dock.querySelector('.nd-nd[data-act="all"]');
        if (anchor && !paramPop.hidden) popFrameAll(anchor);
      }
      return v;
    };
    const sync = () => {
      const p = isVideo ? videoParamsOf(n) : imageParamsOf(n);
      paramPop.querySelectorAll('[data-aspect]').forEach(b => b.classList.toggle('on', b.dataset.aspect === p.aspect));
      if (isVideo) {
        paramPop.querySelectorAll('[data-mp]').forEach(b => b.classList.toggle('on', Math.abs(Number(b.dataset.mp) - p.mp) < 0.001));
        const val = paramPop.querySelector('[data-dur-val]');
        if (val) val.textContent = p.dur + 's';
        const sl = paramPop.querySelector('[data-dur]');
        if (sl && Number(sl.value) !== Number(p.dur)) sl.value = p.dur;
        const num = paramPop.querySelector('[data-dur-num]');
        if (num && Number(num.value) !== Number(p.dur)) num.value = p.dur;
        const note = paramPop.querySelector('[data-frame-note]');
        if (note) note.textContent = ndDurNote(p.dur, n);
        paramPop.querySelectorAll('[data-dur-preset]').forEach(b =>
          b.classList.toggle('on', Math.abs(Number(b.dataset.durPreset) - p.dur) < 0.001));
      } else {
        paramPop.querySelectorAll('[data-long]').forEach(b => b.classList.toggle('on', Math.abs(Number(b.dataset.long) - p.long) < 1));
        paramPop.querySelectorAll('[data-count]').forEach(b => b.classList.toggle('on', Number(b.dataset.count) === p.count));
      }
      paintParams(liveNode(n));
      /* paintParams 会重画 pill（元素被换掉），拿新的那颗再校位置，别停在旧坐标上 */
      const anchor = dock.querySelector('.nd-nd[data-act="all"]');
      if (anchor && !paramPop.hidden) popFrameAll(anchor);
    };
    paramPop.querySelectorAll('[data-aspect]').forEach(b => {
      b.onclick = e => {
        e.stopPropagation();
        if (isVideo) ndSetVideo(n, { aspect: b.dataset.aspect });
        else ndSetImage(n, { aspect: b.dataset.aspect });
        sync();
      };
    });
    paramPop.querySelectorAll('[data-mp]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); ndSetVideo(n, { mp: Number(b.dataset.mp) }); sync(); };
    });
    paramPop.querySelectorAll('[data-dur-preset]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); applyDur(Number(b.dataset.durPreset)); };
    });
    paramPop.querySelectorAll('[data-long]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); ndSetImage(n, { long: Number(b.dataset.long) }); sync(); };
    });
    paramPop.querySelectorAll('[data-count]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); ndSetImage(n, { count: Number(b.dataset.count) }); sync(); };
    });
    const sl = paramPop.querySelector('[data-dur]');
    if (sl) sl.addEventListener('input', () => { applyDur(sl.value); });
    /* 数字框：输入中途只跟着动滑块（不夹取、不写节点，免得输 "1" 想打 "15" 时被改成 1），
       回车 / 失焦才落值。blur 里再夹一次，是因为 type=number 也允许滚轮与粘贴越界值。 */
    const num = paramPop.querySelector('[data-dur-num]');
    if (num) {
      const commit = () => {
        const b3 = ndDurBounds();
        const raw = num.value === '' ? videoParamsOf(n).dur : num.value;
        num.value = Math.max(b3.lo, Math.min(b3.hi, Math.round(Number(raw) || b3.lo)));
        applyDur(num.value);
      };
      num.addEventListener('input', () => {
        const v = Number(num.value);
        if (Number.isFinite(v) && v > 0 && sl) sl.value = v;
      });
      num.addEventListener('change', commit);
      num.addEventListener('blur', commit);
      num.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); commit(); num.blur(); }
        e.stopPropagation();   // 别让画布的快捷键（Delete 删节点等）吃掉输入
      });
    }
  }

  /* 参数 pill 行：值变了才重建（换宿主 / 弹层里改完都走这里） */
  let lastParamSig = '';
  /* 工具节点的坞外壳：提示词框、参考条、上传/模板、生图档位、放大钮都不是给它的。
     每次同步都刷一遍（幂等）：坞是复用同一个 DOM，换回生成节点时按钮文字要还原。 */
  function paintToolChrome(n) {
    const tool = isToolNode(n);
    const wrap = dock.querySelector('.nd-prompt-wrap');
    const refbar = dock.querySelector('.nd-refbar');
    const upload = dock.querySelector('[data-nd="upload"]');
    const tpl = dock.querySelector('[data-nd="template"]');
    const size = dock.querySelector('[data-nd="size"]');
    const run = dock.querySelector('[data-nd="run"]');
    if (wrap) setHidden(wrap, tool);
    if (tool && refbar) setHidden(refbar, true);
    if (upload) setHidden(upload, tool);
    if (tpl) setHidden(tpl, tool);
    if (size) setHidden(size, tool);
    if (run) {
      /* 提示词草稿卡（type='prompt'）只是文本：上游 runCurrent() 对 text 直接 return，
         完整面板的 runBtn 也是 disabled。这里再摆一个点了没反应的「生成」，
         用户只能反复试了才知道没用 —— 跟完整面板对齐，草稿卡不给生成入口。 */
      const noGen = !!n && n.type === 'prompt';
      setHidden(run, noGen);
      const lab = run.querySelector('span');
      const text = tool ? '运行' : '生成';
      if (lab && lab.textContent !== text) lab.textContent = text;
      const tip = tool ? '重新运行这一步（参数改完本来就会自动跑，这里只用于强制重来）'
        : '生成（Ctrl+Enter）';
      if (run.title !== tip) run.title = tip;
    }
    if (dock.classList.contains('nd-is-tool') !== tool) dock.classList.toggle('nd-is-tool', tool);
    /* 大版是为「长提示词」准备的；工具节点没有提示词，停在大版只会挡住画布 */
    if (tool && ndState.large) setLarge(false);
    return tool;
  }

  /* --------------------------- 执行渠道（节点级） ---------------------------
     以前渠道只在「应用页 / 渠道页」上选，画布节点只能跟随全局。云端和本机
     混着用时（同一张图想打仙云宫、下一镜想用 5070Ti），节点上没有入口，只能
     去改全局默认再把别的节点带歪。这里补一颗 pill：写 node.channelId，
     空 = 跟随全局默认渠道（与后端 app_exec.channel_keys 同一口径）。
     渠道清单走 /api/exec-channels（渠道页那份），异步拉一次就缓存。 */
  const chState = { rows: null, ext: [], extChannels: [], vendors: null, defaultName: '', any: null,
    loading: false, failed: false, waiters: [] };

  /* ------------------- 新节点默认执行渠道 = 随机可用 -------------------
     用户 2026-11-28：画布上新建的节点默认走「随机可用」，全局默认那台离线时
     也能跑；老画布里没 channelId 字段的节点仍是「跟随全局」，用户手动改回的
     节点也不回填。基线 h3-canvas.js 的四个 addXxxNodeAt 不碰（R3），这里用
     #nodeLayer 的 childList 认「本次会话新建的卡片」：画布首次加载的那一批
     先从 state.nodes 全量记进 known，之后新出现的 id 才写 any。
     seed 走 state.nodes 而非 addedNodes——空画布首个新节点来之前就先记基线，
     否则第一个新节点会被当成「老节点」漏掉。 */
  const chKnown = new Set();
  let chSeeded = false;
  /* 策略的真源在设置弹窗「常规」栏（2026-11-28 用户口径：随机 / 指定全局配）。
     这里按同一把 key 直接读 localStorage，弹窗没打开也能生效；值坏了一律退回
     随机可用，不让一条坏配置把画布上所有新节点钉死。 */
  const NCP_KEY = 'libtvs.canvasNewNodeChannel.v1';
  function readNewChannelPolicy() {
    try {
      const raw = window.localStorage && window.localStorage.getItem(NCP_KEY);
      if (!raw) return { mode: 'random', channel: '' };
      const v = JSON.parse(raw);
      return {
        mode: v && v.mode === 'fixed' ? 'fixed' : 'random',
        channel: v && typeof v.channel === 'string' ? v.channel : ''
      };
    } catch (e) {
      return { mode: 'random', channel: '' };
    }
  }
  function seedChannelKnown() {
    if (chSeeded) return;
    (((st() || {}).nodes) || []).forEach(n => { if (n && n.id) chKnown.add(n.id); });
    chSeeded = true;
  }
  function defaultChannelOnNew(n) {
    if (!n || !n.id || ('channelId' in n)) return false;
    const pol = readNewChannelPolicy();
    n.channelId = (pol.mode === 'fixed' && pol.channel) ? pol.channel : 'any';
    return true;
  }
  function watchNewNodes() {
    const layer = document.getElementById('nodeLayer');
    if (!layer || typeof MutationObserver === 'undefined') return;
    const apply = added => Array.from(added || []).forEach(el => {
      const id = el && el.dataset && el.dataset.id;
      if (!id) return;
      if (!chSeeded) seedChannelKnown();
      if (chKnown.has(id)) return;
      chKnown.add(id);
      const node = ((((st() || {}).nodes) || []).find(x => x.id === id));
      if (node && defaultChannelOnNew(node)) {
        try { if (window.__h3) window.__h3.scheduleSave(); } catch (e) { }
      }
    });
    new MutationObserver(muts => muts.forEach(m => {
      if (m.addedNodes && m.addedNodes.length) apply(m.addedNodes);
    })).observe(layer, { childList: true });
  }

  /* 拉渠道名单。waiters 是「等名单回来再重画」的回调队列 —— 弹层首帧点开时
     名单往往还没到（异步），早先只重画参数条 pill，已经打开的那份弹层就永远
     空着，界面上等于「执行渠道」下面只有「跟随全局」一项，看着像没有渠道。
     2026-11-28 起同时拉「模型接入」的厂商（/api/model-providers）：A2A Fans
     这类厂商是 providers.json 里的连接，不在 exec-channels 的 external 投影里
     （那份是旧 external_api 的），用户新接的厂商两边都可能在，按 base 去重。 */
  function vendorRows(d) {
    const provs = (d && d.providers) || [];
    const models = (d && d.models) || [];
    return provs.filter(p => p && p.enabled !== false).map(p => {
      const pid = String(p.id || '');
      const own = models.filter(m => m && String(m.provider || '') === pid && m.enabled !== false)
        .map(m => ({ id: m.id, label: m.label || m.id,
          capability: m.capability || (Array.isArray(m.kinds) ? m.kinds[0] : '') || '' }));
      return { id: 'pv:' + pid, provider: pid, name: String(p.label || pid),
        base: String(p.base || ''), configured: !!p.has_key,
        models: own, model_count: own.length };
    });
  }
  function mergeVendors() {
    const ext = chState.extChannels || [];
    const vp = chState.vendors || [];
    /* 同一家可能既在旧 external_api 投影里、又在模型接入里：按 base 认人，
       都认不出 base 时按名字。留下的那行优先用模型接入的（模型清单更全）。 */
    const key = x => (x.base || '').replace(/\/+$/, '').toLowerCase() || ('name:' + x.name);
    const taken = new Set(vp.map(key));
    chState.ext = vp.concat(ext.filter(x => !taken.has(key(x))));
  }

  function channelRefresh() {
    if (chState.loading) return;
    chState.loading = true;
    const json = (url) => fetch(url, { headers: { 'Accept': 'application/json' } })
      .then(r => r.json());
    Promise.all([
      json('/api/exec-channels?probe=1')
        .then(d => {
          const all = ((d && d.channels) || []).filter(c => c && c.enabled !== false);
          /* 外部 API 厂商（protocol='external'）不是 ComfyUI 执行端，单独存一份：
             弹层要把它当「厂商」列出来，但绝不能混进渠道排序与「随机可用」的口径。 */
          chState.rows = all.filter(c => c.protocol === 'comfyui');
          chState.extChannels = all.filter(c => c.protocol === 'external');
          chState.defaultName = String((d && d.default_name) || '');
          /* 「随机可用」的全池汇总：同一次探测里算好（后端 listing 一并返回），
             这里只负责显示「现在能不能用、会落到哪台」。 */
          chState.any = (d && d.any) || null;
          chState.failed = false;
        })
        .catch(() => {
          chState.rows = []; chState.extChannels = []; chState.any = null;
          chState.failed = true;
        }),
      /* 模型接入挂了不该把渠道一起拖下水：那一半失败就当没有厂商。 */
      json('/api/model-providers').then(d => { chState.vendors = vendorRows(d); })
        .catch(() => { /* 保留上一次的结果 */ })
    ]).then(() => {
      mergeVendors();
      chState.loading = false;
      /* 名单回来了重画一次参数条：首帧可能只写着裸 id（或「跟随」） */
      const s = st();
      const n = s && (s.nodes || []).find(x => x.id === ndState.host);
      if (n) paintParams(n);
      chState.waiters.splice(0).forEach(fn => {
        try { fn(); } catch (err) { /* 重画失败不影响主流程 */ }
      });
    });
  }

  function channelRows() {
    if (!chState.rows && !chState.loading) channelRefresh();
    return chState.rows || [];
  }


  /* 「随机可用」这一档此刻的状态：后端把全池合一份 `any`（online/idle/queue/pick）。
     它不属于任何渠道，所以不能拿渠道的 health 去显示；没有探测结果时返回空串，
     界面上就是「不知道」，而不是编一句「可用」。 */
  /* 「会落到哪台」由后端算好（pick 优先给渠道名，端点没挂渠道才给地址），
     这里不自己反查——反查要 key，而后端给的是给人看的名字。 */
  function anyText() {
    const h = chState.any;
    if (!h) return '';
    if (!h.online) return '当前没有在线执行端';
    const busy = (Number(h.queue) || 0) + (Number(h.local) || 0);
    const tag = (Number(h.nodes) || 0) > 1
      ? '（在线 ' + h.online_nodes + '/' + h.nodes + '）' : '';
    return busy
      ? '都在排队 · 共 ' + busy + ' 条' + tag
      : '当前 ' + (h.pick || '最闲那台') + ' 闲置' + tag;
  }

  /* 「随机可用」命中的在线节点清单：把「会在这几台里挑」摆出来。
     摘前三个名字，再多折成「等 N 台」，别把十几台全塞一行把弹层撑破。 */
  function anyNodesText() {
    const h = chState.any;
    const avail = (h && Array.isArray(h.available)) ? h.available : [];
    const names = avail.map(r => r && r.name).filter(Boolean);
    if (!names.length) return '';
    return '会在这 ' + names.length + ' 台里挑：' + names.slice(0, 3).join('、')
      + (names.length > 3 ? ' 等' : '');
  }

  /* 外部 API 厂商（2026-11-28 用户：「还有刚刚新增的 a2a 厂商呢」）。
     A2A Fans 这类厂商在 /api/exec-channels 里是 protocol='external' 的行：没有
     ComfyUI 节点，执行走 tasks_external，所以它**不是**「把 ComfyUI 任务发给哪台
     机器」的选项。但它确实是「渠道厂商」，用户接完就该在这份清单里看见自己刚接的
     那家；节点用的正是这一家的模型时（n.customModel.id 落在那家的 models 里），
     执行厂商由模型决定，pill 更不能还写着「本机 ComfyUI」。 */
  function extRows() {
    channelRows();
    return chState.ext || [];
  }
  function extVendorOf(n) {
    const cm = n && n.customModel;
    const mid = String((cm && (cm.id || cm.label)) || '');
    if (!mid) return null;
    return extRows().find(c => (c.models || []).some(m => m && m.id === mid)) || null;
  }
  const CAP_NAME = { image: '图片', video: '视频', audio: '音频', text: '文本' };

  /* 第一级决策：执行厂商只有两类 —— ComfyUI（本机/云端执行端，跑画布模板）
     与外部 API（走 tasks_provider，模型自带厂商）。
     老画布没有 vendor 字段：用着外部模型就按外部算，其余一律 ComfyUI
     （2026-11-28 用户：「执行厂商：comfyui 或 外部 API」）。 */
  function vendorOf(n) {
    const v = String((n && n.vendor) || '');
    if (v === 'external' || v === 'comfyui') return v;
    return extVendorOf(n) ? 'external' : 'comfyui';
  }

  function channelLabel(n) {
    const ext = extVendorOf(n);
    if (ext) return ext.name;
    /* 厂商已经切到外部 API、但还没挑模型：如实写「外部 API」，别回落到渠道名——
       渠道 id 在这条链上不生效，写着「本机 ComfyUI」等于骗人。 */
    if (vendorOf(n) === 'external') return '外部 API';
    const cid = String((n && n.channelId) || '');
    if (!cid) return '跟随';
    if (cid === 'any') return '随机可用';
    const hit = channelRows().find(c => c.id === cid);
    if (!hit) return cid;
    /* 节点全被停用的渠道，后端 expand() 会回落本机——任务照样能跑，但跑的不是
       这个渠道。名字后面必须挂出来，否则「选了仙云宫、实际在本机」看不出来。 */
    const live = Array.isArray(hit.live_nodes) ? hit.live_nodes.length : -1;
    return hit.name + (live === 0 ? '（已停用）' : '');
  }

  function channelPill(n) {
    /* 画 pill 时就预拉名单。别指望 channelLabel() 顺带触发：节点没钉渠道时它
       直接返回「跟随」，压根不查表——结果页面加载后一次都没拉过，
       第一次点开弹层才发请求，正好撞在「名单还没回来」上，弹层是空的。 */
    channelRows();
    const ext = extVendorOf(n);
    if (ext) {
      /* 外部模型：执行厂商是模型自己带的，渠道 id 在这条链上根本没用。pill 照实
         写那一家的名字（以前这里固定显示节点 channelId，外部模型的节点会一直挂着
         「本机 ComfyUI」，看着像要跑本地）。 */
      const ml = String((n.customModel && (n.customModel.label || n.customModel.id)) || '');
      return '<span class="nd-nd nd-channel on" data-act="channel" title="' + esc(
        '执行厂商：' + ext.name + ' —— 这个节点用的是外部 API 模型「' + ml
        + '」，厂商由模型决定，不是画的渠道；点开可看这一家的地址与模型')
        + '">⇄ ' + esc(ext.name) + '</span>';
    }
    const cid = String((n && n.channelId) || '');
    const name = channelLabel(n);
    /* 厂商=外部 API 还没选模型：pill 得写成「外部 API」，不然会挂在渠道 id 上 */
    if (vendorOf(n) === 'external') {
      return '<span class="nd-nd nd-channel warn" data-act="channel" title="' + esc(
        '执行厂商：外部 API —— 还没选模型。点开挑一家的模型；换回 ComfyUI 也在同一个弹层里')
        + '">⇄ ' + esc(name) + '</span>';
    }
    const dead = /（已停用）$/.test(name);
    const anyMode = cid === 'any';
    const title = anyMode
      ? '执行渠道：随机可用 —— 池里哪台闲就用哪台'
        + (anyText() ? '（' + anyText() + '）' : '')
      : cid
        ? (dead
          ? '执行渠道：' + name.replace('（已停用）', '')
            + ' 的节点已全部停用，任务会回落到本机——去渠道页启用节点，或改回跟随全局'
          : '执行渠道：钉在「' + name + '」（点开可改回跟随全局）')
        : '执行渠道：跟随全局默认渠道'
          + (chState.defaultName ? '（' + chState.defaultName + '）' : '') + '，点开可指定';
    return '<span class="nd-nd nd-channel' + (cid ? ' on' : '') + (dead ? ' warn' : '')
      + '" data-act="channel" title="' + esc(title) + '">⇄ ' + esc(name) + '</span>';
  }

  function openChannelPop(anchorEl, n) {
    const cur = String(n.channelId || '');
    /* 渠道与模型是同一件事的两面：选外部厂商就等于「用这一家的模型」，选 ComfyUI
       渠道就等于「换回本地模板并钉这台」。这一层判定决定右栏摆什么、底部那颗按钮
       点下去做什么（2026-11-28 用户：「执行渠道和模型要有联动」）。 */
    const nodeKind = n.type === 'minimax' ? 'video' : (n.type === 'voice' ? 'audio' : 'image');
    const kindWord = CAP_NAME[nodeKind] || '';
    /* 产物兼容判定复用模型菜单那一份（视频节点不能选图片模型），不在这里另写一套 */
    const fitsNode = (m) => {
      try { return (window.__cmm && window.__cmm.fits) ? !!window.__cmm.fits(m, nodeKind) : true; }
      catch (err) { return true; }
    };
    /* 从渠道挑模型 / 换回本地模板都走模型菜单那个唯一写入口（customModel、
       workflow、customParams 的连带规则只在 pickModel 里有一份）。 */
    const applyModel = (mid, vendorName) => {
      const target = liveNode(n);
      if (!window.__cmm || !window.__cmm.pick) { toast('模型菜单还没就绪，稍后再试', true); return; }
      window.__cmm.pick(mid, target);
      scheduleSaveSafe();
      paintParams(target);
      closeParamPop();
      if (vendorName) toast('执行厂商：外部 API · ' + vendorName + ' —— 模型自带厂商');
    };
    const switchBack = (ent) => {
      /* 换回本地模板 = 清 customModel，再钉渠道。pick('') 会重绘参数条与 pill，
         这里随后补 channelId 并再存一次，避免「模板回来了、渠道还是上一条」。 */
      const target = liveNode(n);
      if (window.__cmm && window.__cmm.pick) window.__cmm.pick('', target);
      target.vendor = 'comfyui';
      if (ent && ent.id) target.channelId = ent.id; else delete target.channelId;
      scheduleSaveSafe();
      paintParams(target);
      closeParamPop();
      toast('已换回本地模板 · 执行厂商：ComfyUI · '
        + (ent && ent.id ? ent.name : '跟随全局默认'));
    };
    /* health 是后端探活结果：online 是否连得上、idle 是否队列空。
       形状见 channels._health_of；没带 probe 时为 undefined，按「不知道」处理。 */
    const stateOf = (c) => {
      const h = c && c.health;
      if (!h) return { rank: 2, txt: '', cls: '', ok: null };
      if (!h.online) {
        return { rank: 3, txt: h.nodes ? '离线' : '无可用节点', cls: 'st-off', ok: false };
      }
      const busy = (Number(h.queue) || 0) + (Number(h.local) || 0);
      if (!busy) return { rank: 0, txt: '闲置', cls: 'st-idle', ok: true };
      return { rank: 1, txt: '排队 ' + busy, cls: 'st-busy', ok: true };
    };
    /* 「能不能用」要写成话，不只是个色点：用户问的就是这个。
       排队的机器算「可用」（会等，但跑得成），离线的才算不可用。 */
    const statusText = (st) => {
      if (!st || st.ok === null || !st.txt) return '';
      return (st.ok ? '可用 · ' : '不可用 · ') + st.txt;
    };
    /* 左栏 = 渠道厂商（外加「跟随全局 / 随机可用」两档），右栏 = 选中那一家下面的
       机器范围（2026-11-28 用户：「左侧还是做成相当于渠道厂商，选择后右边的范围变小」）。
       原来是一条长列表，选谁都得上下翻，而且「这一家有几台机器、哪台在线」没地方看。
       点左栏只切右栏，不落盘；右栏底部那颗按钮才写 node.channelId —— 换执行端是
       整条链路的事，不该点错一下就改掉。 */
    /* 这个节点当前的模型若来自外部 API 厂商，执行厂商就已经定死了（由模型决定），
       弹层里所有 ComfyUI 项都只能看不能钉 —— 否则点完 pill 还是写着厂商名，
       用户会以为没生效。
       注意：厂商清单是异步拉的，`mine` 不能在开放时算一次就存着 —— 首帧拉不到
       就等于「这个节点没有外部厂商」，之后名单回来了也不会纠正。所以每次 draw
       都重算（2026-11-28 实测踩过：弹层里已经有 A2A Fans，右栏却说「不是这一家」）。 */
    let mine = null;
    let mineLabel = '';
    const syncMine = () => {
      mine = extVendorOf(n);
      mineLabel = mine
        ? String((n.customModel && (n.customModel.label || n.customModel.id)) || '') : '';
    };
    syncMine();
    /* 外部模型的节点一打开就停在那一家的详情上：这时候「跟随全局 / 随机可用」都不是答案。
       用户手动点过左栏之后就不再自动跳。 */
    /* 第一级＝执行厂商（ComfyUI / 外部 API），第二级才是 ComfyUI 下的
       「跟随全局 / 随机可用 / 指定渠道」，或外部 API 下的「哪一家」。
       打开时停在节点现在用的那一类上；用户自己点过就不再自动跳。 */
    let vendorTab = vendorOf(n);
    let picked = false;
    let selId = (mine && mine.id) || cur;
    let placed = false;
    const machineRow = (name, sub) => '<div class="ndch-m"><b>' + esc(name) + '</b>'
      /* 名字和地址是同一串时（有些渠道的节点 label 就是 host）不重复写一遍 */
      + (sub && sub !== name ? '<span>' + esc(sub) + '</span>' : '') + '</div>';
    /* ComfyUI 端点的配置本体：连的哪个地址、并发几条、要不要 Token。
       用户点开「本机 ComfyUI / 仙云宫-1」问的就是这个 —— 以前只写渠道名和台数，
       云端那台到底连的哪个域名只能靠猜（2026-11-28 用户：「明确 comfyui 配置」）。 */
    const epText = (it) => {
      const bits = [];
      const url = String(it.url || '');
      if (url) bits.push(url);
      const cc = Number(it.concurrency) || 0;
      if (cc > 0) bits.push('并发 ' + cc);
      if (it.has_token === true) bits.push('需 Token');
      else if (it.has_token === false) bits.push('免 Token');
      return bits.join(' · ');
    };
    const endpointRow = (it) => {
      const url = String(it.url || '');
      /* label 本身就是 host（本机端点几乎都是这样）时不再写一遍名字：
         上一行是截断的 `bs6wz8…c…`、下一行是完整地址，等于同一件事写两遍。 */
      const host = url.replace(/^https?:\/\//, '').replace(/\/+$/, '');
      const label = String(it.label || '');
      const name = it.name || (label && label !== host ? label : '');
      const ep = epText(it);
      return '<div class="ndch-m">' + (name ? '<b>' + esc(name) + '</b>' : '')
        + (ep ? '<i class="ndch-ep">' + esc(ep) + '</i>' : '') + '</div>';
    };
    const machinesHtml = (list) => (list && list.length)
      ? list.map(endpointRow).join('')
      : '<div class="ndch-m"><b>没有可用节点</b></div>';

    /* 两档特殊项 + 真渠道，统一成 {id, kind, name, dot, short, st, row}：
       右栏只按 kind 决定「详情从哪儿取」，不用写两套渲染。
       外部厂商属于另一个「执行厂商」，不混进这份 ComfyUI 清单。 */
    const entriesOf = () => {
      const rows = channelRows();
      const defRow = rows.find(c => c.is_default) || null;
      const defSt = defRow ? stateOf(defRow) : null;
      const anySt = stateOf({ health: chState.any });
      const busy = chState.any
        ? (Number(chState.any.queue) || 0) + (Number(chState.any.local) || 0) : 0;
      const out = [
        { id: '', kind: 'follow', name: '跟随全局', dot: (defSt && defSt.cls) || '',
          short: chState.defaultName || '全局默认', st: defSt, row: defRow },
        { id: 'any', kind: 'any', name: '随机可用', dot: anySt.cls,
          short: chState.any
            ? (chState.any.online ? (busy ? '排队 ' + busy : '闲置') : '离线') : '',
          st: anySt, row: null }
      ];
      /* 闲置的排前面：点开就是为了挑一台不排队的，让它在第一屏。
         同档按队列短的在前，离线沉底（仍可选——云实例可能刚在启动）。 */
      rows.slice().sort((a, b) => {
        const ra = stateOf(a), rb = stateOf(b);
        if (ra.rank !== rb.rank) return ra.rank - rb.rank;
        return ((a.health && a.health.queue) || 0) - ((b.health && b.health.queue) || 0);
      }).forEach(c => {
        const st = stateOf(c);
        const cnt = Number(c.node_count) || 0;
        /* 全失效的渠道仍可点开看原因，但「用」按钮置灰：后端 expand() 会回落本机，
           选中后任务静默跑在另一台机器上，界面上没有任何迹象。 */
        const dead = Array.isArray(c.live_nodes) && c.live_nodes.length === 0;
        out.push({ id: c.id, kind: 'ch', name: c.name, dot: st.cls, st, row: c, dead,
          short: dead ? '已停用' : (cnt ? cnt + ' 台' : '') });
      });
      return out;
    };

    /* 外部 API 厂商：没有 ComfyUI 节点，所以没有色点与台数，只有「几个模型」。
       用户自己接的那家（A2A Fans）就在这儿，不再从清单里消失。
       okModels 是「与这个节点产物兼容的模型」—— 视频节点上看图片厂商，
       一行都点不了，得说清是没有视频模型，而不是「按钮坏了」。 */
    const extEntries = () => extRows().map(c => {
      const isMine = !!(mine && mine.id === c.id);
      const cnt = Number(c.model_count) || (c.models || []).length;
      const okModels = (c.models || []).filter(fitsNode);
      return { id: c.id, kind: 'ext', name: c.name, dot: '', st: null, row: c, mine: isMine,
        okModels, firstModel: okModels[0] || null,
        short: !c.configured ? '缺密钥' : (isMine ? '当前' : (cnt ? cnt + ' 个模型' : '')) };
    });

    const catHtml = (e) => '<button class="ndch-cat' + (e.id === selId ? ' on' : '')
      + (e.dead ? ' dead' : '') + (e.kind === 'ext' ? ' ext' : '')
      + '" data-ch="' + esc(e.id) + '">'
      + (e.dot ? '<i class="ndpp-dot ' + e.dot + '"></i>' : '')
      + '<b>' + esc(e.name) + '</b>'
      + (e.short ? '<em>' + esc(e.short) + '</em>' : '') + '</button>';

    const detailHtml = (e) => {
      if (!e) return '';
      /* 「正在使用」只对 ComfyUI 这条链成立：节点用着外部模型时，channelId 根本
         没参与执行，此时把某一档写成「正在使用」是假话，按钮也就点不动了。 */
      const on = e.id === cur && vendorOf(n) === 'comfyui';
      const stTxt = statusText(e.st);
      let stLine = '';
      let sub = '';
      let machines = '';
      let meta = '';
      let note = '';
      let noteWarn = false;
      if (e.kind === 'follow') {
        stLine = e.row
          ? '跟随渠道页的全局默认：' + e.row.name + (stTxt ? ' · ' + stTxt : '')
          : '还没有设全局默认渠道，任务会落到本机';
        if (e.row) {
          const live = e.row.live_nodes || [];
          sub = '全局默认这一家下面有 ' + live.length + ' 台';
          machines = machinesHtml(live);
          const h = e.row.health || {};
          meta = (Number(e.row.node_count) || 0) + ' 台 · 在线 '
            + (Number(h.online_nodes) || 0) + '/' + (Number(h.nodes) || 0)
            + (Number(h.queue) ? ' · 队列 ' + h.queue : '');
        }
        note = '跟随全局会跟着渠道页的默认渠道变。想让这个节点固定在某一家，'
          + '在左边点它，再点下面那颗按钮。';
      } else if (e.kind === 'any') {
        stLine = anyText() || '还没有探测结果';
        const avail = (chState.any && chState.any.available) || [];
        sub = '会在这 ' + avail.length + ' 台里挑（按负载升序）';
        machines = machinesHtml(avail);
        const h = chState.any || {};
        meta = '池里 ' + (Number(h.nodes) || 0) + ' 台 · 在线 '
          + (Number(h.online_nodes) || 0)
          + (Number(h.queue) ? ' · 队列 ' + h.queue : '');
        note = '不钉渠道：哪台闲就用哪台，有一台在线就能跑。';
      } else if (e.kind === 'ext') {
        /* 外部 API 厂商：右栏列的是「这一家登记了哪些模型」，不是机器。
           一行就是一个可点的选择——选渠道和选模型在这里合成一步，
           点完这个节点就改用它，pill 上的渠道名也跟着变成这一家。 */
        const c = e.row;
        const models = Array.isArray(c.models) ? c.models : [];
        const cnt = Number(c.model_count) || models.length;
        stLine = (c.configured ? '已配置' : '还没配 Key（提交会失败）')
          + ' · 登记 ' + cnt + ' 个模型';
        sub = e.okModels.length
          ? '点一行就换成这一家的模型（共 ' + e.okModels.length + ' 个能用于' + kindWord + '）'
          : '这一家没有能用于' + kindWord + '的模型';
        machines = models.length
          ? models.map(m => {
            const ok = fitsNode(m);
            const on = !!(mine && n.customModel && String(n.customModel.id) === String(m.id));
            return '<button class="ndch-m ndch-mp' + (on ? ' on' : '') + '"'
              + (ok ? ' data-extmodel="' + esc(m.id) + '"' : ' disabled')
              + ' title="' + esc(on ? '这个节点正在用它'
                : ok ? '换成「' + (m.label || m.id) + '」' : '不是' + kindWord + '模型，这个节点用不了')
              + '"><b>' + esc(m.label || m.id) + '</b>'
              + '<span>' + esc(on ? '使用中'
                : ok ? (CAP_NAME[m.capability] || '') : '不适用') + '</span></button>';
          }).join('')
          : '<div class="ndch-m"><b>还没有登记模型</b><span>去「模型接入」拉目录</span></div>';
        meta = c.base ? '地址 ' + c.base : '';
        note = e.mine
          ? '这个节点的模型「' + mineLabel + '」就在这一家：点上面别的模型可以换成同一家的另一个。'
            + '执行厂商：外部 API —— 外部模型自带厂商，不经过 ComfyUI 机器。'
          : '点上面任一模型，执行厂商会切到「外部 API」，这个节点随即改用它 —— '
            + '外部模型自带厂商，不经过 ComfyUI 机器，也不用再把渠道钉在哪儿。';
        if (!c.configured) noteWarn = true;
      } else {
        stLine = stTxt || '还没有探测结果';
        const live = e.row.live_nodes || [];
        sub = '这一家下面有 ' + live.length + ' 台';
        machines = machinesHtml(live);
        const h = e.row.health || {};
        meta = (Number(e.row.node_count) || 0) + ' 台 · 在线 '
          + (Number(h.online_nodes) || 0) + '/' + (Number(h.nodes) || 0)
          + (Number(h.queue) ? ' · 队列 ' + h.queue : '');
        if (e.dead) {
          note = '节点全部停用：后端会回落本机，任务实际不在这一家跑。'
            + '先去渠道页启用节点。';
          noteWarn = true;
        } else if (e.row.stale) {
          note = '有节点已停用，调度会跳过它们。';
          noteWarn = true;
        }
      }
      /* 节点用的是外部模型时，ComfyUI 这几档改不了这一单的去向（外部链路按模型
         找厂商），但用户可能就是要回本地：那颗按钮不能是死的，改成
         「换回本地模板并用这家」——点了就清模型 + 钉渠道，一步到位。 */
      const backToLocal = !!(mine && e.kind !== 'ext');
      if (mine && e.kind !== 'ext') {
        note = '这个节点用的是外部 API 模型「' + mineLabel + '」，生成由模型决定落到「'
          + mine.name + '」。点下面这颗按钮会换回画布默认模板，执行'
          + (e.kind === 'follow' ? '回到全局默认渠道。' : '落到「' + e.name + '」。');
        noteWarn = true;
      }
      // 执行厂商的顺序：先定 ComfyUI / 外部 API，再定具体策略。
      if (e.kind !== 'ext') {
        note = (note ? note + ' ' : '')
          + '定下这一档后，参数条上的模型菜单就只列 ComfyUI 能跑的画布模板。';
      }
      let label;
      let disabled = false;
      if (e.kind === 'ext') {
        if (e.mine) { label = '当前模型就在这一家'; disabled = true; }
        else if (e.firstModel) label = '用这家的「' + (e.firstModel.label || e.firstModel.id) + '」';
        else { label = '这一家没有' + kindWord + '模型'; disabled = true; }
      } else if (on) {
        label = '正在使用'; disabled = true;
      } else if (e.dead) {
        label = '节点全停用，用不了'; disabled = true;
      } else if (backToLocal) {
        label = e.kind === 'follow' ? '换回本地模板并跟随全局'
          : e.kind === 'any' ? '换回本地模板并改为随机可用'
            : '换回本地模板并用「' + e.name + '」';
      } else {
        label = e.kind === 'follow' ? '用「跟随全局」'
          : e.kind === 'any' ? '用「随机可用」' : '用「' + e.name + '」';
      }
      const badge = e.kind === 'ext'
        ? '<span class="ndch-badge ext">' + (e.mine ? '当前模型' : '外部 API') + '</span>'
        : (e.row && e.row.is_default ? '<span class="ndch-badge">全局默认</span>' : '');
      return '<div class="ndch-head"><b>' + esc(e.name) + '</b>' + badge + '</div>'
        + '<div class="ndch-st">' + esc(stLine) + '</div>'
        + (sub ? '<div class="ndch-sub">' + esc(sub) + '</div>' : '')
        + '<div class="ndch-machines">' + machines + '</div>'
        + (meta ? '<div class="ndch-meta">' + esc(meta) + '</div>' : '')
        + (note ? '<div class="ndch-note' + (noteWarn ? ' warn' : '') + '">'
          + esc(note) + '</div>' : '')
        + '<div class="ndch-foot"><button class="ndch-use" data-use="' + esc(e.id) + '"'
        + (disabled ? ' disabled' : '') + '>' + esc(label) + '</button></div>';
    };

    /* 空 = 删除字段：跟随全局靠「没有这个键」表达，写空串会让老画布多一个
       无意义字段（读的时候两者等价，但存盘要保持干净）。 */
    const commit = (id) => {
      /* 外部厂商不是执行端，写进 channelId 只会让下次换回本地模板时莫名钉在一家
         外部 API 上；外部模型的节点更不该被这一下改掉。 */
      if (id && extRows().some(c => c.id === id)) return;
      if (mine) return;
      /* 这一下同时把「执行厂商」钉成 ComfyUI：用户是在 ComfyUI 这一栏里选的渠道，
         节点原本若不是（理论上不会，外部模型会被上面的 mine 挡住），也一并纠正。 */
      n.vendor = 'comfyui';
      if (id) n.channelId = id; else delete n.channelId;
      scheduleSaveSafe();
      paintParams(liveNode(n));
      closeParamPop();
      const hit = channelRows().find(c => c.id === id);
      toast(id
        ? '执行厂商：ComfyUI · ' + (id === 'any' ? '随机可用' : ((hit && hit.name) || id))
        : '执行厂商：ComfyUI · 跟随全局默认');
    };

    const draw = () => {
      paramPop.dataset.act = 'channel';
      syncMine();
      /* 节点用着某家的模型时，首帧就停在「外部 API」那一栏（名单异步回来也能纠正）。 */
      if (!picked && mine) { vendorTab = 'external'; selId = mine.id; }
      const vendorRows = extEntries();
      const entries = vendorTab === 'comfyui' ? entriesOf() : vendorRows;
      if (vendorTab === 'comfyui') {
        /* ComfyUI 这一栏里，'' = 跟随全局，是合法选中项，不能因为找不到就清成别的 */
        if (!entries.some(x => x.id === selId)) selId = '';
      } else if (!entries.some(x => x.id === selId)) {
        selId = entries.length ? entries[0].id : '';
      }
      const sel = entries.find(x => x.id === selId) || entries[0];
      const rows = channelRows();
      /* 一项都没有时要说清是「还在读」还是「读失败/真没有」——
         只留一个「跟随全局」会让人以为渠道列表坏了。 */
      let tail = '';
      if (!rows.length) {
        tail = chState.failed
          ? '<button class="ndch-cat" data-retry="1"><b>渠道列表读取失败</b><em>重试</em></button>'
          : (chState.loading
            ? '<button class="ndch-cat" disabled><b>正在读取渠道…</b></button>'
            : '<button class="ndch-cat" disabled><b>没有可用的 ComfyUI 渠道</b>'
              + '<em>去「渠道」页建</em></button>');
      }
      /* 左栏按厂商分流：ComfyUI 是「两档策略 + 执行端」，外部 API 是「哪一家」。
         两栏不是并列的清单，是同一棵树的两层 —— 混在一列里就是上一版的问题：
         「跟随全局」和「A2A Fans」看着像同级，其实一个是渠道策略、一个是厂商。 */
      const cats = vendorTab === 'comfyui'
        ? '<div class="ndch-lab">执行渠道<span class="ndpp-hint">实时探测</span></div>'
          + entries.filter(x => x.kind !== 'ch').map(catHtml).join('')
          + (rows.length ? '<div class="ndch-lab">ComfyUI 执行端</div>' : '')
          + entries.filter(x => x.kind === 'ch').map(catHtml).join('')
          + tail
        : '<div class="ndch-lab">外部 API 厂商<span class="ndpp-hint">'
          + (vendorRows.length ? vendorRows.length + ' 家' : '') + '</span></div>'
          + (vendorRows.length ? vendorRows.map(catHtml).join('')
            : '<button class="ndch-cat" disabled><b>还没有接入外部 API</b>'
              + '<em>去「模型接入」</em></button>');
      paramPop.innerHTML = '<div class="ndch">'
        + '<div class="ndch-vendor"><span>执行厂商</span>'
        + '<button data-vendor="comfyui"' + (vendorTab === 'comfyui' ? ' class="on"' : '')
        + '><b>ComfyUI</b><em>本机 / 云端执行端，跑画布模板</em></button>'
        + '<button data-vendor="external"' + (vendorTab === 'external' ? ' class="on"' : '')
        + '><b>外部 API</b><em>模型自带厂商，不经 ComfyUI</em></button>'
        + '</div>'
        + '<div class="ndch-main">'
        + '<div class="ndch-cats">' + cats + '</div>'
        + '<div class="ndch-detail">' + detailHtml(sel) + '</div>'
        + '</div>'
        + '</div>';
      if (!placed) { popFrame(anchorEl); placed = true; }
      else {
        /* 换一家时右栏高度会变，弹层可能顶出视口底：只夹 top，不重新居中，
           免得每次都跳一下。 */
        const h = paramPop.offsetHeight;
        const top = parseFloat(paramPop.style.top) || 0;
        if (top + h > innerHeight - 8) {
          paramPop.style.top = Math.max(8, innerHeight - h - 8) + 'px';
        }
      }
      /* 厂商切换只换栏，不落盘：真正的写入在右栏那颗按钮 / 模型行上。
         切到 ComfyUI 时把选中项放回节点现在钉的渠道（'' 就是跟随全局）。 */
      paramPop.querySelectorAll('[data-vendor]').forEach(b => {
        b.onclick = e => {
          e.stopPropagation();
          const v = b.dataset.vendor;
          if (v === vendorTab) return;
          vendorTab = v;
          picked = true;
          if (v === 'comfyui') {
            selId = cur;
          } else {
            const list = extEntries();
            selId = (mine && list.some(x => x.id === mine.id)) ? mine.id
              : (list.length ? list[0].id : '');
          }
          draw();
        };
      });
      paramPop.querySelectorAll('.ndch-cat[data-ch]').forEach(b => {
        b.onclick = e => {
          e.stopPropagation();
          const id = b.dataset.ch || '';
          if (id === selId) return;      /* 再点一次不重画，省一次闪 */
          picked = true;                 /* 用户自己挑了，之后不再自动跳到外部厂商 */
          selId = id;
          draw();
        };
        /* 双击 = 直接确认（挑惯了的人不用再点一次按钮）；已停用的不给过。
           节点用着外部模型时双击 ComfyUI 渠道 = 换回本地模板并钉这条渠道；
           双击外部厂商 = 用这一家的第一个兼容模型。 */
        b.ondblclick = e => {
          e.stopPropagation();
          const ent = entries.find(x => x.id === (b.dataset.ch || ''));
          if (!ent || ent.dead) return;
          if (ent.kind === 'ext') {
            if (ent.firstModel) applyModel(ent.firstModel.id, ent.name);
            return;
          }
          if (mine) switchBack(ent);
          else commit(ent.id);
        };
      });
      /* 外部厂商的模型行：点一行 = 换模型（渠道与模型在这一下里同时对齐） */
      paramPop.querySelectorAll('[data-extmodel]').forEach(b => {
        if (b.disabled) return;
        b.onclick = e => {
          e.stopPropagation();
          const ent = entries.find(x => x.kind === 'ext' && x.id === selId);
          applyModel(b.dataset.extmodel, ent ? ent.name : '');
        };
      });
      const use = paramPop.querySelector('[data-use]');
      if (use) use.onclick = e => {
        e.stopPropagation();
        const ent = entries.find(x => x.id === selId);
        if (!ent) return;
        if (ent.kind === 'ext') {
          if (ent.firstModel) applyModel(ent.firstModel.id, ent.name);
          return;
        }
        if (mine) switchBack(ent);
        else commit(selId);
      };
      const retry = paramPop.querySelector('[data-retry]');
      if (retry) retry.onclick = e => { e.stopPropagation(); kick(); };
    };
    /* 每开一次都重探一轮（服务端 5 秒缓存兜底）：队列是实时量，缓存久了没意义。
       回调登记在 waiters 上——回来时弹层还开着（没被别的 pill 顶掉）就重画。 */
    const kick = () => {
      chState.waiters.push(() => {
        if (!paramPop.hidden && paramPop.dataset.act === 'channel') draw();
      });
      channelRefresh();
    };
    draw();      /* 先拿缓存画一版，不闪空 */
    kick();
  }

  function paintParams(n) {
    const holder = dock.querySelector('.nd-params');
    if (!holder) return;
    if (!n || isAssetCard(n) || n.type === 'prompt' || isToolNode(n)) {
      setHidden(holder, true); lastParamSig = ''; return;
    }
    setHidden(holder, false);
    let sig, html;
    const cm = (n.customModel && n.customModel.id) ? n.customModel : null;
    if (cm) {
      /* 接了模型同样是「模型 + 档位 + 参数」三件套：摆哪几颗由契约能力面决定 ——
         图片「比例 · 清晰度 · 数量」，视频「比例 · 分辨率 · 时长」。
         早先这里只在 /^builtin\// 的图片模板上特判摆三颗，换成 custom/* 的图片
         模板（krea2、moss 云端版）尺寸 pill 就整排消失了，只剩一个「参数」入口；
         而内置模板又反过来只有 pill、没有参数入口（moss 的 steps/种子调不到）——
         都是「按 id 前缀猜」而不是「按能力面判」留下的坑。 */
      const info = (window.__cmm && window.__cmm.info) ? window.__cmm.info(n) : null;
      const label = (info && info.label) || cm.label || cm.id;
      const count = info ? info.params : 0;
      const vis = (info && info.pills) || null;
      const isVideo = n.type === 'minimax';
      const vp = isVideo ? videoParamsOf(n) : imageParamsOf(n);
      /* 外部 API 的尺寸是一个值（resolution）装「比例 + 清晰度」，画质与张数也是
         契约里的独立字段 —— 这三件都摆在参数条上，不再塞进「参数 (N)」点开才调。
         值必须从 customParams 读（提交链路只认它）：早先这里读的是画布的
         imgLong/imgCount，接外部模型时那颗 ×N 改了根本不发出去（假旋钮）。 */
      const vs = !isVideo && info && info.size ? info.size : null;
      const parts = [];
      if (vs) {
        if (vs.aspect) parts.push(['▭', vs.aspect]);
        if (vs.tier) parts.push(['▣', vs.tier + (vs.quality ? ' · ' + vs.quality : '')]);
        parts.push(['×', String(vs.count)]);
      } else if (vis) {
        if (vis.aspect) parts.push(['▭', vp.aspect]);
        if (vis.size) parts.push(['▣', isVideo ? ndMpLabel(vp.mp) : ndLongLabel(vp.long)]);
        if (isVideo) {
          if (vis.duration) parts.push(['⏱', vp.dur + 's']);
        } else if (vis.count) {
          parts.push(['×', String(vp.count)]);
        }
      }
      /* 少了哪颗要说清楚：模板把画幅/清晰度/时长写死在图里，不是画布漏画了控件 */
      const fixedNote = vs ? ''
        : vis
          ? ((vis.aspect ? '' : ' · 画幅由模板固定')
            + (vis.size ? '' : (isVideo ? ' · 分辨率由模板固定' : ' · 清晰度由模板固定'))
            + (isVideo && !vis.duration ? ' · 时长由模板固定' : ''))
          : '';
      sig = ['cm', cm.id, count, isVideo ? 'v' : 'i',
             parts.map(x => x[1]).join(','), fixedNote].join('|');
      html = '<span class="nd-nd on" data-act="model" title="模型（内置模板与已接入模型同一个列表，点开切换）'
        + esc(fixedNote) + '">⚒ ' + esc(label) + '</span>'
        + (parts.length ? ndAllPill(parts, vs
            ? '比例 · 清晰度 · 画质 · 张数：点开一张卡里连着调（档位以模型声明为准）'
            : '比例 · 清晰度 · ' + (isVideo ? '时长' : '数量')
              + '：点开一张卡里连着调（模板没有的档位不摆）') : '')
        + (count ? '<span class="nd-nd" data-act="params" title="模型参数（通用 + 自定义），点开调参">参数 (' + count + ')</span>' : '');
    } else if (n.type === 'minimax') {
      const p = videoParamsOf(n);
      const row = tplRowOf(n);
      const can = tplHasWriter(row);
      /* 短名优先取目录条目：videoTools 是异步拉的，先到的那一帧若只有文件名，
         参数条会一直显示 `WF-13-h3-lossless-canvas`（用户截图里的「怪参数」）。 */
      const wfShort = (row && row.short)
        || (ndSpec().videoTools.find(w => w.name === p.workflow) || {}).short
        || String(p.workflow).replace(/^canvas\//, '').replace(/\.json$/, '');
      const mpT = ndMpLabel(p.mp);
      const anchorOn = !!(p.anchor || p.anchorBuiltin);
      /* 只摆模板真能写的档位：VREV 竖屏没有画幅变量、大闹天宫没有时长变量，
         这三颗里对应的那颗改了也不生效 */
      const parts = [];
      if (can('aspect_ratio')) parts.push(['▭', p.aspect]);
      if (can('megapixels')) parts.push(['▣', mpT]);
      if (can('duration')) parts.push(['⏱', p.dur + 's']);
      const extra = tplExtras(n);
      /* 少了哪颗要说清楚：模板把画幅/时长写死在图里，不是画布漏画了控件 */
      const fixedNote = (can('aspect_ratio') ? '' : ' · 画幅由模板固定')
        + (can('duration') ? '' : ' · 时长由模板固定');
      sig = ['minimax', p.workflow, p.aspect, p.mp, p.dur, anchorOn, !!n.muteAudio,
             row ? (row.writes || []).join(',') : '-', extra.length].join('|');
      html = '<span class="nd-nd" data-nd="wf" data-act="wf" title="视频工作流（点开切换）'
        + esc(fixedNote) + '">⚒ ' + esc(wfShort) + '</span>'
        + (parts.length ? ndAllPill(parts, '比例 · 分辨率 · 时长：点开一张卡里连着调（模板没有的档位不摆）') : '')
        + (extra.length ? '<span class="nd-nd" data-act="params" title="模板参数：'
          + esc(extra.join('、')) + '——点开在面板里调">参数 (' + extra.length + ')</span>' : '')
        + '<span class="nd-nd nd-anchor' + (anchorOn ? ' on' : '') + '" data-act="anchor" title="'
        + (anchorOn ? '衔接帧已开启（点开改接续源）' : '衔接帧：接上一段尾 22 帧（点开启用）') + '">⇥ 衔接</span>'
        /* 静音出片：H3 音画同出，不喂参考音频时模型自己配的音轨常是白噪声。
           开了就出纯画面（画面不变，输出端摘音轨，不占额外生成时间）。 */
        + '<span class="nd-nd' + (n.muteAudio ? ' on' : '') + '" data-act="mute" title="'
        + (n.muteAudio ? '静音出片已开启（出无声视频，点开关闭）'
                       : '静音出片：不要模型配的音轨（点开启用）')
        + '">♪̸ 静音</span>';
    } else {
      const p = imageParamsOf(n);
      const row = tplRowOf(n);
      const can = tplHasWriter(row);
      const modelT = (ndImageModels().find(m => m.key === p.model) || {}).label || p.model;
      sig = ['image', p.model, p.aspect, p.long, p.count,
             row ? (row.writes || []).join(',') : '-'].join('|');
      /* 尺寸写的是 width/height，或由服务端展开成 aspect_ratio + megapixels：
         两种落点都算「画布能调」，只认其中一种会让另一类模板少一颗能用的 pill */
      const parts = [];
      if (can('aspect_ratio') || can('width')) parts.push(['▭', p.aspect]);
      if (can('megapixels') || can('height')) parts.push(['▣', ndLongLabel(p.long)]);
      parts.push(['×', String(p.count)]);
      html = '<span class="nd-nd" data-act="model" title="图片模型（点开切换）">⚒ ' + esc(modelT) + '</span>'
        + ndAllPill(parts, '比例 · 清晰度 · 数量：点开一张卡里连着调');
    }
    /* 画面风格 pill：和「模型 / 参数」并排。词表与作用域都在 canvas-style.js，
       这里只借它的 HTML；组件没加载（离线包 / 老页面）就少这一颗，不报错。 */
    if (window.__styleKit && window.__styleKit.pillHtml) {
      const sp = window.__styleKit.pillHtml(n);
      if (sp) { html += sp; sig += '|st:' + window.__styleKit.pillSig(n); }
    }
    /* 执行渠道 pill：三个分支共用一处，不各写一份（图片 / 视频 / 接入模型）。
       **排在最前**（用户 2026-11-28：渠道要放前面）——dock 固定 640px，
       拼在末尾时一排 pill 塞不下，「⇄ 跟随」会被挤到面板右边缘甚至看不见。
       渠道是「在哪儿跑」，比比例/时长更上游，靠左也更符合阅读顺序。
       sig 用显示名而不是 id —— 渠道名是异步拉的，用 id 的话首帧写完就再也不刷，
       pill 会一直停在裸 id 上。 */
    html = channelPill(n) + html;
    sig = 'ch:' + channelLabel(n) + '|' + sig;
    if (holder.dataset.sig === sig && holder.innerHTML) return;
    holder.dataset.sig = sig;
    holder.innerHTML = html;
  }

  /* 参数弹层：固定一个浮层元素，点 pill 填内容，点外面 / Esc 关 */
  const paramPop = document.createElement('div');
  paramPop.className = 'nd-param-pop';  paramPop.hidden = true;
  function closeParamPop() {
    setHidden(paramPop, true);
    paramPop.innerHTML = '';
    paramPop.classList.remove('nd-pop-all');
    delete paramPop.dataset.act;
  }

  /* 统一模型菜单（canvas-model-menu 的 catalog 菜单：内置模板 + 已接入模型同一列表）。
     补丁没加载时返回 false，调用方退回内置弹层，别让「点不动」变成死路。 */
  function openModelMenu(anchorEl) {
    try {
      if (window.__cmm && window.__cmm.open) { window.__cmm.open(anchorEl); return true; }
    } catch (e) { /* 落到内置弹层 */ }
    return false;
  }
  function openParamPop(anchorEl, n, act) {
    /* 渠道是节点级的独立选择，与模型/参数无关，先按它分流 */
    if (act === 'channel') return openChannelPop(anchorEl, n);
    if (n.type === 'minimax') openVideoParamPop(anchorEl, n, act);
    else openImageParamPop(anchorEl, n);
  }

  function popFrame(anchorEl) {
    /* 先显示再量：offsetHeight/Width 在 display:none 时恒为 0，
       弹层靠底栏时永远算不出「下方放不下」，会直接开在视口外（历史浮层实测 874 > 720）。 */
    setHidden(paramPop, false);
    const r = anchorEl.getBoundingClientRect();
    const h = paramPop.offsetHeight;
    const top = (r.bottom + 8 + h > innerHeight)
      ? Math.max(8, r.top - h - 8) : r.bottom + 8;
    paramPop.style.left = clampNum(r.left, 8, Math.max(8, innerWidth - paramPop.offsetWidth - 8)) + 'px';
    paramPop.style.top = top + 'px';
  }

  /* 这里只剩两个单项弹层：工作流（选工具，不是参数档位）和衔接帧（要挑素材）。
     比例 / 清晰度 / 时长 全在合并卡（openAllParamPop）里，不再各开一个弹层。 */
  function openVideoParamPop(anchorEl, n, act) {
    const p = videoParamsOf(n);
    let html = '';
    if (act === 'wf') {
      html = '<div class="ndpp-sec"><label>视频工作流</label>'
        + ndSpec().videoTools.map(w => '<button class="ndpp-item' + (w.name === p.workflow ? ' on' : '')
          + '" data-wf="' + esc(w.name) + '"><b>' + esc(w.short) + '</b><span>' + esc(w.label) + '</span></button>').join('')
        + '</div>';
    } else if (act === 'mute') {
      /* 静音出片是单开关：没有可挑的候选，点了直接翻转并收层，不值得开弹层 */
      n.muteAudio = !n.muteAudio;
      scheduleSaveSafe();
      paintParams(n);
      closeParamPop();
      toast(n.muteAudio ? '静音出片已开启：这次生成出无声视频'
                        : '静音出片已关闭：恢复模型自动配的音轨');
      return;
    } else {
      html = anchorPopHtml(n, p);
    }
    paramPop.innerHTML = html;
    popFrame(anchorEl);
    bindVideoPop(n, act);
  }

  /* 衔接帧弹层：候选 = 画布上有成片的视频节点（__anc.pickCandidates 同口径的本地简化版）。
     同一镜头多个版本各自成候选：带 verLabel（vN）+ isFinal（该镜头的最终输出），方便区分。 */
  function anchorCandidates() {
    const s = st();
    if (!s) return [];
    const out = [];
    const seen = new Set();
    const urlOf = it => (typeof it === 'string' ? it : (it && (it.url || it.path || it.src)) || '');
    (s.nodes || []).forEach(src => {
      if (src.type === 'minimax') {
        (src.segments || []).forEach(seg => {
          const list = (seg && Array.isArray(seg.results) ? seg.results : []).slice();
          if (seg && seg.result) list.push(seg.result);
          const finUrl = seg && seg.result ? urlOf(seg.result) : '';
          const total = list.filter(r => urlOf(r)).length;
          list.forEach(r => {
            const u = urlOf(r);
            if (!u || seen.has(u)) return;
            seen.add(u);
            /* 版本号与 h3-canvas.js versionName 同口径：vN 按生成顺序倒着数（最新=最大号） */
            const verNo = list.filter(x => urlOf(x)).indexOf(r) + 1;
            out.push({ url: u, nodeId: src.id, name: nodeTitle(src),
              verLabel: total > 1 ? 'v' + (total - verNo + 1) : '',
              isFinal: !!finUrl && u === finUrl });
          });
        });
      } else {
        (src.images || []).forEach(m => {
          const u = urlOf(m);
          if (!u || seen.has(u)) return;
          if (guessKindUrl(u) !== 'video') return;
          seen.add(u);
          out.push({ url: u, nodeId: src.id, name: nodeTitle(src), verLabel: '', isFinal: false });
        });
      }
    });
    return out;
  }
  function anchorPopHtml(n, p) {
    const cands = anchorCandidates().filter(c => c.nodeId !== n.id);
    const multi = cands.some(c => c.verLabel);   // 有镜头出多版时才需要教用户认版本
    let html = '<div class="ndpp-sec"><label>衔接帧（接上一段尾 22 帧钉 latent，接缝不跳）</label>';
    if (p.anchor) {
      html += '<div class="ndpp-note on">已接续 ← ' + esc(p.anchor.name || '已选片段')
        + ' <button class="ndpp-x" data-anchor-clear>✕ 清除</button></div>';
    } else if (p.anchorBuiltin) {
      html += '<div class="ndpp-note on">当前模板自带接续链（anchorBuiltin），在下方选一条源即可</div>';
    }
    if (!cands.length) {
      html += '<div class="ndpp-note">画布上还没有别的出片节点。先让上一段出片，再回来给它接。</div>';
    } else {
      if (multi) html += '<div class="ndpp-note"><b>同一镜头有多个版本</b>：vN 是版本号（大号更新），绿标「最终」=该镜头当前最终输出。</div>';
      html += '<div class="ndpp-list">' + cands.map(c =>
        '<button class="ndpp-item' + (p.anchor && p.anchor.url === c.url ? ' on' : '') + '" data-anchor="' + esc(c.url)
        + '" data-anchor-node="' + esc(c.nodeId) + '" data-anchor-name="' + esc(c.name) + '"><b>' + esc(c.name)
        + (c.verLabel ? ' <i class="ndpp-ver">' + esc(c.verLabel) + '</i>' : '')
        + (c.isFinal ? ' <i class="ndpp-final">最终</i>' : '')
        + '</b><span>' + esc(c.url.slice(0, 64)) + '</span></button>').join('') + '</div>';
    }
    html += '<div class="ndpp-note">选用后自动切到接续帧工作流（已自动勾选）；换回其它工作流即取消衔接。</div></div>';
    return html;
  }

  async function bindVideoPop(n, act) {
    if (act === 'wf') {
      /* 可用工作流置灰：模板不在 /api/workflows 名单里的点不动 */
      const avail = await ndWorkflowAvailable();
      if (avail) {
        paramPop.querySelectorAll('[data-wf]').forEach(b => {
          if (!avail.has(b.dataset.wf)) { b.disabled = true; b.title = '本机没有这个工作流模板'; }
        });
      }
      paramPop.querySelectorAll('[data-wf]').forEach(b => {
        b.onclick = e => {
          e.stopPropagation();
          ndSetVideo(n, { workflow: b.dataset.wf });
          /* 切到非接续模板时清掉接续源（与 h3-anchor-source 的 setAnchor 语义一致） */
          if (b.dataset.wf !== ndAnchorTpl() && n.anchor && !n.anchorBuiltin) delete n.anchor;
          paintParams(liveNode(n));
          closeParamPop();
          toast('视频工作流：' + ((ndSpec().videoTools.find(w => w.name === b.dataset.wf) || {}).label || b.dataset.wf));
        };
      });
    }
    if (act === 'anchor') {
      /* 自动勾选可用工作流：候选一点，setAnchor 语义（存 anchor + 切 WF-15）本地同构实现 */
      paramPop.querySelectorAll('[data-anchor]').forEach(b => {
        b.onclick = e => {
          e.stopPropagation();
          n.anchorPrevWorkflow = n.workflow || '';
          n.workflow = ndAnchorTpl();
          n.anchor = { url: b.dataset.anchor, nodeId: b.dataset.anchorNode || '', name: b.dataset.anchorName || '' };
          scheduleSaveSafe();
          paintParams(n);
          closeParamPop();
          toast('衔接帧已开启：接「' + (b.dataset.anchorName || '上一段') + '」· 已自动切到接续帧工作流');
        };
      });
      const clear = paramPop.querySelector('[data-anchor-clear]');
      if (clear) clear.onclick = e => {
        e.stopPropagation();
        delete n.anchor;
        if (!n.anchorBuiltin) {
          if (n.anchorPrevWorkflow) { n.workflow = n.anchorPrevWorkflow; delete n.anchorPrevWorkflow; }
          else if (n.workflow === ndAnchorTpl()) n.workflow = ndVideoTpl();
        }
        scheduleSaveSafe();
        paintParams(n);
        closeParamPop();
        toast('已清除衔接帧（恢复原工作流）');
      };
    }
  }

  /* 图片节点只剩「模型」单项弹层：比例 / 清晰度 / 数量都在合并卡里 */
  function openImageParamPop(anchorEl, n) {
    const p = imageParamsOf(n);
    paramPop.innerHTML = '<div class="ndpp-sec"><label>图片模型</label>'
      + ndImageModels().map(m => '<button class="ndpp-item' + (m.key === p.model ? ' on' : '')
        + '" data-model="' + m.key + '"><b>' + esc(m.label) + '</b></button>').join('') + '</div>';
    popFrame(anchorEl);
    paramPop.querySelectorAll('[data-model]').forEach(b => {
      b.onclick = e => { e.stopPropagation(); ndSetImage(n, { model: b.dataset.model }); paintParams(n); closeParamPop(); };
    });
  }

  function syncHost() {
    const id = hostOf();
    const s = st();
    if (dock.hidden) hideZoom();       // 框收起了，放大的那张也别留在屏幕上
    if (id && id === ndState.host) {
      /* 同一宿主：只追提示词与进度（正在编辑时不打断） */
      const n = (s.nodes || []).find(x => x.id === id);
      if (!n) { setHidden(dock, true); ndState.host = ''; return; }
      const ta = dock.querySelector('.nd-prompt');
      const sig = promptSig(n);
      if (ta && ta.dataset.sig !== sig && document.activeElement !== ta) {
        ta.value = sig;
        ta.dataset.sig = sig;
        paintCount(n, sig);
      }
      paintProgress();
      paintRefStrip();
      paintRefBar(n, (ta && ta.value) || promptSig(n));
      paintHistBtn(n);
      paintError(n);
      paintToolChrome(n);
      paintParams(n);
      paintSaveBtn(n);
      paintMediaBtn(n);
      /* dock 是 fixed 定位、跟着节点走：拖动/缩放时弹层要跟着重算，否则会飘在半空 */
      if (mention.open) placeMention();
      return;
    }
    /* 只在「从一个真宿主切到另一个」时收预览。
       完整面板开着时 hostOf() 恒为 ''，若这里无条件 closePreview()，
       面板里点参考图刚打开的预览会在下一帧被同步逻辑立刻关掉
       （真浏览器实测：previewOpen=false）。 */
    if (ndState.host && id !== ndState.host) closePreview();
    if (id !== ndState.host) closeMention();   // 换节点：上一个节点的素材列表不能留在屏幕上
    ndState.host = id;
    lastProgState = '';    // 换宿主：进度区显隐强制校准一次
    if (!id) { setHidden(dock, true); closeParamPop(); return; }
    const n = (s.nodes || []).find(x => x.id === id);
    if (!n) { setHidden(dock, true); closeParamPop(); return; }
    setHidden(dock, false);
    lastHistSig = '';      // 换宿主：哨兵重置，版本按钮/参考条强制刷新一次
    ndState.taTouched = false;   // 换节点：光标位置重新算，别拿上一个框的
    lastRefSig = null;     // null：保证「新节点没有参考」也会把上一条清掉
    lastBarSig = null;     // 引用条同理（'' 当哨兵会漏掉「两个节点都没引用」）
    lastParamSig = '';
    closeParamPop();
    const titleText = nodeTitle(n);
    const titleEl = dock.querySelector('.nd-title');
    titleEl.textContent = titleText;
    /* 远景态工具行只有 ~100px 给标题，会被截成省略号：悬停给全文，
       别让人猜这是哪一镜（节点卡上也有标题，这里只是随框走的提示）。 */
    titleEl.title = titleText;
    const kind = kindOf(n);
    /* hostOf 已经挡掉素材卡：走到这里的都是生成节点，底栏标签就是类型词 */
    const kindText = KIND_LABEL[kind] || kind;
    const kindEl = dock.querySelector('.nd-kind');
    kindEl.textContent = kindText;
    /* 生成节点的标题本身带类型词（图片节点 3 / 视频节点 C01），底栏再写一遍
       「图片节点」是重复信息，标题已经包含时就不写。 */
    setHidden(kindEl, titleText.indexOf(kindText) === 0);
    const ta = dock.querySelector('.nd-prompt');
    const sig = promptSig(n);
    if (ta) {
      ta.value = sig;
      ta.dataset.sig = sig;
    }
    paintCount(n, sig);
    paintProgress();
    paintRefStrip();
    paintHistBtn(n);
    paintError(n);
    paintToolChrome(n);
    paintParams(n);
    paintSaveBtn(n);
  }

  /* 固定尺寸（用户要求）：宽 640 不随节点变，默认严格贴节点正下方、水平居中。
     下方放不下时按「下→上→右→左」避让宿主节点（2026-11-15：旧的一刀切
     上移会把框压在节点自己身上，见下面 place() 的实测记录）；大版仍按原口径。 */
  const DOCK_W = 640;
  const DOCK_W_LARGE = 1080;

  function place() {
    if (dock.hidden) return;
    const id = ndState.host;
    const el = id && pickEl(id);
    if (!el) { setHidden(dock, true); ndState.host = ''; return; }
    const r = el.getBoundingClientRect();
    if (!r.width) return;
    /* 大小两态共用同一套定位公式，只有宽度/高度不同（"只改大小框"） */
    const w = ndState.large ? Math.min(DOCK_W_LARGE, innerWidth - 32) : DOCK_W;
    const h = dock.offsetHeight || (ndState.large ? 560 : 214);
    /* 第十六轮：远景态「框跟节点走」。
       第十轮把远景 dock 用 !important 钉在屏幕底部——但用户选中视口内的节点后，
       提示词框出现在半个屏幕外（截图实证：节点在左上、框在底部中央），够不着。
       现在按「节点 bbox 是否与视口相交」分流：
         · 相交（看得见）→ 贴节点正下方正常定位 + .nd-far-near（far-mode CSS 只压尺寸）；
         · 不相交（左侧列表跳转等瞬间）→ .nd-far-dock 交回 far-mode 底部停靠兜底。
       每帧只读一次 classList（布尔），写 class 带值比对，不进渲染热路径。 */
    const far = (document.getElementById('board') || {}).classList;
    const isFar = !!(far && far.contains && far.contains('h3-far'));
    if (isFar) {
      const visible = r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
      if (visible !== ndState.farNear) {
        ndState.farNear = visible;
        dock.classList.toggle('nd-far-near', visible);
        dock.classList.toggle('nd-far-dock', !visible);
      }
      if (!visible) return;   // 底部停靠：位置交给 far-mode CSS，inline 不写
    } else if (ndState.farNear !== undefined) {
      ndState.farNear = undefined;
      dock.classList.remove('nd-far-near', 'nd-far-dock');
    }
    /* 大版（用户主动点 ⤢）：保持原来的「贴节点正下方、放不下整框上移」口径。
       这是明确的读全文意图，遮挡由用户自己承担，不进下面的避让分流。 */
    if (ndState.large) {
      const bigL = clampNum(r.left + r.width / 2 - w / 2, 8, Math.max(8, innerWidth - w - 8));
      const bigT = Math.min(r.bottom + 10, Math.max(8, innerHeight - h - 8));
      const bls = bigL + 'px', bts = bigT + 'px';
      if (dock.style.left !== bls) dock.style.left = bls;
      if (dock.style.top !== bts) dock.style.top = bts;
      return;
    }

    /* 2026-11-15「点某个节点 → 放大缩小 → 该节点竟然消失了」真浏览器实测：
       旧公式 top = min(r.bottom+10, innerHeight-h-8) 在节点靠下 / 近景大卡时，
       会把整个 dock 抬到宿主节点身上（130% 缩放：节点 560×347 @ y565..912，
       dock 640×290 @ y602..892，节点中心命中 TEXTAREA.nd-prompt），而且 dock
       挂在 body 上，被压住的那片区域连滚轮缩放都收不到。
       现在按「绝不压宿主节点」挑位：下 → 上 → 右 → 左，整框留在视口内；
       都放不下（节点比视口还大）时取遮挡面积最小、且不盖住节点中心的一档。 */
    const dr = dock.getBoundingClientRect();      // 远景态有 scale:.88，量真实渲染尺寸
    const dw = dr.width || DOCK_W;
    const dh = dr.height || dock.offsetHeight || 214;
    const M = 8, G = 10;
    const maxL = Math.max(M, innerWidth - dw - M);
    const maxT = Math.max(M, innerHeight - dh - M);
    const centerL = clampNum(r.left + r.width / 2 - dw / 2, M, maxL);
    const sideT = clampNum(r.top, M, maxT);
    const spots = [
      ['below', centerL, r.bottom + G],
      ['above', centerL, r.top - dh - G],
      ['right', r.right + 20, sideT],
      ['left', r.left - dw - 20, sideT]
    ];
    const inView = (l, t) => l >= M && l <= maxL && t >= M && t <= maxT;
    /* 宿主矩形外扩 6px 容差：选中 / 重绘那一瞬卡片会有几像素漂移，贴太紧会
       在下一帧又压回角上（1280×720 实测踩过）。按「下→上→右→左」确定性
       挑位，框始终尽量贴着节点，缩放时不会在四个方位之间来回跳。 */
    const clearOfHost = (l, t) =>
      !(l + dw > r.left - 6 && l < r.right + 6 && t + dh > r.top - 6 && t < r.bottom + 6);
    let best = spots.find(([, l, t]) => inView(l, t) && clearOfHost(l, t));
    if (!best) {
      /* 四种都放不下（节点比视口还大）：取压住宿主最少、且不盖住节点中心的一档 */
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      best = spots.map(([side, l, t]) => {
        const cl = clampNum(l, M, maxL), ct = clampNum(t, M, maxT);
        const ox = Math.max(0, Math.min(cl + dw, r.right) - Math.max(cl, r.left));
        const oy = Math.max(0, Math.min(ct + dh, r.bottom) - Math.max(ct, r.top));
        const centerCovered = cx >= cl && cx <= cl + dw && cy >= ct && cy <= ct + dh;
        return [side, cl, ct, ox * oy + (centerCovered ? dw * dh : 0)];
      }).sort((a, b) => a[3] - b[3])[0];
    }
    /* 变了才写：每帧无条件写 style 会喂给画布上的 observer，拖动时开销叠加 */
    const ls = best[1] + 'px', ts = best[2] + 'px';
    if (dock.style.left !== ls) dock.style.left = ls;
    if (dock.style.top !== ts) dock.style.top = ts;
  }

  function clampNum(v, lo, hi) { return Math.min(Math.max(v, lo), hi); }

  /* --------------------- 视频 hover 自动播放 --------------------- */

  /* 委托：hover 静音预览；用户点过播放键后交还控制权（data-user-played）。
     renderNodes 整块重建会丢掉 dataset——重建后回到 hover 预览模式，可接受。 */
  function hoverVideoOf(e) {
    const nodeEl = e.target.closest && e.target.closest('.h3-node');
    if (!nodeEl) return null;
    return nodeEl.querySelector('video');
  }
  /* 2026-11-15：hover 播放不能有「即时」语义。实测远景态下这里发起 play()，
     canvas-far-mode 下一帧就 pause() 撤回（相隔 1–2ms），鼠标划过一排视频
     就变成整排卡片 play/pause 抖动；快速掠过也不该去解码 50MB 级 MP4。
       · 远景态（缩放 <34%，#board.h3-far）直接不播放：那里 + 号/工具条都收起、
         节点只有几十像素，预览没有意义，far-mode 本来也会撤回；
       · 近景态停留 260ms 才静音播放，pointerout 立刻取消未触发的定时器。
     用户点过播放键（data-user-played）依旧完全交还控制权。 */
  const HOVER_PLAY_DELAY = 260;
  function isFarView() {
    const board = document.getElementById('board');
    return !!(board && board.classList && board.classList.contains('h3-far'));
  }
  document.addEventListener('pointerover', e => {
    const v = hoverVideoOf(e);
    if (!v || v.dataset.userPlayed || v.dataset.ndHover || isFarView()) return;
    v.dataset.ndHover = '1';
    if (v._ndHoverTimer) clearTimeout(v._ndHoverTimer);
    v._ndHoverTimer = setTimeout(() => {
      v._ndHoverTimer = 0;
      if (!v.dataset.ndHover || v.dataset.userPlayed || !v.isConnected || isFarView()) return;
      v.muted = true;
      const p = v.play();
      if (p && p.catch) p.catch(() => { });
    }, HOVER_PLAY_DELAY);
  }, true);
  document.addEventListener('pointerout', e => {
    const v = hoverVideoOf(e);
    if (!v || !v.dataset.ndHover) return;
    delete v.dataset.ndHover;
    if (v._ndHoverTimer) { clearTimeout(v._ndHoverTimer); v._ndHoverTimer = 0; }
    if (v.dataset.userPlayed) return;   // 用户接管后 hover 离开不暂停
    try { v.pause(); } catch (err) { }
  }, true);
  /* 点播放键 = 用户接管（有声），此后 hover 不再抢 */
  document.addEventListener('click', e => {
    if (!e.target.closest || !e.target.closest('[data-play]')) return;
    const nodeEl = e.target.closest('.h3-node');
    const v = nodeEl && nodeEl.querySelector('video');
    if (!v) return;
    v.dataset.userPlayed = '1';
    v.muted = false;
  }, true);

  /* --------------------------- 启动 --------------------------- */

  function boot() {
    if (document.querySelector('link[data-nd-css]')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/css/canvas-node-dock.css?v=' + (window.__ASSET_V__ || '');
    link.dataset.ndCss = '1';
    document.head.appendChild(link);
    build();
    /* 新节点默认渠道：先挂 childList 监听（此刻 nodeLayer 已在 DOM），
       等画布 JSON 加载完 state.nodes 第一次非空时再 seed 基线——顺序反过来会漏
       加载窗口期内新建的节点。 */
    watchNewNodes();

    /* 完整面板的生成按钮走 h3-canvas.js 原生 #runBtn（不经过 dock 的 runHost），
       这里用 capture 前置钩子补上「上游草稿卡自动带入」——不碰 R3 基线，
       只在原生 click 处理之前把词写进节点数据，原生 runCurrent 自然读到。 */
    const fullRun = document.getElementById('runBtn');
    if (fullRun) {
      fullRun.addEventListener('click', () => {
        const s = st();
        const n = s && s.panelId ? (s.nodes || []).find(x => x.id === s.panelId) : null;
        if (n) autofillFromPromptCard(n);
      }, true);
    }
    /* 面板里 Ctrl+Enter 直接绑在 #promptBox 上走 runCurrent()，不经过按钮，
       同样补一个 capture 前置钩子（面板打开时 dock 隐藏，这里只看 state.panelId）。 */
    const fullBox = document.getElementById('promptBox');
    if (fullBox) {
      fullBox.addEventListener('keydown', e => {
        if (!((e.ctrlKey || e.metaKey) && e.key === 'Enter')) return;
        const s = st();
        const n = s && s.panelId ? (s.nodes || []).find(x => x.id === s.panelId) : null;
        if (n) autofillFromPromptCard(n);
      }, true);
    }

    /* 事件驱动跟随（2026-11-08 性能实测）：
       原先 rAF 每帧都做 syncPanelTakeover + syncHost + place，即便鼠标静止、没有选中、
       没有面板变化，也要读 state / getElementById / getBoundingClientRect（强制布局）。
       三个追加组件叠起来每帧 3 次强制布局；156 节点 / 356 连线的画布上明显掉帧。
       现在只在有交互或状态变化的帧同步，空闲帧零 DOM 读写。 */
    let wakeFrames = 2;               // 首帧必须同步一次
    function wake(n) { if (wakeFrames < (n || 2)) wakeFrames = n || 2; }
    window.__ndWake = wake;           // 测试钩子 / 其它组件可主动唤醒
    const WAKE_EVENTS = ['pointerover', 'pointerout', 'pointermove', 'pointerdown',
      'pointerup', 'mousemove', 'wheel', 'click', 'keydown', 'scroll', 'blur', 'focus'];
    WAKE_EVENTS.forEach(t => document.addEventListener(t, () => wake(2), { capture: true, passive: true }));
    window.addEventListener('resize', () => { wake(3); });
    /* 上游异步开关完整面板 / 灯箱时没有指针事件，单独盯这两个元素的 hidden */
    if (typeof MutationObserver !== 'undefined') {
      const ov = new MutationObserver(() => wake(3));
      ['panel', 'lightbox'].forEach(id => {
        const el = document.getElementById(id);
        if (el) ov.observe(el, { attributes: true, attributeFilter: ['hidden'] });
      });
    }
    (function loop() {
      /* 画布 JSON 到位、节点第一次铺进 DOM 时记基线：这之前 state.nodes 是空的，
         seed 会把空集合记为已存在——那样首批加载的节点反被当成「新建」写 any。 */
      if (!chSeeded && ((st() || {}).nodes || []).length) seedChannelKnown();
      if (wakeFrames > 0) {
        wakeFrames -= 1;
        try { syncPanelTakeover(); syncHost(); place(); } catch (e) { }
      }
      requestAnimationFrame(loop);
    })();
    setInterval(() => { try { paintProgress(); } catch (e) { } }, 1000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();

  /* 测试钩子 */
  window.__nd = {
    dock, preview, syncHost, place, hostOf, runHost, cancelHost, openFullPanel,
    openVersions, openHistPop, histItemsOf, insertTemplate, versionCountOf, promptSig,
    ingestFor, progText, taskIdOf, paintProgress, syncPanelTakeover,
    /* 参数条单独重画：验收要逐个模型看「摆了哪几颗 pill」，不必真把 dock 拉出来 */
    paintParams,
    setLarge, isLarge: () => ndState.large,
    refListOf, paintRefStrip, previewRef, closePreview, insertRefToPrompt, thumbUrl,
    host: () => ndState.host,
    promptTa: () => dock.querySelector('.nd-prompt'),
    /* 新节点默认渠道 / 随机可用清单：验收直接喂假节点与假探测结果，不真建画布 */
    seedChannelKnown, defaultChannelOnNew, anyNodesText, anyText,
    readNewChannelPolicy, ncpKey: () => NCP_KEY,
    chKnown: () => Array.from(chKnown),
    setAnyForTest: (data) => { chState.any = data; },
    fileInput
  };
})();
