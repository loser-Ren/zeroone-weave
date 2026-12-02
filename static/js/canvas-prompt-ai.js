/* canvas-prompt-ai.js —— 节点提示词框的 AI 联动（不改 h3-canvas.js 基线）
 *
 * 画布有两个提示词入口，用户真正常用的是 dock 的轻量 textarea：
 *   1. dock（window.__nd）：单击节点 → .nd-dock textarea.nd-prompt，写回 __h3.setPromptOf；
 *   2. 完整面板：只在「参数」入口打开，#promptBox 富文本。
 * 两个入口都挂同一排 AI 动作（扩写 / 适配 / 翻译 / 润色 + 撤销），
 * 复用同一份后端 /api/prompt-tasks，模型从 /api/agents 读已配置的大模型。
 *
 * R3：只操作 DOM + window.__h3 / window.__nd 导出接口，基线一行不动。
 * R16：样式戳走 __ASSET_V__，源码不写版本号。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-prompt-ai.css?v=' + (window.__ASSET_V__ || '');
  var KEY_MODEL = 'cpa.model';
  var KEY_LANG = 'cpa.lang';
  var KEY_EXTRA = 'cpa.extra';
  var KEY_SKILL = 'cpa.skill';
  var bus = new WeakMap();          // node -> { running, act }，同一节点只跑一个任务
  var cache = null;                 // { at, agents }
  var skillCache = null;            // 提示词技能清单（/api/prompt-skills）
  var bars = [];                    // 两个入口的动作条
  var observers = [];

  function h3() { return window.__h3 || null; }
  function nd() { return window.__nd || null; }
  function panelNode() {
    var h = h3();
    return h && h.state && h.state.panelId ? h.nodeById(h.state.panelId) : null;
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function notify(msg, bad) {
    var h = h3();
    if (h && h.toast) h.toast(msg, !!bad);
  }
  /* 额外约束存在 localStorage：两个入口共享，重开画布还在。
     点「AI 扩写 / H3 适配」先弹窗让用户填，确认后才发请求。 */
  function loadExtra() {
    try { return localStorage.getItem(KEY_EXTRA) || ''; } catch (e) { return ''; }
  }
  function saveExtra(v) {
    try { localStorage.setItem(KEY_EXTRA, v); } catch (e) { }
  }
  function injectCss() {
    if (document.querySelector('link[data-cpa-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet'; link.href = CSS_HREF; link.setAttribute('data-cpa-css', '1');
    document.head.appendChild(link);
  }

  /* --------------------------- 已配置的大模型 --------------------------- */
  function candidates() {
    var now = Date.now();
    if (cache && now - cache.at < 60000) return Promise.resolve(cache.agents);
    return fetch('/api/agents').then(function (r) { return r.json(); }).then(function (box) {
      var rows = (box.agents || []).filter(function (a) {
        return a && a.id && a.enabled !== false && (a.models || []).length;
      });
      cache = { at: now, agents: rows };
      return rows;
    }).catch(function () { return []; });
  }
  function picks(rows) {
    var out = [];
    rows.forEach(function (a) {
      (a.models || []).slice(0, 3).forEach(function (m) {
        out.push({ provider: a.id, model: String(m), label: String(a.name || a.id) + ' · ' + m });
      });
    });
    return out.slice(0, 12);
  }
  function preferred(list) {
    var saved = '';
    try { saved = localStorage.getItem(KEY_MODEL) || ''; } catch (e) { }
    return list.filter(function (p) { return p.provider + '/' + p.model === saved; })[0] || list[0] || null;
  }

  /* ---------------------------- 提示词技能 ----------------------------
     技能就是「这一步该怎么写」的配方，存在 /api/agents/pipelines 的技能库里，
     用户能在「AI 助手」页新增 / 导入 SKILL.md / 改正文。这里只读清单，
     按当前节点的载体过滤后给一次选择；留空表示交给后端按场景自动匹配。 */
  function loadSkills() {
    if (skillCache) return Promise.resolve(skillCache);
    return fetch('/api/prompt-skills').then(function (r) { return r.json(); })
      .then(function (box) {
        skillCache = ((box && box.skills) || []).filter(function (s) {
          return s && s.installed !== false;
        });
        return skillCache;
      }).catch(function () { return []; });
  }

  /* ------------------------------ 动作条 ------------------------------ */
  var ACTIONS = [
    ['expand', 'AI 扩写', '把短想法扩成可生成的提示词'],
    ['adapt', 'H3 适配', '改写成 H3 六段式'],
    ['translate', '翻译', '只翻译，不改结构'],
    ['polish', '润色', '理顺镜头与动词，不新增事实']
  ];

  function barMarkup(scope, suffix) {
    var lang = 'auto';
    try { lang = localStorage.getItem(KEY_LANG) || 'auto'; } catch (e) { }
    return '<span class="cpa-label">AI</span>' +
      '<div class="cpa-actions">' + ACTIONS.map(function (a) {
        return '<button type="button" class="cpa-btn" data-cpa="' + a[0] + '" title="' + a[2] + '">' +
          esc(a[1]) + '</button>';
      }).join('') + '</div>' +
      '<select class="cpa-lang" data-cpa-role="lang" title="翻译目标语言">' +
      '<option value="auto"' + (lang === 'auto' ? ' selected' : '') + '>自动互译</option>' +
      '<option value="zh"' + (lang === 'zh' ? ' selected' : '') + '>译中文</option>' +
      '<option value="en"' + (lang === 'en' ? ' selected' : '') + '>译英文</option></select>' +
      '<select class="cpa-model" data-cpa-role="model" title="用哪个已配置的大模型"></select>' +
      '<select class="cpa-skill" data-cpa-role="skill" title="提示词技能（留空自动匹配）"></select>' +
      '<button type="button" class="cpa-undo" data-cpa-role="undo" hidden>撤销本次</button>' +
      '<span class="cpa-tip" data-cpa-role="tip">选中文字只改选段，未选中改整段</span>';
  }

  function makeBar(scope, parent, before) {
    var bar = document.createElement('div');
    bar.className = 'cpa-bar cpa-' + scope;
    bar.setAttribute('data-cpa-scope', scope);
    bar.id = 'cpaBar' + (scope === 'dock' ? 'Dock' : '');
    bar.innerHTML = barMarkup(scope);
    parent.insertBefore(bar, before || null);
    bar.addEventListener('click', onClick);
    var lang = bar.querySelector('[data-cpa-role="lang"]');
    var model = bar.querySelector('[data-cpa-role="model"]');
    var skill = bar.querySelector('[data-cpa-role="skill"]');
    lang.addEventListener('change', function (e) {
      try { localStorage.setItem(KEY_LANG, e.target.value); } catch (err) { }
      bars.forEach(syncBar);
    });
    model.addEventListener('change', function (e) {
      try { localStorage.setItem(KEY_MODEL, e.target.value); } catch (err) { }
    });
    if (skill) skill.addEventListener('change', function (e) {
      try { localStorage.setItem(KEY_SKILL, e.target.value); } catch (err) { }
      bars.forEach(syncBar);
    });
    bars.push(bar);
    return bar;
  }

  function ensurePanelBar() {
    if (bars.some(function (b) { return b.getAttribute('data-cpa-scope') === 'panel'; })) return;
    var foot = document.querySelector('.h3-panel-prompt-foot');
    if (foot) makeBar('panel', foot.parentNode, foot);
  }
  function ensureDockBar() {
    if (!nd()) return;
    if (bars.some(function (b) { return b.getAttribute('data-cpa-scope') === 'dock'; })) return;
    var dock = nd().dock;
    var ta = nd().promptTa && nd().promptTa();
    if (!dock || !ta || !ta.parentNode) return;
    makeBar('dock', ta.parentNode, ta);
  }

  function role(bar, name) { return bar.querySelector('[data-cpa-role="' + name + '"]'); }

  /* H3 适配只对 H3（minimax）上下文有意义：节点自己是 H3，或草稿卡沿下游连到 H3。
     图片节点（包括 Qwen 生图那种）挂这个按钮只会误导——完整面板 renderPanel
     本来就只在 kind==='video'（= isVideoGen = type==='minimax'）时给「H3 适配」。
     这里对齐同一口径：草稿卡自身没时长/画幅，genParamsOf 本就支持沿下游取 H3 参数，
     所以只在「下游确实是 H3」时才留这个入口，不误伤那条链路（R3：只改补丁层）。 */
  function isH3Context(n) {
    if (!n) return false;
    if (n.type === 'minimax') return true;
    if (n.type !== 'prompt') return false;
    var h = h3(), st = (h && h.state) || {};
    var nodes = st.nodes || [], conns = st.connections || [];
    var queue = [n.id], seen = {};
    while (queue.length) {
      var id = queue.shift();
      if (seen[id]) continue;
      seen[id] = 1;
      for (var i = 0; i < conns.length; i += 1) {
        if (conns[i].from !== id) continue;
        var nx = null;
        for (var j = 0; j < nodes.length; j += 1) {
          if (nodes[j].id === conns[i].to) { nx = nodes[j]; break; }
        }
        if (!nx) continue;
        if (nx.type === 'minimax') return true;
        queue.push(nx.id);
      }
    }
    return false;
  }

  function syncBar(bar) {
    if (!bar || !document.body.contains(bar)) return;
    /* 显隐与模型列表无关，同步判定，别等 /api/agents 回来才藏——切节点要立即可见。 */
    var adaptBtn = bar.querySelector('[data-cpa="adapt"]');
    if (adaptBtn) adaptBtn.hidden = !isH3Context(barNode(bar));
    candidates().then(function (rows) {
      var list = picks(rows);
      var sel = role(bar, 'model');
      if (!sel) return;
      var current = sel.value;
      var pref = preferred(list);
      var want = current || (pref ? pref.provider + '/' + pref.model : '');
      var html = list.length
        ? list.map(function (p) {
          return '<option value="' + esc(p.provider + '/' + p.model) + '">' + esc(p.label) + '</option>';
        }).join('')
        : '<option value="">未配置 AI 大模型</option>';
      /* 只在选项真的变了才重建：每次都 innerHTML 会打断用户选择，也会喂给 observer。 */
      if (sel.innerHTML !== html) sel.innerHTML = html;
      if (want && Array.prototype.some.call(sel.options, function (o) { return o.value === want; })) sel.value = want;
      var n = barNode(bar);
      var job = n && bus.get(n);
      Array.prototype.forEach.call(bar.querySelectorAll('[data-cpa]'), function (btn) {
        btn.disabled = !list.length || !!(job && job.running);
        var act = btn.getAttribute('data-cpa');
        var label = (ACTIONS.filter(function (a) { return a[0] === act; })[0] || [])[1] || act;
        btn.textContent = job && job.running && job.act === act ? '处理中…' : label;
      });
      /* 扩写按载体走两套口径（图片=静态一段，视频=H3 六段式）：悬停写清楚这次会产什么，
         否则同一个「AI 扩写」在两个节点上给出两种东西，用户只会觉得串了。 */
      var expandBtn = bar.querySelector('[data-cpa="expand"]');
      if (expandBtn) {
        expandBtn.title = nodeKind(n) === 'image'
          ? '把短想法扩成图片提示词（静态画面，无时长/台词）'
          : '把短想法扩成 H3 六段式视频提示词';
      }
      var tip = role(bar, 'tip');
      if (tip) tip.textContent = list.length ? '选中文字只改选段，未选中改整段' : '先在 AI 助手里配置一个大模型';
      var undo = role(bar, 'undo');
      if (undo) undo.hidden = !(n && n._cpaBefore && n._cpaBefore !== textOf(n));
    });
    /* 技能按节点载体过滤：图片节点不该看到 H3 六段式配方，反之亦然。
       缓存按「一次页面会话」算；在设置页改了配方后刷新画布即可看到新版。 */
    loadSkills().then(function (rows) {
      var sel = role(bar, 'skill');
      if (!sel) return;
      var want = nodeKind(barNode(bar)) === 'image' ? 'image' : 'h3';
      var list = rows.filter(function (s) {
        var ts = s.targets || [];
        return !ts.length || ts.indexOf(want) >= 0;
      });
      var saved = '';
      try { saved = localStorage.getItem(KEY_SKILL) || ''; } catch (err) { }
      var html = '<option value="">自动匹配</option>' + list.map(function (s) {
        return '<option value="' + esc(s.id) + '">' + esc(s.name || s.id) + '</option>';
      }).join('');
      if (sel.innerHTML !== html) sel.innerHTML = html;
      var chosen = saved && Array.prototype.some.call(sel.options, function (o) {
        return o.value === saved;
      }) ? saved : '';
      sel.value = chosen;
      sel.title = chosen
        ? '已指定技能：' + chosen + '（在 AI 助手页可改配方）'
        : '技能按载体自动匹配（H3 / 图片各一套；可在 AI 助手页导入自己的）';
    });
  }

  /* 撤销态必须读节点数据，不能读 DOM：面板/框被切走时 DOM 还停在旧文本上。 */
  function textOf(n) {
    if (!n) return '';
    if (n.segments && n.segments.length && n.segments[0]) return String(n.segments[0].prompt || '');
    if (n.type === 'prompt') return String(n.text || '');
    return String(n.prompt || '');
  }
  function barNode(bar) {
    if (bar.getAttribute('data-cpa-scope') === 'dock') {
      var d = nd();
      var id = d && d.host && d.host();
      var h = h3();
      return id && h ? h.nodeById(id) : null;
    }
    return panelNode();
  }
  function editorOf(bar) {
    return bar.getAttribute('data-cpa-scope') === 'dock'
      ? (nd() && nd().promptTa && nd().promptTa())
      : document.getElementById('promptBox');
  }
  function fullOf(bar) {
    var el = editorOf(bar);
    if (!el) return '';
    if ('value' in el) return String(el.value || '');
    var h = h3();
    return h ? String(h.promptTextOf(el) || '') : '';
  }
  /* dock 的 textarea 用 selectionStart/End，面板的富文本用 window.getSelection。 */
  function selectedText(bar) {
    var el = editorOf(bar);
    if (!el) return '';
    if ('value' in el) {
      var a = el.selectionStart, b = el.selectionEnd;
      return b > a ? String(el.value || '').slice(a, b) : '';
    }
    var sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.toString().trim()) return '';
    if (!el.contains(sel.anchorNode) || !el.contains(sel.focusNode)) return '';
    return sel.toString();
  }

  /* ------------------------------ 约束弹窗 ------------------------------
     扩写 / H3 适配先弹窗让用户写约束，确认后才发请求：正文里的「不要改场景」会被
     后端当成待改写素材稀释，独立约束块 + 弹窗才能让用户明确知道这是硬约束。
     翻译 / 润色不改事实，直接跑，不弹窗打扰。 */
  var modal = null;
  var modalJob = null;
  var CHIPS = [
    ['场景：街上', '场景是街上，不要摄影棚 / 无缝背景 / 展示底板'],
    ['人物按参考图', '人物长相、脸型、发型、发色、妆容、服装、配饰、体型严格按 <Picture 1>，不做任何改动'],
    ['只补镜头', '只补镜头语言和动作节奏，不新增人物、地点、道具与剧情']
  ];

  function ensureModal() {
    if (modal) return modal;
    var m = document.createElement('div');
    m.className = 'cpa-modal-mask';
    m.hidden = true;
    m.innerHTML =
      '<div class="cpa-modal" role="dialog" aria-modal="true">' +
        '<div class="cpa-modal-head"><strong data-cpa-modal-title>补充说明</strong>' +
        '<button type="button" class="cpa-modal-x" data-cpa-modal-close title="关闭">×</button></div>' +
        '<p class="cpa-modal-desc">勾选需要的约束，或在框里自己补充——每次都由你当场选，' +
        '不会自动套用上次。约束以最高优先级发给模型，冲突时覆盖原文和参考图背景' +
        '（四视图的灰底不算场景）。</p>' +
        '<div class="cpa-modal-chips">' + CHIPS.map(function (c) {
          return '<button type="button" data-cpa-chip="' + esc(c[1]) + '">' + esc(c[0]) + '</button>';
        }).join('') +
        '<button type="button" class="cpa-modal-load" data-cpa-modal-load hidden>载入上次</button>' +
        '</div>' +
        '<textarea class="cpa-modal-ta" data-cpa-modal-input rows="5" maxlength="2000" ' +
        'placeholder="补充自己的约束（可选），例：场景是街上，台词只有一句"></textarea>' +
        '<div class="cpa-modal-foot">' +
        '<span class="cpa-modal-hint">可留空 · Esc 取消</span>' +
        '<button type="button" class="cpa-modal-cancel" data-cpa-modal-close>取消</button>' +
        '<button type="button" class="cpa-modal-ok" data-cpa-modal-ok>开始改写</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(m);
    m.addEventListener('click', onModalClick);
    modal = m;
    return m;
  }

  function onModalClick(e) {
    if (e.target === modal || e.target.closest('[data-cpa-modal-close]')) { closeModal(); return; }
    if (e.target.closest('[data-cpa-modal-ok]')) { confirmModal(); return; }
    var chip = e.target.closest('[data-cpa-chip]');
    if (chip) { chip.classList.toggle('on'); return; }
    if (e.target.closest('[data-cpa-modal-load]')) {
      var ta = modal.querySelector('[data-cpa-modal-input]');
      if (ta) { ta.value = loadExtra(); ta.focus(); }
    }
  }

  function onModalKey(e) {
    if (e.key === 'Escape' && modal && !modal.hidden) closeModal();
  }

  function openModal(bar, task) {
    var m = ensureModal();
    var label = (ACTIONS.filter(function (a) { return a[0] === task; })[0] || [])[1] || task;
    m.querySelector('[data-cpa-modal-title]').textContent = label + ' · 补充说明';
    m.querySelector('[data-cpa-modal-ok]').textContent = '开始' + (task === 'expand' ? '扩写' : '适配');
    /* 每次打开都从空开始：约束由用户当场勾 / 填，不把上次的内容偷偷带上。 */
    m.querySelector('[data-cpa-modal-input]').value = '';
    Array.prototype.forEach.call(m.querySelectorAll('[data-cpa-chip]'), function (c) {
      c.classList.remove('on');
    });
    var load = m.querySelector('[data-cpa-modal-load]');
    if (load) load.hidden = !loadExtra();
    m.hidden = false;
    modalJob = { bar: bar, task: task };
    document.addEventListener('keydown', onModalKey);
    setTimeout(function () {
      var ta = m.querySelector('[data-cpa-modal-input]');
      if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
    }, 0);
  }

  function closeModal() {
    if (!modal) return;
    modal.hidden = true;
    modalJob = null;
    document.removeEventListener('keydown', onModalKey);
  }

  function confirmModal() {
    var job = modalJob;
    var picked = [];
    Array.prototype.forEach.call(modal.querySelectorAll('[data-cpa-chip].on'), function (c) {
      picked.push(c.getAttribute('data-cpa-chip'));
    });
    var ta = modal.querySelector('[data-cpa-modal-input]');
    var typed = ta ? String(ta.value || '').trim() : '';
    if (typed) picked.push(typed);
    var extra = picked.join('\n');
    if (extra) saveExtra(extra);
    closeModal();
    if (job) run(job.bar, job.task, extra);
  }

  /* ------------------------------ 执行任务 ------------------------------ */
  function onClick(e) {
    var bar = e.target.closest && e.target.closest('.cpa-bar');
    if (!bar) return;
    var undo = e.target.closest && e.target.closest('[data-cpa-role="undo"]');
    if (undo) { undoTask(bar); return; }
    var btn = e.target.closest && e.target.closest('[data-cpa]');
    if (!btn || btn.disabled) return;
    e.preventDefault(); e.stopPropagation();
    var task = btn.getAttribute('data-cpa');
    if (task === 'expand' || task === 'adapt') openModal(bar, task);
    else run(bar, task, loadExtra());
  }

  /* 适配要跟着**实际执行的那个节点**走：在独立的提示词卡上点适配时，卡片自己没有
     时长/画幅，旧代码就退回 5 秒 16:9，产出的提示词写着「画面时长5秒，画幅16:9」，
     跟下游节点的 14 秒 9:16 直接打架。查找顺序：自身 → 下游生成节点 → 画布上唯一的
     生成节点（孤儿提示词卡的常见情况）→ 默认值。 */
  function genParamsOf(n) {
    var h = h3();
    var st = (h && h.state) || {};
    var nodes = st.nodes || [];
    var conns = st.connections || [];
    function isGen(x) {
      return x && (x.type === 'minimax' || x.type === 'video') &&
        (x.duration || (x.segments && x.segments.length));
    }
    function read(x) {
      var segs = x.segments || [];
      var seg = segs.filter(function (s) { return s.id === x.selectedSegmentId; })[0] || segs[0] || {};
      return {
        seconds: Number(seg.duration || x.duration || 0) || 5,
        aspect: x.aspectRatio || seg.aspectRatio || '16:9'
      };
    }
    if (isGen(n)) return read(n);
    var queue = [n.id], seen = {};
    while (queue.length) {
      var id = queue.shift();
      if (seen[id]) continue;
      seen[id] = 1;
      for (var i = 0; i < conns.length; i += 1) {
        if (conns[i].from !== id) continue;
        var nx = nodes.filter(function (x) { return x.id === conns[i].to; })[0];
        if (!nx) continue;
        if (isGen(nx)) return read(nx);
        queue.push(nx.id);
      }
    }
    var only = nodes.filter(isGen);
    if (only.length === 1) return read(only[0]);
    return { seconds: Number(n.seconds || n.duration || 5), aspect: n.aspectRatio || '16:9' };
  }

  /* 参考素材必须带 url 上报：后端要靠它把图读出来送进模型。
     只给文件名的话，模型看到 `ref_01.png` 等于什么都不知道，就会照用户那句
     想法编场景（实测图里是室内、扩写却写「城市高楼天台，夜晚」）。 */
  function baseName(url) {
    var raw = String(url || '');
    var q = raw.indexOf('?');
    var qs = q >= 0 ? raw.slice(q + 1) : '';
    if (qs) {
      var m = /(?:^|&)filename=([^&]*)/.exec(qs);
      if (m) {
        try { return decodeURIComponent(m[1]); } catch (e) { return m[1]; }
      }
    }
    return raw.split('?')[0].split('/').pop() || '素材';
  }

  function collectRefs(h, n) {
    var refs = [];
    ['picture', 'video', 'audio'].forEach(function (kind) {
      (h.promptRefUrls(n, kind) || []).slice(0, 12).forEach(function (url, i) {
        if (!url) return;
        refs.push({ kind: kind, index: i + 1, url: String(url), name: baseName(url) });
      });
    });
    return refs;
  }

  function run(bar, task, extra) {
    var h = h3();
    var n = barNode(bar);
    if (!h || !n || bus.get(n) && bus.get(n).running) return;
    var full = fullOf(bar);
    var sel = selectedText(bar);
    var src = sel || String(full).trim();
    if (!src) { notify('先写一句想法，或选中一段提示词', true); return; }
    var chosen = role(bar, 'model') ? role(bar, 'model').value : '';
    var cut = chosen.indexOf('/');
    var provider = cut > 0 ? chosen.slice(0, cut) : '';
    var model = cut > 0 ? chosen.slice(cut + 1) : '';
    if (!provider || !model) { notify('先在 AI 助手里配置一个可用的大模型', true); return; }
    var actName = (ACTIONS.filter(function (a) { return a[0] === task; })[0] || [])[1] || task;
    var refs = collectRefs(h, n);
    var langEl = role(bar, 'lang');
    var skillEl = role(bar, 'skill');
    var gp = genParamsOf(n);
    var kind = nodeKind(n);
    var target = task === 'adapt' ? 'h3' : (kind === 'image' ? 'image' : 'h3');
    /* 图片节点没有时长概念：genParamsOf 会沿下游视频节点取时长，那个 5 秒跟图片无关，
       跟着发出去后端的图片口径里就会冒出「视频 5 秒 / 台词 N 字」。只清时长，画幅留着。 */
    if (kind !== 'video') gp = { seconds: 0, aspect: gp.aspect };
    var payload = {
      task: task,
      target: target,
      source: 'auto',
      lang: langEl ? langEl.value : 'auto',
      prompt: src,
      extra: extra || '',
      skill_id: skillEl ? skillEl.value : '',
      seconds: gp.seconds,
      aspect: gp.aspect,
      refs: refs,
      provider: provider,
      model: model
    };
    bus.set(n, { running: true, act: task });
    bars.forEach(syncBar);
    /* 扩写/适配先说清「正在核对几张图」：后端真的要读像素，慢一点是正常的，
       不说的话用户会以为卡住了。 */
    var pics = task === 'expand' || task === 'adapt'
      ? refs.filter(function (r) { return r.kind === 'picture'; }).length : 0;
    notify(actName + '中' + (pics ? ' · 先核对 ' + pics + ' 张参考图' : '') + ' · ' + model);

    fetch('/api/prompt-tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (r) {
      return r.json().then(function (box) {
        if (!r.ok) throw new Error(box.detail || ('HTTP ' + r.status));
        return box;
      });
    }).then(function (res) {
      var text = String(res.text || '').trim();
      if (!text) throw new Error('模型没有返回内容');
      var out = sel && full.indexOf(sel) >= 0 ? full.replace(sel, text) : (sel ? text : full.replace(src, text));
      // 「撤销本次」回到这次改写之前，而不是本轮第一次改写之前。
      n._cpaBefore = full;
      n._cpaTask = task;
      n._promptBeforeAdapt = full;
      n._promptBeforeTask = task === 'expand' ? 'expand' : 'adapt';
      applyText(bar, n, out);
      var warns = (res.warnings || []).filter(function (w) { return !!w; });
      if (warns.length) {
        /* 降级说明必须让用户看见（模型看不了图 / 有素材没用上），
           否则他拿到一段「看着挺顺」却和参考图不符的提示词。 */
        notify(warns[0] + (warns.length > 1 ? '（另有 ' + (warns.length - 1) + ' 条提示）' : ''), true);
      } else {
        notify(actName + '完成 · ' + res.model);
      }
      bars.forEach(syncBar);
    }).catch(function (err) {
      notify(actName + '失败：' + (err && err.message || err), true);
    }).then(function () {
      var job = bus.get(n);
      if (job) job.running = false;
      bars.forEach(syncBar);
    });
  }

  /* dock 的 textarea 有自己的 input 监听：dispatch 一次让计数 / 引用高亮 / 防抖存盘照常走。 */
  function applyText(bar, n, text) {
    var h = h3();
    h.setPromptOf(n, text);
    var el = editorOf(bar);
    if (el && 'value' in el) {
      el.value = text;
      el.dataset.sig = text;
      el.dispatchEvent(new Event('input', { bubbles: true }));
    } else {
      if (h.state.panelId === n.id) {
        h.setPromptText(n, text);
        h.updatePromptFoot();
      }
      h.scheduleSave();
    }
  }

  function undoTask(bar) {
    var h = h3(); var n = barNode(bar);
    if (!h || !n || !n._cpaBefore) return;
    var prev = n._cpaBefore;
    applyText(bar, n, prev);
    delete n._cpaBefore; delete n._cpaTask;
    delete n._promptBeforeAdapt; delete n._promptBeforeTask;
    notify('已撤销本次 AI 改写');
    bars.forEach(syncBar);
  }

  /* 载体判定：**视频先判**。本应用的视频生成节点 type 是 'minimax'（h3-canvas 建节点时的
     取值），不是 'video'；以前先判 image，视频节点一旦带上 imageModel 字段就会被认成图片
     节点，扩写于是产出图片提示词——这就是「图片/视频混了」的入口。 */
  function nodeKind(n) {
    if (!n) return 'text';
    if (n.type === 'minimax' || n.type === 'video' || n.videoModel ||
      (n.segments && n.segments.length)) return 'video';
    if (n.type === 'image' || n.imageModel) return 'image';
    return 'text';
  }

  function watch() {
    ensurePanelBar(); ensureDockBar();
    var tools = document.getElementById('panelTools');
    if (tools && observers.indexOf(tools) < 0) {
      var ob = new MutationObserver(function () { ensurePanelBar(); bars.forEach(syncBar); });
      ob.observe(tools, { childList: true });
      observers.push(tools);
    }
    var dock = nd() && nd().dock;
    if (dock && observers.indexOf(dock) < 0) {
      /* 只盯 dock 的显隐与直接子节点：subtree 会把动作条自己的 select 更新也算进来，
         syncBar 改 DOM → observer 再回调 → 死循环，整个页面 DOMContentLoaded 都过不去。 */
      var ob2 = new MutationObserver(function () { ensureDockBar(); bars.forEach(syncBar); });
      ob2.observe(dock, { childList: true, attributes: true, attributeFilter: ['hidden'] });
      observers.push(dock);
    }
  }

  function mount() {
    if (!window.__h3) { setTimeout(mount, 60); return; }
    injectCss();
    watch();
    bars.forEach(syncBar);
    // dock 由 defer 脚本稍后 boot；等到它挂出来再插第二条动作条。
    var tries = 0;
    var t = setInterval(function () {
      ensureDockBar();
      watch();
      if (bars.some(function (b) { return b.getAttribute('data-cpa-scope') === 'dock'; }) || ++tries > 60) {
        clearInterval(t);
        bars.forEach(syncBar);
      }
    }, 100);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();

  window.__canvasPromptAI = {
    run: function (task) {
      var b = bars[0];
      if (!b) return;
      if (task === 'expand' || task === 'adapt') openModal(b, task);
      else run(b, task, loadExtra());
    },
    undo: function () { var b = bars[0]; if (b) undoTask(b); },
    sync: function () { bars.forEach(syncBar); },
    bars: function () { return bars.map(function (b) { return b.getAttribute('data-cpa-scope'); }); }
  };
})();
