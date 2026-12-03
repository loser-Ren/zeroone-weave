/* hardcode-audit: ui-form —— 主题/形状/线条样式是渲染细节；审计跳过，新增模型/模板清单不在此列 */
/* 画布主题 · 皮肤与连线样式（补丁层 追加）
 *
 * 给无限画布加两样东西：换肤（原味 / 简约 / 星图 / 霓虹 / 蓝图 / 暖金），
 * 以及连线的形状、线宽、线色、线型、辉光、流向。
 *
 * 2026-11-12（用户：一键星图也不要）：顶栏的「一键星图」快捷按钮撤掉。
 *   星图本身还在——它仍是主题面板里 6 套皮肤之一，只是不再单独给一个开关。
 *
 * 设计约束（对着 AGENTS.md）：
 *   R3  h3.html / h3-canvas.js / h3-canvas.css 是上游原样文件，这里一行不改：
 *       - 换肤：全部靠外挂样式表 + html[data-h3-theme] 前缀，见 canvas-themes.css；
 *       - 连线：形状不能靠 CSS 改，所以用 MutationObserver 盯着 #wireLayer 里 path 的 d，
 *               读出两个端点后按当前形状重写。写回的 d 记在 ourD 里，回调看到相等就跳过，
 *               不会自己触发自己。
 *   默认主题 default 不覆盖任何上游规则，出问题切回它即完全回到原样。
 *   R2  偏好只存 localStorage，不动画布 JSON —— 主题不是画布数据，不该进版本库里的画布。
 *
 * 纯函数（parseEnds / buildPathD / normalize）在 node 里可直接 require，见 tests/_canvas_theme.js。
 */
