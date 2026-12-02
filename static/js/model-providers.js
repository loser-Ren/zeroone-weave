/* 模型接入页：连接 / 模型 / 协议三段式（AGENTS 13.4 的三张表第一次有界面）
 *
 * 三条不能破的规矩：
 *   1. **Key 只写不读**。界面永远只显示后端给的 `key_hint`，输入框留空＝不改，
 *      填 `__clear__` 由「清除」按钮负责，用户不需要知道这个哨兵。
 *   2. **目录来源如实显示**。`remote` 才是「从厂商拉到的」，其余三种都必须带警告，
 *      不许把本地登记渲染成"已验证"。
 *   3. **预览不联网**。它调的是后端同一套渲染函数，Key 固定 `********`；
 *      页面上不提供任何"顺手跑一次真请求"的按钮——那会点击即扣费。
 */
(function () {
  'use strict';

  var API = '/api/model-providers';
  var PROTO = '/api/model-protocol';
  var DEFAULT_PARAMS = '{"width":1024,"height":768}';

  var state = {
    providers: [], models: [], policies: [], presets: {},
    vocab: { capabilities: [], billings: [], auth_modes: [], ops: [], roles: [],
      uses: [], domains: null },
    providerForm: null,   // {mode:'new'|'edit', row}
    modelForm: null,      // {pid, mode:'new'|'edit', row}
    domain: '',           // 领域筛选：'' = 全部
    types: [],            // 模型表单里勾的可调用类型（op 名）
    keyFor: '',           // 正在设 Key 的 provider id
    open: {},             // 展开的连接
    preview: null,        // {pid, name, data}
    /* 目录型号的勾选（按连接 id 存）：重渲染不丢。默认「全选未导入」，
       保留一键添加的手感；不想全加的用户取消几个即可。 */
    adoptPicked: {}
  };

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function $(id) { return document.getElementById(id); }

  /* 改 / 删模型时 URL 里必须放 id 的后半段（slug），不是显示名。
     a2afans-gpt2 的型号 id 是 a2afans-gpt2/image-2，name 却是「Image 2」；
     拿 name 拼路径，后端查的是 a2afans-gpt2/Image 2 →「找不到模型」，
     三条型号的删除和协议保存全废，连接也跟着删不掉（2026-11-18 实测）。
     id 里理论上只有字母数字 . _ -，仍按段编码，防止将来出现多级路径。 */
  function modelSlug(m) {
    var pid = String((m && m.provider) || '');
    var id = String((m && m.id) || '');
    if (pid && id.indexOf(pid + '/') === 0) id = id.slice(pid.length + 1);
    return id.split('/').map(encodeURIComponent).join('/');
  }

  /* 站内确认框：canvas-dialog.js 提供的 window.siteConfirm。原生 confirm 是浅色
     系统框，压在深色设置弹窗里很割裂（用户 2026-11-18 反馈「弹窗没按标准来」）。
     opts 支持 {title, message, note, okText, danger}，返回 Promise<boolean>。
     脚本没加载时回退原生 confirm，不让按钮点了没反应。 */
  function ask(opts) {
    if (window.siteConfirm) return window.siteConfirm(opts);
    return Promise.resolve(confirm(opts.message || opts.title || ''));
  }

  function toast(msg, bad) {
    var el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.style.borderColor = bad ? 'var(--danger)' : 'var(--line2)';
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.hidden = true; }, bad ? 7000 : 4200);
  }

  async function api(path, method, body) {
    var res = await fetch(path, {
      method: method || 'GET',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
      cache: 'no-store'
    });
    var text = await res.text();
    var data;
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: text }; }
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    return data;
  }

  /* ------------------------------------------------------------ 数据 */

  async function load() {
    try {
      var data = await api(API);
      state.providers = data.providers || [];
      state.models = data.models || [];
      state.policies = data.policies || [];
      var preset = await api(PROTO + '/presets').catch(function () { return {}; });
      state.presets = preset.presets || {};
      if (!state.vocab.ops || !state.vocab.ops.length || !state.vocab.domains) {
        // 词表是可选增强：拿不到就退回后端会校验的那几个值，不让页面直接白屏
        var vocab = await api(API + '/vocab').catch(function () { return null; });
        if (vocab) state.vocab = vocab;
      }
    } catch (err) {
      var box = $('mpList');
      box.innerHTML = '<div class="mp-empty">读不到连接列表：' + esc(err.message) + '</div>';
      $('mpCount').textContent = '读取失败';
      $('backendAlert').hidden = false;
      return;
    }
    $('backendAlert').hidden = true;
    wireStatus();
    renderAll();
  }

  /* 「登记了但生成链路不读」这件事必须在页面上说清楚：否则用户加完模型，
     去画布发现没有，只会以为是自己填错了。能力位由 /api/status 给。 */
  function wireStatus() {
    var box = $('genWired');
    if (!box) return;
    fetch('/api/status').then(function (res) { return res.ok ? res.json() : {}; })
      .then(function (st) {
        var wired = (st.features || []).indexOf('provider-gen') >= 0;
        box.hidden = wired;
      }).catch(function () { box.hidden = false; });
  }

  function modelsOf(pid) {
    return state.models.filter(function (m) { return m.provider === pid; });
  }

  /* 领域清单只有一个来源（后端 /vocab 的 domains）：前端不再写死「图片/文本/视频/音频」。
     拿不到词表时用最小兜底，页面照样能读能改。 */
  function domainList() {
    var list = (state.vocab.domains || {}).domains;
    return (list && list.length) ? list : [
      { id: 'image', label: '图片' }, { id: 'text', label: '文本' },
      { id: 'video', label: '视频' }, { id: 'audio', label: '音频' }
    ];
  }
  function domainLabel(id) {
    if (id === 'multimodal') return '多模态';
    var list = domainList();
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i].label;
    return id;
  }
  function typeList() {
    return (state.vocab.domains || {}).types || [];
  }
  /* 连接的领域：显式声明优先，没声明按它下面的模型汇总（后端已算好 domains_effective）。 */
  function domainsOfProvider(p) {
    return (p && (p.domains_effective || p.domains)) || [];
  }
  function policyOf(id) {
    for (var i = 0; i < state.policies.length; i++) {
      if (state.policies[i].id === id) return state.policies[i];
    }
    return null;
  }

  /* ------------------------------------------------------------ 渲染 */

  function renderAll() {
    var counts = { providers: state.providers.length, models: state.models.length, keys: 0 };
    state.providers.forEach(function (p) { if (p.has_key) counts.keys += 1; });
    $('statProviders').textContent = counts.providers;
    $('statModels').textContent = counts.models;
    $('statKeys').textContent = counts.keys;
    $('mpCount').textContent = counts.providers
      ? counts.providers + ' 条连接 · ' + counts.models + ' 个模型'
      : '还没有连接';

    var missing = state.providers.filter(function (p) {
      var auth = p.auth || {};
      return !p.has_key && auth.mode !== 'none' && !auth.env;
    });
    $('mpListHint').textContent = missing.length
      ? '有 ' + missing.length + ' 条连接还没配 Key'
      : '';

    renderForm();
    renderDomainsFilter();
    renderList();
  }

  /* 领域筛选：一条连接可能同时覆盖图片与视频（多模态厂商），所以是「任一命中」。 */
  function renderDomainsFilter() {
    var host = $('mpDomains');
    if (!host) return;
    var items = [{ id: '', label: '全部领域' }].concat(domainList());
    host.innerHTML = items.map(function (item) {
      var count = item.id ? state.providers.filter(function (p) {
        return domainsOfProvider(p).indexOf(item.id) >= 0;
      }).length : state.providers.length;
      return '<button type="button" class="mp-domain' + (state.domain === item.id ? ' on' : '') +
        '" data-domain="' + esc(item.id) + '">' + esc(item.label) +
        '<i>' + count + '</i></button>';
    }).join('');
  }

  var SOURCE_LABEL = {
    remote: '厂商目录 · 已验证',
    static_unverified: '本地登记 · 未验证权限',
    keep_last: '上次结果 · 本次没拉到',
    none: '没有可用目录'
  };

  function providerCard(p) {
    var auth = p.auth || {};
    var models = modelsOf(p.id);
    var open = !!state.open[p.id];
    var tags = [];

    tags.push('<span class="mp-tag info">' + esc((policyOf(p.policy_id) || {}).label || p.policy_id) + '</span>');
    if (auth.mode === 'none') {
      tags.push('<span class="mp-tag">免鉴权</span>');
    } else if (p.has_key) {
      tags.push('<span class="mp-tag ok">Key ' + esc(p.key_hint || '已配置') + '</span>');
    } else if (auth.env) {
      tags.push('<span class="mp-tag">读环境变量 ' + esc(auth.env) + '</span>');
    } else {
      tags.push('<span class="mp-tag warn">未配 Key</span>');
    }
    var doms = domainsOfProvider(p);
    if (doms.length) {
      doms.forEach(function (id) {
        tags.push('<span class="mp-tag dom">' + esc(domainLabel(id)) + '</span>');
      });
      if (doms.length > 1) tags.push('<span class="mp-tag dom multi">多模态</span>');
    }
    tags.push('<span class="mp-tag">' + models.length + ' 个模型</span>');
    if (!p.enabled) tags.push('<span class="mp-tag bad">已停用</span>');

    var catalog = p.catalog || {};
    var source = catalog.source || '';
    if (source) {
      var cls = source === 'remote' ? 'ok' : (source === 'none' ? 'bad' : 'warn');
      tags.push('<span class="mp-tag ' + cls + '">' +
        esc(SOURCE_LABEL[source] || source) + '</span>');
    }

    var body = '';
    if (open) {
      var authText = auth.mode === 'none' ? '不需要认证'
        : (auth.mode === 'query'
          ? '查询参数 ' + (auth.query || 'api_key')
          : (auth.header || 'Authorization') + '：' + (auth.prefix || '') + '‹Key›');
      body = '<div class="mp-card-body">' +
        '<div class="mp-kv"><span>根地址</span><code>' + esc(p.base || '（未填）') + '</code></div>' +
        '<div class="mp-kv"><span>认证</span><code>' + esc(authText) + '</code></div>' +
        (auth.env ? '<div class="mp-kv"><span>环境变量</span><code>' + esc(auth.env) +
          '</code><span class="mp-hint">优先于本地密钥文件</span></div>' : '') +
        (Object.keys(p.headers || {}).length
          ? '<div class="mp-kv"><span>固定头</span><code>' + esc(JSON.stringify(p.headers)) + '</code></div>'
          : '') +
        (p.notes ? '<div class="mp-kv"><span>备注</span><code>' + esc(p.notes) + '</code></div>' : '') +
        (catalog.warning ? '<p class="mp-note">' + esc(catalog.warning) + '</p>' : '') +
        adoptPanel(p, catalog.models || []) +
        keyPanel(p) +
        modelsPanel(p, models) +
        '</div>';
    }

    return '<div class="mp-card' + (p.enabled ? '' : ' is-off') + '" data-card="' + esc(p.id) + '">' +
      '<div class="mp-card-head">' +
        '<div class="mp-title"><b>' + esc(p.label || p.id) + '</b><code>' + esc(p.id) + '</code></div>' +
        '<div class="mp-tags">' + tags.join('') + '</div>' +
        '<div class="mp-acts">' +
          '<button class="btn ghost" type="button" data-act="toggle" data-id="' + esc(p.id) + '">' +
            (open ? '收起' : '展开') + '</button>' +
          '<button class="btn ghost" type="button" data-act="key" data-id="' + esc(p.id) + '">设置 Key</button>' +
          '<button class="btn ghost" type="button" data-act="test" data-id="' + esc(p.id) + '">测连接</button>' +
          '<button class="btn ghost" type="button" data-act="catalog" data-id="' + esc(p.id) + '">拉目录</button>' +
          '<button class="btn ghost" type="button" data-act="edit" data-id="' + esc(p.id) + '">编辑</button>' +
          '<button class="btn ghost danger" type="button" data-act="del" data-id="' + esc(p.id) + '">删除</button>' +
        '</div>' +
      '</div>' + body + '</div>';
  }

  /* 目录里哪些型号被勾上了。
     默认全选「未导入」的（保留原来一键添加的手感），用户取消勾选后按他改的来。
     目录刷新后型号可能变，已不在目录里的名字就地丢掉，不会拿幽灵名字去请求。 */
  function adoptPicked(p, pending) {
    if (!state.adoptPicked[p.id]) {
      state.adoptPicked[p.id] = pending.slice();
      return state.adoptPicked[p.id];
    }
    state.adoptPicked[p.id] = state.adoptPicked[p.id].filter(function (name) {
      return pending.indexOf(name) >= 0;
    });
    return state.adoptPicked[p.id];
  }

  /* 从 DOM 回读勾选并刷新按钮文案。**不重渲染**——重渲染会把用户刚点的
     复选框连状态一起丢掉（4.59 在向导型号行上踩过同一个坑）。 */
  function syncAdopt(pid) {
    var host = document.querySelector('[data-adopt-card="' + pid + '"]');
    if (!host) return [];
    var boxes = Array.prototype.slice.call(host.querySelectorAll('.mp-adopt-pick'));
    var names = boxes.filter(function (el) { return el.checked; })
      .map(function (el) { return el.getAttribute('data-adopt-name'); });
    state.adoptPicked[pid] = names;
    var left = boxes.filter(function (el) { return !el.disabled; }).length;
    var cnt = host.querySelector('.mp-adopt-count');
    if (cnt) cnt.textContent = left ? ('未导入 ' + left + ' 个') : '已全部添加';
    var btn = host.querySelector('[data-act="adopt"]');
    if (btn) {
      btn.textContent = names.length ? ('导入选中 ' + names.length + ' 个') : '导入选中';
      btn.disabled = !names.length;
    }
    var all = host.querySelector('[data-act="adopt-all"]');
    if (all) all.disabled = !left || names.length >= left;
    var none = host.querySelector('[data-act="adopt-none"]');
    if (none) none.disabled = !names.length;
    return names;
  }

  function adoptPanel(p, listed) {
    if (!listed || !listed.length) return '';
    var mine = {};
    (state.models || []).forEach(function (m) {
      if (m.provider === p.id) mine[String(m.name || m.id).toLowerCase()] = m.id;
    });
    var pending = listed.filter(function (name) { return !mine[String(name).toLowerCase()]; });
    var added = listed.length - pending.length;
    var picked = adoptPicked(p, pending);
    /* 已添加的也列出来（灰掉、带「已添加」），用户才知道目录总貌；
       只列未导入的话，刷新后型号变少会让人以为目录被拉残了。 */
    var rows = listed.map(function (name) {
      var has = !!mine[String(name).toLowerCase()];
      var on = !has && picked.indexOf(name) >= 0;
      return '<label class="mp-adopt-row' + (has ? ' is-has' : '') + '">' +
        '<input class="mp-adopt-pick" type="checkbox" data-adopt-name="' + esc(name) + '"' +
          (on ? ' checked' : '') + (has ? ' disabled' : '') + '>' +
        '<code>' + esc(name) + '</code>' +
        (has ? '<span class="mp-tag">已添加</span>' : '') +
        '</label>';
    }).join('');
    return '<div class="mp-adopt" data-adopt-card="' + esc(p.id) + '">' +
      '<div class="mp-adopt-head"><b>厂商目录：' + listed.length + ' 个型号</b>' +
        '<span class="mp-adopt-count">' +
          (pending.length ? '未导入 ' + pending.length + ' 个' : '已全部添加') + '</span>' +
        '<span class="mp-adopt-acts">' +
          (pending.length
            ? '<button class="btn ghost" type="button" data-act="adopt-all" data-id="' + esc(p.id) + '">' +
                '全选未导入</button>' +
              '<button class="btn ghost" type="button" data-act="adopt-none" data-id="' + esc(p.id) + '">' +
                '全不选</button>' +
              '<button class="btn primary" type="button" data-act="adopt" data-id="' + esc(p.id) + '"' +
                (picked.length ? '' : ' disabled') + '>' +
                (picked.length ? '导入选中 ' + picked.length + ' 个' : '导入选中') + '</button>'
            : '<span class="mp-tag ok">已全部添加</span>') +
        '</span>' +
      '</div>' +
      '<p class="mp-hint">勾选要导入的型号，再点「导入选中」。默认全选未导入的，' +
        '不想加的直接取消勾选。型号名会转成合法 id（Image 2.5 Sunburst → image-2.5-sunburst）；' +
        '分类与动作先按名字推导，加完可以再改。' +
        (added ? ' 已加的 ' + added + ' 个会自动跳过。' : '') + '</p>' +
      (pending.length ? '<div class="mp-adopt-list">' + rows + '</div>' : '') +
      '</div>';
  }

  function keyPanel(p) {
    if (state.keyFor !== p.id) return '';
    return '<div class="mp-form" style="margin:12px 0 0">' +
      '<h3>设置 ' + esc(p.label || p.id) + ' 的 Key</h3>' +
      '<div class="mp-field"><label>API Key（留空＝不改；只写不读，保存后只回显末四位）</label>' +
        '<input id="mpKeyValue" type="password" autocomplete="new-password" placeholder="粘贴 Key"></div>' +
      '<div class="mp-form-acts">' +
        '<button class="btn primary" type="button" data-act="key-save" data-id="' + esc(p.id) + '">保存</button>' +
        (p.has_key
          ? '<button class="btn ghost danger" type="button" data-act="key-clear" data-id="' + esc(p.id) + '">清除 Key</button>'
          : '') +
        '<button class="btn ghost" type="button" data-act="key-cancel">取消</button>' +
        '<span class="mp-hint">Key 落到本机 data/secrets/ 下的独立文件（0600），配置文件里只留引用。</span>' +
      '</div></div>';
  }

  /* 动作徽标要说清「这句话从哪来」：用户写的、内置画像给的、按契约推断的、按能力推导的。
     四者混成一个「已声明」会让排查时无从下手——推出来的值和核对过的值不该长得一样。 */
  var OPS_SOURCE = {
    profile: { suffix: ' ·内置', cls: '', title: '来自内置能力画像（workflows/_spec/capability_profiles.json），已核对' },
    contract: { suffix: ' ·按契约', cls: ' warn', title: '按工作流契约暴露的标准变量推断，没人核对过；点「协议」可以改成明确动作' },
    derived: { suffix: ' ·推导', cls: ' warn', title: '按「能力」分类推导，没经过声明；点「协议」可以改成明确的动作' },
    user: { suffix: '', cls: '', title: '已声明' }
  };

  function opsTag(m) {
    var ops = m.ops || [];
    if (!ops.length) return '';
    var meta = OPS_SOURCE[m.ops_source || (m.ops_declared === false ? 'derived' : 'user')] || OPS_SOURCE.user;
    return '<span class="mp-tag' + meta.cls + '" title="' + esc(meta.title) + '">' +
      esc(ops.join(' / ')) + esc(meta.suffix) + '</span>';
  }

  /* 窗口的显示口径：128000 → 128K。只显示用户/目录填过的值；没填就交给后端
     按模型名识别（`agent_context`），界面上不编一个数字出来。 */
  function ctxText(tokens) {
    var n = Number(tokens || 0);
    if (n <= 0) return '';
    if (n >= 1000000) return (Math.round(n / 100000) / 10) + 'M';
    if (n >= 1000) return Math.round(n / 1000) + 'K';
    return String(n);
  }

  function modelRow(m) {
    var mode = ((m.protocol || {}).response || {}).mode || '未声明';
    var modeCls = mode === 'text' ? 'info' : (mode === 'async' ? '' : 'ok');
    /* 对话模型的能力说的是「能看懂什么」（文本 / 看图 / 听音），生成模型说的是
       「能产出什么」。同一个徽标位，两边的解读不同——所以取哪一份标注要看用途，
       不能一律显示产物：助手模型显示成「文字」会把「能看图」藏起来。 */
    var chatOnly = usesOfModel(m).indexOf('generate') < 0;
    var labels = chatOnly
      ? ((m.domains_label || []).length ? m.domains_label : (m.kinds_label || []))
      : (m.kinds_label || []);
    var kinds = labels.length ? labels.join(' · ') : '';
    return '<div class="mp-model">' +
      '<div class="mp-model-main"><b>' + esc(m.label || m.name) + '</b>' +
        '<small>' + esc(m.id) + '</small></div>' +
      (kinds ? '<span class="mp-tag dom" title="' +
        (chatOnly ? '能理解：文本 / 图片 / 音频' : '能产出：文本 / 图片 / 音频 / 视频') + '">' +
        esc(kinds) + '</span>' : '') +
      (m.io_label ? '<span class="mp-tag io" title="吃什么素材 → 出什么产物">' +
        esc(m.io_label) + '</span>' : '') +
      (ctxText(m.context_window)
        ? '<span class="mp-tag" title="上下文窗口（token）：AI 助手按它算读多少字">上下文 ' +
          esc(ctxText(m.context_window)) + '</span>' : '') +
      ((m.ops || []).length ? opsTag(m) : '') +
      '<span class="mp-tag' + (modeCls ? ' ' + modeCls : '') + '">' + esc(mode) + '</span>' +
      (m.billing && m.billing !== 'unknown' ? '<span class="mp-tag">' + esc(m.billing) + '</span>' : '') +
      (m.enabled === false ? '<span class="mp-tag bad">停用</span>' : '') +
      '<div class="mp-acts">' +
        '<button class="btn ghost" type="button" data-act="m-edit" data-id="' + esc(m.id) + '">协议</button>' +
        '<button class="btn ghost danger" type="button" data-act="m-del" data-id="' + esc(m.id) + '">删除</button>' +
      '</div></div>';
  }

  function usesOfModel(m) {
    var uses = (m && m.uses) || [];
    return uses.length ? uses : ['generate'];
  }

  /* 模型清单按**用途**分两块：AI 助手（对话）与画布生成（节点）。
     这两块是被两段代码分别消费的（助手模型下拉 / 画布节点菜单），混在一张
     列表里只能靠人肉分辨「这个会不会出现在生图菜单」——2026-11-26 用户口径：
     两块必须分开摆，各自的解读也不一样（助手看上下文，生成看产物）。 */
  function modelsPanel(p, models) {
    var groups = useList().map(function (use) {
      return { use: use, rows: models.filter(function (m) {
        return usesOfModel(m).indexOf(use.id) >= 0;
      }) };
    });
    /* 词表没读到时也别把模型藏起来：退回一块「全部」。 */
    if (!groups.length) groups = [{ use: { id: '', label: '模型', short: '全部' }, rows: models }];
    var body = groups.map(function (group) {
      var head = '<div class="mp-models-head"><b>' + esc(group.use.label) + '（' +
        group.rows.length + '）</b>' +
        (group.use.note ? '<span class="mp-hint">' + esc(group.use.note) + '</span>' : '') +
        '<button class="btn ghost" type="button" data-act="m-new" data-id="' + esc(p.id) +
          '" data-use="' + esc(group.use.id) + '">＋ 添加</button></div>';
      var rows = group.rows.map(modelRow).join('');
      if (!rows) {
        rows = '<div class="mp-empty">' + (group.use.id === 'chat'
          ? '还没有对话模型。助手模型下拉只列这一块，生图 / 生视频模型不会出现在那里。'
          : '还没有生成模型。画布节点菜单只列这一块。') + '</div>';
      }
      return '<div class="mp-models-group" data-use="' + esc(group.use.id) + '">' +
        head + '<div class="mp-models">' + rows + '</div></div>';
    }).join('');

    return '<div class="mp-models-head"><b>模型（' + models.length + '）</b>' +
      '<span class="mp-hint">按用途分两块：AI 助手用「对话」那一块，画布节点用「生成」那一块。</span>' +
      '</div>' + body;
  }

  /* ------------------------------------------------------------ 连接表单 */

  function renderForm() {
    var host = $('mpForm');
    if (state.providerForm) { host.innerHTML = providerFormHtml(); return; }
    if (state.modelForm) { host.innerHTML = modelFormHtml(); return; }
    host.innerHTML = '';
  }

  function authSelect(mode) {
    var opts = [['header', '请求头（最常见）'], ['query', '查询参数'], ['none', '不需要认证']];
    return opts.map(function (o) {
      return '<option value="' + o[0] + '"' + (mode === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
    }).join('');
  }

  /* 领域勾选块：连接与模型共用。selected 是当前已勾的 id 数组。
     用 button 而不是 checkbox：这套页面的表单全是 .btn 风格，原生复选框在深色下
     对比度不够，还要另配一套样式。 */
  function domainChips(selected) {
    return domainList().map(function (item) {
      var on = (selected || []).indexOf(item.id) >= 0;
      return '<button type="button" class="mp-chip' + (on ? ' on' : '') +
        '" data-pick-domain="' + esc(item.id) + '" title="' + esc(item.note || '') + '">' +
        esc(item.label) + '</button>';
    }).join('');
  }

  /* 用途勾选块：对话（AI 助手）与生成（画布 / 应用）。两块清单本来就是分开消费的，
     这里只是把「凭什么进哪一栏」摆到用户眼前。词表来自 /vocab 的 uses：
     前端不再抄一份——加第三种用途时要能只改后端一处。 */
  function useList() { return (state.vocab.uses || []); }

  function useChips(selected) {
    return useList().map(function (item) {
      var on = (selected || []).indexOf(item.id) >= 0;
      return '<button type="button" class="mp-chip' + (on ? ' on' : '') +
        '" data-pick-use="' + esc(item.id) + '" title="' + esc(item.note) + '">' +
        esc(item.label) + '</button>';
    }).join('');
  }

  /* 能力勾选块：勾选清单随「用途」联动——助手只能勾文本/图片/音频（图片＝能看图，
     音频＝能听音），生成勾的是产物。词表来自 /vocab 的 standard，前端不另存一份。 */
  function standardUses() {
    var std = ((state.vocab.domains || {}).standard || {}).uses || [];
    return std.length ? std : useList();
  }

  function kindsForUses(uses) {
    var picked = uses && uses.length ? uses : ['generate'];
    var out = [];
    standardUses().forEach(function (item) {
      if (picked.indexOf(item.id) < 0) return;
      (item.kinds || []).forEach(function (id) { if (out.indexOf(id) < 0) out.push(id); });
    });
    // 固定按「文本 → 图片 → 音频 → 视频」的展示顺序，勾选换用途时位置不跳
    return ['text', 'image', 'audio', 'video'].filter(function (id) {
      return out.indexOf(id) >= 0;
    });
  }

  function kindChips(selected, uses) {
    return kindsForUses(uses).map(function (id) {
      var on = (selected || []).indexOf(id) >= 0;
      return '<button type="button" class="mp-chip' + (on ? ' on' : '') +
        '" data-pick-kind="' + esc(id) + '">' + esc(domainLabel(id)) + '</button>';
    }).join('');
  }

  function kindHint(uses) {
    var picked = uses && uses.length ? uses : ['generate'];
    var notes = standardUses().filter(function (item) {
      return picked.indexOf(item.id) >= 0;
    }).map(function (item) { return item.note; });
    return notes.join('；') || '先选用途，能力清单跟着用途变。';
  }

  /* 可调用类型：按领域分组，一个模型可以横跨多组（多模态）。
     与后端 ops 是同一份定义（/vocab 的 domains.types），这里不维护第二张表。 */
  function typeChips(selected) {
    var groups = (state.vocab.domains || {}).groups || [];
    if (!groups.length) return '<span class="mp-hint">词表没读到，可先保存，稍后回来补类型。</span>';
    return groups.map(function (group) {
      if (!group.types || !group.types.length) return '';
      return '<div class="mp-type-row"><b>' + esc(group.label) + '</b>' +
        group.types.map(function (type) {
          var on = (selected || []).indexOf(type.op) >= 0;
          var io = (type.inputs || []).map(function (key) {
            return key === 'text' ? '文' : key === 'image' ? '图' : key === 'video' ? '视' : '音';
          }).join('＋');
          return '<button type="button" class="mp-chip' + (on ? ' on' : '') +
            '" data-pick-type="' + esc(type.op) + '" title="' + esc(type.op) + '">' +
            esc(type.label) + '<i>' + esc(io) + '</i></button>';
        }).join('') + '</div>';
    }).join('');
  }

  function providerFormHtml() {
    var f = state.providerForm;
    var row = f.row || {};
    var auth = row.auth || { mode: 'header', header: 'Authorization', prefix: 'Bearer ' };
    var isEdit = f.mode === 'edit';
    var policyOpts = state.policies.map(function (p) {
      return '<option value="' + esc(p.id) + '"' +
        (row.policy_id === p.id ? ' selected' : '') + '>' + esc(p.label) + '</option>';
    }).join('');
    var hint = (policyOf(row.policy_id) || {}).label || '';

    return '<div class="mp-form" id="mpProviderForm">' +
      '<h3>' + (isEdit ? '编辑连接' : '新建连接') + '</h3>' +
      '<div class="mp-field-row">' +
        '<div class="mp-field"><label>显示名</label>' +
          '<input id="mpLabel" value="' + esc(row.label || '') + '" placeholder="例如：某某云"></div>' +
        '<div class="mp-field"><label>连接 id（英文，留空按显示名生成）</label>' +
          '<input id="mpId" value="' + esc(row.id || '') + '" placeholder="例如：foo-cloud"' +
          (isEdit ? ' disabled' : '') + '></div>' +
      '</div>' +
      '<div class="mp-field"><label>API 根地址</label>' +
        '<input id="mpBase" placeholder="https://api.foo.com" value="' + esc(row.base || '') + '"></div>' +
      '<div class="mp-field"><label>覆盖领域（可多选；勾两个以上就算多模态厂商）</label>' +
        '<div class="mp-chips" id="mpDomainsPick">' + domainChips(row.domains || []) + '</div>' +
        '<span class="mp-hint">领域决定这条连接被哪些入口看见：画布按领域筛模型，' +
          '应用按领域挑厂商。留空不勾＝按它下面的模型自动汇总。</span></div>' +
      '<div class="mp-field"><label>接线策略（决定目录怎么拉、换 Key 会不会作废旧目录、能不能进对话）</label>' +
        '<select id="mpPolicy">' + policyOpts + '</select>' +
        '<span class="mp-hint" id="mpPolicyHint">' + esc(hint) + '</span></div>' +
      '<div class="mp-field-row-3">' +
        '<div class="mp-field"><label>认证方式</label>' +
          '<select id="mpAuthMode">' + authSelect(auth.mode || 'header') + '</select></div>' +
        '<div class="mp-field" id="mpHeaderField"><label>请求头名</label>' +
          '<input id="mpAuthHeader" value="' + esc(auth.header || 'Authorization') + '"></div>' +
        '<div class="mp-field"><label>前缀（Key 前面那一段）</label>' +
          '<input id="mpAuthPrefix" value="' + esc(auth.prefix == null ? 'Bearer ' : auth.prefix) + '"></div>' +
      '</div>' +
      '<div class="mp-field-row">' +
        '<div class="mp-field" id="mpQueryField"><label>查询参数名（认证方式选「查询参数」时才用）</label>' +
          '<input id="mpAuthQuery" value="' + esc(auth.query || 'api_key') + '"></div>' +
        '<div class="mp-field"><label>读哪个环境变量（可选，配了就不用往界面里贴 Key）</label>' +
          '<input id="mpAuthEnv" value="' + esc(auth.env || '') + '" placeholder="例如 FOO_API_KEY"></div>' +
      '</div>' +
      '<div class="mp-field"><label>备注（可选）</label>' +
        '<input id="mpNotes" value="' + esc(row.notes || '') + '" placeholder="例如：走代理、限流 10 次/分"></div>' +
      '<label class="mp-check"><input type="checkbox" id="mpEnabled"' +
        (row.enabled === false ? '' : ' checked') + '> 启用这条连接</label>' +
      '<div class="mp-form-acts">' +
        '<button class="btn primary" type="button" data-act="p-save">' +
          (isEdit ? '保存' : '创建') + '</button>' +
        '<button class="btn ghost" type="button" data-act="p-cancel">取消</button>' +
        '<span class="mp-hint">创建后先「测连接」再「拉目录」，最后才加模型——顺序反了会在目录为空时以为配置错了。</span>' +
      '</div></div>';
  }

  function modelFormHtml() {
    var f = state.modelForm;
    var row = f.row || {};
    var isEdit = f.mode === 'edit';
    var proto = row.protocol || {};
    var bills = state.vocab.billings.length ? state.vocab.billings : ['free', 'credits', 'unknown'];

    /* 用途/能力：新加的模型从「这一组里点＋」进来，默认就落在那一组；
       编辑时按已存的声明回显。能力没声明就按主产物回显，不凭空补。 */
    var usesNow = (row.uses && row.uses.length) ? row.uses : (f.use ? [f.use] : ['generate']);
    var kindsNow = (row.kinds && row.kinds.length) ? row.kinds
      : ((row.capability && row.capability !== 'multimodal') ? [row.capability] : []);
    /* 对话模型的能力勾的是「能看懂什么」，存在 `domains` 里（产物恒为文字）。
       回显时读 domains，否则「能看图」这个声明在编辑态看不见、一保存就被洗掉。 */
    if (usesNow.indexOf('generate') < 0 && (row.domains || []).length) {
      kindsNow = row.domains.slice();
    }
    var billOpts = bills.map(function (b) {
      return '<option value="' + esc(b) + '"' + ((row.billing || 'unknown') === b ? ' selected' : '') + '>' + esc(b) + '</option>';
    }).join('');
    var presetNames = Object.keys(state.presets);
    var presetOpts = presetNames.map(function (n) {
      return '<option value="' + esc(n) + '">' + esc(n) + '</option>';
    }).join('');

    return '<div class="mp-form" id="mpModelForm">' +
      '<h3>' + (isEdit ? '编辑模型协议' : '添加模型') + ' · ' + esc(f.pid) + '</h3>' +
      '<div class="mp-field-row">' +
        '<div class="mp-field"><label>模型名（英文，接口里传的那个）</label>' +
          '<input id="mpName" value="' + esc(row.name || '') + '" placeholder="例如：flux-dev"' +
          (isEdit ? ' disabled' : '') + '></div>' +
        '<div class="mp-field"><label>显示名</label>' +
          '<input id="mpModelLabel" value="' + esc(row.label || '') + '" placeholder="例如：FLUX 开发版"></div>' +
      '</div>' +
      '<div class="mp-field-row">' +
        '<div class="mp-field"><label>计费</label><select id="mpBilling">' + billOpts + '</select></div>' +
        '<div class="mp-field"><label>计费说明（可选）</label>' +
          '<input id="mpCredit" value="' + esc(row.credit_hint || '') + '" placeholder="例如：1 张 0.2 点"></div>' +
      '</div>' +
      /* 上下文窗口：AI 助手的预算按它算（读多少字、留多少历史）。留空＝后端按
         上游目录里给的 context_length 或内置型号表自动识别；自建网关、改名发布
         的模型认不出来，就在这里填官方值——填一次，两份剧本就能一次读完。 */
      '<div class="mp-field-row">' +
        '<div class="mp-field"><label>上下文窗口（token）</label>' +
          '<input id="mpCtxWindow" type="number" min="0" step="1000" value="' +
            (row.context_window || '') + '" placeholder="留空＝自动识别，例如 128000">' +
          '<span class="mp-hint">助手按「窗口 − 输出预留」算这一轮能读多少字：' +
            '128K 的模型能一次吃完两份剧本，填小了就会在中途截断并写明还剩多少。</span></div>' +
        '<div class="mp-field"><label>单次输出上限（token，可选）</label>' +
          '<input id="mpMaxOutput" type="number" min="0" step="1024" value="' +
            (row.max_output || '') + '" placeholder="留空＝按模型默认，例如 8192"></div>' +
      '</div>' +
      /* 两轴标准（2026-11-26）：只问「用途」和「能力」。以前还要再选一个单选的
         「主领域」，它和多选的能力打架时谁也不知道以哪个为准——现在主产物由
         能力清单的第一项推，界面上不再出现第三个分类控件。 */
      '<div class="mp-field"><label>用途（给谁用）</label>' +
        '<div class="mp-chips" id="mpUsesPick">' + useChips(usesNow) + '</div>' +
        '<span class="mp-hint" id="mpUsesHint">勾「AI 助手」＝进助手模型下拉；' +
          '勾「画布生成」＝进画布节点菜单。两处都要用就都勾。</span></div>' +
      '<div class="mp-field"><label>能力（可多选）</label>' +
        '<div class="mp-chips" id="mpKindPick">' + kindChips(kindsNow, usesNow) + '</div>' +
        '<span class="mp-hint" id="mpKindHint">' + esc(kindHint(usesNow)) + '</span></div>' +
      '<div class="mp-field" id="mpOpsField"' +
        (usesNow.indexOf('generate') < 0 ? ' hidden' : '') + '>' +
        '<label>可调用类型（生成用途的细一级；不勾＝按能力推导）</label>' +
        '<div class="mp-chips mp-chips-block" id="mpTypePick">' + typeChips(state.types) + '</div>' +
        '<span class="mp-hint">类型比能力细一级：文生图和图生图同属图片、两个类型。' +
          '横跨两个能力的勾选就是「多模态」。对话用途用不到这一块。</span></div>' +
      (isEdit ? '' :
        '<div class="mp-field"><label>从预设起稿（只填模板，不会发请求）</label>' +
          '<div style="display:flex;gap:8px">' +
            '<select id="mpPreset" style="flex:1">' + presetOpts + '</select>' +
            '<button class="btn ghost" type="button" data-act="p-fill">填入</button>' +
          '</div><span class="mp-hint">预设只覆盖「提交/响应/轮询」骨架，地址路径和字段名还得按厂商文档改。</span></div>') +
      '<div class="mp-proto">' +
        '<div class="mp-proto-head"><b>协议（v2）</b>' +
          '<span class="mp-hint">提交即计费的请求不会重试；只有查询阶段按状态码退避重试。</span></div>' +
        '<div class="mp-field"><label>submit / response / poll 三段声明</label>' +
          '<textarea id="mpProto" rows="16" spellcheck="false">' +
          esc(JSON.stringify(proto, null, 2)) + '</textarea></div>' +
        '<div class="mp-field-row">' +
          '<div class="mp-field"><label>预览用的提示词</label>' +
            '<input id="mpCtxPrompt" value="一只猫"></div>' +
          '<div class="mp-field"><label>预览用的参数（JSON）</label>' +
            '<input id="mpCtxParams" value=\'' + DEFAULT_PARAMS + '\'></div>' +
        '</div>' +
        '<div class="mp-form-acts">' +
          '<button class="btn ghost" type="button" data-act="p-validate">校验协议</button>' +
          '<button class="btn ghost" type="button" data-act="p-preview">本地预览</button>' +
          '<button class="btn primary" type="button" data-act="p-model-save">' +
            (isEdit ? '保存' : '添加') + '</button>' +
          '<button class="btn ghost" type="button" data-act="p-cancel">取消</button>' +
        '</div>' +
        previewHtml() +
      '</div></div>';
  }

  function previewHtml() {
    var pv = state.preview;
    if (!pv) return '';
    var d = pv.data || {};
    if (!d.ok) {
      return '<div class="mp-preview is-bad"><h4>渲染不出请求</h4><pre>' +
        esc(d.reason || '未知原因') + '</pre></div>';
    }
    var req = d.request || {};
    var body = req.json == null ? req.form : req.json;
    return '<div class="mp-preview">' +
      '<h4>这次会发什么（Key 已掩码，未联网）</h4>' +
      '<pre><span class="mp-url">' + esc((req.method || '?') + ' ' + (req.url || '')) + '</span>\n' +
        esc(JSON.stringify(req.headers || {}, null, 2)) + '\n' +
        esc(JSON.stringify(body || {}, null, 2)) + '</pre>' +
      '<h4 style="margin-top:12px">结果从哪里取</h4>' +
      '<pre>' + esc(JSON.stringify(d.response || {}, null, 2)) +
        (Object.keys(d.poll || {}).length ? '\n\n轮询：' + esc(JSON.stringify(d.poll)) : '') + '</pre>' +
      ((d.notes || []).length
        ? '<ul>' + d.notes.map(function (n) { return '<li>' + esc(n) + '</li>'; }).join('') + '</ul>'
        : '') +
      '</div>';
  }

  function renderList() {
    var box = $('mpList');
    var rows = state.providers.filter(function (p) {
      return !state.domain || domainsOfProvider(p).indexOf(state.domain) >= 0;
    });
    if (state.providers.length && !rows.length) {
      box.innerHTML = '<div class="mp-empty">这个领域下还没有连接。' +
        '给已有连接勾上领域，或新建一条。</div>';
      return;
    }
    if (!state.providers.length) {
      box.innerHTML = '<div class="mp-empty">还没有任何连接。<br>' +
        '点右上角「新建连接」先挑一家厂商，填个 Key 就能开始；表里没有的厂商走' +
        '「自定义接口」或「手动填写」。「导入旧配置」可以把渠道页里登记过的' +
        '外部 API 服务商搬过来。</div>';
      return;
    }
    box.innerHTML = rows.map(providerCard).join('');
  }

  /* ------------------------------------------------------------ 动作 */

  function readProviderPayload() {
    var mode = $('mpAuthMode').value;
    return {
      label: $('mpLabel').value.trim(),
      id: $('mpId').value.trim(),
      base: $('mpBase').value.trim(),
      policy_id: $('mpPolicy').value,
      notes: $('mpNotes').value.trim(),
      enabled: $('mpEnabled').checked,
      domains: pickedDomains(),
      auth: {
        mode: mode,
        header: $('mpAuthHeader').value.trim(),
        prefix: $('mpAuthPrefix').value,
        query: $('mpAuthQuery').value.trim(),
        env: $('mpAuthEnv').value.trim()
      }
    };
  }

  function pickedDomains() {
    var host = $('mpDomainsPick');
    if (!host) return [];
    return Array.prototype.slice.call(host.querySelectorAll('.mp-chip.on'))
      .map(function (el) { return el.getAttribute('data-pick-domain'); });
  }

  async function saveProvider() {
    var f = state.providerForm;
    if (!f) return;
    var payload = readProviderPayload();
    if (!payload.base) { toast('先填 API 根地址', true); return; }
    try {
      if (f.mode === 'edit') {
        await api(API + '/' + encodeURIComponent(f.row.id), 'PUT', payload);
        toast('已保存');
      } else {
        await api(API, 'POST', payload);
        toast('已创建。下一步：设置 Key → 测连接 → 拉目录 → 加模型');
      }
      state.providerForm = null;
      await load();
    } catch (err) { toast('保存失败：' + err.message, true); }
  }

  /* 只回写用户可声明的键。摘要里带回来的 `external` / `protocol_v2` 是内部标记，
     回写会把「这是外部模型」写进模型行，下次读出来就变成两份来源各说一套。 */
  var DECLARABLE_CAPS = ['ops', 'roles', 'limits'];

  function declaredCaps(row) {
    var base = row.capabilities || {};
    var out = {};
    DECLARABLE_CAPS.forEach(function (key) {
      if (base[key] !== undefined && base[key] !== null) out[key] = base[key];
    });
    if (state.types.length) out.ops = state.types.slice();
    else delete out.ops;
    return out;
  }

  async function saveModel() {    var f = state.modelForm;
    if (!f) return;
    var text = $('mpProto').value.trim() || '{}';
    var proto;
    try { proto = JSON.parse(text); }
    catch (e) { toast('协议不是合法 JSON：' + e.message, true); return; }
    var uses = pickedUses();
    var kinds = pickedKinds();
    if (!uses.length) { toast('先选用途：给 AI 助手用，还是给画布节点用', true); return; }
    if (!kinds.length) { toast('至少勾一个能力（文本 / 图片 / 音频 / 视频）', true); return; }
    var payload = {
      provider: f.pid,
      name: $('mpName').value.trim(),
      label: $('mpModelLabel').value.trim(),
      // 主产物由能力清单推（第一项），界面上不再有第三个分类控件
      capability: kinds[0],
      kinds: kinds,
      uses: uses,
      // 能处理的模态：助手勾「图片」＝能看图，写进 domains 供视觉判定；
      // 生成用途下它同时是产物，连接按领域筛选也读这份汇总。
      domains: kinds,
      billing: $('mpBilling').value,
      credit_hint: $('mpCredit').value.trim(),
      // 窗口与输出上限：0 表示交给后端自动识别（上游目录 / 内置型号表）。
      context_window: Math.max(0, Number($('mpCtxWindow').value || 0) || 0),
      max_output: Math.max(0, Number($('mpMaxOutput').value || 0) || 0),
      protocol: proto,
      capabilities: declaredCaps(f.row || {})
    };
    if (!payload.name && f.mode !== 'edit') { toast('模型名不能为空', true); return; }
    try {
      if (f.mode === 'edit') {
        await api(API + '/' + encodeURIComponent(f.pid) + '/models/' +
          modelSlug(f.row), 'PUT', payload);
        toast('协议已保存');
      } else {
        await api(API + '/' + encodeURIComponent(f.pid) + '/models', 'POST', payload);
        toast('已添加模型');
      }
      state.modelForm = null;
      state.preview = null;
      await load();
    } catch (err) { toast('保存失败：' + err.message, true); }
  }

  /* 模型表单上的能力勾选（#mpKindPick），与连接的 #mpDomainsPick 分开取：
     同一页有多个勾选块，按容器取才不会把另一块的勾选算进来。 */
  function pickedKinds() {
    var host = $('mpKindPick');
    if (!host) return [];
    return Array.prototype.slice.call(host.querySelectorAll('.mp-chip.on'))
      .map(function (el) { return el.getAttribute('data-pick-kind'); });
  }

  function pickedUses() {
    var host = $('mpUsesPick');
    if (!host) return [];
    return Array.prototype.slice.call(host.querySelectorAll('.mp-chip.on'))
      .map(function (el) { return el.getAttribute('data-pick-use'); });
  }

  /* 旧口径的「按可调用类型反推领域」已删除：能力清单现在由用户直接勾，
     类型只负责细一级的动作（文生图 / 图生图），不再反向决定分类。 */

  function contextPayload() {
    var prompt = ($('mpCtxPrompt') || {}).value || '';
    var raw = ($('mpCtxParams') || {}).value || '{}';
    var params;
    try { params = JSON.parse(raw); }
    catch (e) { throw new Error('预览参数不是合法 JSON：' + e.message); }
    return { prompt: prompt, params: params };
  }

  function protocolPayload() {
    var text = ($('mpProto') || {}).value || '{}';
    try { return JSON.parse(text); }
    catch (e) { throw new Error('协议不是合法 JSON：' + e.message); }
  }

  async function validateProtocol() {
    var f = state.modelForm;
    if (!f) return;
    try {
      var provider = null;
      for (var i = 0; i < state.providers.length; i++) {
        if (state.providers[i].id === f.pid) provider = state.providers[i];
      }
      var res = await api(PROTO + '/validate', 'POST', {
        base: (provider || {}).base || '',
        protocol: protocolPayload()
      });
      // 后端会补默认值（轮询间隔、超时），校验通过时把这些回填到编辑器里，
      // 让用户看到「实际会被执行成什么」，而不是自己写的那份草稿。
      $('mpProto').value = JSON.stringify(res.protocol, null, 2);
      toast('协议通过校验，已按后端默认值回填');
    } catch (err) { toast('协议有问题：' + err.message, true); }
  }

  async function previewProtocol() {
    var f = state.modelForm;
    if (!f) return;
    try {
      var data = await api(PROTO + '/preview', 'POST', {
        provider: f.pid,
        model: { protocol: protocolPayload() },
        context: contextPayload()
      });
      state.preview = { pid: f.pid, data: data };
      // 只重绘预览块：整表重绘会把用户正在编辑的 textarea 洗掉
      var form = $('mpModelForm');
      var old = form.querySelector('.mp-preview');
      if (old) old.outerHTML = previewHtml();
      else form.querySelector('.mp-proto').insertAdjacentHTML('beforeend', previewHtml());
    } catch (err) { toast('预览失败：' + err.message, true); }
  }

  async function act(fn) {
    try { await fn(); }
    catch (err) { toast(err.message || '操作失败', true); }
  }

  /* ------------------------------------------------------------ 事件 */

  /* 领域筛选、领域勾选、类型勾选：都是「就地切类名」，不重绘整页——
     重绘会把用户正在填的其它字段洗掉（与认证方式切换同一个理由）。 */
  document.addEventListener('click', function (ev) {
    var chip = ev.target.closest('[data-pick-domain],[data-pick-type],[data-pick-use],[data-pick-kind]');
    if (chip) {
      chip.classList.toggle('on');
      if (chip.hasAttribute('data-pick-type')) {
        // 类型按领域分组渲染，勾选要跨组收：所以查整个容器，不查当前这一行。
        var box = $('mpTypePick');
        state.types = box ? Array.prototype.slice.call(box.querySelectorAll('.mp-chip.on'))
          .map(function (el) { return el.getAttribute('data-pick-type'); }) : [];
      }
      /* 换用途要重画能力清单：助手能勾的和生成能勾的不是同一批。已经勾了、
         但新用途下不成立的（比如把「生成」取消勾选后的「视频」）就地丢掉，
         否则会带着一个看不见的声明保存下去。 */
      if (chip.hasAttribute('data-pick-use') && $('mpKindPick')) {
        var uses = pickedUses();
        var allowed = kindsForUses(uses);
        var kept = pickedKinds().filter(function (id) { return allowed.indexOf(id) >= 0; });
        if (!kept.length) kept = allowed.slice(0, 1);
        $('mpKindPick').innerHTML = kindChips(kept, uses);
        var hint = $('mpKindHint');
        if (hint) hint.textContent = kindHint(uses);
        /* 纯对话模型不显示「可调用类型」：那一块全是文生图/图生视频，摆在
           一个只负责聊天的模型下面，只会让人以为它还能画图。 */
        var opsField = $('mpOpsField');
        if (opsField) opsField.hidden = uses.indexOf('generate') < 0;
      }
      return;
    }
    var domainBtn = ev.target.closest('[data-domain]');
    if (domainBtn) {
      state.domain = domainBtn.getAttribute('data-domain') || '';
      renderDomainsFilter();
      renderList();
      return;
    }
  });

  /* 目录型号的勾选：只同步状态与按钮文案，不重渲染。 */
  document.addEventListener('change', function (ev) {
    var el = ev.target;
    if (!el || !el.classList || !el.classList.contains('mp-adopt-pick')) return;
    var host = el.closest('[data-adopt-card]');
    if (host) syncAdopt(host.getAttribute('data-adopt-card'));
  });

  document.addEventListener('click', function (ev) {
    var el = ev.target.closest('[data-act]');
    if (!el) return;
    var actName = el.getAttribute('data-act');
    var id = el.getAttribute('data-id') || '';

    /* 「新建连接」默认走向导（先挑厂商，地址/认证/策略按内置预设带出来）：
       六件事里五件对同一家永远一样，手填只会多出抄错的机会。向导脚本没加载时
       退回原来那张高级表单，点了不能没反应。 */
    if (actName === 'new' && window.__providerWizardOpen) {
      window.__providerWizardOpen();
      return;
    }

    if (actName === 'new' || actName === 'new-adv') {
      state.providerForm = { mode: 'new', row: { policy_id: (state.policies[0] || {}).id || '' } };
      state.modelForm = null; state.keyFor = ''; state.preview = null;
      renderAll();
      var label = $('mpLabel'); if (label) label.focus();
      return;
    }

    if (actName === 'toggle') {
      state.open[id] = !state.open[id];
      renderList();
      return;
    }

    if (actName === 'edit') {
      var row = null;
      state.providers.forEach(function (p) { if (p.id === id) row = p; });
      if (!row) return;
      state.providerForm = { mode: 'edit', row: row };
      state.modelForm = null; state.keyFor = ''; state.preview = null;
      renderAll();
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }

    if (actName === 'p-cancel') {
      state.providerForm = null; state.modelForm = null; state.preview = null;
      renderAll();
      return;
    }

    if (actName === 'key') {
      state.keyFor = (state.keyFor === id) ? '' : id;
      state.open[id] = true;
      renderList();
      var input = $('mpKeyValue'); if (input) input.focus();
      return;
    }

    if (actName === 'key-cancel') { state.keyFor = ''; renderList(); return; }

    if (actName === 'key-save') {
      var value = ($('mpKeyValue') || {}).value || '';
      if (!value.trim()) { toast('留空等于不改；要删除请点「清除 Key」', true); return; }
      act(async function () {
        var r = await api(API + '/' + encodeURIComponent(id) + '/key', 'POST', { key: value });
        var p = r.provider || {};
        state.keyFor = '';
        await load();
        toast('Key 已保存，界面只显示末四位：' + (p.key_hint || '••••'));
      });
      return;
    }

    if (actName === 'key-clear') {
      act(async function () {
        var ok = await ask({
          title: '清除 Key',
          message: '清除这条连接的 Key？',
          note: '清掉之后所有用到它的模型都会鉴权失败。',
          okText: '清除', danger: true
        });
        if (!ok) return;
        await api(API + '/' + encodeURIComponent(id) + '/key', 'POST', { key: '__clear__' });
        state.keyFor = '';
        await load();
        toast('Key 已清除');
      });
      return;
    }

    if (actName === 'test') {
      el.disabled = true;
      act(async function () {
        var r = await api(API + '/' + encodeURIComponent(id) + '/test', 'POST', {});
        if (r.ok) {
          var n = (r.models || []).length;
          toast('连得上（' + (r.latency_ms || 0) + 'ms，HTTP ' + r.status + '）' +
            (n ? '，看到 ' + n + ' 个型号' : '，但没解析出型号清单'));
        } else {
          toast('连不上：' + (r.reason || '未知原因'), true);
        }
      }).then(function () { el.disabled = false; });
      return;
    }

    if (actName === 'catalog') {
      el.disabled = true;
      act(async function () {
        var r = await api(API + '/' + encodeURIComponent(id) + '/catalog/refresh', 'POST', {});
        var c = r.catalog || {};
        state.open[id] = true;
        await load();
        if (c.source === 'remote') toast('已从厂商拉到 ' + (c.models || []).length + ' 个型号');
        else toast('没能拉到目录：' + (c.warning || '原因不明') + '（界面已按策略标注来源，不会当成已验证）', true);
      }).then(function () { el.disabled = false; });
      return;
    }

    if (actName === 'del') {
      var target = null;
      state.providers.forEach(function (p) { if (p.id === id) target = p; });
      var name = (target && (target.label || target.id)) || id;
      act(async function () {
        var ok = await ask({
          title: '删除连接',
          message: '删除连接「' + name + '」？',
          note: '它下面的模型要先单独删除；Key 会一起清掉。',
          okText: '删除', danger: true
        });
        if (!ok) return;
        var r = await api(API + '/' + encodeURIComponent(id), 'DELETE');
        delete state.open[id];
        await load();
        toast(r.had_key ? '连接已删除（Key 一并清除）' : '连接已删除');
      });
      return;
    }

    if (actName === 'adopt') {
      /* 只导勾上的：目录动辄十几个型号，全导会把画布菜单和助手下拉一起塞满。
         勾选状态以 DOM 为准（用户可能刚点过），提交前先同步一次。 */
      var chosen = syncAdopt(id);
      if (!chosen.length) { toast('先勾选要导入的型号', true); return; }
      el.disabled = true;
      act(async function () {
        var path = API + '/' + encodeURIComponent(id) + '/catalog/adopt';
        var dry = await api(path, 'POST', { names: chosen });
        var todo = (dry.plan || []).filter(function (row) { return !row.exists; });
        if (!todo.length) { toast('选中的型号都已经添加过了'); return; }
        var lines = todo.slice(0, 8).map(function (row) {
          return '· ' + row.name + '  →  ' + row.id +
            '（' + row.capability + '：' + ((row.ops_label || []).join(' / ') || '未定') + '）';
        });
        var more = todo.length > 8 ? '\n… 还有 ' + (todo.length - 8) + ' 个' : '';
        var ok = await ask({
          title: '导入选中的型号',
          message: '将添加 ' + todo.length + ' 个模型：\n\n' + lines.join('\n') + more,
          note: '分类与动作是按型号名推导的（界面上会标「推导」），不对的话在「协议」里改。',
          okText: '导入'
        });
        if (!ok) return;
        var done = await api(path, 'POST', { names: chosen, apply: true });
        state.open[id] = true;
        await load();
        var failed = done.failed || [];
        toast('已添加 ' + (done.added || []).length + ' 个模型' +
              (failed.length ? '；' + failed.length + ' 个失败：' + failed[0].error : ''),
              failed.length > 0);
      }).then(function () { el.disabled = false; });
      return;
    }

    /* 全选 / 全不选：只动 DOM 勾选，不重渲染面板（不然会把复选框节点换掉，
       滚动位置也会跳回顶部）。 */
    if (actName === 'adopt-all' || actName === 'adopt-none') {
      var box = document.querySelector('[data-adopt-card="' + id + '"]');
      if (!box) return;
      var on = actName === 'adopt-all';
      Array.prototype.forEach.call(box.querySelectorAll('.mp-adopt-pick'), function (item) {
        if (!item.disabled) item.checked = on;
      });
      syncAdopt(id);
      return;
    }

    if (actName === 'm-new') {
      state.types = [];
      /* 从哪一组点「＋ 添加」就默认落在哪一组：点「对话」进来却默认成生成，
         用户得自己发现要改用途，改漏了就是「加了但助手下拉里没有」。 */
      var use = el.getAttribute('data-use') || 'generate';
      state.modelForm = { pid: id, mode: 'new', use: use,
                          row: { billing: 'unknown', uses: [use] } };
      state.providerForm = null; state.keyFor = ''; state.preview = null;
      state.open[id] = true;
      renderAll();
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }

    if (actName === 'm-edit') {
      var model = null;
      state.models.forEach(function (m) { if (m.id === id) model = m; });
      if (!model) return;
      state.types = ((model.capabilities || {}).ops || []).slice();
      state.modelForm = { pid: model.provider, mode: 'edit', row: model };
      state.providerForm = null; state.keyFor = ''; state.preview = null;
      renderAll();
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }

    if (actName === 'm-del') {
      var m2 = null;
      state.models.forEach(function (m) { if (m.id === id) m2 = m; });
      if (!m2) return;
      act(async function () {
        var ok = await ask({
          title: '删除模型',
          message: '删除模型「' + (m2.label || m2.name) + '」？',
          note: '只删登记，不影响厂商后台。',
          okText: '删除', danger: true
        });
        if (!ok) return;
        await api(API + '/' + encodeURIComponent(m2.provider) + '/models/' +
          modelSlug(m2), 'DELETE');
        await load();
        toast('已删除');
      });
      return;
    }

    if (actName === 'p-save') { act(saveProvider); return; }
    if (actName === 'p-model-save') { act(saveModel); return; }
    if (actName === 'p-validate') { act(validateProtocol); return; }
    if (actName === 'p-preview') { act(previewProtocol); return; }

    if (actName === 'p-fill') {
      var pick = ($('mpPreset') || {}).value || '';
      var preset = state.presets[pick];
      if (!preset) { toast('没有可用的预设', true); return; }
      $('mpProto').value = JSON.stringify(preset, null, 2);
      toast('已填入 ' + pick + '，记得把路径和字段名改成厂商文档里的');
      return;
    }
  });

  /* 认证方式切换只切显隐，不重绘表单 —— 重绘会把用户已经填好的其它字段清空 */
  document.addEventListener('change', function (ev) {
    if (ev.target && ev.target.id === 'mpAuthMode') {
      var mode = ev.target.value;
      var header = $('mpHeaderField');
      var query = $('mpQueryField');
      if (header) header.hidden = mode !== 'header';
      if (query) query.hidden = mode !== 'query';
      return;
    }
    if (ev.target && ev.target.id === 'mpPolicy') {
      var p = policyOf(ev.target.value);
      var hint = $('mpPolicyHint');
      if (hint && p) hint.textContent = p.label;
    }
  });

  $('mpMigrate').addEventListener('click', function () {
    var btn = this;
    act(async function () {
      var ok = await ask({
        title: '导入旧配置',
        message: '把渠道页里登记的外部 API 服务商与模型导入到这张表？',
        note: '只读取旧文件，不会删除或修改它；已经有同 id 的连接会跳过。',
        okText: '导入'
      });
      if (!ok) return;
      btn.disabled = true;
      var r = await api(API + '/migrate', 'POST', {});
      await load();
      var msg = '导入 ' + (r.providers || 0) + ' 条连接、' + (r.models || 0) + ' 个模型';
      if (r.skipped) msg += '，跳过 ' + r.skipped + ' 项（已存在或缺字段）';
      toast(msg);
    }).then(function () { btn.disabled = false; });
  });

  /* 向导提交后回来刷新：它挂在 window.top 上，只能靠这个钩子叫醒列表。 */
  window.__mpReload = load;

  /* 服务状态：与渠道页同一口径——只判「后端在不在」，不猜执行端连没连上。
     这个页面全是配置类操作，不会因为 ComfyUI 掉线而不可用，标错反而让人以为不能改配置。 */
  (async function ping() {
    try {
      await api('/api/status');
      var dot = $('engineDot');
      if (dot) dot.classList.add('ok');
      $('engineText').textContent = '服务在线';
    } catch (e) {
      $('engineText').textContent = '服务离线';
    }
  })();

  load();
})();
