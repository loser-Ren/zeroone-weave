/* 新建连接向导：选择 API 厂商 → 填连接信息 → 勾选型号（AGENTS 13.5 / 4.59）
 *
 * 厂商清单来自内置配置 `workflows/_spec/vendors.json`（`GET /api/model-providers/vendors`
 * 读出来）：加一家厂商改那份文件即可，这一页不用动。表里没有的走「自定义接口」，
 * 字段与协议自己填。
 *
 * 四条不破的规矩：
 *   1. **草稿不落盘**。验证 / 拉模型走 `/api/provider-wizard/{test,catalog}`，不写
 *      providers.json、不写 Key；点取消什么都不留下。只有「添加厂商」才 commit。
 *   2. **只读探测**。验证连接打 GET /models，绝不发 /chat/completions —— 后者是一次
 *      真实计费调用，设置页不该有「点一下就扣钱」的按钮。
 *   3. **Key 只写不读**：密码框不预填、不回显，列表里只显示后端给的末四位。
 *   4. **来源如实**：内置预设型号标「预设」，拉到的标「目录」，手工填的标「手填」；
 *      只有拉成功那次才允许把目录来源写成 remote。
 *
 * 挂载 window.top.document：设置弹窗用 iframe ?embed=1 嵌了 /model-providers，
 * 浮层挂在 iframe 里会被裁掉。CSS 动态注入，版本戳只认 __ASSET_V__。
 */
