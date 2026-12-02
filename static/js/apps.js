/* AI 应用库：模型统一管控台（独立组件，DOM 只操作本页）
 *
 * 数据：GET /api/apps?scope=all（内置 / 本地 / 云端 / 已接入 / 外部 API 全部模型 +
 *       已隐藏清单；服务端按产物类型分好类，带 slot/is_default/promoted）。
 * 操作：设为默认 → /api/workflow-registry/default ；隐藏/恢复 → /api/workflow-registry/hide ；
 *       设为内置 → promote|demote ；应用搬家 → GET/POST /api/apps/{id}/package（.libapp
 *       里带门面+参数+工作流+契约+封面，导入即用，不必再单独导工作流）；
 *       编辑门面 → PATCH /api/gen/models/{id}；调试运行 → /model-app?id= 。
 * 配置页 /settings 退役后，默认绑定与内置清单都在本页管控。
 */
(function () {
  'use strict';

  var $ = function (s) { return document.querySelector(s); };
  var state = { data: null, ready: false, cat: 'all', tag: '', q: '', src: 'all',
                vendor: 'all', editing: null, sel: '', models: null,
                // 左栏批量操作：picked 存 id（对象当集合用），lastPick 给 Shift 连选用
                picked: {}, lastPick: '' };
  /* 深链：?vendor=<厂商> 是新的「按厂商看」，?source=<来源> 保留给
     plugin-manager 的 /apps?source=plugin 老链接（换成厂商筛选后它仍然能用）。
     解析必须放在 state 之后——以前写在 var state 之前，赋值落在 undefined 上，
     异常又被 catch 吞掉，于是所有 ?source= 深链一直静默失效。 */
  try {
    var qs0 = new URLSearchParams(location.search);
    var wantedSource = qs0.get('source');
    if (wantedSource) state.src = wantedSource;
    var wantedVendor = qs0.get('vendor');
    if (wantedVendor) state.vendor = wantedVendor;
  } catch (e) { /* 老浏览器忽略深链 */ }

  var CAT_ICON = {
    image: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9" r="1.5"/><path d="M4 17l5-5 4 4 3-3 4 4"/></svg>',
    video: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9l5 3-5 3z"/></svg>',
    audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M9 18V5l10-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="16" cy="16" r="3"/></svg>',
    text: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 6h16M4 12h10M4 18h13"/></svg>',
    multimodal: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 5h7v7H4zM13 5h7v4h-7zM13 12h7v7h-7zM4 15h7v4H4z"/></svg>'
  };
  var CAT_NAME = { image: '图片', video: '视频', audio: '音频', text: '文本', multimodal: '多模态' };
  var SOURCE_LABEL = { builtin: '内置', local: '本地', imported: '已接入',
                       cloud: '云端', external: '外部 API' };
  /* 插件应用在目录里通常仍带 imported 来源；列表筛选要用稳定的派生 key，
     才能把「插件提供」和普通「已接入」分开。 */
  function sourceKey(app) {
    if (app.owner_appid) return 'plugin';
    return app.source_kind || 'local';
  }

  /* 厂商：应用库、应用页、画布都只认「谁家的」这一个口径。
     key 用于筛选与配色（稳定），label 用于显示；后端 /api/apps 已归一，
     这里只做缺字段时兜底，免得旧进程 / 旧缓存把 runninghub 原样露出来。 */
  /* comfy-local 是类别（自托管 ComfyUI），不是机器位置：同一条链路可落本机或云端，
     厂商标签只写类别，真正跑在哪看任务记录的执行端。 */
  var VENDOR_FALLBACK = { 'comfy-local': 'ComfyUI', runninghub: 'RunningHub',
                          h3: 'MiniMax H3', minimax: 'MiniMax' };
  function vendorOf(app) {
    var key = String(app.vendor || app.provider || '').toLowerCase();
    var label = String(app.vendor_label || '');
    if (!label) {
      /* 旧进程 / 旧缓存把 provider 原样塞进 provider_label（runninghub、comfy-local）。
         这种值与机器 id 相同，不算可读名，先走别名表；再兜不住才原样显示。 */
      var raw = String(app.provider_label || '');
      var alias = VENDOR_FALLBACK[key];
      label = alias || (raw && raw.toLowerCase() !== key ? raw : '') ||
        (app.owner_appid ? '插件应用' : '未标注厂商');
    }
    return { key: key || 'unknown', label: label };
  }

  /* 计费只有两种要先看清：免费、需积分。unknown 不装成免费，也不写「未知」占位——
     没有计费信息的应用干脆不显示这枚徽标，免得每一行都多一个灰块。 */
  function billingOf(app) {
    if (app.billing === 'free') return { key: 'free', text: '免费' };
    if (app.billing === 'credits') {
      return { key: 'credits',
               text: app.credit_hint ? ('需积分 · ' + app.credit_hint) : '需积分' };
    }
    return null;
  }
  function billingText(app) {
    var bill = billingOf(app);
    return bill ? bill.text : '';
  }

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  async function api(path, method, body, isForm) {
    var opt = { method: method || 'GET', cache: 'no-store' };
    if (body) {
      if (isForm) { opt.body = body; }
      else { opt.headers = { 'Content-Type': 'application/json' }; opt.body = JSON.stringify(body); }
    }
    var res = await fetch(path, opt);
    var text = await res.text();
    var data;
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: text }; }
    if (!res.ok) {
      /* detail 可能是 {code, message}（应用包导入用它区分「同名已存在」）：
         统一取 message，同时把 code 与 HTTP 状态挂在异常上给调用方判断。 */
      var detail = data.detail;
      var msg = detail && typeof detail === 'object'
        ? (detail.message || detail.code || ('HTTP ' + res.status))
        : (detail || ('HTTP ' + res.status));
      var err = new Error(msg);
      err.status = res.status;
      err.code = (detail && typeof detail === 'object' && detail.code) || '';
      throw err;
    }
    return data;
  }

  function toast(msg, bad) {
    var box = $('#toast');
    box.textContent = msg;
    box.classList.toggle('error', !!bad);
    box.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { box.hidden = true; }, 3400);
  }

  /* ------------------------------ 渲染 ------------------------------ */

  function visible(app, skipFacet) {
    if (state.cat !== 'all' && app.category !== state.cat) return false;
    if (!skipFacet) {
      if (state.vendor !== 'all' && vendorOf(app).key !== state.vendor) return false;
      if (state.src !== 'all' && sourceKey(app) !== state.src) return false;
    }
    if (state.tag && (app.tags || []).indexOf(state.tag) < 0) return false;
    if (state.q) {
      // 厂商名进搜索词：用户常常记得「RunningHub 那个双采流」，不记得应用名
      var hay = (app.label + ' ' + app.description + ' ' + (app.tags || []).join(' ') +
        ' ' + app.id + ' ' + vendorOf(app).label).toLowerCase();
      if (hay.indexOf(state.q.toLowerCase()) < 0) return false;
    }
    return true;
  }

  /* ------------------------------ 列表行 ------------------------------ */

  /* 列表行与详情卡共用一份「这应用现在是什么状态」的判断，
     避免左边标「内置」右边写「已接入」这种自相矛盾。 */
  function thumbHtml(app) {
    if (app.cover) return '<img src="' + esc(app.cover) + '" alt="">';
    return '<span class="ap-thumb-ph">' + (CAT_ICON[app.category] || CAT_ICON.image) + '</span>';
  }

  /* 行首的勾选块：默认淡出，hover / 选中 / 勾上后显形。批量操作全靠它，
     但平时不许抢走「点一行看详情」的主交互，所以只在左侧留一条窄槽。 */
  function pickHtml(app) {
    var on = !!state.picked[app.id];
    return '<span class="ap-pick' + (on ? ' on' : '') + '" role="checkbox" aria-checked="' +
      (on ? 'true' : 'false') + '" data-pick="' + esc(app.id) +
      '" title="勾选后可批量操作（Shift 连选）"><svg viewBox="0 0 12 12" aria-hidden="true">' +
      '<path d="M2.3 6.3l2.3 2.3 5-5"/></svg></span>';
  }

  function rowHtml(app) {
    var active = state.sel === app.id;
    var picked = !!state.picked[app.id];
    var v = vendorOf(app);
    var bill = billingOf(app);
    var flags = '';
    /* 计费徽标排在状态徽标最前：右对齐成一列，扫列表时价格位置固定。
       放标题行里会因为名称长短不一而左右跳动，反而更难扫。 */
    if (bill) {
      flags += '<span class="ap-flag bill ' + bill.key + '" title="' +
        esc(bill.key === 'free' ? '免费：跑本机或自备算力，不扣积分'
          : '需积分：每次生成会扣积分，运行前先看清') + '">' +
        esc(bill.text) + '</span>';
    }
    if (app.is_default) flags += '<span class="ap-flag def">默认</span>';
    if (app.promoted) flags += '<span class="ap-flag builtin">内置</span>';
    if (app.needs_config) flags += '<span class="ap-flag warn">需配置</span>';
    if (app.enabled === false) flags += '<span class="ap-flag off">停用</span>';
    /* 副标题只留「厂商 · N 参数」：分类在组头上，计费在右侧徽标里。
       原来三件事挤成一句 10.5px 灰字（「5 参数 · 免费」），厂商根本不出现，
       用户只能靠猜——这是「标识太乱、认不出」的直接原因（2026-11-16）。 */
    var sub = '<span class="ap-vendor" data-v="' + esc(v.key) + '"><i aria-hidden="true"></i>' +
      esc(v.label) + '</span><span class="ap-dot-sep">·</span>' +
      (app.params_count || 0) + ' 参数';
    return '<div role="option" tabindex="0" class="ap-row' + (active ? ' on' : '') +
      (picked ? ' picked' : '') + '" aria-selected="' + (active ? 'true' : 'false') +
      '" data-id="' + esc(app.id) + '">' +
      pickHtml(app) +
      '<span class="ap-row-thumb">' + thumbHtml(app) + '</span>' +
      '<span class="ap-row-main"><span class="ap-row-title"><b>' + esc(app.label) + '</b>' +
      '</span><span class="ap-row-sub">' + sub + '</span></span>' +
      '<span class="ap-row-flags">' + flags + '</span></div>';
  }

  /* ------------------------------ 详情卡 ------------------------------ */

  var PARAM_TYPE = { number: '数字', slider: '滑块', select: '下拉', dropdown: '下拉',
                     text: '文本', textarea: '多行文本', boolean: '开关' };

  function findModel(id) {
    var rows = (state.models && state.models.models) || [];
    for (var i = 0; i < rows.length; i++) if (rows[i].id === id) return rows[i];
    return null;
  }

  /* 参数表：右边这一栏的价值就在这——不用点进应用页就知道它能调什么、
     默认多少、范围多大。数据来自 /api/gen/models（同一份目录，不另造口径）。 */
  function paramsHtml(app) {
    var model = findModel(app.id);
    if (!model) return '<div class="ap-detail-note">参数清单读取中…</div>';
    var params = model.params || {};
    var slotNames = [];
    Object.keys(model.inputs || {}).forEach(function (k) {
      var decl = model.inputs[k] || {};
      slotNames = slotNames.concat(decl.slots || []);
      slotNames.push(k);
    });
    var panel = model.panel || {};
    var hidden = (panel.hidden || []).map(String);
    var rows = [];
    Object.keys(params).forEach(function (name) {
      if (name === 'prompt') return;
      var decl = params[name];
      if (!decl || typeof decl !== 'object') return;
      var isSlot = slotNames.indexOf(name) >= 0;
      var tag = isSlot ? '<span class="ap-mini-tag">素材</span>'
        : (hidden.indexOf(name) >= 0 ? '<span class="ap-mini-tag">页面上隐藏</span>' : '');
      var range = '';
      if (decl.options && decl.options.length) {
        range = decl.options.slice(0, 6).map(function (o) {
          return esc(typeof o === 'object' ? (o.value || o.label) : o);
        }).join(' / ') + (decl.options.length > 6 ? ' …' : '');
      } else if (decl.min != null || decl.max != null) {
        range = (decl.min != null ? decl.min : '–') + ' ~ ' + (decl.max != null ? decl.max : '–');
        if (decl.step != null) range += '（步进 ' + decl.step + '）';
      }
      rows.push('<tr><td><b>' + esc(decl.label || name) + '</b>' + tag +
        '<code>' + esc(name) + '</code></td>' +
        '<td>' + esc(PARAM_TYPE[String(decl.type || '').toLowerCase()] || decl.type || '—') + '</td>' +
        '<td><code>' + esc(decl.default == null ? '—' : decl.default) + '</code></td>' +
        '<td class="ap-param-range">' + (range || '<span class="ap-dim">—</span>') + '</td></tr>');
    });
    var slotRows = Object.keys(model.inputs || {}).map(function (bucket) {
      var decl = model.inputs[bucket] || {};
      if (!decl || !Object.keys(decl).length) return '';
      var label = decl.label || bucket;
      var max = decl.max || 0;
      var state_ = decl.slot_mode === 'none' ? '模板无素材槽'
        : (max ? ('最多 ' + max + ' 个') : '不限');
      return '<div class="ap-slot-row"><b>' + esc(label) + '</b>' +
        '<span>' + esc(state_) + ' · ' + esc(decl.accept || '') + '</span>' +
        ((decl.slots || []).length ? '<code>' + esc(decl.slots.join(', ')) + '</code>' : '') + '</div>';
    }).join('');
    return (rows.length
      ? '<table class="ap-param-table"><thead><tr><th>参数</th><th>类型</th><th>默认</th><th>范围 / 选项</th></tr></thead>' +
        '<tbody>' + rows.join('') + '</tbody></table>'
      : '<div class="ap-detail-note">这个应用没有可调参数，运行时全按模板原值。</div>') +
      (slotRows ? '<div class="ap-slot-block"><h4>素材槽</h4>' + slotRows + '</div>' : '');
  }

  /* 能做什么：动作 + 素材角色 + 上限。数据全部来自目录（`capabilities.roles/limits`），
     这一栏不许自己推断——「这个模型到底能不能接尾帧」只该有一个答案。 */
  var OPS_SOURCE = { profile: '内置画像', contract: '按契约推断', user: '已声明', derived: '按能力推导' };

  function capabilityHtml(app) {
    var model = findModel(app.id);
    if (!model) return '';
    var caps = model.capabilities || {};
    var ops = model.ops || [];
    if (!ops.length) return '';
    var chips = ops.map(function (op, i) {
      return '<span class="ap-mini-tag">' + esc((model.ops_label || [])[i] || op) + '</span>';
    }).join('');
    var src = OPS_SOURCE[model.ops_source || ''] || '';
    var roles = caps.roles || {};
    var labels = model.role_labels || {};
    var roleRows = Object.keys(roles).map(function (role) {
      var vars = roles[role] || [];
      return '<div class="ap-slot-row"><b>' + esc(labels[role] || role) + '</b>' +
        '<span>' + vars.length + ' 个槽</span>' +
        '<code>' + esc(vars.join(', ') || '—') + '</code></div>';
    }).join('');
    var limits = caps.limits || {};
    var limitBits = [];
    if (limits.maxImageReferences != null) limitBits.push('图 ' + limits.maxImageReferences);
    if (limits.maxVideoReferences) limitBits.push('视频 ' + limits.maxVideoReferences);
    if (limits.maxAudioReferences) limitBits.push('音频 ' + limits.maxAudioReferences);
    if (limits.maxBatch != null) limitBits.push('批量 ' + limits.maxBatch);
    var note = (model.capability_note || '');
    return '<div class="ap-cap"><div class="ap-cap-line">' + chips +
      (src ? '<span class="ap-dim">来源：' + esc(src) + '</span>' : '') + '</div>' +
      (roleRows ? '<div class="ap-slot-block">' + roleRows + '</div>' : '') +
      (limitBits.length ? '<div class="ap-detail-note">素材上限：' + esc(limitBits.join(' · ')) + '</div>' : '') +
      (note ? '<div class="ap-detail-note">' + esc(note) + '</div>' : '') + '</div>';
  }

  function detailEmptyHtml() {
    return '<div class="ap-detail-blank">' +
      '<div class="ap-detail-blank-icon" aria-hidden="true">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">' +
        '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 20V10"/></svg></div>' +
      '<strong>从左边选一个应用</strong>' +
      '<p>右栏会显示它的封面、可调参数和配置，可以直接去画布使用、调试运行或设为默认。</p>' +
      '<div class="ap-detail-blank-tips">' +
        '<span><kbd>↑</kbd><kbd>↓</kbd> 切换</span>' +
        '<span><kbd>/</kbd> 搜索</span>' +
        '<span><kbd>Enter</kbd> 调试运行</span>' +
      '</div></div>';
  }

  function detailHtml(app) {
    if (!app) return detailEmptyHtml();
    var lite = state.data && state.data.mode === 'lite';
    var imported = String(app.id).indexOf('custom/') === 0 || app.source_kind === 'imported';
    var v = vendorOf(app);
    /* 徽标顺序 = 用户的判断顺序：谁家的 → 要不要钱 → 状态（内置/默认/告警）。
       不再放「已接入 / 本地 / 云端 / 外部 API」：那是接入方式，跟厂商并排只会
       让人以为 RunningHub 和「云端」是两件事（2026-11-16 用户口径）。 */
    var badges = '<span class="ap-badge vendor" data-v="' + esc(v.key) + '">' +
      esc(v.label) + '</span>';
    var bill = billingOf(app);
    if (bill) {
      badges += '<span class="ap-badge bill ' + bill.key + '">' + esc(bill.text) + '</span>';
    }
    if (app.promoted) badges += '<span class="ap-badge builtin">系统内置</span>';
    if (app.is_default) badges += '<span class="ap-badge ap-default">当前默认</span>';
    if (app.needs_config) badges += '<span class="ap-badge off">需配置</span>';
    if (app.enabled === false) badges += '<span class="ap-badge off">已停用</span>';

    var acts = [];
    if (lite) {
      acts.push('<a class="ap-btn primary" href="/api/workflows/' +
        esc(String(app.source || '').split('/').map(encodeURIComponent).join('/')) +
        '" target="_blank">查看工作流 JSON</a>');
    } else {
      acts.push('<a class="ap-btn primary" href="/model-app?id=' + encodeURIComponent(app.id) +
        '">调试运行</a>');
      acts.push('<a class="ap-btn" href="/h3?model=' + encodeURIComponent(app.id) +
        '" target="_blank" rel="noopener" title="打开画布；还没有同类生成节点时会自动新建一个并绑上这台模型">去画布使用</a>');
    }
    // 默认态已经是一枚「当前默认」徽标，不再多一颗按不动的「已默认」按钮
    if (app.slot && state.ready && !app.is_default) {
      acts.push('<button class="ap-btn ap-setdefault" data-act="default" data-id="' + esc(app.id) +
        '" title="新建画布节点时默认使用这个模型">设为默认</button>');
    }
    if (imported && !app.external && !app.owner_appid && state.ready) {
      acts.push(app.promoted
        ? '<button class="ap-btn" data-act="demote" data-id="' + esc(app.id) + '">取消内置</button>'
        : '<button class="ap-btn ap-promote" data-act="promote" data-id="' + esc(app.id) +
          '">设为内置</button>');
    }
    if (!lite && imported && !app.owner_appid) {
      acts.push('<button class="ap-btn" data-act="edit" data-id="' + esc(app.id) + '">编辑</button>');
    }
    /* 依赖：说清这台应用要哪些权重/节点、本机缺什么、该放哪个目录。
       只列出有本地工作流的（导入/打包类），外部 API 没有可扫描的依赖。 */
    if (app.packable) {
      acts.push('<button class="ap-btn" data-act="deps" data-id="' + esc(app.id) +
        '" title="检查所需模型与节点：跨目录已有的会自动跳过，给出缺失清单与放置路径">依赖</button>');
    }
    /* 导出：打包带走的是「配好的一套」——参数、工作流、契约、封面。别人导入后
       直接能用，不必再按 ComfyUI 节点一格格重配。外部 API 应没有本地工作流，不给。 */
    if (app.packable) {
      acts.push('<button class="ap-btn" data-act="export" data-id="' + esc(app.id) +
        '" title="打包成 .libapp：参数、工作流、封面一起带走，对方导入即用">导出</button>');
    }
    if (app.deletable !== false && !app.owner_appid) {
      var mode = app.delete_mode || (imported || app.external ? 'purge' : 'shelve');
      acts.push('<button class="ap-btn ap-del" data-act="del" data-id="' + esc(app.id) +
        '" data-mode="' + mode + '" title="' +
        (mode === 'purge' ? '从应用库撤下（工作流文件保留，可重新导入）'
          : '从应用库移除；工作流文件与目录条目都保留，可在「已移除」区恢复') +
        '">删除</button>');
    }

    /* 只列「标签行没说过」的事实：分类 / 厂商 / 参数数量 / 计费已经在徽标与
       mini tag 里各出现一次，再进这张表就是同一句话读两遍。执行端原先单列一栏，
       归一后它和厂商是同一个品牌名，一并去掉（重复）。 */
    var cfg = [
      ['厂商', v.label],
      ['产物', CAT_NAME[app.category] || app.output_kind || '—'],
      ['能力槽位', app.slot || '未接入槽位']
    ];
    if (app.external && app.endpoint) cfg.push(['接口', app.endpoint]);
    var cfgHtml = cfg.map(function (pair) {
      return '<div><b>' + esc(pair[0]) + '</b><span>' + esc(pair[1]) + '</span></div>';
    }).join('');

    return '<article class="ap-card ap-detail-card" data-id="' + esc(app.id) + '">' +
      '<div class="ap-detail-top">' +
        '<div class="ap-card-cover ap-detail-cover">' + thumbHtml(app) + '</div>' +
        '<div class="ap-detail-head">' +
          '<h2>' + esc(app.label) + '</h2>' +
          '<code class="ap-detail-id">' + esc(app.id) + '</code>' +
          '<p class="ap-detail-desc">' + esc(app.description ||
            '还没有说明。点「编辑」补一句它解决什么问题，检索时更容易找到。') + '</p>' +
          '<div class="ap-card-meta ap-detail-badges">' + badges +
            '<span class="ap-mini-tag cat">' +
            esc(CAT_NAME[app.category] || app.category) + '应用</span>' +
            '<span class="ap-mini-tag">' + (app.params_count || 0) + ' 参数</span>' +
            (app.owner_appid ? '<span class="ap-mini-tag">插件应用</span>' : '') +
            (app.tags || []).map(function (t) {
              return '<span class="ap-mini-tag">#' + esc(t) + '</span>';
            }).join('') + '</div>' +
        '</div>' +
      '</div>' +
      '<div class="ap-detail-actions">' + acts.join('') + '</div>' +
      '<div class="ap-detail-grid">' + cfgHtml + '</div>' +
      '<div id="detailCaps">' + capabilityHtml(app) + '</div>' +
      '<div class="ap-detail-sec"><div class="ap-detail-sec-head"><b>参数与素材</b>' +
        '<span>改默认值请到「调试运行」页；这里只读，方便先看清能调什么</span></div>' +
        '<div id="detailParams">' + paramsHtml(app) + '</div></div>' +
      '<div class="ap-detail-sec ap-exec-box" id="appExecBox"></div>' +
    '</article>';
  }

  /* 厂商下拉：选项来自 /api/apps 的 vendors（服务端按同一份 apps 汇总），每项带条数。
     计数跟随分类 / 标签 / 搜索、但不跟随厂商自身——选完一家后其余家仍显示自己的
     条数，不会出现「切到 RunningHub 只剩 3 条，下拉里却还写着 5」。
     空厂商不占位（与分类 chip 同一个规则：默认一堆 0 只是噪音）。 */
  function renderVendorFilter() {
    var sel = $('#sourceFilter');
    if (!sel) return;
    var d = state.data || {};
    var counts = {};
    var labels = {};
    (d.apps || []).forEach(function (a) {
      if (!visible(a, true)) return;
      var v = vendorOf(a);
      counts[v.key] = (counts[v.key] || 0) + 1;
      labels[v.key] = v.label;
    });
    var opts = ['<option value="all"' + (state.vendor === 'all' ? ' selected' : '') +
      '>全部厂商</option>'];
    (d.vendors || []).forEach(function (row) {
      var n = counts[row.key] || 0;
      if (!n && state.vendor !== row.key) return;
      opts.push('<option value="' + esc(row.key) + '"' +
        (state.vendor === row.key ? ' selected' : '') + '>' +
        esc(labels[row.key] || row.label) + '（' + n + '）</option>');
    });
    /* 兼容老深链 /apps?source=plugin：来源筛选已不在下拉里，但生效期间必须可见，
       否则用户看到「全部厂商」却少了条目，只会以为应用丢了。 */
    if (state.src !== 'all') {
      var srcLabel = SOURCE_LABEL[state.src] || (state.src === 'plugin' ? '插件' : state.src);
      opts.push('<option value="__src" selected disabled>来源：' + esc(srcLabel) + '</option>');
    }
    sel.innerHTML = opts.join('');
  }

  function render() {
    var d = state.data;
    if (!d) return;
    var totals = d.totals || {};
    $('#statApps').textContent = totals.apps || 0;
    var statVendors = $('#statVendors');
    if (statVendors) statVendors.textContent = (d.vendors || []).length || totals.vendors || 0;
    // 外部 API 计数保留：它回答「接了几家的 API」，厂商数回答「一共有几家」，
    // 两者不是一件事。分类数删掉——左栏 chip 上已经写着，再占一格只是重复。
    var statExternal = $('#statExternal');
    if (statExternal) statExternal.textContent = totals.external || 0;
    $('#statBuiltin').textContent = totals.promoted || 0;
    var sideAppBadge = $('#sideAppCount');
    if (sideAppBadge) sideAppBadge.textContent = totals.apps || 0;
    $('#appCount').textContent = (totals.apps || 0) + ' 个模型 · ' + (totals.promoted || 0) +
      ' 个已转内置' + (totals.hidden ? ' · ' + totals.hidden + ' 个已移除' : '');
    $('#backendAlert').hidden = state.ready;

    // 分类筛选 chips
    var chips = ['<button class="chip' + (state.cat === 'all' ? ' on' : '') +
      '" data-cat="all">全部 <span class="n">' + (totals.apps || 0) + '</span></button>'];
    (d.groups || []).forEach(function (g) {
      // 空分类不占位（默认 6 个 chip 里一半是 0，纯噪音）；当前选中的那个要留着，否则取消不掉
      if (!g.count && state.cat !== g.id) return;
      chips.push('<button class="chip' + (state.cat === g.id ? ' on' : '') +
        '" data-cat="' + esc(g.id) + '">' + esc(g.name) + ' <span class="n">' + g.count + '</span></button>');
    });
    $('#catFilters').innerHTML = chips.join('');

    // 厂商下拉（不再列「内置 / 本地 / 云端 / 已接入 / 外部 API」）
    renderVendorFilter();

    // 标签下拉（保留当前选择）
    var tagSel = $('#tagFilter');
    tagSel.innerHTML = '<option value="">全部标签</option>' + (d.tags || []).map(function (t) {
      return '<option value="' + esc(t) + '"' + (state.tag === t ? ' selected' : '') + '>' + esc(t) + '</option>';
    }).join('');

    // 选中项：先认 URL 里的 ?id / ?focus，再退回列表第一个。
    // ?id= 是「打开某个应用」最自然的写法（详情页按钮都用 /model-app?id=），
    // 之前只读 ?focus=，导致 /apps?id=custom%2Fh3 静默落到列表第一项。
    var qs = new URLSearchParams(location.search);
    var focus = qs.get('focus') || qs.get('id') || '';
    if (focus && !state._focused) {
      state._focused = true;
      if (!state.sel) state.sel = focus;
    }
    var list = visibleApps();
    if (!list.some(function (a) { return a.id === state.sel; })) {
      state.sel = list.length ? list[0].id : '';
    }

    // 左栏列表：按分类分组，组头吸顶
    var html = (d.groups || []).map(function (g) {
      /* 包一层再 filter：visible 的第二个参数是「跳过厂商/来源这一维」，
         直接 `filter(visible)` 会把数组下标当参数传进去，第 2 项起全部跳过筛选。 */
      var apps = (g.apps || []).filter(function (a) { return visible(a); });
      if (!apps.length) return '';
      return '<section class="ap-group"><div class="ap-group-head"><h3>' + esc(g.name) + '</h3>' +
        '<span class="ap-cat-count">' + apps.length + '</span></div>' +
        apps.map(rowHtml).join('') + '</section>';
    }).join('');
    $('#groups').innerHTML = html || '<div class="ap-list-empty"><strong>没有符合条件的应用</strong>' +
      '<p>换个分类、标签或搜索词试试。</p></div>';
    $('#listCount').textContent = list.length + ' / ' + (totals.apps || 0) + ' 个应用';
    renderHidden();
    updateBulkBar();

    // 空态只在整个应用库真没东西时出现；筛选无结果留左栏提示
    $('#emptyState').hidden = !!(d.apps && d.apps.length);

    // 右栏详情
    var detail = $('#appDetail');
    if (detail) {
      detail.innerHTML = detailHtml(findApp(state.sel));
      if (!state.models) loadModels();
      // 执行插件勾选是应用自己的事，独立于插件页（AGENTS 11.2）
      if (window.AppExec) window.AppExec.render(state.sel, findApp(state.sel));
    }
    // ?focus= 跳过来时把选中行滚进可视区
    if (state._focused === true && !state._scrolled && focus) {
      var row = $('#groups .ap-row[data-id="' + focus.replace(/"/g, '\\"') + '"]');
      if (row) {
        state._scrolled = true;
        row.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }
  }

  /* 当前筛选下、按分类顺序排好的应用：键盘上下切换要跟眼睛看到的顺序一致 */
  function visibleApps() {
    var out = [];
    ((state.data && state.data.groups) || []).forEach(function (g) {
      (g.apps || []).forEach(function (a) { if (visible(a)) out.push(a); });
    });
    return out;
  }

  function selectApp(id) {
    if (state.sel === id) return;
    state.sel = id;
    try {
      var url = new URL(location.href);
      if (id) url.searchParams.set('id', id); else url.searchParams.delete('id');
      url.searchParams.delete('focus');
      history.replaceState(null, '', url);
    } catch (e) { /* 无 URL API 就只改内存态 */ }
    render();
  }

  function moveSelection(step) {
    var list = visibleApps();
    if (!list.length) return;
    var idx = -1;
    for (var i = 0; i < list.length; i++) if (list[i].id === state.sel) { idx = i; break; }
    var next = idx < 0 ? 0 : Math.min(list.length - 1, Math.max(0, idx + step));
    if (list[next].id === state.sel) return;
    selectApp(list[next].id);
    var row = $('#groups .ap-row.on');
    if (row) row.scrollIntoView({ block: 'nearest' });
  }

  async function loadModels() {
    try {
      state.models = await api('/api/gen/models');
      var detail = $('#appDetail');
      if (detail && state.sel) {
        var box = $('#detailParams');
        var app = findApp(state.sel);
        if (box && app) box.innerHTML = paramsHtml(app);
        var capsBox = $('#detailCaps');
        if (capsBox && app) capsBox.innerHTML = capabilityHtml(app);
      }
    } catch (e) { /* 参数清单拿不到就只显示详情，不影响主流程 */ }
  }

  /* ------------------------------ 编辑门面 ------------------------------ */

  function findApp(id) {
    var all = (state.data.apps || []).concat(state.data.hidden || []);
    return all.filter(function (a) { return a.id === id; })[0];
  }

  /* 已移除 / 已隐藏是同一份清单（都记在注册表 hidden 里）：
     列表里摘掉、画布菜单里不出现，但工作流文件与目录条目都在，点一下就回来。 */
  function renderHidden() {
    var rows = (state.data && state.data.hidden) || [];
    var box = $('#hiddenBlock');
    if (!box) return;
    box.hidden = !rows.length;
    $('#hiddenCount').textContent = rows.length;
    $('#hiddenList').innerHTML = (rows.length > 1
      ? '<div class="ap-hidden-bulk"><span>' + rows.length + ' 项已移除 · 恢复后回到左栏列表</span>' +
        '<button class="ap-btn" data-act="unhide-all"' + (state.ready ? '' : ' disabled') +
        '>全部恢复显示</button></div>'
      : '') + rows.map(function (a) {
      var v = vendorOf(a);
      return '<div class="ap-hidden-row"><span class="ap-mini-tag vendor" data-v="' +
        esc(v.key) + '">' + esc(v.label) + '</span>' +
        '<b>' + esc(a.label || a.id) + '</b><span class="mid">' + esc(a.id) + '</span>' +
        (a.needs_config ? '<span class="ap-mini-tag" style="color:#b45309" title="服务商密钥未配置，恢复显示后提交生成会失败">需配置</span>' : '') +
        '<button class="ap-btn" data-act="unhide" data-id="' + esc(a.id) +
        '"' + (state.ready ? '' : ' disabled') + '>恢复显示</button></div>';
    }).join('');
  }

  function toggleHidden() {
    var box = $('#hiddenBlock');
    if (!box || box.hidden) return;
    box.classList.toggle('open');
    var toggle = $('#hiddenToggle');
    if (toggle) toggle.setAttribute('aria-expanded', box.classList.contains('open') ? 'true' : 'false');
  }

  function openEdit(id) {
    var app = findApp(id);
    if (!app) return;
    state.editing = app;
    $('#edLabel').value = app.label || '';
    $('#edDesc').value = app.description || '';
    $('#edTags').value = (app.tags || []).join(', ');
    $('#edCover').value = app.cover || '';
    paintCoverPreview(app.cover);
    $('#editModal').hidden = false;
    setTimeout(function () { $('#edLabel').focus(); }, 20);
  }

  function paintCoverPreview(url) {
    var box = $('#edCoverPreview');
    box.innerHTML = url ? '<img src="' + esc(url) + '" alt="封面预览">' : '<span>无封面</span>';
  }

  function closeEdit() {
    state.editing = null;
    $('#editModal').hidden = true;
  }

  async function uploadCover(file) {
    try {
      var form = new FormData();
      form.append('file', file);
      var out = await api('/api/upload', 'POST', form, true);
      var url = (out.files && out.files[0] && out.files[0].url) || '';
      if (!url) throw new Error('上传没返回素材地址');
      $('#edCover').value = url;
      paintCoverPreview(url);
      toast('封面已上传，点「保存」生效');
    } catch (e) { toast('上传失败：' + e.message, true); }
  }

  async function saveEdit() {
    var app = state.editing;
    if (!app) return;
    var label = ($('#edLabel').value || '').trim();
    if (!label) { toast('应用名称不能为空', true); return; }
    var btn = $('#edSave');
    btn.disabled = true;
    try {
      await api('/api/gen/models/' + encodeURIComponent(app.id), 'PATCH', {
        label: label,
        description: ($('#edDesc').value || '').trim(),
        tags: ($('#edTags').value || '').split(/[,，]/).map(function (t) {
          return t.trim();
        }).filter(Boolean),
        cover: $('#edCover').value || ''
      });
      closeEdit();
      await reload();
      toast('应用信息已保存');
    } catch (e) { toast('保存失败：' + e.message, true); }
    finally { btn.disabled = false; }
  }

  /* ------------------------------ 删除 ------------------------------ */

  /* 站内确认框（canvas-dialog.js 提供 siteConfirm）。原生 confirm 是浅色系统框，
     压在深色应用库上很割裂；脚本没加载时回退原生，不让按钮点了没反应。 */
  function ask(opts) {
    if (window.siteConfirm) return window.siteConfirm(opts);
    return Promise.resolve(confirm(opts.message || opts.title || ''));
  }

  /* 删除分两种（策略由服务端 /api/apps 的 delete_mode 给，前端不再自己推）：
       purge  = 真删：导入模型摘目录登记、外部 API 摘登记，工作流文件保留可重导
       shelve = 软删：内置 / 本地 / 云端进 hidden 清单，文件与代码条目都不动，可恢复
     内置应用也走 shelve——用户要求「内置也能删」，但没理由真删别人的模板文件。 */
  function deleteMode(app) {
    return app.delete_mode || (app.external || String(app.id).indexOf('custom/') === 0
      ? 'purge' : 'shelve');
  }

  /* 单条删除的确认文案：说清「删完还能不能救回来」，比一句「确定删除？」有用 */
  function askDelete(app) {
    var name = app.label || app.id;
    var purge = deleteMode(app) === 'purge';
    return ask({
      title: purge ? '删除应用' : '移除应用',
      message: (purge ? '把「' : '把「') + name + '」' + (purge ? '从应用库撤下？' : '从应用库移除？'),
      note: purge
        ? '只摘目录登记，工作流文件与契约还留在本地，以后能重新导入。'
        : '文件与目录条目都保留，可在左栏「已移除 / 已隐藏」区一键恢复显示。',
      okText: purge ? '删除' : '移除',
      danger: true
    });
  }

  /* 真正的删除动作（不含确认、不刷新列表）：批量与单条共用这一份 */
  async function deleteOne(app) {
    var mode = deleteMode(app);
    if (mode === 'purge') {
      if (app.delete_target === 'model-provider') {
        /* 「模型接入」页登记的模型在 providers.json：id 形如 provider/model-name。
           必须走该接口才能真摘登记；打 /api/external-models 只会 404 删不掉。 */
        var cut = app.id.indexOf('/');
        var pid = app.id.slice(0, cut);
        var name = app.id.slice(cut + 1);
        await api('/api/model-providers/' + encodeURIComponent(pid) +
                  '/models/' + name.split('/').map(encodeURIComponent).join('/'), 'DELETE');
      } else if (app.external) await api('/api/external-models', 'DELETE', { kind: 'model', id: app.id });
      else await api('/api/gen/models/' + encodeURIComponent(app.id), 'DELETE', {});
    } else {
      await api('/api/workflow-registry/items', 'DELETE', { item_id: app.id });
    }
    if (state.sel === app.id) state.sel = '';
    delete state.picked[app.id];
  }

  async function doDelete(app) {
    try {
      await deleteOne(app);
      await reload();
      toast(deleteMode(app) === 'purge'
        ? '已从应用库撤下（工作流文件保留，可重新导入）'
        : '已从应用库移除，可在「已移除」区恢复显示');
    } catch (e) { toast('删除失败：' + e.message, true); }
  }

  /* ------------------------------ 转内置 ------------------------------ */

  /* 转内置成功后给一张引导卡：「设为默认」直接在本页调接口，不再跳配置页。 */
  function openPromoteDone(app) {
    state.promotedApp = app;
    $('#promoteName').textContent = app.label || app.id;
    $('#promoteSetDefault').checked = true;
    $('#promoteModal').hidden = false;
  }
  function closePromoteDone() { $('#promoteModal').hidden = true; }

  async function goSetDefault() {
    var app = state.promotedApp;
    if (!app) { closePromoteDone(); return; }
    closePromoteDone();
    if (!$('#promoteSetDefault').checked) return;
    if (!app.slot) { toast('这个模型没有能力槽位，不能设为默认', true); return; }
    await setDefault(app);
  }

  /* ------------------------------ 默认 / 隐藏 ------------------------------ */

  async function setDefault(app) {
    if (!state.ready) { toast('画布服务是旧进程，需重启后才能改配置', true); return; }
    try {
      var out = await api('/api/workflow-registry/default', 'POST',
        { slot: app.slot, item_id: app.id });
      await reload();
      toast(out.note || '已设为默认：新建画布节点会自动使用它');
    } catch (e) { toast('设为默认失败：' + e.message, true); }
  }

  async function setHidden(app, hidden) {
    if (!state.ready) { toast('画布服务是旧进程，需重启后才能改配置', true); return; }
    try {
      var out = await api('/api/workflow-registry/hide', 'POST',
        { item_id: app.id, hidden: hidden });
      await reload();
      toast(out.note || (hidden ? '已隐藏' : '已恢复显示'));
    } catch (e) { toast((hidden ? '隐藏' : '恢复') + '失败：' + e.message, true); }
  }

  async function promote(app, undo) {
    if (!state.ready) { toast('画布服务是旧进程，需重启后才能转内置', true); return; }
    try {
      await api('/api/workflow-registry/' + (undo ? 'demote' : 'promote'),
        'POST', { item_id: app.id });
      await reload();
      if (undo) { toast('已取消内置'); return; }
      openPromoteDone(findApp(app.id) || app);
    } catch (e) { toast(e.message, true); }
  }

  /* ------------------------------ 左栏批量操作 ------------------------------ */

  /* 已勾选的条目：按库里的顺序取（不是点击顺序），批量操作的提示才跟眼睛看到的一致 */
  function pickedApps() {
    var out = [];
    ((state.data && state.data.groups) || []).forEach(function (g) {
      (g.apps || []).forEach(function (a) { if (state.picked[a.id]) out.push(a); });
    });
    return out;
  }

  function updateBulkBar() {
    var bar = $('#bulkBar');
    if (!bar) return;
    // 库里已经没有的 id（删掉 / 换仓库）顺手清掉，免得条上数字和列表对不上
    var alive = {};
    ((state.data && state.data.groups) || []).forEach(function (g) {
      (g.apps || []).forEach(function (a) { alive[a.id] = 1; });
    });
    Object.keys(state.picked).forEach(function (id) { if (!alive[id]) delete state.picked[id]; });

    var n = Object.keys(state.picked).length;
    bar.hidden = !n;
    if (!n) return;
    var vis = visibleApps().length;
    $('#bulkCount').textContent = '已选 ' + n + ' 个';
    var allBtn = bar.querySelector('[data-bulk="all"]');
    if (allBtn) allBtn.textContent = (vis && n >= vis) ? '取消全选' : '全选当前';
  }

  /* 勾选 / 取消勾选；按住 Shift 连选一段（和文件管理器同一个手感） */
  function togglePick(id, ev) {
    var order = visibleApps().map(function (a) { return a.id; });
    var at = order.indexOf(id);
    if (ev && ev.shiftKey && state.lastPick && at >= 0) {
      var from = order.indexOf(state.lastPick);
      if (from >= 0) {
        var on = !state.picked[id];
        for (var i = Math.min(from, at); i <= Math.max(from, at); i++) {
          if (on) state.picked[order[i]] = 1; else delete state.picked[order[i]];
        }
      }
    } else if (state.picked[id]) {
      delete state.picked[id];
    } else {
      state.picked[id] = 1;
    }
    state.lastPick = id;
    render();
  }

  function pickAllVisible() {
    var ids = visibleApps().map(function (a) { return a.id; });
    var allOn = ids.length && ids.every(function (id) { return !!state.picked[id]; });
    if (allOn) { state.picked = {}; state.lastPick = ''; }
    else ids.forEach(function (id) { state.picked[id] = 1; });
    render();
  }

  function clearPicked() {
    state.picked = {};
    state.lastPick = '';
    render();
  }

  /* 批量执行：逐条打同一批接口（数量在个位数到几十，串行比并发好排错），
     最后统一刷一次列表并报结果。中途失败不中断，把失败的报出来。 */
  async function runBulk(action) {
    if (!state.ready) { toast('画布服务是旧进程，需重启后才能批量改配置', true); return; }
    var apps = pickedApps();
    if (!apps.length) { toast('先勾选要操作的应用', true); return; }
    var i, ok = 0, failed = [];
    var names = function (list) {
      return list.slice(0, 4).map(function (a) { return a.label || a.id; }).join('、') +
        (list.length > 4 ? ' 等' : '');
    };

    if (action === 'hide') {
      var yesHide = await ask({
        title: '隐藏 ' + apps.length + ' 个应用',
        message: names(apps),
        note: '隐藏后左栏与画布「选择模型」里都不再出现，文件不动，随时能恢复。',
        okText: '隐藏'
      });
      if (!yesHide) return;
      for (i = 0; i < apps.length; i++) {
        try { await api('/api/workflow-registry/hide', 'POST', { item_id: apps[i].id, hidden: true }); ok++; }
        catch (e) { failed.push(apps[i].label || apps[i].id); }
      }
      clearPicked();
      await reload();
      toast('已隐藏 ' + ok + ' 个' + (failed.length ? '，' + failed.length + ' 个失败：' + failed.join('、') : ''), !!failed.length);
      return;
    }

    if (action === 'promote') {
      // 只有「已接入」的 ComfyUI 应用能转内置：外部 API / 插件 / 本来就内置的跳过
      var eligible = apps.filter(function (a) {
        return !a.promoted && !a.external && !a.owner_appid &&
          (String(a.id).indexOf('custom/') === 0 || a.source_kind === 'imported');
      });
      if (!eligible.length) { toast('选中的应用里没有可转内置的：只有「已接入」的应用能转', true); return; }
      var yesPro = await ask({
        title: '转为内置 ' + eligible.length + ' 个',
        message: names(eligible),
        note: '转内置后它们出现在所有画布的应用菜单里，和系统自带模型一样。',
        okText: '转为内置'
      });
      if (!yesPro) return;
      for (i = 0; i < eligible.length; i++) {
        try { await api('/api/workflow-registry/promote', 'POST', { item_id: eligible[i].id }); ok++; }
        catch (e) { failed.push(eligible[i].label || eligible[i].id); }
      }
      var skip = apps.length - eligible.length;
      clearPicked();
      await reload();
      toast('已转内置 ' + ok + ' 个' + (skip ? '，' + skip + ' 个不支持转内置已跳过' : '') +
        (failed.length ? '，' + failed.length + ' 个失败' : ''), !!failed.length);
      return;
    }

    if (action === 'del') {
      var purge = [], shelve = [];
      apps.forEach(function (a) { (deleteMode(a) === 'purge' ? purge : shelve).push(a); });
      var note = [];
      if (shelve.length) note.push(shelve.length + ' 个进「已移除 / 已隐藏」区，随时能恢复');
      if (purge.length) note.push(purge.length + ' 个从应用库撤下，工作流文件保留可重导');
      var yesDel = await ask({
        title: '删除 ' + apps.length + ' 个应用',
        message: names(apps),
        note: note.join('；') + '。',
        okText: '删除', danger: true
      });
      if (!yesDel) return;
      for (i = 0; i < apps.length; i++) {
        try { await deleteOne(apps[i]); ok++; }
        catch (e) { failed.push(apps[i].label || apps[i].id); }
      }
      clearPicked();
      await reload();
      toast('已删除 ' + ok + ' 个' + (failed.length ? '，' + failed.length + ' 个失败：' + failed.join('、') : ''), !!failed.length);
      return;
    }
  }

  /* 隐藏区「全部恢复」：同样逐条打接口、逐条容错 */
  async function unhideAll() {
    var rows = (state.data && state.data.hidden) || [];
    if (!rows.length) return;
    if (!state.ready) { toast('画布服务是旧进程，需重启后才能改配置', true); return; }
    var yes = await ask({
      title: '恢复 ' + rows.length + ' 个应用',
      message: '它们会重新出现在左栏列表和画布的模型菜单里。',
      okText: '全部恢复'
    });
    if (!yes) return;
    var done = 0;
    for (var i = 0; i < rows.length; i++) {
      try { await api('/api/workflow-registry/hide', 'POST', { item_id: rows[i].id, hidden: false }); done++; }
      catch (e) { }
    }
    await reload();
    toast('已恢复 ' + done + ' / ' + rows.length + ' 个', done < rows.length);
  }

  /* ------------------------------ 外部 API：已迁出 ------------------------------
   * 2026-11-15 重新规划：AI 应用页只负责「把已有能力变成应用」，不再登记厂商与模型。
   * 外部 API 的根地址 / Key / 模型 / 字段映射统一在「模型接入」维护（protocol v2）。
   * 本页原来的登记弹窗已删除，下面这些 xxxExternal 函数只留作历史参考，不再被任何入口调用；
   * 后端 /api/external-models 仍存在，供模型接入页做一次性迁移读取。
   * -------------------------------------------------------------------------- */

  function openExternal() {
    location.href = '/model-providers';          // 老入口一律转去模型接入
  }
  window.__appsOpenExternal = openExternal;

  function closeExternal() {
    var m = $('#externalModal');
    if (m) m.hidden = true;                       // 弹窗已删，保留空实现防老代码调用
  }

  async function loadExternalList() {
    var box = $('#extList');
    if (!box) return;
    try {
      var d = await api('/api/external-models');
      var chans = await api('/api/exec-channels').catch(function () { return { channels: [] }; });
      /* 外部 API 服务商就是「外部 API 渠道」：下拉直接列渠道，不再单独维护一份服务商表 */
      var ext = (chans.channels || []).filter(function (c) {
        return c.protocol === 'external' && c.enabled !== false;
      });
      var sel = $('#emProvider');
      if (sel) {
        sel.innerHTML = ext.map(function (c) {
          return '<option value="' + esc(c.provider || c.id) + '">' + esc(c.name) +
            ' · 外部 API 渠道</option>';
        }).join('') || '<option value="">（先在「外部 API 渠道」里新建一个）</option>';
      }
      var rows = (d.models || []).map(function (m) {
        return '<div class="ap-ext-row"><b>' + esc(m.label || m.id) + '</b>' +
          '<span class="tag">' + esc(m.id) + '</span>' +
          '<span class="tag">' + esc(m.capability || 'image') + '</span>' +
          (m.billing === 'credits' ? '<span class="tag bill">需积分</span>' : '') +
          '<span>' + esc(m.provider_label || m.provider || '') + '</span>' +
          '<button type="button" data-ext-del="' + esc(m.id) + '">移除</button></div>';
      }).join('');
      box.innerHTML = '<div class="ap-group-head"><h3 style="font-size:12px">已登记 ' +
        (d.totals ? d.totals.models : 0) + ' 个外部模型 · ' + ext.length +
        ' 个外部 API 渠道</h3>' +
        (ext.length ? '' : '<a class="ap-hint" href="/channels?new=external">去渠道页新建一个 →</a>') +
        '</div>' +
        (rows || '<div class="ap-hint">还没有登记外部模型。填上面的表单即可接入。</div>');
    } catch (e) { box.innerHTML = '<div class="ap-hint">读取失败：' + esc(e.message) + '</div>'; }
  }

  /* id 自动生成：中文/空格转连字符；全无 ascii 时用 fallback + 时间戳 */
  function slugify(text, fallback) {
    var s = String(text || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
    return s || (fallback || '') + '-' + String(Date.now()).slice(-4);
  }
  function val(id, def) { var v = ($('#' + id).value || '').trim(); return v || def; }
  function listOf(id, def) {
    return val(id, def).split(/[,，]/).map(function (s) { return s.trim(); }).filter(Boolean);
  }

  /* ---------------- 参数映射（可视化键值对，渐进式披露的「简单模式」） ---------------- */

  var MAP_SOURCES = [['prompt', '提示词'], ['ref', '参考图'], ['param', '自定义参数'], ['fixed', '固定值']];
  var mapRowSeq = 0;

  function mapRowHtml(row) {
    row = row || {};
    var src = row.src || 'prompt';
    return '<div class="ap-map-row" data-mr="' + (++mapRowSeq) + '">' +
      '<select class="mr-src">' + MAP_SOURCES.map(function (o) {
        return '<option value="' + o[0] + '"' + (src === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
      }).join('') + '</select>' +
      '<input class="mr-name" placeholder="参数名" value="' + esc(row.name || '') + '"' +
        (src === 'param' ? '' : ' hidden') + '>' +
      '<span class="mr-arrow">→</span>' +
      '<input class="mr-field" placeholder="API 字段名" value="' + esc(row.field || '') + '">' +
      '<input class="mr-fixed" placeholder="固定值"' + (src === 'fixed' ? '' : ' hidden') + '>' +
      '<button class="ap-btn mr-del" type="button" title="删除这行">✕</button></div>';
  }

  function paintMapRows() {
    $('#emMapRows').innerHTML = mapRowHtml({ src: 'prompt', field: 'prompt' }) +
      mapRowHtml({ src: 'ref', field: 'image' }) +
      mapRowHtml({ src: 'param', name: 'size', field: 'size' });
  }

  function buildRequest() {
    var body = {};
    $$('#emMapRows .ap-map-row').forEach(function (row) {
      var src = row.querySelector('.mr-src').value;
      var field = (row.querySelector('.mr-field').value || '').trim();
      if (!field) return;
      if (src === 'prompt') body[field] = '{{prompt}}';
      else if (src === 'ref') body[field] = '{{refs.images.0}}';
      else if (src === 'param') {
        var name = (row.querySelector('.mr-name').value || '').trim().replace(/^params\./, '');
        if (name) body[field] = '{{params.' + name + '}}';
      } else if (src === 'fixed') {
        body[field] = row.querySelector('.mr-fixed').value;
      }
    });
    return body;
  }

  function buildResponse() {
    if ($('#emRespMode').value === 'async') {
      return { mode: 'async',
        task_id: val('emTaskId', 'data.task_id'),
        query: { endpoint: val('emQuery', ''), method: 'GET' },
        status: { path: val('emStatusPath', 'data.status'),
                  success: listOf('emStatusOk', 'succeeded'),
                  failed: listOf('emStatusFail', 'failed') },
        urls: val('emRespUrls2', 'data.video_url') };
    }
    return { mode: 'sync', urls: val('emRespUrls', 'data.url') };
  }

  /* 测试提取：粘贴示例返回 JSON，按路径取值给用户看（纯前端干跑，不发请求） */
  function extractPath(obj, path) {
    var cur = [obj];
    String(path || '').split('.').filter(Boolean).forEach(function (part) {
      var key = part.replace(/\[\]$/, '');
      var next = [];
      cur.forEach(function (node) {
        if (node == null) return;
        if (Array.isArray(node)) {
          node.forEach(function (n) { if (n && n[key] !== undefined) next.push(n[key]); });
        } else if (node[key] !== undefined) next.push(node[key]);
      });
      cur = next;
    });
    return cur.length ? cur[0] : undefined;
  }

  async function saveProvider() {
    var base = ($('#epBase').value || '').trim();
    var label = ($('#epLabel').value || '').trim();
    var pid = ($('#epId').value || '').trim();
    if (!base) { toast('API 根地址必填', true); return; }
    if (!label) { toast('给这个外部 API 渠道起个名字', true); return; }
    var type = $('#epAuthType').value;
    /* 服务商就是「外部 API 渠道」：一份数据，渠道页与这里读写同一份 */
    var body = { protocol: 'external', name: label, base: base, auth_type: type };
    if (pid) body.provider = pid;
    if (type === 'none') {
      body.auth_header = ''; body.auth_prefix = '';   // 显式清掉旧凭证
    } else {
      body.auth_header = ($('#epHeader').value || 'Authorization').trim();
      body.auth_prefix = type === 'bearer' ? 'Bearer ' : ($('#epPrefix').value || '');
      var key = ($('#epEnv').value || '').trim();
      if (key) body.auth_key = key;                    // env:xxx 或明文，后端消化
      else if (!pid) { toast('填一下 API Key（直接粘贴即可）', true); return; }
    }
    try {
      var listing = await api('/api/exec-channels').catch(function () { return { channels: [] }; });
      var hit = (listing.channels || []).filter(function (c) {
        return c.protocol === 'external' && c.provider === (pid || label);
      })[0];
      if (hit) await api('/api/exec-channels/' + encodeURIComponent(hit.id), 'PUT', body);
      else await api('/api/exec-channels', 'POST', body);
      toast('外部 API 渠道已保存' + (type === 'none' ? '' : '（Key 已安全存放，不回显）'));
      await loadExternalList();
    } catch (e) { toast('保存失败：' + e.message, true); }
  }

  async function saveModel() {
    var label = ($('#emLabel').value || '').trim();
    var mid = ($('#emId').value || '').trim() || slugify(label, 'model');
    var provider = ($('#emProvider').value || '').trim();
    if (!label) { toast('先起个显示名称', true); return; }
    if (!provider) { toast('还没有服务商：先到「配置服务商」保存一个', true); return; }
    var advanced = $('#emAdvanced').open;
    var request, response;
    if (advanced) {
      try { request = JSON.parse($('#emRequest').value || '{}'); }
      catch (e) { toast('请求映射不是合法 JSON', true); return; }
      try { response = JSON.parse($('#emResponse').value || '{}'); }
      catch (e) { toast('响应映射不是合法 JSON', true); return; }
    } else {
      request = buildRequest();
      response = buildResponse();
      if (response.mode === 'async' && !(response.query && response.query.endpoint)) {
        toast('异步模型要填「查询地址」（带 {{task_id}} 占位）', true); return;
      }
    }
    response.mode = response.mode || 'sync';
    var m = {
      id: mid, provider: provider, label: label,
      capability: $('#emCap').value, billing: $('#emBilling').value,
      credit_hint: ($('#emHint').value || '').trim(),
      endpoint: ($('#emEndpoint').value || '').trim() || '/',
      request: request, response: response
    };
    try {
      await api('/api/external-models', 'POST', { model: m, overwrite: true });
      toast('外部模型已登记，刷新后可在应用库与画布节点里调用');
      await loadExternalList();
      await reload();
    } catch (e) { toast('登记失败：' + e.message, true); }
  }

  async function deleteExternal(id) {
    try {
      await api('/api/external-models', 'DELETE', { kind: 'model', id: id });
      toast('已移除外部模型 ' + id);
      await loadExternalList();
      await reload();
    } catch (e) { toast('移除失败：' + e.message, true); }
  }

  function bindExternal() {
    /* 导入只有一个落点：工作流互通页的拖放区。AI 应用库只是同一条 custom/* 记录的
       另一个视图（AGENTS 10.1），所以本页两颗「导入」都送用户过去，不再打开应用
       工厂的 comfy 分支重复导一次；那边的完成卡会带 focus 把人送回刚导入的卡片。
       登记入口已迁到「模型接入」：另外两颗 CTA 只负责把用户送过去。
       弹窗 DOM 已删除，所以不要再绑 #externalModal 上的任何事件。 */
    var go = function () { location.href = '/model-providers'; };
    var goImport = function () {
      /* 4.29：导入已经是全局弹窗，就地打开；组件没加载时才退回唯一深链。 */
      if (typeof window.__importOpen === 'function') { window.__importOpen(); return; }
      location.href = '/workflow-exchange?direction=import&from=apps';
    };
    var btn = $('#externalBtn');
    if (btn) { btn.textContent = '去模型接入'; btn.addEventListener('click', go); }
    var ext = $('#emptyExternalBtn');
    /* 文案跟页面保持一致：这里是「跳去登记」，不是「在本页接入」。
       写成「接入外部 API 模型」会让人以为点了就能填表单（表单已经搬走了）。 */
    if (ext) { ext.textContent = '去模型接入'; ext.addEventListener('click', go); }
    var comfy = $('#emptyComfyBtn');
    if (comfy) comfy.addEventListener('click', goImport);
    /* 空库时的首选动作是「装一个配好的应用」：新用户手里往往只有别人分享的包 */
    var emptyPack = $('#emptyPackBtn');
    if (emptyPack) emptyPack.addEventListener('click', function () { $('#importAppFile').click(); });
    var topImport = $('#importWfBtn');
    if (topImport) topImport.addEventListener('click', goImport);
    /* 弹窗导入成功后组件会派发 import:done；应用库立刻重载，不用用户手动刷新。 */
    window.addEventListener('import:done', function () { reload(); });
    if (!$('#externalModal')) return;             // 新版本：没有弹窗，也就没有表单要绑
    bindExternalForms();
    var ep = $('#epSave'); if (ep) ep.addEventListener('click', saveProvider);
    var em = $('#emSave'); if (em) em.addEventListener('click', saveModel);
  }

  /* 表单渐进式披露：认证预设 / 参数映射行 / 结果映射模式 / 测试提取 / id 自动生成 */
  function bindExternalForms() {
    if ($('#epAuthType').dataset.bound) return;
    $('#epAuthType').dataset.bound = '1';
    var paintAuth = function () {
      var type = $('#epAuthType').value;
      $('#epAuthAdv').hidden = type === 'none';
      $('#epEnv').disabled = type === 'none';
    };
    $('#epAuthType').addEventListener('change', paintAuth);
    paintAuth();
    /* id 自动生成：用户手动改过就不再覆盖 */
    [['epLabel', 'epId', 'provider'], ['emLabel', 'emId', 'model']].forEach(function (pair) {
      var src = $('#' + pair[0]), dst = $('#' + pair[1]);
      dst.addEventListener('input', function () { dst.dataset.manual = dst.value ? '1' : ''; });
      src.addEventListener('input', function () {
        if (!dst.dataset.manual) dst.value = slugify(src.value, pair[2]);
      });
    });
    $('#emAddRow').addEventListener('click', function () {
      $('#emMapRows').insertAdjacentHTML('beforeend',
        mapRowHtml({ src: 'param', name: '', field: '' }));
    });
    $('#emMapRows').addEventListener('click', function (ev) {
      if (ev.target.closest('.mr-del')) {
        ev.target.closest('.ap-map-row').remove();
        return;
      }
      var row = ev.target.closest('.ap-map-row');
      if (!row) return;
      if (ev.target.classList.contains('mr-src')) {
        var src = ev.target.value;
        row.querySelector('.mr-name').hidden = src !== 'param';
        row.querySelector('.mr-fixed').hidden = src !== 'fixed';
      }
    });
    $('#emRespMode').addEventListener('change', function () {
      $('#emPollRows').hidden = this.value !== 'async';
      $('#emRespUrls').closest('.ap-field').hidden = this.value === 'async';
    });
    $('#emTestExtract').addEventListener('click', function () {
      var sample = $('#emTestSample');
      if (sample.hidden) { sample.hidden = false; sample.focus(); return; }
      var data;
      try { data = JSON.parse(sample.value || '{}'); }
      catch (e) { toast('示例 JSON 不合法：' + e.message, true); return; }
      var async = $('#emRespMode').value === 'async';
      var out = [];
      [['结果 URL', val('emRespUrls', 'data.url')], ['任务号', val('emTaskId', '')],
       ['状态', val('emStatusPath', '')]].forEach(function (pair) {
        if (!pair[1] || (pair[0] !== '结果 URL' && !async)) return;
        var got = extractPath(data, pair[1]);
        out.push('<div><b>' + esc(pair[0]) + '</b>（' + esc(pair[1]) + '）→ ' +
          (got === undefined ? '<i class="miss">没取到</i>' : '<code>' + esc(JSON.stringify(got)) + '</code>') + '</div>');
      });
      var box = $('#emTestOut');
      box.innerHTML = out.join('') || '填好映射路径再测试';
      box.hidden = false;
    });
    var adv = $('#emAdvanced');
    adv.addEventListener('toggle', function () {
      if (adv.open) {   // 切高级：把表单里已配置的映射同步成 JSON，别让用户从零抄
        if (!$('#emRequest').value) $('#emRequest').value = JSON.stringify(buildRequest(), null, 2);
        if (!$('#emResponse').value) $('#emResponse').value = JSON.stringify(buildResponse(), null, 2);
      }
    });
  }

  /* ------------------------------ 加载 / 绑定 ------------------------------ */

  async function reload() {
    try {
      // 统一管控口径：内置 / 云端 / 已接入 / 外部 API 全在应用库
      state.data = await api('/api/apps?scope=all');
      state.models = null;   // 目录可能因增删而变，详情里的参数清单下次渲染重取
      render();
    } catch (e) { toast('读取应用库失败：' + e.message, true); }
  }

  /* ------------------------------ 应用包（.libapp） ------------------------------ */

  /* 导出 = 把「配好的一套」打包：门面 + 参数 + 工作流 + 契约 + 封面。
     别人导入后直接能用，不用再按 ComfyUI 节点一格格重配参数。 */
  async function exportApp(app) {
    var url = '/api/apps/' + String(app.id || '').split('/').map(encodeURIComponent).join('/') + '/package';
    try {
      var res = await fetch(url, { cache: 'no-store' });
      if (!res.ok) {
        var data = {};
        try { data = await res.json(); } catch (e) { /* 非 JSON 就按状态码说 */ }
        var detail = data.detail;
        throw new Error(detail && detail.message ? detail.message : ('HTTP ' + res.status));
      }
      saveBlob(await res.blob(), packageName(res, app));
      toast('已导出「' + (app.label || app.id) + '」');
    } catch (e) { toast('导出失败：' + e.message, true); }
  }

  /* 服务端给的文件名最准（它按 slug 生成、且已避开响应头编码问题），
     拿不到就按 id 尾巴兜底——总之别让用户下到一个叫 download 的文件。 */
  function packageName(res, app) {
    var head = res.headers.get('Content-Disposition') || '';
    var hit = /filename="([^"]+)"/i.exec(head);
    if (hit && hit[1]) return hit[1];
    var tail = String(app.id || 'app').split('/').pop() || 'app';
    return tail + '.libapp';
  }

  function saveBlob(blob, filename) {
    if (window.TingyinSave) { window.TingyinSave.blob(blob, filename); return; }
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  /* 导入 = 一次落齐：工作流、契约、封面写进库，目录里多一条能直接跑的应用。
     overwrite 只在用户确认覆盖同名应用后为 true（服务端返回 409 的那一步）。 */
  async function importApp(file, overwrite) {
    if (!file) return;
    if (!/\.libapp$/i.test(file.name || '')) {
      toast('请选 .libapp 应用包；ComfyUI 工作流请走「导入工作流」', true);
      return;
    }
    var form = new FormData();
    form.append('file', file);
    if (overwrite) form.append('overwrite', 'true');
    try {
      var out = await api('/api/apps/package', 'POST', form, true);
      await reload();
      if (out.id) {
        state.sel = out.id;
        try { history.replaceState(null, '', '/apps?focus=' + encodeURIComponent(out.id)); }
        catch (e) { /* file:// 下改不了 URL，不影响列表定位 */ }
        render();
      }
      toast((out.replaced ? '已覆盖并导入「' : '已导入「') + (out.label || out.id) + '」' +
        ((out.notes || []).length ? '，参数按包里的配置还原' : ''));
      /* 导入即检查依赖：后端随包返回清单，有内容就弹面板说清缺什么、放哪里。
         跨目录已有的已由服务端标成「别处已有」，不会让用户重复下载。 */
      if (out.dependencies && window.__depsOpen) {
        window.__depsOpen(out.dependencies, { title: out.label || out.id, appId: out.id });
      }
    } catch (e) {
      if (e.status === 409 && !overwrite) {
        var ok = await ask({
          title: '覆盖同名应用',
          message: e.message,
          note: '覆盖会替换它的工作流与参数；原应用若想留着，先用「导出」备份一份。',
          okText: '覆盖导入',
          danger: true
        });
        if (ok) await importApp(file, true);
        return;
      }
      toast('导入失败：' + e.message, true);
    }
  }

  /* 应用工厂（app-studio.js）发布成功后用：刷新列表并把新卡片高亮定位。
     复用 render() 的 ?focus= 逻辑，重置 _focused 让它再走一遍。 */
  window.__appsRefresh = async function (focusId) {
    state._focused = false;
    if (focusId) {
      try {
        var url = new URL(location.href);
        url.searchParams.set('focus', focusId);
        history.replaceState(null, '', url);
      } catch (e) { /* URL API 不可用就只刷新 */ }
    }
    await reload();
  };

  async function probe() {
    var status = null;
    for (var i = 0; i < 2 && !status; i++) {
      try { status = await api(i ? '/api/health' : '/api/status'); } catch (e) { }
    }
    if (!status) { state.ready = true; return; }
    state.ready = !!(status.features && status.features.indexOf('workflow-promote') >= 0);
    var dot = $('#engineDot');
    if (dot) dot.style.background = status.degraded && status.degraded.length ? '#ef9f27' : '#41d19a';
    var t = $('#engineText');
    if (t) t.textContent = '服务在线';
  }

  /* 动作分发：列表行与详情卡共用，避免两处各写一份走进不一致 */
  function runAction(btn, app) {
    var act = btn.dataset.act;
    if (act === 'edit') openEdit(app.id);
    else if (act === 'promote') promote(app, false);
    else if (act === 'demote') promote(app, true);
    else if (act === 'del') askDelete(app).then(function (ok) { if (ok) doDelete(app); });
    else if (act === 'export') exportApp(app);
    else if (act === 'deps' && window.__depsFromApp) window.__depsFromApp(app.id, app.label || app.id);
    else if (act === 'default') setDefault(app);
    else if (act === 'unhide') setHidden(app, false);
  }

  function bind() {
    $('#catFilters').addEventListener('click', function (ev) {
      var b = ev.target.closest('[data-cat]');
      if (!b) return;
      state.cat = b.dataset.cat;
      render();
    });
    $('#tagFilter').addEventListener('change', function () { state.tag = this.value; render(); });
    $('#sourceFilter').addEventListener('change', function () {
      if (this.value === '__src') return;        // 老深链的来源占位项，不可手选
      state.vendor = this.value;
      state.src = 'all';                         // 改厂商即退出 ?source= 老口径
      render();
    });
    $('#searchBox').addEventListener('input', function () { state.q = this.value.trim(); render(); });
    /* 左栏：点行就选中（不直接跳走），行内的操作按钮才触发动作 */
    $('#groups').addEventListener('click', function (ev) {
      // 勾选块优先：点它是批量选择，不该顺带把详情也切走
      var pick = ev.target.closest('[data-pick]');
      if (pick) {
        ev.preventDefault();
        ev.stopPropagation();
        togglePick(pick.dataset.pick, ev);
        return;
      }
      var act = ev.target.closest('[data-act]');
      if (act) {
        var target = findApp(act.dataset.id);
        if (target) runAction(act, target);
        return;
      }
      var row = ev.target.closest('.ap-row');
      if (row) selectApp(row.dataset.id);
    });
    /* 行是 div 了（里面要放勾选块），Enter / 空格 手动补上选中语义 */
    $('#groups').addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      var row = ev.target.closest('.ap-row');
      if (!row) return;
      ev.preventDefault();
      selectApp(row.dataset.id);
    });
    /* 批量操作条 */
    var bulkBar = $('#bulkBar');
    if (bulkBar) {
      bulkBar.addEventListener('click', function (ev) {
        var b = ev.target.closest('[data-bulk]');
        if (!b) return;
        var act = b.dataset.bulk;
        if (act === 'all') pickAllVisible();
        else if (act === 'clear') clearPicked();
        else runBulk(act);
      });
    }
    /* 右栏详情卡：动作按钮与列表同一套处理 */
    var detail = $('#appDetail');
    if (detail) {
      detail.addEventListener('click', function (ev) {
        var act = ev.target.closest('[data-act]');
        if (!act) return;
        var target = findApp(act.dataset.id);
        if (target) runAction(act, target);
      });
    }
    $('#hiddenBlock').addEventListener('click', function (ev) {
      var all = ev.target.closest('[data-act="unhide-all"]');
      if (all) { ev.stopPropagation(); unhideAll(); return; }
      var b = ev.target.closest('[data-act="unhide"]');
      if (b) {
        var app = findApp(b.dataset.id);
        if (app) setHidden(app, false);
        return;
      }
      // 点标题区折叠/展开这份清单：默认收起，免得几十条历史模型把列表挤没
      if (ev.target.closest('#hiddenToggle')) toggleHidden();
    });
    var toggle = $('#hiddenToggle');
    if (toggle) {
      toggle.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); toggleHidden(); }
      });
    }
    $('#editModal').addEventListener('click', function (ev) {
      if (ev.target.closest('[data-act="close"]')) closeEdit();
    });
    $('#promoteModal').addEventListener('click', function (ev) {
      if (ev.target.closest('[data-act="close-promote"]')) closePromoteDone();
    });
    $('#promoteGo').addEventListener('click', goSetDefault);
    /* 应用包只有一步：选文件就开装（包里已经带了参数与工作流，没有表单要填）。
       先清空 input.value 再处理，否则同一个包连选两次不会触发 change。 */
    var packBtn = $('#importAppBtn');
    if (packBtn) packBtn.addEventListener('click', function () { $('#importAppFile').click(); });
    $('#importAppFile').addEventListener('change', async function () {
      var file = this.files && this.files[0];
      this.value = '';
      if (file) await importApp(file, false);
    });
    $('#edCoverFile').addEventListener('change', function () {
      var f = this.files && this.files[0];
      if (f) uploadCover(f);
      this.value = '';
    });
    $('#edCoverClear').addEventListener('click', function () {
      $('#edCover').value = '';
      paintCoverPreview('');
    });
    $('#edSave').addEventListener('click', saveEdit);
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        if (!$('#editModal').hidden) closeEdit();
        if ($('#externalModal') && !$('#externalModal').hidden) closeExternal();
        if (!$('#promoteModal').hidden) closePromoteDone();
        // 弹窗都没开时，Esc 优先退掉批量选择（比关掉页面更符合预期）
        if (Object.keys(state.picked).length) clearPicked();
        return;
      }
      var tag = (ev.target.tagName || '').toLowerCase();
      var typing = tag === 'input' || tag === 'textarea' || tag === 'select'
        || ev.target.isContentEditable;
      // 「/」聚焦搜索：列表页最高频的动作，省一次鼠标
      if (ev.key === '/' && !typing) {
        ev.preventDefault();
        $('#searchBox').focus();
        return;
      }
      if (typing) return;
      if (ev.key === 'ArrowDown' || ev.key === 'j') { ev.preventDefault(); moveSelection(1); }
      else if (ev.key === 'ArrowUp' || ev.key === 'k') { ev.preventDefault(); moveSelection(-1); }
      else if (ev.key === 'Enter' && state.sel) {
        // Enter = 调试运行，和右栏主按钮同一动作
        location.href = '/model-app?id=' + encodeURIComponent(state.sel);
      }
    });
  }

  (async function init() {
    bind();
    bindExternal();
    await probe();
    await reload();
    /* 渠道页「管理模型」直链：/apps?external=1 自动打开登记弹窗 */
    try {
      if (new URLSearchParams(location.search).get('external') === '1') openExternal();
    } catch (e) { /* 忽略深链失败 */ }
  })();
})();