(() => {
  'use strict';

  /* 主题是全站共用的一份偏好：8 个自建页由 site-theme.js 读写同一个 key，
     这里仍管画布专属的连线项。两个脚本注入的皮肤表版本必须一致。 */
  const KEY = 'libtvs.canvasTheme.v1';
  const CSS_HREF = '/static/css/canvas-themes.css?v=' + (window.__ASSET_V__ || '');

  /* URL 上的临时覆盖（不写 localStorage）：
       ?ct=starmap      套用指定主题看一眼，刷新/换页即丢，适合分享"这个画布配这套配色"
       ?ctpanel=1       进来就把主题面板展开，截图和演示用
     只看 query，不碰 hash（hash 归上游的画布定位用）。
     这里不用 URLSearchParams：它在 vm 沙箱里没有，自己解 query 反而更好测。 */
  function parseQuery(search) {
    const out = {};
    const s = String(search || '').replace(/^\?/, '');
    if (!s) return out;
    const parts = s.split('&');
    for (let i = 0; i < parts.length; i += 1) {
      if (!parts[i]) continue;
      const eq = parts[i].indexOf('=');
      const k = eq < 0 ? parts[i] : parts[i].slice(0, eq);
      const v = eq < 0 ? '' : parts[i].slice(eq + 1);
      try { out[decodeURIComponent(k)] = decodeURIComponent(v); } catch (e) { out[k] = v; }
    }
    return out;
  }

  const Q = parseQuery(typeof location !== 'undefined' ? location.search : '');
  const FORCED = String(Q.ct || '').trim();
  const OPEN_PANEL = Q.ctpanel === '1';

  /* 每套主题自带一条连线"基调"。soft 是常态线色、wire 是 hover、accent 是选中。
     三个都要给**半透明**值 —— 这是上一版最大的错：常态线用不透明的高饱和色，
     八十个节点的画布上几百条线叠起来就是一堵青色瀑布，把结构整个盖住。
     preset 在切主题时套用，用户手动改过任一连线项（wire.manual）之后就不再覆盖。 */
  const THEMES = [
    { key: 'default', label: '原味', hint: '深色极简', bg: '#0a0a0b',
      soft: 'rgba(255,255,255,.22)', wire: 'rgba(255,255,255,.5)', accent: '#5b8cff',
      preset: { width: 1.4, glow: 0, flow: false, shape: 'curve' } },
    { key: 'paper', label: '简约', hint: '纸白细线', bg: '#f2f3f6',
      soft: 'rgba(16,20,32,.24)', wire: 'rgba(16,20,32,.55)', accent: '#3b6dff',
      preset: { width: 1.4, glow: 0, flow: false, shape: 'curve' } },
    { key: 'starmap', label: '星图', hint: '深空星点', bg: '#04060f',
      soft: 'rgba(96,208,255,.38)', wire: 'rgba(158,236,255,.8)', accent: '#4fd6ff',
      preset: { width: 1.2, glow: 1.5, flow: false, shape: 'curve' } },
    { key: 'neon', label: '霓虹', hint: '紫青发光', bg: '#07030f',
      soft: 'rgba(255,110,215,.26)', wire: 'rgba(255,160,230,.8)', accent: '#c15bff',
      preset: { width: 1.3, glow: 2, flow: false, shape: 'curve' } },
    { key: 'blueprint', label: '蓝图', hint: '工程网格', bg: '#07182b',
      soft: 'rgba(127,196,255,.3)', wire: 'rgba(190,230,255,.8)', accent: '#7fc4ff',
      preset: { width: 1.2, glow: 0.5, flow: false, shape: 'ortho' } },
    { key: 'amber', label: '暖金', hint: '影院暖调', bg: '#120e09',
      soft: 'rgba(229,185,106,.28)', wire: 'rgba(246,216,166,.8)', accent: '#e5b96a',
      preset: { width: 1.4, glow: 0.5, flow: false, shape: 'curve' } },
    { key: 'glass2', label: '液态玻璃 2.0', hint: '毛玻璃 · 流光', bg: '#080d18',
      soft: 'rgba(124,196,255,.32)', wire: 'rgba(190,230,255,.85)', accent: '#7cc4ff',
      preset: { width: 1.3, glow: 1, flow: false, shape: 'curve' } },
  ];
  const SHAPES = [
    { key: 'curve', label: '曲线' },
    { key: 'ortho', label: '折线' },
    { key: 'line', label: '直线' },
  ];
  const DASHES = [
    { key: 'solid', label: '实线', css: 'none' },
    { key: 'dash', label: '虚线', css: '7 5' },
    { key: 'dot', label: '点线', css: '1.5 4' },
  ];
  const PALETTE = ['#5b8cff', '#4fd6ff', '#63e2c6', '#7ee787', '#ffd166', '#ff9f43', '#ff5bd0', '#c15bff'];

  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
    + 'stroke-linecap="round" stroke-linejoin="round">'
    + '<path d="M12 3a9 9 0 1 0 0 18h1.4a2.2 2.2 0 0 0 1.6-3.8c-.5-.5-.1-1.5.6-1.5H18a3 3 0 0 0 3-3A8.8 8.8 0 0 0 12 3Z"/>'
    + '<circle cx="7.6" cy="11.6" r="1.1"/><circle cx="10.6" cy="7.9" r="1.1"/>'
    + '<circle cx="15.2" cy="8.6" r="1.1"/><circle cx="17" cy="12.6" r="1.1"/></svg>';

  /* --------------------------- 纯逻辑（可单测） --------------------------- */

  function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

  function num(v, dv) {
    const n = typeof v === 'number' ? v : parseFloat(v);
    return isFinite(n) ? n : dv;
  }

  function defaults() {
    return { theme: 'default', wire: { shape: 'curve', width: 1.4, color: '', dash: 'solid', glow: 0, flow: false } };
  }

  function normalize(raw) {
    const out = defaults();
    if (!raw || typeof raw !== 'object') return out;
    if (THEMES.some((t) => t.key === raw.theme)) out.theme = raw.theme;
    const w = raw.wire && typeof raw.wire === 'object' ? raw.wire : {};
    if (SHAPES.some((s) => s.key === w.shape)) out.wire.shape = w.shape;
    if (DASHES.some((d) => d.key === w.dash)) out.wire.dash = w.dash;
    out.wire.width = Math.round(clamp(num(w.width, 1.4), 0.6, 3.2) * 10) / 10;
    out.wire.glow = Math.round(clamp(num(w.glow, 0), 0, 4) * 2) / 2;
    if (typeof w.color === 'string' && /^#[0-9a-f]{6}$/i.test(w.color)) out.wire.color = w.color.toLowerCase();
    out.wire.flow = !!w.flow;
    /* manual 只在这一项为 true 时出现（不然默认对象的结构就跟 v1 存档不一样了） */
    if (w.manual === true) out.wire.manual = true;
    return out;
  }

  /* 把某套主题自带的连线基调合进一个 wire 对象（纯函数，给 read 和 setTheme 共用）。 */
  function mergePreset(wire, key) {
    const p = themeOf(key).preset || {};
    if (SHAPES.some((s) => s.key === p.shape)) wire.shape = p.shape;
    if (typeof p.width === 'number') wire.width = Math.round(clamp(p.width, 0.6, 3.2) * 10) / 10;
    if (typeof p.glow === 'number') wire.glow = Math.round(clamp(p.glow, 0, 4) * 2) / 2;
    if (typeof p.flow === 'boolean') wire.flow = p.flow;
    delete wire.manual;
    return wire;
  }

  /* 把主题基调写进 S.wire。切主题时用；用户手动动过连线就不该再覆盖他。 */
  function applyPreset(key) { mergePreset(S.wire, key); }

  /* 从上游写的 d 里把两个端点抠出来。
     上游的 wirePathD 只产 `M x,y C c1 c2 x,y`（8 个数字），但 ghost 线与将来可能的写法
     都按"第一个坐标对 = 起点、最后一对 = 终点"读，不依赖控制点个数。 */
  function parseEnds(d) {
    if (typeof d !== 'string' || !d) return null;
    const nums = d.match(/-?\d+(?:\.\d+)?/g);
    if (!nums || nums.length < 4) return null;
    const x1 = +nums[0], y1 = +nums[1];
    const x2 = +nums[nums.length - 2], y2 = +nums[nums.length - 1];
    if (!isFinite(x1) || !isFinite(y1) || !isFinite(x2) || !isFinite(y2)) return null;
    return { x1, y1, x2, y2 };
  }

  function r2(v) { return Math.round(v * 100) / 100; }

  /* 形状由两端点决定，与上游的曲线公式保持数值一致（curve 就是上游那条） */
  function buildPathD(shape, p) {
    const { x1, y1, x2, y2 } = p;
    if (shape === 'line') return 'M' + r2(x1) + ',' + r2(y1) + ' L' + r2(x2) + ',' + r2(y2);
    const dx = Math.max(46, Math.abs(x2 - x1) * 0.45);
    if (shape !== 'ortho') {
      return 'M' + r2(x1) + ',' + r2(y1)
        + ' C' + r2(x1 + dx) + ',' + r2(y1)
        + ' ' + r2(x2 - dx) + ',' + r2(y2)
        + ' ' + r2(x2) + ',' + r2(y2);
    }
    // 折线：目标在左边时不能往右挤中线，会跟节点叠在一起，改成从右侧绕出
    const back = x2 < x1 + 24;
    const mx = back ? x1 + dx : x1 + Math.max(18, (x2 - x1) / 2);
    const rad = Math.min(12, Math.abs(y2 - y1) / 2, Math.abs(mx - x1), Math.abs(x2 - mx));
    if (!(rad >= 1)) {
      return 'M' + r2(x1) + ',' + r2(y1) + ' L' + r2(mx) + ',' + r2(y1)
        + ' L' + r2(mx) + ',' + r2(y2) + ' L' + r2(x2) + ',' + r2(y2);
    }
    const sy = y2 >= y1 ? 1 : -1;
    const sx = x2 >= mx ? 1 : -1;
    return 'M' + r2(x1) + ',' + r2(y1)
      + ' L' + r2(mx - sx * rad) + ',' + r2(y1)
      + ' Q' + r2(mx) + ',' + r2(y1) + ' ' + r2(mx) + ',' + r2(y1 + sy * rad)
      + ' L' + r2(mx) + ',' + r2(y2 - sy * rad)
      + ' Q' + r2(mx) + ',' + r2(y2) + ' ' + r2(mx + sx * rad) + ',' + r2(y2)
      + ' L' + r2(x2) + ',' + r2(y2);
  }

  const API = { KEY, THEMES, SHAPES, DASHES, PALETTE, defaults, normalize, parseEnds, buildPathD, parseQuery };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = API;
    return;
  }

  /* ------------------------------ 运行时 ------------------------------ */

  const $ = (sel, root) => (root || document).querySelector(sel);
  const S = normalize(read());
  let panel = null;
  let btn = null;
  let obs = null;
  let appliedShape = '';
  const ourD = new WeakMap();

  function read() {
    let raw = null;
    try { raw = JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (e) { raw = null; }
    const out = normalize(raw);
    /* ?ct= 是"看这套主题"的预览态：主题连同它自带的线型/辉光一起上，
       但不落盘、也不受存档里的 manual 影响 —— 否则预览出来的不是那套颜色该有的样子。 */
    if (FORCED && THEMES.some((t) => t.key === FORCED)) {
      out.theme = FORCED;
      mergePreset(out.wire, FORCED);
    }
    return out;
  }

  function save() {
    if (FORCED) return;   // URL 指定了主题 = 预览态，不落盘，别把用户的固定选择改掉
    try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) { /* 隐私模式写不进去，忽略 */ }
  }

  function themeOf(key) {
    for (let i = 0; i < THEMES.length; i += 1) if (THEMES[i].key === key) return THEMES[i];
    return THEMES[0];
  }

  function layer() { return document.getElementById('wireLayer'); }

  /* --------------------------- 应用主题与变量 --------------------------- */

  function apply() {
    const html = document.documentElement;
    const t = themeOf(S.theme);
    const custom = S.wire.color;
    const st = html.style;

    html.setAttribute('data-h3-theme', S.theme);
    st.setProperty('--h3w-base', t.wire);
    st.setProperty('--h3w-c', custom || t.soft);
    /* 原味主题 + 没自定义色 = 上游原样：把可选变量撤掉，让 CSS 里的兜底值（与上游一致）生效。
       这样 default 下连 hover 色、端点描边都还是原来那个值，不是"接近"。 */
    if (S.theme === 'default' && !custom) {
      st.removeProperty('--h3w-c-hover');
      st.removeProperty('--h3w-active');
      st.removeProperty('--h3w-dot-stroke');
    } else {
      st.setProperty('--h3w-c-hover', custom || t.wire);
      st.setProperty('--h3w-active', custom || t.accent);
      st.setProperty('--h3w-dot-stroke', custom || t.wire);
    }
    const dash = S.wire.flow && S.wire.dash === 'solid'
      ? '9 13'                        // 流动动画需要 dasharray，实线时临时换成虚的
      : (DASHES.filter((d) => d.key === S.wire.dash)[0] || DASHES[0]).css;
    st.setProperty('--h3w-dash', dash);
    html.setAttribute('data-h3w-flow', S.wire.flow ? '1' : '0');
    applyScale();   // 线宽与辉光随缩放补偿，颜色/线型只在这里定

    if (S.wire.shape !== appliedShape) {
      const first = appliedShape === '';
      appliedShape = S.wire.shape;
      /* 启动就是曲线 = 用户没改过形状：一个字节都不碰上游的 d。
         只有"从别的形状切回曲线"时才需要按曲线重写一遍把折线擦掉。 */
      if (!(first && S.wire.shape === 'curve')) switchShape();
    }
  }

  function currentZoom() {
    const w = document.querySelector('.h3-world');
    const m = w && w.style ? /scale\(([\d.]+)\)/.exec(w.style.transform || '') : null;
    const z = m ? parseFloat(m[1]) : 1;
    return (isFinite(z) && z > 0) ? z : 1;
  }

  /* 缩放补偿 —— 这才是"星图主题看着干净但连线也看不见"的真正原因。
     SVG 挂在 .h3-world 里，线宽和辉光跟着 world 一起缩：缩到 22% 时 1.2px 的线
     只剩 0.26px，还叠着低透明度，屏幕上直接没了。所以按当前 scale 反向放大线宽；
     同时把整层线压淡一点（fade），否则几百条线又会糊成一堵墙。两件事必须一起做。
     **原味主题一律不碰**，它每一像素都得跟上游一致。 */
  function applyScale() {
    const st = document.documentElement.style;
    if (S.theme === 'default') {
      st.removeProperty('--h3w-fade');
      st.removeProperty('--h3w-w');
      st.removeProperty('--h3w-glow');
      return;
    }
    const z = currentZoom();
    const k = Math.max(z, 0.34);            // 补偿上限，再放大会显得线在飘
    st.setProperty('--h3w-fade', String(Math.max(0.68, Math.min(1, z / 0.6)).toFixed(3)));
    st.setProperty('--h3w-w', (S.wire.width / k).toFixed(2) + 'px');
    st.setProperty('--h3w-glow', S.wire.glow > 0
      ? 'drop-shadow(0 0 ' + (S.wire.glow / k).toFixed(2) + 'px ' + (S.wire.color || themeOf(S.theme).soft) + ')'
      : 'none');
  }

  /* 缩放一变就要重算线宽补偿与淡化（applyScale 见下），
     world 的 transform 是上游直接写 style 的，盯 style 属性最省事。 */
  let zoomObs = null;

  function watchZoom() {
    const w = document.querySelector('.h3-world');
    if (!w || typeof MutationObserver === 'undefined') return false;
    if (!zoomObs) zoomObs = new MutationObserver(applyScale);
    zoomObs.observe(w, { attributes: true, attributeFilter: ['style'] });
    applyScale();
    return true;
  }

  /* ---------------------------- 连线形状接管 ---------------------------- */

  function rewire(el, shape) {
    const d = el.getAttribute && el.getAttribute('d');
    if (!d) return;
    if (ourD.get(el) === d) return;          // 这条就是我们刚写的，跳过
    const p = parseEnds(d);
    if (!p) return;
    const nd = buildPathD(shape, p);
    if (nd === d) return;
    ourD.set(el, nd);
    el.setAttribute('d', nd);
  }

  function rewireAll(shape) {
    const g = layer();
    if (!g || !g.querySelectorAll) return;
    const all = g.querySelectorAll('path');
    for (let i = 0; i < all.length; i += 1) rewire(all[i], shape);
  }

  /* 同步改写，不排队到下一帧。MutationObserver 的回调在微任务里跑，早于这一帧的绘制，
     所以用户看到的是"这一帧就已经是折线"；排到 rAF 会永远慢一帧，拖节点时线会闪。
     改完的 d 记进 ourD，回调里读到相等就跳过 —— 多出来的那一轮空回调到此为止。 */
  function onMuts(muts) {
    const shape = S.wire.shape;
    if (shape === 'curve') return;
    for (let i = 0; i < muts.length; i += 1) {
      const el = muts[i].target;
      if (el && el.tagName) rewire(el, shape);
    }
  }

  function switchShape() {
    const shape = S.wire.shape;
    if (shape === 'curve') {
      // 先按曲线重写一遍把折线擦掉（与上游公式同值），再交还上游自己管
      rewireAll('curve');
      if (obs) obs.disconnect();
      return;
    }
    const g = layer();
    if (!g) { setTimeout(() => { if (S.wire.shape !== 'curve') switchShape(); }, 200); return; }
    if (!obs) obs = new MutationObserver(onMuts);
    obs.observe(g, { subtree: true, attributes: true, attributeFilter: ['d'] });
    rewireAll(shape);
  }

  /* -------------------------------- 面板 -------------------------------- */

  function themeCard(t) {
    const on = t.key === S.theme ? ' on' : '';
    return '<button class="ct-tcard' + on + '" data-theme="' + t.key + '" title="' + t.label + ' · ' + t.hint + '">'
      + '<span class="ct-swatch" style="background:' + t.bg + '">'
      + '<u style="background:' + t.soft + '"></u>'
      + '<i style="background:' + t.soft + '"></i>'
      + '<s style="background:' + t.accent + '"></s></span>'
      + '<span class="ct-tname">' + t.label + '<em>' + t.hint + '</em></span></button>';
  }

  function segHtml(list, cur, field) {
    return list.map((x) => '<button' + (x.key === cur ? ' class="on"' : '')
      + ' data-' + field + '="' + x.key + '">' + x.label + '</button>').join('');
  }

  function colorHtml() {
    let h = '<button class="ct-sw auto' + (S.wire.color ? '' : ' on') + '" data-color="" '
      + 'title="跟随主题" style="color:' + themeOf(S.theme).accent + '">A</button>';
    PALETTE.forEach((c) => {
      h += '<button class="ct-sw' + (S.wire.color === c ? ' on' : '') + '" data-color="' + c + '" '
        + 'style="background:' + c + ';color:' + c + '"></button>';
    });
    h += '<input class="ct-color" type="color" id="ctPick" value="' + (S.wire.color || themeOf(S.theme).accent) + '">';
    return h;
  }

  function buildPanel() {
    panel = document.createElement('div');
    panel.className = 'ct-panel';
    panel.hidden = true;
    panel.innerHTML = '<div class="ct-head"><b>画布主题</b><em>底纹与连线一起换</em>'
      + '<button class="ct-x" data-act="close" title="关闭">×</button></div>'
      + '<div class="ct-body">'
      + '<div class="ct-sec">主题</div><div class="ct-themes" id="ctThemes"></div>'
      + '<div class="ct-sec">连线</div>'
      + '<div class="ct-row"><label>形状</label><div class="ct-seg" id="ctShape"></div></div>'
      + '<div class="ct-row"><label>线宽</label><div class="ct-fill">'
      + '<input class="ct-range" type="range" min="0.6" max="3.2" step="0.1" id="ctWidth">'
      + '<span class="ct-val" id="ctWidthV"></span></div></div>'
      + '<div class="ct-row"><label>颜色</label><div class="ct-fill ct-swatches" id="ctColors"></div></div>'
      + '<div class="ct-row"><label>线型</label><div class="ct-seg" id="ctDash"></div></div>'
      + '<div class="ct-row"><label>辉光</label><div class="ct-fill">'
      + '<input class="ct-range" type="range" min="0" max="4" step="0.5" id="ctGlow">'
      + '<span class="ct-val" id="ctGlowV"></span></div></div>'
      + '<div class="ct-row"><label>流向</label><div class="ct-fill">'
      + '<button class="ct-switch" id="ctFlow" title="让连线流动"></button>'
      + '<span style="color:var(--h3-text-3);font-size:11px">沿连线方向流动</span></div></div>'
      + '</div>'
      + '<div class="ct-foot"><button class="ct-reset" data-act="reset">恢复默认</button>'
      + '<button class="ct-done" data-act="close">完成</button></div>';
    document.body.appendChild(panel);
    bind();
    mark();
  }

  function mark() {
    if (!panel) return;
    const html = $('#ctThemes', panel);
    if (html) html.innerHTML = THEMES.map(themeCard).join('');
    const sh = $('#ctShape', panel);
    if (sh) sh.innerHTML = segHtml(SHAPES, S.wire.shape, 'shape');
    const da = $('#ctDash', panel);
    if (da) da.innerHTML = segHtml(DASHES, S.wire.dash, 'dash');
    const co = $('#ctColors', panel);
    if (co) co.innerHTML = colorHtml();
    const w = $('#ctWidth', panel);
    if (w) { w.value = String(S.wire.width); $('#ctWidthV', panel).textContent = S.wire.width.toFixed(1) + 'px'; }
    const g = $('#ctGlow', panel);
    if (g) { g.value = String(S.wire.glow); $('#ctGlowV', panel).textContent = S.wire.glow.toFixed(1); }
    const f = $('#ctFlow', panel);
    if (f) f.classList.toggle('on', S.wire.flow);
  }

  function setColor(c) { S.wire.color = c; S.wire.manual = true; save(); apply(); mark(); }

  /* 换主题：主题自带的连线基调一并套上，除非用户自己动过连线（manual）。
     forcePreset 留作调试口（?ct= 之外强制套基调），面板路径不传。 */
  function setTheme(key, forcePreset) {
    S.theme = key;
    if (forcePreset || !S.wire.manual) applyPreset(key);
    save();
    apply();
    if (panel) mark();
  }

  function setWire(patch) {
    Object.keys(patch).forEach((k) => { S.wire[k] = patch[k]; });
    S.wire.manual = true;
    save(); apply(); mark();
  }

  function bind() {
    panel.addEventListener('click', (e) => {
      const el = e.target && e.target.closest ? e.target.closest('[data-theme],[data-shape],[data-dash],[data-color],[data-act]') : null;
      if (!el) return;
      if (el.dataset.theme) { setTheme(el.dataset.theme); return; }
      if (el.dataset.shape) { setWire({ shape: el.dataset.shape }); return; }
      if (el.dataset.dash) { setWire({ dash: el.dataset.dash }); return; }
      if (el.dataset.color !== undefined) { setColor(el.dataset.color || ''); return; }
      const act = el.dataset.act;
      if (act === 'close') { hide(); return; }
      if (act === 'reset') {
        const d = defaults();
        S.theme = d.theme;
        S.wire = d.wire;
        save(); apply(); mark();
      }
    });
    const w = $('#ctWidth', panel);
    if (w) w.addEventListener('input', () => {
      S.wire.width = clamp(num(w.value, 1.4), 0.6, 3.2);
      S.wire.manual = true;
      save(); apply();
      $('#ctWidthV', panel).textContent = S.wire.width.toFixed(1) + 'px';
    });
    const g = $('#ctGlow', panel);
    if (g) g.addEventListener('input', () => {
      S.wire.glow = clamp(num(g.value, 0), 0, 4);
      S.wire.manual = true;
      save(); apply();
      $('#ctGlowV', panel).textContent = S.wire.glow.toFixed(1);
    });
    const pick = $('#ctPick', panel);
    if (pick) {
      /* 取色器拖动中不能 mark()：那会把 <input type=color> 整个重建，拖到一半就断。
         所以 input 只上色，松手（change）才重排色板的选中态。 */
      const tint = () => { S.wire.color = String(pick.value).toLowerCase(); save(); apply(); };
      pick.addEventListener('input', tint);
      pick.addEventListener('change', () => { tint(); mark(); });
    }
    const f = $('#ctFlow', panel);
    if (f) f.addEventListener('click', () => {
      S.wire.flow = !S.wire.flow;
      S.wire.manual = true;
      save(); apply(); mark();
    });
  }

  function place() {
    if (!btn || !panel) return;
    const r = btn.getBoundingClientRect();
    panel.style.top = Math.round(r.bottom + 8) + 'px';
    panel.style.right = Math.max(8, Math.round(window.innerWidth - r.right)) + 'px';
  }

  function show() {
    if (!panel) buildPanel();
    mark();
    place();
    panel.hidden = false;
    if (btn) btn.classList.add('on');
  }

  function hide() {
    if (panel) panel.hidden = true;
    if (btn) btn.classList.remove('on');
  }

  function toggle() { if (panel && !panel.hidden) hide(); else show(); }

  /* -------------------------------- 挂载 -------------------------------- */

  function mountBtn() {
    const right = document.querySelector('.h3-top-right');
    if (!right) return false;
    if (!btn) {
      btn = document.createElement('button');
      btn.className = 'h3-icon-btn ct-fab';
      btn.id = 'ctBtn';
      btn.title = '画布主题与连线样式';
      btn.innerHTML = ICON;
      btn.addEventListener('click', (e) => { e.stopPropagation(); toggle(); });
    }
    if (btn.parentNode === right) return true;
    const help = right.querySelector('#btnHelp');
    if (help) right.insertBefore(btn, help);
    else right.appendChild(btn);
    return true;
  }

  function injectCss() {
    if (!document.querySelector('link[data-ct-css]')) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = CSS_HREF;
      link.setAttribute('data-ct-css', '1');
      document.head.appendChild(link);
    }
    /* 液态玻璃 2.0 补丁层：与站点页共用同一份文件，只在 glass2 主题下生效。 */
    if (!document.querySelector('link[data-lg2-css]')) {
      const glass = document.createElement('link');
      glass.rel = 'stylesheet';
      glass.href = '/static/css/liquid-glass-2.css?v=' + (window.__ASSET_V__ || '');
      glass.setAttribute('data-lg2-css', '1');
      document.head.appendChild(glass);
    }
  }

  function boot() {
    injectCss();
    apply();          // 先上主题，避免等 DOM 就绪时闪一下原色

    document.addEventListener('click', (e) => {
      if (!panel || panel.hidden) return;
      if (panel.contains(e.target)) return;
      if (btn && btn.contains(e.target)) return;
      hide();
    }, true);
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' || e.key === 'Esc') hide();
    });
    window.addEventListener('resize', () => { if (panel && !panel.hidden) place(); });
    /* 别的标签页在主页切了主题：同一份 key 要即时跟上，不用等刷新。
       ?ct= 预览态仍然只认 URL，不被别的标签页覆盖。 */
    window.addEventListener('storage', (e) => {
      if (FORCED || (e.key && e.key !== KEY)) return;
      let raw = null;
      try { raw = JSON.parse(e.newValue || 'null'); } catch (err) { raw = null; }
      const next = normalize(raw);
      S.theme = next.theme;
      S.wire = next.wire;
      apply();
      if (panel) mark();
    });

    // 顶栏按钮和世界层都可能比脚本晚建好，一起等
    const settle = () => mountBtn() && watchZoom();
    if (!settle()) {
      let n = 0;
      const wait = setInterval(() => {
        n += 1;
        if (settle() || n > 30) clearInterval(wait);
      }, 100);
    }
    // 形状不是曲线时，wireLayer 里已有的线也要改（页面可能已经画过一轮）
    if (S.wire.shape !== 'curve') setTimeout(() => { if (S.wire.shape !== 'curve') rewireAll(S.wire.shape); }, 300);
    if (OPEN_PANEL) setTimeout(show, 400);
  }

  window.__ct = API;
  /* setTheme 一起导出（2026-11-15）：设置浮层的「外观」分类要能从别的页面切主题，
     以前只导出了 apply（只套当前 key、不落盘），那边就点不动。语义与面板里点
     「纸白」完全一致——会连带套用该主题的连线基调，手动改过连线的除外。 */
  window.__ct.ui = { show, hide, state: () => S, apply, read, setTheme };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
