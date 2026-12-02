/* canvas-mask-studio.js —— 画布蒙版工作室
 *   遮罩笔刷（画笔 / 橡皮 / 矩形 / 套索）· 蒙版导入 · 扩图画板
 *   产物：新派生节点（原图不动，R2），走 /api/gen/tasks 的统一任务通道。
 *
 * 为什么在前端画：蒙版是「显示坐标下的意图」，服务端拿到的必须是原图坐标；
 * 只在前端换算一次（display → natural），服务端只当文件仓库。导出的 PNG 用
 * **alpha 通道**表达选区：涂过的地方 alpha=0，其余不透明 —— 这与 ComfyUI 侧
 * LoadImageGoohai 的口径一致（MASK = 1 - alpha），所以局部重绘 / 元素移除
 * 两条链路拿到就能直接用，不需要额外的蒙版图。
 *
 * 三条模式对应上一轮接进来的 Qwen2.1 Turbo 九步工作流：
 *   inpaint  → builtin/qwen21-turbo-inpaint（选区内按提示词重画）
 *   remove   → builtin/qwen21-turbo-remove（选区物体抹掉、补背景）
 *   outpaint → builtin/qwen21-turbo-outpaint（四边扩/裁，外补灰底）
 *
 * 扩图画板的四边参数写的是契约里的 c_pad_left/right/top/bottom（百分比：
 * 左右按宽、上下按高），负值 = 向内裁 —— 与孤海外补画板节点的口径逐字一致。
 * 棋盘格 = 输出画布（总尺寸 = 原图 + 四边）：拖四条边改画布大小；拖图片本体
 * 则一增一减成对改对边 pad（left/right、top/bottom 的和不变），于是总尺寸
 * 不变、图片在固定画布里平移 —— 对应截图那句「拖拽图片调整位置」。
 *
 * 入口：图片节点右键 →「AI 图像工具」（canvas-img-context.js 调 __maskstudio.open）。
 * 执行渠道与画布节点同一口径（AGENTS 13.1）：默认跟随宿主节点 channelId，
 * 弹窗里可临时改，提交时作为 channel_id 走 /api/gen/tasks。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.28.1';

  /* 模式表：模型 id 是内置契约 id（builtin_apps.json 注册的那 5 个）。
     打开时不去猜，提交前问一次 /api/gen/models：缺了就直说缺哪个模型，
     不让用户涂半天再吃一个 400。拉不到目录（服务端异常）时不拦，交给提交报错。 */
  var modelPromise = null;
  var MODES = {
    inpaint: {
      label: '局部重绘', model: 'builtin/qwen21-turbo-inpaint', kind: 'mask',
      note: '涂出要重画的区域', action: '重绘选区', verb: '重绘',
      prompt: '把选区里的内容按提示重画，保持人物与光影一致'
    },
    remove: {
      label: '元素移除', model: 'builtin/qwen21-turbo-remove', kind: 'mask',
      note: '涂掉要去掉的东西', action: '移除选区', verb: '移除',
      prompt: '移除选区中的物体，自然补全背景与光影'
    },
    outpaint: {
      label: '扩图画板', model: 'builtin/qwen21-turbo-outpaint', kind: 'pad',
      note: '拖图片调整位置，拖四边改画布大小', action: '开始扩图', verb: '扩图',
      prompt: '把画面自然向外延展，保持主体与光影一致'
    }
  };
  /* 比例档位是界面形态（与裁剪工坊同一套），常量用小写声明：
     数据类清单走 model_list 审计，这里不该被当成模型清单豁免掉。 */
  var ratioStops = [
    { k: 'free', label: '自由', r: 0 },
    { k: '1:1', label: '1:1', r: 1 },
    { k: '4:3', label: '4:3', r: 4 / 3 },
    { k: '3:4', label: '3:4', r: 3 / 4 },
    { k: '16:9', label: '16:9', r: 16 / 9 },
    { k: '9:16', label: '9:16', r: 9 / 16 },
    { k: '2:1', label: '2:1', r: 2 },
    { k: '3:2', label: '3:2', r: 3 / 2 }
  ];
  var MAXSIDE = { min: 512, max: 4096, def: 2048 };

  var modal = null;
  var st = null;

  /* ------------------------------ 小工具 ------------------------------ */
  function mt() { return window.__mt || null; }
  function h3() { return window.__h3 || null; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function $(id) { return document.getElementById(id); }
  function toast(msg, bad) { if (mt() && mt().toast) mt().toast(msg, bad); }
  function rnd(n) { return Math.floor(Math.random() * n); }

  /* 渠道名来自本机配置，不能信它不带尖括号 */
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  /* ------------------------------ 执行渠道 ------------------------------
     图片工具与画布节点共用一套渠道口径（AGENTS 13.1.x）：
       ''   = 跟随全局默认；'any' = 池里随机可用；ch-* = 钉在具体渠道。
     清单取 /api/exec-channels?probe=1，只留启用的 comfyui 行。全停用的渠道
     后端 expand() 会回落本机，选了等于骗人，直接置灰。
     默认取宿主节点的 channelId —— 节点钉在哪台，作用在这张图上的处理也得
     跟着走；弹窗里改只影响本次提交，不写回节点（调试态覆盖，见 13.1）。 */
  var chState = { rows: null, defaultName: '', any: null,
    loading: false, failed: false };

  function channelRefresh() {
    if (chState.loading) return;
    chState.loading = true;
    fetch('/api/exec-channels?probe=1', { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        chState.rows = ((d && d.channels) || []).filter(function (c) {
          return c && c.enabled !== false && c.protocol === 'comfyui';
        });
        chState.defaultName = String((d && d.default_name) || '');
        chState.any = (d && d.any) || null;
        chState.failed = false;
      })
      .catch(function () { chState.rows = []; chState.failed = true; })
      .then(function () {
        chState.loading = false;
        paintChannels();
      });
  }

  function channelRows() {
    if (!chState.rows && !chState.loading) channelRefresh();
    return chState.rows || [];
  }

  function channelStatus(c) {
    /* 节点全停用的渠道即使 /queue 显示为闲置也沉底：后端会回落本机，
       排前面会让人以为还能选。 */
    var live = Array.isArray(c && c.live_nodes) ? c.live_nodes.length : -1;
    if (live === 0) return { rank: 4, txt: '' };
    var h = c && c.health;
    if (!h) return { rank: 2, txt: '' };
    if (!h.online) return { rank: 3, txt: '不可用 · 离线' };
    var busy = (Number(h.queue) || 0) + (Number(h.local) || 0);
    return busy
      ? { rank: 1, txt: '可用 · 排队 ' + busy }
      : { rank: 0, txt: '可用 · 闲置' };
  }

  function anyLabel(a) {
    if (!a) return '';
    if (!a.online) return '当前没有在线执行端';
    var busy = (Number(a.queue) || 0) + (Number(a.local) || 0);
    if (busy) return '都在排队 · 共 ' + busy;
    return '当前 ' + (a.pick || '最闲那台') + ' 闲置';
  }

  /* 纯函数：下拉选项表，给界面与用例共用。顺序固定
     跟随 → 随机 → 闲置 → 排队 → 离线；全停用的渠道禁用。 */
  function channelOptions(rows, defaultName, anyInfo, cur) {
    var out = [{
      value: '', label: defaultName ? '跟随全局（' + defaultName + '）' : '跟随全局',
      disabled: false
    }];
    var anyTxt = anyLabel(anyInfo);
    out.push({ value: 'any', label: '随机可用' + (anyTxt ? ' · ' + anyTxt : ''),
      disabled: false });
    (rows || []).slice().sort(function (x, y) {
      var sx = channelStatus(x), sy = channelStatus(y);
      return sx.rank - sy.rank
        || ((x.health && x.health.queue) || 0) - ((y.health && y.health.queue) || 0);
    }).forEach(function (c) {
      var live = Array.isArray(c.live_nodes) ? c.live_nodes.length : -1;
      var dead = live === 0;
      var s = channelStatus(c);
      out.push({
        value: String(c.id || ''),
        label: String(c.name || c.id || '') + ' · ' + (Number(c.node_count) || 0) + ' 台'
          + (s.txt ? ' · ' + s.txt : '')
          + (dead ? ' · 不可用 · 节点全部停用' : ''),
        disabled: dead
      });
    });
    /* 当前渠道被删/停用也留一项：否则 select 会悄悄跳到「跟随全局」，
       用户以为还钉在旧机器上。标签写明「已不在列表」让他自己改。 */
    if (cur && !out.some(function (o) { return o.value === cur; })) {
      out.unshift({ value: cur, label: cur + '（已不在列表）', disabled: false });
    }
    return out;
  }

  function paintChannels() {
    var sel = $('mksChannel');
    if (!sel || !st) return;
    var cur = st.channelId || '';
    var opts = channelOptions(chState.rows, chState.defaultName, chState.any, cur);
    if (!chState.rows && !chState.loading) {
      opts.push({ value: '', label: chState.failed
        ? '渠道列表读取失败（按默认渠道跑）' : '没有可用的 ComfyUI 渠道', disabled: true });
    }
    sel.innerHTML = opts.map(function (o) {
      return '<option value="' + esc(o.value) + '"' + (o.disabled ? ' disabled' : '')
        + (o.value === cur ? ' selected' : '') + '>' + esc(o.label) + '</option>';
    }).join('');
  }

  function nodeOf(id) {
    var h = h3();
    var s = h && h.state;
    if (!s || !id) return null;
    return (s.nodes || []).find(function (n) { return n.id === id; }) || null;
  }

  /* 缩略预览 URL（/api/media-preview?url=…）要还原成真实资源再上画布 */
  function realUrl(src) {
    try {
      var u = new URL(src, (window.location && window.location.origin) || 'http://localhost');
      var inner = u.searchParams.get('url');
      if (inner && inner.charAt(0) === '/') return inner;
    } catch (e) { /* 相对路径按原样用 */ }
    return src;
  }

  /* 节点当前「最终版」的图片地址：与媒体工具同一套取法，都有兜底 */
  function nodeImageUrl(n) {
    if (!n) return '';
    var m = mt();
    var url = '';
    if (m && typeof m.finalUrl === 'function') {
      try { url = m.finalUrl(n) || ''; } catch (e) { url = ''; }
    }
    if (!url && window.__ab && window.__ab.nodeFinalUrl) {
      try { url = window.__ab.nodeFinalUrl(n) || ''; } catch (e) { url = ''; }
    }
    if (!url) {
      var imgs = n.images || [];
      for (var i = imgs.length - 1; i >= 0; i--) {
        if (imgs[i] && imgs[i].url) { url = imgs[i].url; break; }
      }
    }
    if (!url) url = n.finalUrl || n.url || '';
    return url ? realUrl(url) : '';
  }

  function fileNameOf(url) {
    try {
      var p = realUrl(url).split('?')[0];
      return p.slice(p.lastIndexOf('/') + 1) || 'image.png';
    } catch (e) { return 'image.png'; }
  }

  /* ------------------------------- 外壳 ------------------------------- */
  function build() {
    if (modal) return;
    modal = document.createElement('div');
    modal.className = 'h3-modal mt-modal mks-modal';
    modal.id = 'mksModal';
    modal.hidden = true;
    modal.innerHTML =
      '<div class="mt-card mks-card" role="dialog" aria-modal="true" aria-labelledby="mksTitle">' +
        '<div class="mt-head">' +
          '<h3 id="mksTitle">蒙版工作室</h3>' +
          '<div class="mks-tabs" id="mksTabs">' +
            Object.keys(MODES).map(function (k) {
              return '<button type="button" class="mks-tab" data-mks-mode="' + k + '">' +
                MODES[k].label + '</button>';
            }).join('') +
          '</div>' +
          '<span class="mks-headnote" id="mksHeadNote"></span>' +
          '<button class="mt-x" type="button" data-mks-close aria-label="关闭">' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
            '<path d="M6 6l12 12M18 6L6 18"/></svg></button>' +
        '</div>' +
        '<div class="mks-body">' +
          '<div class="mks-stagewrap" id="mksWrap">' +
            '<div class="mks-stage" id="mksStage">' +
              '<canvas id="mksImg"></canvas>' +
              '<canvas id="mksMask" class="mks-mask"></canvas>' +
              '<div class="mks-note" id="mksNote"></div>' +
            '</div>' +
          '</div>' +
          '<aside class="mks-side">' +
            /* --- 遮罩笔刷 --- */
            '<div class="mks-pane" data-pane="mask">' +
              '<div class="mks-sect">选区工具</div>' +
              '<div class="mks-tools" id="mksTools">' +
                '<button type="button" class="mks-tool" data-mks-tool="brush" title="画笔（B）">画笔</button>' +
                '<button type="button" class="mks-tool" data-mks-tool="erase" title="橡皮（E）">橡皮</button>' +
                '<button type="button" class="mks-tool" data-mks-tool="rect" title="矩形（R）">矩形</button>' +
                '<button type="button" class="mks-tool" data-mks-tool="lasso" title="套索（L）">套索</button>' +
              '</div>' +
              '<div class="mks-row"><span>笔刷</span>' +
                '<input type="range" id="mksSize" min="6" max="240" step="2"><em id="mksSizeVal"></em></div>' +
              '<div class="mks-row"><span>羽化</span>' +
                '<input type="range" id="mksFeather" min="0" max="40" step="1"><em id="mksFeatherVal"></em></div>' +
              '<div class="mks-mini">' +
                '<button type="button" data-mks-act="undo" title="撤销上一笔（Ctrl+Z）">撤销</button>' +
                '<button type="button" data-mks-act="invert" title="反选选区">反选</button>' +
                '<button type="button" data-mks-act="clear" title="清空选区">清空</button>' +
              '</div>' +
              '<div class="mks-mini">' +
                '<button type="button" data-mks-act="import" title="把一张 PNG 的透明区/白色区当蒙版">导入蒙版</button>' +
                '<button type="button" data-mks-act="save" title="把当前选区存成黑白蒙版节点">蒙版存节点</button>' +
              '</div>' +
              '<input type="file" id="mksFile" accept="image/png,image/jpeg,image/webp" hidden>' +
            '</div>' +
            /* --- 扩图画板 --- */
            '<div class="mks-pane" data-pane="pad" hidden>' +
              '<div class="mks-sect">画幅比例</div>' +
              '<div class="mks-chips" id="mksRatios">' +
                ratioStops.map(function (r) {
                  return '<button type="button" class="mks-chip" data-mks-ratio="' + r.k + '">' +
                    r.label + '</button>';
                }).join('') +
              '</div>' +
              '<div class="mks-padinfo" id="mksPadInfo"></div>' +
              '<div class="mks-sect">四边外补（%，负值向内裁）</div>' +
              '<div class="mks-pads">' +
                '<label class="mks-pad"><span>上</span><input type="number" id="mksPadTop" step="5" min="-90" max="300"><em>%</em></label>' +
                '<label class="mks-pad"><span>下</span><input type="number" id="mksPadBottom" step="5" min="-90" max="300"><em>%</em></label>' +
                '<label class="mks-pad"><span>左</span><input type="number" id="mksPadLeft" step="5" min="-90" max="300"><em>%</em></label>' +
                '<label class="mks-pad"><span>右</span><input type="number" id="mksPadRight" step="5" min="-90" max="300"><em>%</em></label>' +
              '</div>' +
              '<div class="mks-mini">' +
                '<button type="button" data-mks-act="pad-reset" title="四周各 20%">复位</button>' +
                '<button type="button" data-mks-act="pad-symmetric" title="左右/上下对称">对称</button>' +
                '<button type="button" data-mks-act="pad-center" title="保持画布大小，把图片放回正中">居中</button>' +
              '</div>' +
              '<div class="mks-field"><span>外补底色</span>' +
                '<input type="text" id="mksPadColor" value="#808080" readonly></div>' +
            '</div>' +
            /* --- 提交区 --- */
            '<div class="mks-pane" data-pane="run">' +
              '<div class="mks-field"><span>执行渠道</span>' +
                '<select class="mks-select" id="mksChannel" ' +
                'title="本次生成打到哪台执行端；改这里不会改节点上的渠道"></select></div>' +
              '<div class="mks-sect">提示词</div>' +
              '<textarea class="mks-prompt" id="mksPrompt" spellcheck="false"></textarea>' +
              '<div class="mks-row"><span>采样长边</span>' +
                '<input type="range" id="mksMaxSide" min="' + MAXSIDE.min + '" max="' + MAXSIDE.max +
                '" step="64"><em id="mksMaxSideVal"></em></div>' +
              '<div class="mks-field"><span>随机种子（留空 = 每次随机）</span>' +
                '<input type="number" id="mksSeed" placeholder="随机" min="-1" step="1"></div>' +
            '</div>' +
          '</aside>' +
        '</div>' +
        '<div class="mt-foot">' +
          '<span class="mks-info" id="mksInfo"></span>' +
          '<span class="mt-spacer"></span>' +
          '<span class="mks-status" id="mksStatus"></span>' +
          '<button class="mt-btn" type="button" data-mks-close>取消</button>' +
          '<button class="mt-btn primary" type="button" id="mksRun">重绘选区</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(modal);

    modal.addEventListener('mousedown', function (e) { e.stopPropagation(); });
    modal.addEventListener('click', function (e) {
      if (e.target === modal || e.target.closest('[data-mks-close]')) { close(); return; }
      var tab = e.target.closest('[data-mks-mode]');
      if (tab) { setMode(tab.getAttribute('data-mks-mode')); return; }
      var tool = e.target.closest('[data-mks-tool]');
      if (tool) { setTool(tool.getAttribute('data-mks-tool')); return; }
      var ratio = e.target.closest('[data-mks-ratio]');
      if (ratio) { applyRatio(ratio.getAttribute('data-mks-ratio')); return; }
      var act = e.target.closest('[data-mks-act]');
      if (act) { doAction(act.getAttribute('data-mks-act')); return; }
    });

    var stage = $('mksStage');
    stage.addEventListener('pointerdown', onDown);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
    stage.addEventListener('contextmenu', function (e) { e.preventDefault(); });

    $('mksSize').addEventListener('input', function () {
      if (!st) return;
      st.size = Number(this.value) || 40;
      $('mksSizeVal').textContent = st.size + 'px';
    });
    $('mksFeather').addEventListener('input', function () {
      if (!st) return;
      st.feather = Number(this.value) || 0;
      $('mksFeatherVal').textContent = st.feather ? st.feather + 'px' : '关';
    });
    $('mksMaxSide').addEventListener('input', function () {
      if (!st) return;
      st.maxSide = Number(this.value) || MAXSIDE.def;
      $('mksMaxSideVal').textContent = st.maxSide + 'px';
    });
    ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
      $('mksPad' + k).addEventListener('input', function () {
        if (!st) return;
        var v = Number(this.value);
        st.pads[k.toLowerCase()] = isFinite(v) ? clamp(Math.round(v), -90, 300) : 0;
        st.ratio = 'free';
        paintChips();
        repaintPad();
        syncInfo();
      });
    });
    $('mksFile').addEventListener('change', onMaskFile);
    $('mksChannel').addEventListener('change', function () {
      if (!st) return;
      st.channelId = this.value || '';
      paintChannels();
    });
    $('mksRun').addEventListener('click', run);

    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', function () {
      if (modal && !modal.hidden) layout();
    });
  }

  /* ------------------------------- 打开 ------------------------------- */
  function open(nodeId, mode) {
    var node = nodeOf(nodeId);
    if (!node) { toast('找不到这个节点，刷新后再试', true); return; }
    var url = nodeImageUrl(node);
    if (!url) { toast('这个节点还没有图片', true); return; }
    build();
    var m = mt();
    if (!m || !m.loadImage) { toast('媒体工具还没加载，刷新后再试', true); return; }

    st = {
      nodeId: nodeId, node: node, url: url, img: null,
      mode: MODES[mode] ? mode : 'inpaint',
      tool: 'brush', size: 48, feather: 0, maxSide: MAXSIDE.def,
      pads: { left: 20, right: 20, top: 20, bottom: 20 },
      ratio: 'free', ops: [], busy: false, taskId: '',
      channelId: String(node.channelId || ''),
      last: null, drag: null, lasso: null, rect: null,
      g: { scale: 1, ox: 0, oy: 0, dw: 0, dh: 0 },
      w: 0, h: 0
    };

    st.mctx = null;
    modal.hidden = false;
    $('mksPrompt').value = MODES[st.mode].prompt;
    $('mksSeed').value = '';
    $('mksSize').value = st.size;
    $('mksSizeVal').textContent = st.size + 'px';
    $('mksFeather').value = 0;
    $('mksFeatherVal').textContent = '关';
    $('mksMaxSide').value = st.maxSide;
    $('mksMaxSideVal').textContent = st.maxSide + 'px';
    ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
      $('mksPad' + k).value = st.pads[k.toLowerCase()];
    });
    paintChips();
    setTool('brush');
    setMode(st.mode);
    /* 先拿缓存画一版（点开就有内容），再每开一次重探一轮 —— 队列是实时量，
       服务端 5 秒缓存兜底，不会为一次翻弹窗付出多轮超时。 */
    channelRows();
    paintChannels();
    channelRefresh();

    m.loadImage(url).then(function (img) {
      if (!st) return;
      st.img = img;
      st.w = img.naturalWidth;
      st.h = img.naturalHeight;
      var mask = document.createElement('canvas');
      mask.width = st.w;
      mask.height = st.h;
      st.mask = mask;
      st.mctx = mask.getContext('2d');
      st.mctx.lineCap = 'round';
      st.mctx.lineJoin = 'round';
      layout();
      syncInfo();
    }).catch(function (err) {
      toast('图片打不开：' + (err && err.message ? err.message : err), true);
    });
  }

  function close() {
    if (!modal) return;
    modal.hidden = true;
    if (st && st.busy) toast('任务在后台继续跑，好了会落到新节点');
    st = null;
  }

  /* 底图地址归一：生成链路只吃 assets/ 下的文件（h3_engine.refs 会拒 /static/…）。
     画布上有些节点用的是站内静态图（示例图、logo、旧素材），这里先抓成 blob 再
     上传一次，落到 assets/input 再提交 —— 比在服务端放宽路径白名单安全。 */
  function ensureAssetUrl(url) {
    if (!url) return Promise.resolve('');
    if (/^\/assets\//.test(url) || /^\/api\/view\?/.test(url)) return Promise.resolve(url);
    var m = mt();
    return fetch(url).then(function (res) {
      if (!res.ok) throw new Error('底图读不到（HTTP ' + res.status + '）');
      return res.blob();
    }).then(function (blob) {
      return m.uploadBlob(blob, 'mask-src-' + Date.now() + '.png');
    }).then(function (file) {
      if (!file || !file.url) throw new Error('底图转存失败');
      return file.url;
    });
  }

  /* ------------------------------- 模式 ------------------------------- */
  function setMode(mode) {
    if (!st || !MODES[mode]) return;
    var prevDefault = MODES[st.mode].prompt;
    st.mode = mode;
    var txt = $('mksPrompt');
    if (!txt.value.trim() || txt.value.trim() === prevDefault.trim()) {
      txt.value = MODES[mode].prompt;
    }
    Array.prototype.forEach.call(modal.querySelectorAll('[data-mks-mode]'), function (b) {
      b.classList.toggle('on', b.getAttribute('data-mks-mode') === mode);
    });
    var maskPane = modal.querySelector('[data-pane="mask"]');
    var padPane = modal.querySelector('[data-pane="pad"]');
    var isPad = MODES[mode].kind === 'pad';
    if (maskPane) maskPane.hidden = isPad;
    if (padPane) padPane.hidden = !isPad;
    $('mksRun').textContent = MODES[mode].action;
    $('mksHeadNote').textContent = MODES[mode].note;
    if (!isPad) {
      $('mksNote').innerHTML = '左键涂抹 = 选中（红）· 右键/橡皮擦回 · <b>B</b> 画笔 <b>E</b> 橡皮 <b>[ ]</b> 调笔刷';
    }
    st.ratio = st.ratio || 'free';
    paintChips();
    layout();
    syncInfo();
  }

  function setTool(tool) {
    if (!st) return;
    st.tool = tool;
    Array.prototype.forEach.call(modal.querySelectorAll('[data-mks-tool]'), function (b) {
      b.classList.toggle('on', b.getAttribute('data-mks-tool') === tool);
    });
    $('mksStage').style.cursor = tool === 'erase' ? 'cell' : 'crosshair';
  }

  /* ------------------------------- 布局 ------------------------------- */
  function layout() {
    if (!st || !st.img) return;
    var wrap = $('mksWrap');
    var availW = Math.max(200, wrap.clientWidth - 24);
    var availH = Math.max(160, wrap.clientHeight - 24);
    var g = st.g;

    if (MODES[st.mode].kind === 'pad') {
      var pad = padPx();
      var total = padTotal();
      var totalW = Math.max(32, total.w);
      var totalH = Math.max(32, total.h);
      /* 拖边时锁住比例：否则每帧重算 scale，画布会跟着手一起缩放，手感像在追鼠标 */
      g.scale = (st.drag && st.drag.scale) || Math.min(availW / totalW, availH / totalH, 1.2);
      g.dw = Math.round(totalW * g.scale);
      g.dh = Math.round(totalH * g.scale);
      g.ox = Math.round(pad.left * g.scale);
      g.oy = Math.round(pad.top * g.scale);
    } else {
      g.scale = Math.min(availW / st.w, availH / st.h, 1.6);
      g.dw = Math.max(32, Math.round(st.w * g.scale));
      g.dh = Math.max(32, Math.round(st.h * g.scale));
      g.ox = 0;
      g.oy = 0;
    }
    var stage = $('mksStage');
    stage.style.width = g.dw + 'px';
    stage.style.height = g.dh + 'px';
    setCanvasSize($('mksImg'), g.dw, g.dh);
    setCanvasSize($('mksMask'), g.dw, g.dh);
    $('mksMask').hidden = MODES[st.mode].kind === 'pad';
    if (MODES[st.mode].kind === 'pad') repaintPad();
    else repaintMask();
    syncInfo();
  }

  function setCanvasSize(cv, w, h) {
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    cv.width = Math.max(1, Math.round(w * dpr));
    cv.height = Math.max(1, Math.round(h * dpr));
    cv.style.width = w + 'px';
    cv.style.height = h + 'px';
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  }

  /* ------------------------------- 绘制 ------------------------------- */
  function repaintMask() {
    if (!st || !st.img) return;
    var g = st.g;
    var ctx = $('mksImg').getContext('2d');
    ctx.clearRect(0, 0, g.dw, g.dh);
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(st.img, 0, 0, g.dw, g.dh);

    var mv = $('mksMask').getContext('2d');
    mv.clearRect(0, 0, g.dw, g.dh);
    mv.drawImage(st.mask, 0, 0, g.dw, g.dh);
    /* 用 source-in 把蒙版整体染成品牌红，避免每帧做一份 tint 画布 */
    mv.globalCompositeOperation = 'source-in';
    mv.fillStyle = 'rgba(255,72,96,.95)';
    mv.fillRect(0, 0, g.dw, g.dh);
    mv.globalCompositeOperation = 'source-over';

    /* 矩形 / 套索的进行中预览 */
    if (st.rect && st.rect.live) {
      mv.strokeStyle = 'rgba(255,255,255,.9)';
      mv.lineWidth = 1;
      mv.setLineDash([5, 4]);
      mv.strokeRect(st.rect.x * g.scale, st.rect.y * g.scale,
        st.rect.w * g.scale, st.rect.h * g.scale);
      mv.setLineDash([]);
    }
    if (st.lasso && st.lasso.length > 1) {
      mv.beginPath();
      st.lasso.forEach(function (p, i) {
        var x = p.x * g.scale, y = p.y * g.scale;
        if (i) mv.lineTo(x, y); else mv.moveTo(x, y);
      });
      mv.strokeStyle = 'rgba(255,255,255,.9)';
      mv.lineWidth = 1;
      mv.setLineDash([5, 4]);
      mv.stroke();
      mv.setLineDash([]);
    }
  }

  function repaintPad() {
    if (!st || !st.img) return;
    var g = st.g;
    var ctx = $('mksImg').getContext('2d');
    ctx.clearRect(0, 0, g.dw, g.dh);
    /* 外补区：灰底 + 斜纹，和节点里的「外补颜色 #808080」是同一个语义 */
    ctx.fillStyle = 'rgba(128,128,128,.42)';
    ctx.fillRect(0, 0, g.dw, g.dh);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, g.dw, g.dh);
    ctx.clip();
    ctx.strokeStyle = 'rgba(255,255,255,.05)';
    ctx.lineWidth = 1;
    for (var x = -g.dh; x < g.dw; x += 14) {
      ctx.beginPath();
      ctx.moveTo(x, 0); ctx.lineTo(x + g.dh, g.dh); ctx.stroke();
    }
    ctx.restore();

    var iw = st.w * g.scale, ih = st.h * g.scale;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(st.img, g.ox, g.oy, iw, ih);
    ctx.strokeStyle = 'rgba(120,220,255,.9)';
    ctx.lineWidth = 1;
    ctx.strokeRect(g.ox + .5, g.oy + .5, iw - 1, ih - 1);

    /* 图片中心画一个四向拖拽手柄：告诉用户「图片可以拖」 */
    var cx = g.ox + iw / 2, cy = g.oy + ih / 2;
    ctx.save();
    ctx.fillStyle = 'rgba(0,0,0,.4)';
    ctx.beginPath(); ctx.arc(cx, cy, 13, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = 'rgba(255,255,255,.92)';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(cx - 5, cy); ctx.lineTo(cx + 5, cy);
    ctx.moveTo(cx, cy - 5); ctx.lineTo(cx, cy + 5);
    ctx.stroke();
    ctx.restore();

    /* 四边数值：贴着画布边缘写，和截图里那块可视化画板一个读法 */
    var pad = st.pads;
    ctx.font = '11px system-ui, -apple-system, "Segoe UI", sans-serif';
    ctx.fillStyle = 'rgba(255,255,255,.86)';
    ctx.textAlign = 'center';
    if (g.oy > 14) ctx.fillText(pad.top + '%', g.dw / 2, Math.max(12, g.oy / 2));
    if (g.dh - (g.oy + ih) > 14) {
      ctx.fillText(pad.bottom + '%', g.dw / 2, g.oy + ih + (g.dh - g.oy - ih) / 2 + 4);
    }
    ctx.textAlign = 'left';
    if (g.ox > 26) ctx.fillText(pad.left + '%', Math.max(3, g.ox / 2 - 10), g.oy + ih / 2);
    ctx.textAlign = 'right';
    var rightW = g.dw - (g.ox + iw);
    if (rightW > 26) ctx.fillText(pad.right + '%', g.dw - Math.max(3, rightW / 2 - 10), g.oy + ih / 2);

    var total = padTotal();
    var totalW = total.w, totalH = total.h;
    ctx.textAlign = 'right';
    ctx.fillStyle = 'rgba(255,255,255,.75)';
    ctx.font = '11.5px system-ui, -apple-system, "Segoe UI", sans-serif';
    ctx.fillText(totalW + ' × ' + totalH, g.dw - 8, g.dh - 8);
    $('mksNote').innerHTML = '棋盘格 = 输出画布 · <b>拖图片调整位置</b> · 拖四边改画布大小';
  }

  /* ------------------------------ 蒙版操作 ------------------------------ */
  function maskHasInk() {
    if (!st || !st.mask) return false;
    var probe = document.createElement('canvas');
    probe.width = 128;
    probe.height = Math.max(1, Math.round(128 * st.h / st.w));
    var c = probe.getContext('2d');
    c.drawImage(st.mask, 0, 0, probe.width, probe.height);
    var data = c.getImageData(0, 0, probe.width, probe.height).data;
    for (var i = 3; i < data.length; i += 4) if (data[i] > 8) return true;
    return false;
  }

  function clearMask() {
    if (!st) return;
    st.mctx.clearRect(0, 0, st.w, st.h);
    st.ops = [];
    repaintMask();
    syncInfo();
  }

  function invertMask() {
    if (!st || !st.mask) return;
    var img = st.mctx.getImageData(0, 0, st.w, st.h);
    var d = img.data;
    for (var i = 0; i < d.length; i += 4) {
      var a = d[i + 3];
      d[i] = 255; d[i + 1] = 255; d[i + 2] = 255;
      d[i + 3] = 255 - a;
    }
    st.mctx.putImageData(img, 0, 0);
    /* 反选是「当前结果的函数」，用它当基线：旧笔画全部折叠掉，撤销仍可用 */
    st.ops = [{ t: 'raw', data: st.mctx.getImageData(0, 0, st.w, st.h) }];
    repaintMask();
    syncInfo();
  }

  function applyOp(op) {
    var c = st.mctx;
    c.save();
    if (op.t === 'brush') {
      c.globalCompositeOperation = op.erase ? 'destination-out' : 'source-over';
      c.strokeStyle = '#fff';
      c.fillStyle = '#fff';
      c.lineWidth = op.size;
      c.lineCap = 'round';
      c.lineJoin = 'round';
      var pts = op.pts;
      if (pts.length === 1) {
        c.beginPath();
        c.arc(pts[0].x, pts[0].y, op.size / 2, 0, Math.PI * 2);
        c.fill();
      } else {
        c.beginPath();
        c.moveTo(pts[0].x, pts[0].y);
        for (var i = 1; i < pts.length; i++) c.lineTo(pts[i].x, pts[i].y);
        c.stroke();
      }
    } else if (op.t === 'rect') {
      c.globalCompositeOperation = op.erase ? 'destination-out' : 'source-over';
      c.fillStyle = '#fff';
      c.fillRect(op.x, op.y, op.w, op.h);
    } else if (op.t === 'lasso') {
      c.globalCompositeOperation = op.erase ? 'destination-out' : 'source-over';
      c.fillStyle = '#fff';
      c.beginPath();
      op.pts.forEach(function (p, i) {
        if (i) c.lineTo(p.x, p.y); else c.moveTo(p.x, p.y);
      });
      c.closePath();
      c.fill();
    } else if (op.t === 'raw' && op.data) {
      c.putImageData(op.data, 0, 0);
    } else if (op.t === 'clear') {
      c.clearRect(0, 0, st.w, st.h);
    }
    c.restore();
  }

  function replay() {
    st.mctx.clearRect(0, 0, st.w, st.h);
    st.ops.forEach(applyOp);
    repaintMask();
    syncInfo();
  }

  function undo() {
    if (!st || !st.ops.length) { toast('没有可撤销的笔画'); return; }
    st.ops.pop();
    replay();
  }

  /* 导出合成图：原图 + 选区 alpha=0（羽化按像素模糊 alpha 边） */
  function exportComposite() {
    var m = mt();
    var c = document.createElement('canvas');
    c.width = st.w;
    c.height = st.h;
    var x = c.getContext('2d');
    x.drawImage(st.img, 0, 0);
    x.globalCompositeOperation = 'destination-out';
    if (st.feather > 0) x.filter = 'blur(' + st.feather + 'px)';
    x.drawImage(st.mask, 0, 0);
    x.filter = 'none';
    x.globalCompositeOperation = 'source-over';
    return m.canvasToBlob(c);
  }

  /* 黑白蒙版图（白 = 选区），给需要独立蒙版的链路用 */
  function exportMaskImage() {
    var m = mt();
    var c = document.createElement('canvas');
    c.width = st.w;
    c.height = st.h;
    var x = c.getContext('2d');
    x.fillStyle = '#000';
    x.fillRect(0, 0, st.w, st.h);
    var src = st.mask;
    var tint = document.createElement('canvas');
    tint.width = st.w; tint.height = st.h;
    var tc = tint.getContext('2d');
    tc.drawImage(src, 0, 0);
    tc.globalCompositeOperation = 'source-in';
    tc.fillStyle = '#fff';
    tc.fillRect(0, 0, st.w, st.h);
    x.drawImage(tint, 0, 0);
    return m.canvasToBlob(c);
  }

  /* ------------------------------ 扩图参数 ------------------------------ */
  function padPx() {
    var p = st.pads, w = st.w, h = st.h;
    return {
      left: Math.round(p.left * w / 100),
      right: Math.round(p.right * w / 100),
      top: Math.round(p.top * h / 100),
      bottom: Math.round(p.bottom * h / 100)
    };
  }

  /* 输出画布总尺寸：用百分比「和」一次性换算，不用四边各自 round 后相加。
     否则 20%+20% 各自取整，与 25%+15% 各自取整可能差 1px，拖图时读数会跳。
     后端节点收的也是百分比，和不变 ⇒ 真实输出尺寸本就不变，读数要跟它一致。 */
  function padTotal() {
    var p = st.pads;
    return {
      w: st.w + Math.round((p.left + p.right) * st.w / 100),
      h: st.h + Math.round((p.top + p.bottom) * st.h / 100)
    };
  }

  /* 拖图片本体的几何：屏幕位移 → 成对改对边 pad。
     关键不变量：left+right 与 top+bottom 的和恒定 ⇒ 输出画布总尺寸不变，
     g.ox/g.oy 随 left/top 移动 ⇒ 看起来就是图片在固定棋盘格里平移。
     单边 clamp 时按「和」反推对边可用区间，保证对边也落在 [-90,300]。
     纯函数，挂到 API 上供回归测试直接验算。 */
  function padShift(pads, dxPx, dyPx, scale, w, h) {
    var sx = pads.left + pads.right, sy = pads.top + pads.bottom;
    var loX = Math.max(-90, sx - 300), hiX = Math.min(300, sx + 90);
    var loY = Math.max(-90, sy - 300), hiY = Math.min(300, sy + 90);
    var nl = clamp(Math.round(pads.left + dxPx / scale / w * 100), loX, hiX);
    var nt = clamp(Math.round(pads.top + dyPx / scale / h * 100), loY, hiY);
    return { left: nl, right: sx - nl, top: nt, bottom: sy - nt };
  }

  function shiftImage(dxPx, dyPx, base) {
    var g = st.g;
    st.pads = padShift(base || st.pads, dxPx, dyPx, g.scale, st.w, st.h);
    st.ratio = 'free';
    paintChips();
    ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
      $('mksPad' + k).value = st.pads[k.toLowerCase()];
    });
    repaintPad();
    syncInfo();
  }

  function paintChips() {
    if (!modal) return;
    Array.prototype.forEach.call(modal.querySelectorAll('[data-mks-ratio]'), function (b) {
      b.classList.toggle('on', b.getAttribute('data-mks-ratio') === (st && st.ratio));
    });
  }

  function applyRatio(key) {
    if (!st) return;
    var hit = ratioStops.filter(function (r) { return r.k === key; })[0];
    if (!hit) return;
    st.ratio = key;
    paintChips();
    if (!hit.r) { repaintPad(); return; }
    var W = st.w, H = st.h;
    var extraW = Math.max(0, Math.round(H * hit.r) - W);
    var extraH = Math.max(0, Math.round(W / hit.r) - H);
    var pl = Math.round(extraW / 2 / W * 100);
    var pt = Math.round(extraH / 2 / H * 100);
    st.pads = { left: pl, right: pl, top: pt, bottom: pt };
    ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
      var v = st.pads[k.toLowerCase()];
      $('mksPad' + k).value = v;
    });
    layout();
  }

  function syncInfo() {
    if (!st || !modal || !st.w) return;
    var info = $('mksInfo');
    if (!info) return;
    if (MODES[st.mode].kind === 'pad') {
      var px = padPx();
      var total = padTotal();
      info.textContent = '原图 ' + st.w + '×' + st.h + ' → ' + total.w + '×' + total.h;
      var read = $('mksPadInfo');
      if (read) {
        read.innerHTML =
          '<div><span>输出画布</span><b>' + total.w + ' × ' + total.h + '</b></div>' +
          '<div><span>上 / 下</span><b>' + px.top + ' / ' + px.bottom + ' px</b></div>' +
          '<div><span>左 / 右</span><b>' + px.left + ' / ' + px.right + ' px</b></div>';
      }
    } else {
      info.textContent = '原图 ' + st.w + '×' + st.h + ' · ' +
        (st.ops.length ? st.ops.length + ' 步选区' : '还没涂选区');
    }
  }

  /* ------------------------------ 指针交互 ------------------------------ */
  function pointOf(ev) {
    var r = $('mksStage').getBoundingClientRect();
    var g = st.g;
    return {
      x: clamp((ev.clientX - r.left - g.ox) / g.scale, 0, st.w),
      y: clamp((ev.clientY - r.top - g.oy) / g.scale, 0, st.h)
    };
  }

  function onDown(ev) {
    if (!st || !st.img || st.busy) return;
    if (ev.button !== 0) return;
    ev.preventDefault();
    $('mksStage').setPointerCapture && ev.currentTarget.setPointerCapture(ev.pointerId);

    if (MODES[st.mode].kind === 'pad') {
      var r = $('mksStage').getBoundingClientRect();
      var g = st.g;
      var px = ev.clientX - r.left, py = ev.clientY - r.top;
      var iw = st.w * g.scale, ih = st.h * g.scale;
      var near = 14;
      var dL = Math.abs(px - g.ox), dR = Math.abs(px - (g.ox + iw));
      var dT = Math.abs(py - g.oy), dB = Math.abs(py - (g.oy + ih));
      var best = null, bestD = near;
      if (dL < bestD) { best = 'left'; bestD = dL; }
      if (dR < bestD) { best = 'right'; bestD = dR; }
      if (dT < bestD) { best = 'top'; bestD = dT; }
      if (dB < bestD) { best = 'bottom'; bestD = dB; }
      /* 没碰到四边、但落在图片内部 → 拖图片在画布里平移（改四边 pad 的和不变） */
      if (!best && px > g.ox && px < g.ox + iw && py > g.oy && py < g.oy + ih) {
        best = 'image';
      }
      if (!best) return;
      st.drag = { edge: best, x: ev.clientX, y: ev.clientY, scale: g.scale, pads: {
        left: st.pads.left, right: st.pads.right, top: st.pads.top, bottom: st.pads.bottom } };
      $('mksStage').classList.add('panning');
      return;
    }

    var p = pointOf(ev);
    if (st.tool === 'brush' || st.tool === 'erase') {
      st.cur = { t: 'brush', pts: [p], size: st.size, erase: st.tool === 'erase' };
      st.last = p;
      applyOp(st.cur);
      repaintMask();
    } else if (st.tool === 'rect') {
      st.rect = { x: p.x, y: p.y, w: 0, h: 0, live: true };
    } else if (st.tool === 'lasso') {
      st.lasso = [p];
    }
  }

  function onMove(ev) {
    if (!st || !st.img) return;
    if (!st.drag && MODES[st.mode].kind === 'pad') {
      /* 悬停在图片内部时给 move 光标，提示「这块可以拖」 */
      var r0 = $('mksStage').getBoundingClientRect();
      var g0 = st.g;
      var hx = ev.clientX - r0.left, hy = ev.clientY - r0.top;
      var inside = hx > g0.ox && hx < g0.ox + st.w * g0.scale &&
        hy > g0.oy && hy < g0.oy + st.h * g0.scale;
      $('mksStage').classList.toggle('mks-drag-image', !!inside);
    }
    if (st.drag) {
      var g = st.g;
      var dx = (ev.clientX - st.drag.x) / g.scale;
      var dy = (ev.clientY - st.drag.y) / g.scale;
      var pads = st.drag.pads;
      var key = st.drag.edge;
      if (key === 'image') {
        /* shiftImage 收屏幕增量（内部按 scale 折回原图像素），基准取按下时的 pads */
        shiftImage(ev.clientX - st.drag.x, ev.clientY - st.drag.y, pads);
        return;
      }
      var pct = key === 'left' || key === 'right'
        ? dx / st.w * 100 * (key === 'left' ? -1 : 1)
        : dy / st.h * 100 * (key === 'top' ? -1 : 1);
      st.pads[key] = clamp(Math.round((pads[key] + pct) / 5) * 5, -90, 300);
      st.ratio = 'free';
      paintChips();
      $('mksPad' + key.charAt(0).toUpperCase() + key.slice(1)).value = st.pads[key];
      layout();
      return;
    }
    if (st.rect && st.rect.live) {
      var p = pointOf(ev);
      st.rect.w = p.x - st.rect.x;
      st.rect.h = p.y - st.rect.y;
      repaintMask();
      return;
    }
    if (st.lasso) {
      var q = pointOf(ev);
      var last = st.lasso[st.lasso.length - 1];
      if (Math.abs(q.x - last.x) + Math.abs(q.y - last.y) > 2) st.lasso.push(q);
      repaintMask();
      return;
    }
    if (!st.cur) return;
    var p2 = pointOf(ev);
    if (st.last && Math.abs(p2.x - st.last.x) + Math.abs(p2.y - st.last.y) < 0.6) return;
    st.cur.pts.push(p2);
    st.last = p2;
    applyOp({ t: 'brush', pts: st.cur.pts.slice(-2), size: st.size, erase: st.tool === 'erase' });
    repaintMask();
  }

  function onUp() {
    if (!st) return;
    if (st.drag) { st.drag = null; $('mksStage').classList.remove('panning'); syncInfo(); return; }
    if (st.rect && st.rect.live) {
      var r = st.rect;
      st.rect = null;
      var x = Math.min(r.x, r.x + r.w), y = Math.min(r.y, r.y + r.h);
      var w = Math.abs(r.w), h = Math.abs(r.h);
      if (w >= 2 && h >= 2) {
        st.ops.push({ t: 'rect', x: x, y: y, w: w, h: h });
        applyOp({ t: 'rect', x: x, y: y, w: w, h: h });
      }
      repaintMask();
      syncInfo();
      return;
    }
    if (st.lasso) {
      var pts = st.lasso;
      st.lasso = null;
      if (pts.length > 2) {
        st.ops.push({ t: 'lasso', pts: pts });
        applyOp({ t: 'lasso', pts: pts });
      }
      repaintMask();
      syncInfo();
      return;
    }
    if (st.cur) {
      if (st.cur.pts.length) st.ops.push(st.cur);
      st.cur = null;
      st.last = null;
      repaintMask();
      syncInfo();
    }
  }

  /* ------------------------------ 动作分发 ------------------------------ */
  function doAction(act) {
    if (!st) return;
    if (act === 'undo') undo();
    else if (act === 'invert') invertMask();
    else if (act === 'clear') clearMask();
    else if (act === 'import') $('mksFile').click();
    else if (act === 'save') saveMaskNode();
    else if (act === 'pad-reset') {
      st.pads = { left: 20, right: 20, top: 20, bottom: 20 };
      st.ratio = 'free';
      ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
        $('mksPad' + k).value = st.pads[k.toLowerCase()];
      });
      paintChips();
      layout();
    } else if (act === 'pad-symmetric') {
      /* 对称：取较大的一边，画布会变大（老「对称」语义，保留） */
      var lr = Math.max(st.pads.left, st.pads.right);
      var tb = Math.max(st.pads.top, st.pads.bottom);
      st.pads = { left: lr, right: lr, top: tb, bottom: tb };
      st.ratio = 'free';
      ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
        $('mksPad' + k).value = st.pads[k.toLowerCase()];
      });
      paintChips();
      layout();
    } else if (act === 'pad-center') {
      /* 居中：左右/上下和不变（画布大小不变），把图片放回正中 */
      var sx = st.pads.left + st.pads.right, sy = st.pads.top + st.pads.bottom;
      var halfX = Math.floor(sx / 2), halfY = Math.floor(sy / 2);
      st.pads = { left: halfX, right: sx - halfX, top: halfY, bottom: sy - halfY };
      st.ratio = 'free';
      ['Top', 'Bottom', 'Left', 'Right'].forEach(function (k) {
        $('mksPad' + k).value = st.pads[k.toLowerCase()];
      });
      paintChips();
      repaintPad();
      syncInfo();
    }
  }

  /* 把一张 PNG 当蒙版：有 alpha 用 alpha（不透明 = 保留），否则用亮度 */
  function onMaskFile() {
    var input = $('mksFile');
    var file = input.files && input.files[0];
    input.value = '';
    if (!file || !st) return;
    var url = URL.createObjectURL(file);
    mt().loadImage(url).then(function (img) {
      URL.revokeObjectURL(url);
      var c = document.createElement('canvas');
      c.width = st.w;
      c.height = st.h;
      var x = c.getContext('2d');
      x.drawImage(img, 0, 0, st.w, st.h);
      var data = x.getImageData(0, 0, st.w, st.h);
      var d = data.data;
      var hasAlpha = false;
      for (var i = 3; i < d.length; i += 4) {
        if (d[i] < 250) { hasAlpha = true; break; }
      }
      var out = x.createImageData(st.w, st.h);
      for (var j = 0; j < d.length; j += 4) {
        var sel = hasAlpha
          ? d[j + 3] > 127
          : (d[j] * 0.299 + d[j + 1] * 0.587 + d[j + 2] * 0.114) > 127;
        out.data[j] = 255; out.data[j + 1] = 255; out.data[j + 2] = 255;
        out.data[j + 3] = sel ? 255 : 0;
      }
      st.mctx.putImageData(out, 0, 0);
      st.ops = [{ t: 'raw', data: st.mctx.getImageData(0, 0, st.w, st.h) }];
      repaintMask();
      syncInfo();
      toast(hasAlpha ? '已按透明通道导入蒙版' : '已按亮色区域导入蒙版');
    }).catch(function () {
      URL.revokeObjectURL(url);
      toast('这张图读不出来', true);
    });
  }

  /* ------------------------------ 提交任务 ------------------------------ */
  function seedValue() {
    var raw = $('mksSeed').value.trim();
    if (!raw || Number(raw) < 0) return rnd(2147483000);
    return Math.floor(Number(raw));
  }

  function setStatus(text, kind) {
    var el = $('mksStatus');
    if (!el) return;
    el.className = 'mks-status' + (kind ? ' ' + kind : '');
    el.innerHTML = text || '';
  }

  function setBusy(on) {
    if (!st) return;
    st.busy = !!on;
    $('mksRun').disabled = !!on;
    $('mksRun').textContent = on ? '生成中…' : MODES[st.mode].action;
  }

  function fail(err) {
    setBusy(false);
    var msg = err && err.message ? err.message : String(err || '任务失败');
    setStatus('失败：' + msg, 'bad');
    toast('生成失败：' + msg, true);
  }

  function run() {
    if (!st || st.busy) return;
    var mode = MODES[st.mode];
    if (!window.__mt || !window.__mt.uploadBlob) { toast('媒体工具还没加载，刷新后再试', true); return; }
    var prompt = $('mksPrompt').value.trim();
    if (!prompt) { toast('先写一句要做什么（提示词不能空）', true); return; }
    ensureModels().then(function (ids) {
      if (!st) return;
      if (ids && !ids[mode.model]) {
        toast('没找到「' + mode.label + '」模型（' + mode.model + '），先去 AI 应用页确认它已接入', true);
        return;
      }
      proceed(mode, prompt);
    });
  }

  /* 图片节点的「放大 / 高清修复」快捷入口：不开蒙版弹窗，直接把当前这张图
     送去做一道处理。两条放大工作流共用 submit / poll / finish —— 轮询、
     产物落盘、派生节点只有一份实现，不再为「工具」另写一条通道。
       builtin/upscale-esrgan         本地 ESRGAN 4x，秒级，纯放大
       builtin/upscale-vosr2-seedvr2  VOSR2 放大 + SeedVR2 一步修复，按目标长边出图
     参数由调用方给（opts.long_side），没给就吃模板自己的默认长边。
     没有界面状态可依赖：setStatus / setBusy 在弹窗未打开时是空操作，
     进度与结果统一走 toast。 */
  function upscaleQuick(nodeId, opts) {
    var o = opts || {};
    var modelId = o.model || 'builtin/upscale-esrgan';
    var node = nodeOf(nodeId);
    if (!node) { toast('找不到这个节点，刷新后再试', true); return null; }
    var url = nodeImageUrl(node);
    if (!url) { toast('这个节点还没有图片', true); return null; }
    return ensureModels().then(function (map) {
      if (map && !map[modelId]) {
        toast('目录里还没有这个放大模板，刷新后再试', true);
        return null;
      }
      var params = {};
      if (o.long_side) params.c_long_side = Number(o.long_side);
      var label = o.label || '超分';
      toast(label + '已排队，出图后会自动落成新节点');
      /* 快捷放大不开弹窗，渠道取节点上钉的那台，不偷偷改用它处的选择 */
      return submit({ model: modelId, label: label, kind: 'image',
                      resultLabel: o.resultLabel || '超分 4x' },
                    params, url, '', node, String(node.channelId || ''));
    });
  }

  function ensureModels() {
    if (modelPromise) return modelPromise;
    modelPromise = fetch('/api/gen/models').then(function (r) { return r.json(); })
      .then(function (data) {
        var map = {};
        (data && data.models || []).forEach(function (m) { if (m && m.id) map[m.id] = m; });
        return map;
      })
      .catch(function () { modelPromise = null; return null; });   // 拉不到就别拦
    return modelPromise;
  }

  function proceed(mode, prompt) {
    if (!st.img) { toast('底图还在加载，稍等一下再点', true); return; }
    var params = {
      seed: seedValue(),
      c_max_size: st.maxSide
    };
    /* 上传 / 轮询期间用户可能把弹窗关了（st 被置空）：先把宿主节点与渠道抓住，
       结果回来照样能落成新节点，不会因为关闭而丢产物或丢用户刚选的渠道。 */
    var host = st.node;
    var channelId = st.channelId || '';

    if (mode.kind === 'mask') {
      if (!maskHasInk()) { toast('先在图上涂出要处理的区域', true); return; }
      setBusy(true);
      setStatus('<i class="mks-spin"></i>正在上传蒙版…', 'run');
      exportComposite()
        .then(function (blob) { return window.__mt.uploadBlob(blob, 'mask-' + Date.now() + '.png'); })
        .then(function (file) { submit(mode, params, file.url, prompt, host, channelId); })
        .catch(fail);
    } else {
      var sum = st.pads.left + st.pads.right + st.pads.top + st.pads.bottom;
      if (!sum) { toast('至少给一边留出扩图空间（负值是向内裁）', true); return; }
      params.c_pad_left = st.pads.left;
      params.c_pad_right = st.pads.right;
      params.c_pad_top = st.pads.top;
      params.c_pad_bottom = st.pads.bottom;
      setBusy(true);
      setStatus('<i class="mks-spin"></i>正在准备底图…', 'run');
      ensureAssetUrl(st.url)
        .then(function (assetUrl) { submit(mode, params, assetUrl, prompt, host, channelId); })
        .catch(fail);
    }
  }

  function submit(mode, params, imageUrl, prompt, hostNode, channelId) {
    setStatus('<i class="mks-spin"></i>排队中…', 'run');
    var body = {
      model_id: mode.model,
      prompt: prompt,
      params: params,
      refs: { images: [{ slot: 'input_image', url: imageUrl }] },
      /* 空串 = 跟随全局默认（后端 app_exec.resolve_run 同一口径） */
      channel_id: channelId || '',
      snapshot: { node_id: (hostNode && hostNode.id) || '', label: mode.label, seed: params.seed }
    };
    return fetch('/api/gen/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data && data.detail ? data.detail : 'HTTP ' + res.status);
        return data;
      });
    }).then(function (task) {
      if (!task || !task.task_id) throw new Error('提交没有返回任务号');
      return poll(task.task_id);
    }).then(function (row) {
      return finish(row, mode, hostNode);
    }).catch(fail);
  }

  function poll(id) {
    return new Promise(function (resolve, reject) {
      var tries = 0;
      (function tick() {
        fetch('/api/gen/tasks/' + encodeURIComponent(id))
          .then(function (r) { return r.json(); })
          .then(function (row) {
            var status = row && row.status;
            if (status === 'succeeded') return resolve(row);
            if (status === 'failed' || status === 'cancelled') {
              return reject(new Error((row && row.error) || '任务失败'));
            }
            var prog = row && row.progress;
            var text = '生成中…';
            if (prog && prog.state === 'queued' && prog.queue_position) {
              text = '排队中 · 第 ' + prog.queue_position + ' 位';
            } else if (prog && typeof prog.value === 'number') {
              text = '生成中 · ' + Math.round(prog.value) + '%';
            }
            setStatus('<i class="mks-spin"></i>' + text, 'run');
            if (++tries > 1200) return reject(new Error('等太久了，先去看看任务列表'));
            setTimeout(tick, 1500);
          })
          .catch(function () {
            if (++tries > 1200) return reject(new Error('拿不到任务进度'));
            setTimeout(tick, 2500);
          });
      })();
    });
  }

  function finish(row, mode, hostNode) {
    var images = (row && row.result && row.result.images) || [];
    var url = images[0] || '';
    if (!url) throw new Error('任务成功但没有返回图片');
    var m = mt();
    return m.loadImage(url).then(function (img) {
      var label = mode.resultLabel ||
        (mode.label + ' · ' + (mode.kind === 'pad' ? '扩图' : '选区'));
      var node = m.derive(hostNode || (st && st.node), { url: url, kind: 'image' }, label,
        { w: img.naturalWidth, h: img.naturalHeight });
      setBusy(false);
      setStatus('已完成');
      if (node) {
        toast(label + '完成，已落到新节点');
        close();
      } else {
        toast('图片已生成，但没能新建节点（画布可能还没就绪）', true);
      }
      return node;
    });
  }

  /* 蒙版存成节点：白 = 选区，黑 = 保留；给需要独立蒙版图的链路用 */
  function saveMaskNode() {
    if (!st || !st.mask) return;
    if (!maskHasInk()) { toast('选区是空的，先涂两笔', true); return; }
    var host = st.node;                 // 存盘期间可能被关掉，先把宿主抓住
    setStatus('正在保存蒙版…', 'run');
    exportMaskImage()
      .then(function (blob) { return mt().uploadBlob(blob, 'mks-mask-' + Date.now() + '.png'); })
      .then(function (file) {
        return mt().loadImage(file.url).then(function (img) {
          var node = mt().derive(host, { url: file.url, kind: 'image' }, '蒙版 · 选区',
            { w: img.naturalWidth, h: img.naturalHeight });
          setStatus('');
          if (node) toast('蒙版已存成节点');
        });
      })
      .catch(function (err) {
        setStatus('保存失败：' + (err && err.message ? err.message : err), 'bad');
      });
  }

  /* ------------------------------- 键盘 ------------------------------- */
  function onKey(e) {
    if (!modal || modal.hidden) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); return; }
    var tag = (e.target && e.target.tagName) || '';
    var typing = tag === 'INPUT' || tag === 'TEXTAREA';
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); run(); return; }
    if ((e.ctrlKey || e.metaKey) && (e.key === 'z' || e.key === 'Z')) {
      e.preventDefault(); undo(); return;
    }
    if (typing) return;
    var k = e.key.toLowerCase();
    if (k === 'b') setTool('brush');
    else if (k === 'e') setTool('erase');
    else if (k === 'r') setTool('rect');
    else if (k === 'l') setTool('lasso');
    else if (k === '[' || k === ']') {
      st.size = clamp(st.size + (k === '[' ? -6 : 6), 6, 240);
      $('mksSize').value = st.size;
      $('mksSizeVal').textContent = st.size + 'px';
    }
  }

  function boot() {
    if (window.__maskstudio) return;
    injectCss();
    window.__maskstudio = {
      version: VERSION,
      open: open,
      close: close,
      modes: Object.keys(MODES),
      padShift: padShift,
      channelOptions: channelOptions,
      upscale: upscaleQuick
    };
  }

  /* 画布补丁层的惯例：canvas-*.css 由各自脚本运行时注入，h3.html 只留基线那两张 */
  function injectCss() {
    if (document.querySelector('link[data-mks-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/css/canvas-mask-studio.css';
    link.setAttribute('data-mks-css', '1');
    document.head.appendChild(link);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