(function () {
  'use strict';

  var host;
  try { host = (window.top && window.top.document) ? window.top : window; }
  catch (e) { host = window; }
  var inFrame = host !== window;
  var doc = host.document;

  if (host.__providerWizardOpen) {
    window.__providerWizardOpen = host.__providerWizardOpen;
    window.__providerWizardClose = host.__providerWizardClose;
    if (inFrame) {
      host.__providerWizardFrame = document;
      bindDelegate(document, host.__providerWizardOpen);
    }
    return;
  }
  if (inFrame) host.__providerWizardFrame = document;

  var CSS_HREF = '/static/css/provider-wizard.css?v=' +
    (host.__ASSET_V__ || window.__ASSET_V__ || '');
  var WIZ = '/api/provider-wizard';
  var VENDORS = '/api/model-providers/vendors';
  var CAPS = [
    ['text', '文本'], ['image', '图片'], ['video', '视频'],
    ['audio', '音频'], ['multimodal', '多模态']
  ];
  /* 筛选按**用途**分，不再按模态分四档：用户真正要区分的是「这个型号给谁用」，
     给助手还是给画布节点。模态是选完之后的事（每行一个下拉）。
     顺序与后端 /vocab 的 uses 一致：助手在前，生成在后。 */
  var FILTERS = [['all', '全部'], ['chat', 'AI 助手'], ['generate', '画布生成']];
  var USE_GROUPS = [
    ['chat', 'AI 助手（对话）', '进助手模型下拉；勾「图片」＝能看图'],
    ['generate', '画布生成（节点）', '进画布节点菜单；勾的就是产物']
  ];

  /* 用途与能力由「模态」推：文本→助手，图片/视频/音频→生成，多模态两边都算。
     与后端 domains.uses_of 同一套判定，只是这里给的是候选值。 */
  function usesForCap(cap) {
    if (cap === 'multimodal') return ['chat', 'generate'];
    return cap === 'text' ? ['chat'] : ['generate'];
  }

  function kindsForCap(cap) {
    return cap === 'multimodal' ? ['text', 'image', 'audio', 'video'] : [cap];
  }
  var POLICY_NOTE = {
    'openai-compatible': '使用 Chat Completions、Bearer Key 和 OpenAI SSE；验证连接打 GET /models，不产生计费。',
    'local-openai': '本地 OpenAI 兼容服务；可不填 Key，验证连接打 GET /models。',
    'media-async': '通用 REST 媒体：提交 + 轮询，参考图按公网链接传；协议可在高级表单里改。',
    'media-sync': '通用 REST 同步返回，参考图按公网链接传；协议可在高级表单里改。',
    'generic-rest': '未分类外部 REST：只登记连接，协议骨架需要在高级表单里补齐。'
  };
  var SOURCE_LABEL = { remote: '目录', preset: '预设', manual: '手填' };

  var state = {
    vendors: [], vendorsPath: '', vendorErrors: [], vendorsLoaded: false,
    step: 'pick', vendor: null, siteId: '',
    policies: [], rows: [], filter: 'all', busy: false,
    catalogSource: 'manual', catalogIds: [], verified: false
  };
  var modal = null;

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function $(id) { return doc.getElementById(id); }
  function capLabel(v) {
    for (var i = 0; i < CAPS.length; i++) if (CAPS[i][0] === v) return CAPS[i][1];
    return '文本';
  }

  var TEMPLATE = ''
    + '<div class="pw-modal" id="providerWizard" hidden>'
    + '  <div class="pw-card" role="dialog" aria-modal="true" aria-label="新建连接">'
    /* ---- 第一步：挑厂商 ---- */
    + '    <div class="pw-screen" id="pwPick">'
    + '      <div class="pw-head">'
    + '        <div><div class="pw-crumb">新建连接</div><h3>选择 API 厂商</h3></div>'
    + '        <div class="spacer"></div>'
    + '        <button class="pw-x" id="pwPickClose" type="button" title="关闭">✕</button>'
    + '      </div>'
    + '      <div class="pw-body">'
    + '        <p class="pw-lead">选定厂商后只需填 Key：地址、认证方式、接线策略按预设带出来。</p>'
    + '        <div class="pw-grid" id="pwGrid"></div>'
    + '        <p class="pw-preset-path" id="pwPresetPath"></p>'
    + '      </div>'
    + '    </div>'
    /* ---- 第二步：连接信息 + 启用模型 ---- */
    + '    <div class="pw-screen" id="pwForm" hidden>'
    + '      <div class="pw-head">'
    + '        <div class="pw-ident"><span class="pw-av" id="pwAv">自</span>'
    + '          <div><div class="pw-crumb" id="pwCrumb">新建连接</div><h3 id="pwTitle">自定义接口</h3></div></div>'
    + '        <div class="spacer"></div>'
    + '        <button class="pw-link" id="pwAdvanced" type="button">高级表单</button>'
    + '        <button class="pw-x" id="pwClose" type="button" title="关闭">✕</button>'
    + '      </div>'
    + '      <div class="pw-body">'
    + '        <div class="pw-sec"><b>连接信息</b>'
    + '          <span id="pwSecHint">兼容接口；非标准协议在高级表单里单独声明</span>'
    + '          <button class="pw-link" id="pwSwitch" type="button">更换厂商</button></div>'
    + '        <div class="pw-notice" id="pwVendorNote" hidden></div>'
    + '        <label class="pw-field"><span>连接名称</span>'
    + '          <input id="pwLabel" type="text" maxlength="60" placeholder="给这条连接起个名字"></label>'
    + '        <div class="pw-field" id="pwSiteField" hidden><span>API 站点</span>'
    + '          <select id="pwSite"></select></div>'
    + '        <div class="pw-field" id="pwPolicyField"><span>对话协议</span>'
    + '          <select id="pwPolicy"></select>'
    + '          <em id="pwPolicyNote"></em></div>'
    + '        <div class="pw-grid2">'
    + '          <label class="pw-field"><span>API Key <i id="pwKeyNeed">*</i></span>'
    + '            <input id="pwKey" type="password" autocomplete="new-password" spellcheck="false" placeholder="只写不读，保存后仅显示末四位"></label>'
    + '          <label class="pw-field"><span>接口地址 <i>*</i></span>'
    + '            <input id="pwBase" type="text" spellcheck="false" placeholder="https://api.example.com/v1"></label>'
    + '        </div>'
    + '        <div class="pw-links" id="pwLinks" hidden></div>'
    + '        <div class="pw-verify">'
    + '          <button class="pw-btn" id="pwTest" type="button">验证连接</button>'
    + '          <span id="pwTestState">只读探测，不产生计费</span>'
    + '        </div>'
    + '        <details class="pw-more"><summary>高级选项（认证方式 / 请求头 / 备注）</summary>'
    + '          <div class="pw-more-grid">'
    + '            <label class="pw-field"><span>认证方式</span><select id="pwAuthMode">'
    + '              <option value="header">请求头（Bearer）</option><option value="query">查询参数</option>'
    + '              <option value="none">不需要认证</option></select></label>'
    + '            <label class="pw-field"><span>请求头名</span>'
    + '              <input id="pwAuthHeader" type="text" value="Authorization"></label>'
    + '            <label class="pw-field"><span>前缀</span>'
    + '              <input id="pwAuthPrefix" type="text" value="Bearer "></label>'
    + '            <label class="pw-field"><span>备注（可选）</span>'
    + '              <input id="pwNotes" type="text" placeholder="例如：走代理、限流 10 次/分"></label>'
    + '          </div>'
    + '          <p>参考图怎么发由「对话协议」对应的接线策略决定（base64 / 公网链接），'
    + '            这里不额外登记图床；需要自定义上传端点时，在高级表单里补请求头与协议。</p>'
    + '        </details>'
    + '        <div class="pw-sec pw-sec-models"><b>启用模型</b>'
    + '          <span>对话模型进 AI 助手，生成模型进画布节点</span>'
    + '          <button class="pw-btn" id="pwFetch" type="button">拉取模型</button></div>'
    + '        <div class="pw-filters" id="pwFilters"></div>'
    + '        <div class="pw-empty" id="pwEmpty">还没有模型。点「拉取模型」向厂商要目录，或在下面手动输入模型 ID。</div>'
    + '        <div class="pw-rows" id="pwRows"></div>'
    + '        <div class="pw-add">'
    + '          <input id="pwManualId" type="text" spellcheck="false" placeholder="手动输入模型 ID">'
    + '          <input id="pwManualLabel" type="text" placeholder="显示名称（可选）">'
    + '          <select id="pwManualCap"></select>'
    + '          <button class="pw-btn" id="pwManualAdd" type="button" title="添加到清单">＋</button>'
    + '        </div>'
    + '      </div>'
    + '      <div class="pw-foot">'
    + '        <span id="pwFootHint">至少选择一个模型</span>'
    + '        <div class="spacer"></div>'
    + '        <button class="pw-btn" id="pwCancel" type="button">取消</button>'
    + '        <button class="pw-btn primary" id="pwSubmit" type="button" disabled>添加厂商</button>'
    + '      </div>'
    + '    </div>'
    + '  </div>'
    + '</div>';

  function injectCss() {
    if (doc.querySelector('link[data-pw-css]')) return;
    var link = doc.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-pw-css', '1');
    doc.head.appendChild(link);
  }

  function bareIfNeeded() {
    var card = '';
    try { card = host.getComputedStyle(doc.documentElement).getPropertyValue('--card'); }
    catch (e) { card = ''; }
    modal.classList.toggle('pw-bare', !String(card || '').trim());
  }

  function ensure() {
    if (modal) return modal;
    injectCss();
    var box = doc.createElement('div');
    box.innerHTML = TEMPLATE;
    modal = box.firstChild;
    doc.body.appendChild(modal);
    bareIfNeeded();
    modal.addEventListener('click', onClick);
    modal.addEventListener('change', onFormChange);
    modal.addEventListener('input', onFormInput);
    doc.addEventListener('keydown', onKey);
    return modal;
  }

  async function api(path, body, method) {
    var res = await fetch(path, {
      method: method || 'POST', headers: { 'Content-Type': 'application/json' },
      body: method === 'GET' ? undefined : JSON.stringify(body || {}), cache: 'no-store'
    });
    var text = await res.text();
    var data;
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: text }; }
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    return data;
  }

  function note(msg, bad) {
    var el = $('pwFootHint');
    if (!el) return;
    el.textContent = msg;
    el.className = bad ? 'is-bad' : (msg.indexOf('已添加') >= 0 ? 'is-ok' : '');
  }
  function busy(on) {
    state.busy = !!on;
    ['pwTest', 'pwFetch', 'pwSubmit', 'pwManualAdd'].forEach(function (id) {
      var el = $(id);
      if (el) el.disabled = !!on || (id === 'pwSubmit' && !selected().length);
    });
  }

  /* ------------------------------------------------------------ 第一步：厂商表 */

  function renderGrid() {
    var cards = state.vendors.map(function (v) {
      return '<button class="pw-vcard" type="button" data-vendor="' + esc(v.id) + '">'
        + '<span class="pw-av" data-tone="' + esc(v.tone || 'info') + '">' + esc(v.abbr) + '</span>'
        + '<span class="pw-vmain"><b>' + esc(v.label) + '</b>'
        + '<small>' + esc(v.desc || v.policy_label || '') + '</small>'
        + (v.installed ? '<i class="pw-vbadge">已有连接</i>' : '') + '</span>'
        + '<span class="pw-vchev">›</span></button>';
    }).join('');
    var custom = '<button class="pw-vcard is-custom" type="button" data-vendor="">'
      + '<span class="pw-av" data-tone="warn">自</span>'
      + '<span class="pw-vmain"><b>自定义接口</b>'
      + '<small>表里没有的中转站 / 自建网关：自己填地址与协议</small></span>'
      + '<span class="pw-vchev">›</span></button>';
    $('pwGrid').innerHTML = cards + custom;
    var errs = (state.vendorErrors || []).length
      ? '（配置有 ' + state.vendorErrors.length + ' 处问题：' + state.vendorErrors.join('；') + '）'
      : '';
    $('pwPresetPath').textContent = state.vendorsPath
      ? '厂商清单来自内置配置 ' + state.vendorsPath + '：加一家改那份文件，存盘即生效。' + errs
      : errs || '暂时读不到内置厂商清单，先用「自定义接口」。';
  }

  async function loadVendors() {
    if (state.vendorsLoaded) return;
    try {
      var data = await api(VENDORS, null, 'GET');
      state.vendors = data.vendors || [];
      state.vendorsPath = data.path || '';
      state.vendorErrors = data.errors || [];
      state.vendorsLoaded = true;
    } catch (e) {
      state.vendors = [];
      state.vendorErrors = ['读不到厂商预设：' + e.message];
    }
    renderGrid();
  }

  /* 选中一家厂商：把地址 / 认证 / 策略 / 领域按预设带出来，只说一遍的地方说一遍。 */
  function pickVendor(id) {
    var v = null;
    state.vendors.forEach(function (row) { if (row.id === id) v = row; });
    state.vendor = v || null;
    state.siteId = v ? (v.default_site || '') : '';
    state.step = 'form';
    state.rows = [];
    state.catalogIds = [];
    state.catalogSource = 'manual';
    state.filter = 'all';
    $('pwAv').textContent = v ? v.abbr : '自';
    $('pwAv').setAttribute('data-tone', v ? (v.tone || 'info') : 'warn');
    $('pwCrumb').textContent = '新建连接';
    $('pwTitle').textContent = v ? v.label : '自定义接口';
    $('pwSecHint').textContent = v
      ? '地址、认证与接线策略按预设填好，一般只需要填 Key'
      : '兼容接口；非标准协议在高级表单里单独声明';
    $('pwLabel').value = v ? v.label : '自定义接口';
    $('pwPolicy').value = v ? v.policy_id : ($('pwPolicy').value || state.defaultPolicy || '');
    $('pwBase').value = v ? siteBase(v, state.siteId) : '';
    $('pwKey').value = '';
    /* 认证方式也必须按预设带出来：Ollama / LM Studio 是免鉴权，默认成「请求头 Bearer」
       会让它们被标成「未配 Key」，还会往本机请求里塞一个空的 Authorization。 */
    var auth = (v && v.auth) || { mode: 'header', header: 'Authorization', prefix: 'Bearer ' };
    $('pwAuthMode').value = auth.mode || 'header';
    $('pwAuthHeader').value = auth.header || 'Authorization';
    $('pwAuthPrefix').value = auth.prefix == null ? 'Bearer ' : auth.prefix;
    $('pwAuthHeader').disabled = (auth.mode || 'header') !== 'header';
    $('pwAuthPrefix').disabled = (auth.mode || 'header') !== 'header';
    $('pwKeyNeed').textContent = (auth.mode || 'header') === 'none' ? '（不需要）' : '*';
    var noteBox = $('pwVendorNote');
    var notes = [];
    if (v && v.note) notes.push(v.note);
    /* 已经建过连接的厂商：与其让用户填完 Key 再吃一个 409，不如现在说清楚。 */
    if (v && v.installed) {
      notes.push('这家已经有一条连接了：要改它请回列表点「编辑」，这里再加会被拒绝。');
    }
    noteBox.textContent = notes.join(' ');
    noteBox.hidden = !notes.length;
    renderSite(v);
    renderLinks(v);
    renderPolicies();
    $('pwTestState').textContent = '只读探测，不产生计费';
    $('pwTestState').className = '';
    /* 预设里带型号的厂商先把候选摆出来（标「预设」，不是「已验证」）：
       不点「拉取模型」也看得到东西，但来源一眼能分清。 */
    if (v && (v.models || []).length) {
      state.rows = v.models.map(function (m) {
        return { name: m.name, label: m.label || m.name,
                 capability: m.capability || 'text',
                 kinds: m.kinds || kindsForCap(m.capability || 'text'),
                 uses: m.uses || usesForCap(m.capability || 'text'),
                 selected: false, source: 'preset' };
      });
      note('下面是内置预设型号（未验证权限），勾选后可直接添加');
    } else {
      note('至少选择一个模型');
    }
    showStep('form');
    renderRows();
    try { $('pwKey').focus(); } catch (e) { /* noop */ }
  }

  function siteBase(v, siteId) {
    var sites = (v && v.sites) || [];
    for (var i = 0; i < sites.length; i++) if (sites[i].id === siteId) return sites[i].base;
    return sites.length ? sites[0].base : '';
  }

  function renderSite(v) {
    var sites = (v && v.sites) || [];
    var field = $('pwSiteField');
    if (sites.length < 2) { field.hidden = true; $('pwSite').innerHTML = ''; return; }
    field.hidden = false;
    $('pwSite').innerHTML = sites.map(function (s) {
      return '<option value="' + esc(s.id) + '"' + (s.id === state.siteId ? ' selected' : '') + '>'
        + esc(s.label) + '（' + esc(String(s.base).replace(/^https?:\/\//, '')) + '）</option>';
    }).join('');
  }

  function renderLinks(v) {
    var box = $('pwLinks');
    var out = [];
    if (v && v.console) {
      out.push('<a href="' + esc(v.console) + '" target="_blank" rel="noreferrer noopener">'
        + '前往厂商控制台</a>');
    }
    if (v && v.docs) {
      out.push('<a href="' + esc(v.docs) + '" target="_blank" rel="noreferrer noopener">官方文档</a>');
    }
    box.innerHTML = out.join('<span> · </span>');
    box.hidden = !out.length;
  }

  function showStep(step) {
    state.step = step;
    $('pwPick').hidden = step !== 'pick';
    $('pwForm').hidden = step !== 'form';
    if (step === 'pick') { loadVendors(); renderGrid(); }
  }

  /* ------------------------------------------------------------ 第二步：表单 */

  function authOf() {
    return {
      mode: $('pwAuthMode').value,
      header: $('pwAuthHeader').value.trim() || 'Authorization',
      prefix: $('pwAuthPrefix').value,
      query: 'api_key'
    };
  }

  function shape() {
    return {
      vendor_id: state.vendor ? state.vendor.id : '',
      site_id: state.siteId || '',
      label: $('pwLabel').value.trim() || '自定义接口',
      base: $('pwBase').value.trim(),
      policy_id: $('pwPolicy').value,
      key: $('pwKey').value.trim(),
      auth: authOf(),
      headers: {},
      notes: $('pwNotes').value.trim(),
      domains: state.vendor ? (state.vendor.domains || []) : []
    };
  }

  function requireBase() {
    var base = shape().base;
    if (!/^https?:\/\//i.test(base)) {
      note('接口地址要以 http:// 或 https:// 开头', true);
      return false;
    }
    return true;
  }

  function selected() {
    syncRows();
    return state.rows.filter(function (r) { return r.selected; });
  }

  function syncRows() {
    var nodes = $('pwRows').querySelectorAll('.pw-row');
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      var name = node.getAttribute('data-name');
      var row = null;
      for (var j = 0; j < state.rows.length; j++) if (state.rows[j].name === name) row = state.rows[j];
      if (!row) continue;
      row.selected = node.querySelector('.pw-sel').checked;
      row.label = node.querySelector('.pw-mlabel').value.trim() || row.name;
      var capValue = node.querySelector('.pw-mcap').value;
      /* 改模态 = 同时改用途与能力：文本进助手，图片/视频/音频进生成，多模态两边。
         三处必须一起变，只改一个会让这一行在界面上属于 A 组、落盘却在 B 组。 */
      if (row.capability !== capValue) {
        row.capability = capValue;
        row.kinds = kindsForCap(capValue);
        row.uses = usesForCap(capValue);
      }
    }
  }

  function renderPolicies() {
    var opts = state.policies.map(function (p) {
      return '<option value="' + esc(p.id) + '">' + esc(p.label) + '</option>';
    }).join('');
    $('pwPolicy').innerHTML = opts;
    var manual = CAPS.map(function (c) {
      return '<option value="' + c[0] + '"' + (c[0] === 'text' ? ' selected' : '') + '>' + c[1] + '</option>';
    }).join('');
    $('pwManualCap').innerHTML = manual;
    if (state.defaultPolicy && !$('pwPolicy').value) $('pwPolicy').value = state.defaultPolicy;
    if (state.vendor) $('pwPolicy').value = state.vendor.policy_id;
    renderFilters();
    onPolicyChange();
  }

  function renderFilters() {
    $('pwFilters').innerHTML = FILTERS.map(function (f) {
      return '<button type="button" data-filter="' + f[0] + '"' +
        (state.filter === f[0] ? ' class="on"' : '') + '>' + f[1] + '</button>';
    }).join('');
  }

  function rowHtml(r) {
    var caps = CAPS.map(function (c) {
      return '<option value="' + c[0] + '"' + (r.capability === c[0] ? ' selected' : '') + '>' + c[1] + '</option>';
    }).join('');
    var uses = r.uses || usesForCap(r.capability);
    return '<div class="pw-row" data-name="' + esc(r.name) + '" data-cap="' + esc(r.capability) +
      '" data-use="' + esc(uses[0] || 'generate') + '">'
      + '<label class="pw-check"><input class="pw-sel" type="checkbox"' + (r.selected ? ' checked' : '') + '></label>'
      + '<code class="pw-mid" title="' + esc(r.name) + '">' + esc(r.name) + '</code>'
      + '<input class="pw-mlabel" type="text" value="'
      + esc(r.label && r.label !== r.name ? r.label : '') + '" placeholder="显示名称（可选）">'
      + '<select class="pw-mcap">' + caps + '</select>'
      + '<span class="pw-msrc" data-src="' + esc(r.source) + '">' + (SOURCE_LABEL[r.source] || '手填') + '</span>'
      + '<button class="pw-mdel" type="button" data-del="' + esc(r.name) + '" title="移除">✕</button>'
      + '</div>';
  }

  /* 型号按用途分两组摆：组头写明「这些会被谁看见」。混着列的时候，用户只能靠
     型号名猜哪条会进助手下拉——猜错就是「加了模型，助手还是说没模型」。 */
  function renderRows() {
    var visible = state.rows.filter(function (r) {
      return state.filter === 'all' || (r.uses || usesForCap(r.capability)).indexOf(state.filter) >= 0;
    });
    var html = USE_GROUPS.map(function (group) {
      var rows = visible.filter(function (r) {
        return (r.uses || usesForCap(r.capability))[0] === group[0];
      });
      if (!rows.length) return '';
      return '<div class="pw-group" data-use="' + group[0] + '">'
        + '<div class="pw-group-head"><b>' + group[1] + '（' + rows.length + '）</b>'
        + '<span>' + group[2] + '</span></div>'
        + rows.map(rowHtml).join('') + '</div>';
    }).join('');
    $('pwRows').innerHTML = html;
    $('pwEmpty').hidden = state.rows.length > 0;
    $('pwRows').hidden = !visible.length;
    refreshFoot();
  }

  function refreshFoot() {
    var n = selected().length;
    $('pwFootHint').textContent = n
      ? ('已选 ' + n + ' 个模型，添加后立刻出现在画布与应用里')
      : '至少选择一个模型';
    $('pwFootHint').className = n ? 'is-ok' : '';
    $('pwSubmit').disabled = !n || state.busy;
  }

  function onPolicyChange() {
    var id = $('pwPolicy') ? $('pwPolicy').value : '';
    $('pwPolicyNote').textContent = POLICY_NOTE[id] || '';
    /* 本地服务允许不填 Key；其余协议的 Key 是硬要求，占位符直接把规矩说出来。 */
    $('pwKey').placeholder = (id === 'local-openai')
      ? '本地服务可留空' : '只写不读，保存后仅显示末四位';
  }

  /* ------------------------------------------------------------ 动作 */

  async function loadPolicies() {
    if (state.policies.length) { renderPolicies(); return; }
    try {
      var data = await api('/api/model-providers/policies', null, 'GET');
      state.policies = data.policies || [];
      var hit = state.policies.filter(function (p) { return p.id === 'openai-compatible'; })[0];
      state.defaultPolicy = hit ? hit.id : (state.policies[0] || {}).id || '';
      renderPolicies();
    } catch (e) {
      note('读不到协议清单，请刷新页面重试', true);
    }
  }

  async function doTest() {
    if (!requireBase()) return;
    busy(true);
    $('pwTestState').textContent = '正在探测…';
    try {
      var r = await api(WIZ + '/test', shape());
      state.verified = !!r.ok;
      $('pwTestState').textContent = r.ok
        ? ('连接正常 · HTTP ' + (r.status || 200) + ' · ' + (r.latency_ms || 0) + 'ms')
        : ('连不上：' + (r.reason || '未知原因'));
      $('pwTestState').className = r.ok ? 'is-ok' : 'is-bad';
      note(r.ok ? '连接可用，接下来点「拉取模型」' : '请先核对地址与 Key', !r.ok);
    } catch (e) {
      $('pwTestState').textContent = '验证失败：' + e.message;
      $('pwTestState').className = 'is-bad';
      note(e.message, true);
    } finally { busy(false); }
  }

  async function doFetch() {
    if (!requireBase()) return;
    busy(true);
    note('正在向厂商拉取模型目录…');
    try {
      var r = await api(WIZ + '/catalog', shape());
      if (!r.ok) { note('拉取失败：' + (r.reason || '未知原因'), true); return; }
      syncRows();
      var known = {};
      state.rows.forEach(function (x) { known[String(x.name).toLowerCase()] = true; });
      (r.models || []).forEach(function (m) {
        var key = String(m.name || '').toLowerCase();
        if (!key || known[key]) return;
        known[key] = true;
        state.rows.push({ name: m.name, label: m.label || m.name,
                          capability: m.capability || 'text',
                          kinds: m.kinds || kindsForCap(m.capability || 'text'),
                          uses: m.uses || usesForCap(m.capability || 'text'),
                          selected: false, source: 'remote' });
      });
      state.catalogSource = 'remote';
      state.catalogIds = (r.models || []).map(function (m) { return m.name; });
      renderRows();
      note('拉到 ' + (r.count || 0) + ' 个模型，勾选要启用的型号');
    } catch (e) {
      note('拉取失败：' + e.message, true);
    } finally { busy(false); }
  }

  function doManualAdd() {
    var name = $('pwManualId').value.trim();
    if (!name) { note('先填模型 ID', true); return; }
    syncRows();
    var dup = null;
    state.rows.forEach(function (r) { if (r.name.toLowerCase() === name.toLowerCase()) dup = r; });
    if (dup) { dup.selected = true; note('这个型号已在清单里，已帮你勾上'); }
    else {
      var cap = $('pwManualCap').value;
      state.rows.push({ name: name, label: $('pwManualLabel').value.trim() || name,
                        capability: cap, kinds: kindsForCap(cap), uses: usesForCap(cap),
                        selected: true, source: 'manual' });
      note('已添加并勾选 ' + name);
    }
    $('pwManualId').value = '';
    $('pwManualLabel').value = '';
    state.filter = 'all';
    renderFilters();
    renderRows();
  }

  function payload() {
    var s = shape();
    var rows = selected();
    s.models = rows.map(function (r) {
      return { name: r.name, label: r.label, capability: r.capability,
               kinds: r.kinds || kindsForCap(r.capability),
               uses: r.uses || usesForCap(r.capability) };
    });
    s.catalog = state.catalogIds.map(function (name) { return { name: name }; });
    s.catalog_source = state.catalogSource;
    return s;
  }

  async function doCommit() {
    var rows = selected();
    if (!rows.length) { note('至少选择一个模型', true); return; }
    if (!requireBase()) return;
    var mode = $('pwAuthMode').value;
    var policy = $('pwPolicy').value;
    if (!shape().key && mode !== 'none' && policy !== 'local-openai') {
      note('这个协议需要 API Key', true);
      return;
    }
    busy(true);
    note('正在添加厂商…');
    try {
      var r = await api(WIZ + '/commit', payload());
      note('已添加 ' + (r.count || rows.length) + ' 个模型');
      notifyChanged();
      setTimeout(close, 420);
    } catch (e) {
      note('添加失败：' + e.message, true);
    } finally { busy(false); }
  }

  function notifyChanged() {
    try { if (host.__mpReload) host.__mpReload(); } catch (e) { /* 顶层没有列表 */ }
    try { if (window !== host && window.__mpReload) window.__mpReload(); } catch (e) { /* noop */ }
    try { host.dispatchEvent(new Event('provider:changed')); } catch (e) { /* noop */ }
    try { if (window !== host) window.dispatchEvent(new Event('provider:changed')); } catch (e) { /* noop */ }
  }

  function openAdvanced() {
    close();
    var target = (host.__providerWizardFrame || doc);
    var btn = target.querySelector('[data-act="new-adv"]');
    if (btn) btn.click();
  }

  /* ------------------------------------------------------------ 事件 */

  function onClick(ev) {
    var el = ev.target;
    if (el === modal) { close(); return; }
    var vendor = el.closest ? el.closest('[data-vendor]') : null;
    if (vendor && !$('pwPick').hidden) {
      var vid = vendor.getAttribute('data-vendor');
      if (vid) pickVendor(vid); else { pickVendor(''); }
      return;
    }
    var hit = el.closest ? el.closest('button') : null;
    if (!hit) return;
    var id = hit.id;
    if (id === 'pwClose' || id === 'pwCancel' || id === 'pwPickClose') close();
    else if (id === 'pwAdvanced') openAdvanced();
    else if (id === 'pwSwitch') showStep('pick');
    else if (id === 'pwTest') doTest();
    else if (id === 'pwFetch') doFetch();
    else if (id === 'pwManualAdd') doManualAdd();
    else if (id === 'pwSubmit') doCommit();
    else if (hit.hasAttribute('data-filter')) {
      syncRows();
      state.filter = hit.getAttribute('data-filter');
      renderFilters(); renderRows();
    } else if (hit.hasAttribute('data-del')) {
      syncRows();
      var gone = hit.getAttribute('data-del');
      state.rows = state.rows.filter(function (r) { return r.name !== gone; });
      renderRows();
    }
  }

  function onFormChange(ev) {
    var t = ev.target;
    if (t.id === 'pwPolicy') onPolicyChange();
    if (t.id === 'pwSite' && state.vendor) {
      state.siteId = t.value;
      $('pwBase').value = siteBase(state.vendor, state.siteId);
      state.verified = false;
      $('pwTestState').textContent = '只读探测，不产生计费';
      $('pwTestState').className = '';
    }
    if (t.id === 'pwAuthMode') {
      var off = t.value !== 'header';
      $('pwAuthHeader').disabled = off;
      $('pwAuthPrefix').disabled = off;
    }
    if (t.className === 'pw-sel') {
      /* 先回写再重绘：直接 renderRows() 会拿「还没同步的 state」重建列表，
         刚勾上的那一行会被旧值刷回去（点了没反应的样子）。勾选本身不改变
         可见性，所以只更新行高亮与底部提示就够。 */
      syncRows();
      var row = t.closest ? t.closest('.pw-row') : null;
      if (row) row.classList.toggle('on', !!t.checked);
      refreshFoot();
      return;
    }
    if (t.className === 'pw-mcap') { syncRows(); renderRows(); }
  }

  function onFormInput(ev) {
    if (ev.target.id === 'pwBase' || ev.target.id === 'pwKey') {
      state.verified = false;
      $('pwTestState').textContent = '只读探测，不产生计费';
      $('pwTestState').className = '';
    }
  }

  function onKey(ev) {
    if (ev.key === 'Escape' && modal && !modal.hidden) close();
  }

  function open() {
    ensure();
    state.rows = [];
    state.filter = 'all';
    state.catalogIds = [];
    state.catalogSource = 'manual';
    state.verified = false;
    state.vendor = null;
    state.siteId = '';
    $('pwLabel').value = '自定义接口';
    $('pwKey').value = '';
    $('pwBase').value = '';
    $('pwNotes').value = '';
    $('pwAuthMode').value = 'header';
    $('pwAuthHeader').value = 'Authorization';
    $('pwAuthHeader').disabled = false;
    $('pwAuthPrefix').value = 'Bearer ';
    $('pwAuthPrefix').disabled = false;
    $('pwKeyNeed').textContent = '*';
    $('pwTestState').textContent = '只读探测，不产生计费';
    $('pwTestState').className = '';
    $('pwManualId').value = '';
    $('pwManualLabel').value = '';
    $('pwVendorNote').hidden = true;
    $('pwLinks').hidden = true;
    $('pwSiteField').hidden = true;
    renderFilters();
    renderRows();
    loadPolicies();
    showStep('pick');
    modal.hidden = false;
    doc.body.classList.add('pw-locked');
  }

  function close() {
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    if (doc.body) doc.body.classList.remove('pw-locked');
  }

  function bindDelegate(target, opener) {
    if (!target || !target.addEventListener) return;
    target.addEventListener('click', function (ev) {
      var el = ev.target && ev.target.closest && ev.target.closest('[data-provider-open]');
      if (!el) return;
      ev.preventDefault();
      opener();
    });
  }

  bindDelegate(doc, open);
  if (inFrame) bindDelegate(document, open);
  host.__providerWizardOpen = open;
  host.__providerWizardClose = close;
  window.__providerWizardOpen = open;
  window.__providerWizardClose = close;
})();
