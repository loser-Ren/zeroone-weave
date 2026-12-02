/* hardcode-audit: ui-form —— 创建应用的来源卡片是文案与图标，不是模型清单；审计跳过，新增模型/模板清单不在此列 */
/* 应用工厂向导：三步把 ComfyUI 工作流 / 外接 API 模型封装成 AI 应用。
 *
 * 只做编排，不复刻执行链：
 *   ① 选来源（ComfyUI 工作流 / 外接 API 模型 / 插件应用——插件只读引导）
 *   ② 收集：ComfyUI 贴 JSON / 选文件 → preview；外接 API 选已登记模型 → preview
 *      （后端返回参数草稿 + 素材槽 + 干跑渲染的请求体预览，不发真请求）
 *   ③ 设计发布：外接 API 可改参数类型/默认值/标签；两者都能填名称 / 用途 / 标签 / 说明
 *      → publish → 复用 apps.js 的 window.__appsRefresh 刷新并定位新卡片。
 *
 * 后端：POST /api/apps/studio/preview | /publish（见 app_studio.py）。
 * 本组件不操作应用库列表 DOM（那是 apps.js 的地盘），只通过 __appsRefresh 通知。
 */
(function () {
  'use strict';

  var $ = function (s, root) { return (root || document).querySelector(s); };
  var $$ = function (s, root) { return Array.prototype.slice.call((root || document).querySelectorAll(s)); };

  var state = { step: 1, source: '', workflow: null, draft: null, modelId: '', busy: false };

  var SOURCE_CARDS = [
    { id: 'comfy', icon: '(workflow)', title: 'ComfyUI 工作流', desc: '进阶：给一份 workflow.json 补应用契约、归属与用途（只是接入不用走这里）' },
    { id: 'external', icon: '(api)', title: '外接 API 模型', desc: '从「接入外部 API」登记的模型里挑一个，反推参数契约并封装成应用' },
    { id: 'plugin', icon: '(plugin)', title: '插件应用', desc: '插件包封装的应用已经进画布可选清单，这里只做查看与引导' }
  ];
  var TYPE_OPTIONS = [['text', '文本'], ['number', '数字'], ['switch', '开关'], ['select', '枚举']];
  var PURPOSES = {
    image: [['', '通用'], ['t2i', '文生图'], ['i2i', '图生图']],
    video: [['', '通用 / 多参考'], ['t2v', '文生视频'], ['i2v', '图生视频'],
            ['lipsync', '对口型 / 唱段'], ['anchor', '段间接续']],
    audio: [['', '通用']]
  };

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function toast(msg, bad) {
    var box = $('#toast');
    if (!box) { window.alert(msg); return; }
    box.textContent = msg;
    box.classList.toggle('error', !!bad);
    box.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { box.hidden = true; }, 3600);
  }
  async function api(path, method, body) {
    var opt = { method: method || 'GET', cache: 'no-store' };
    if (body !== undefined) {
      opt.headers = { 'Content-Type': 'application/json' };
      opt.body = JSON.stringify(body);
    }
    var res = await fetch(path, opt);
    var text = await res.text();
    var data;
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: text }; }
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    return data;
  }

  /* ------------------------------ 壳与导航 ------------------------------ */

  var STEPS = ['选来源', '收集素材', '设计发布'];

  /* 示例工作流：最小可解析的文生图（KSampler + CLIP 正负 + EmptyLatent + SaveImage），
     给第一次进来的用户「点一下就有东西」的低门槛入口 */
  var SAMPLE_WORKFLOW = {
    '3': { 'class_type': 'KSampler', 'inputs': { 'seed': 1, 'steps': 20, 'cfg': 7,
      'sampler_name': 'euler', 'scheduler': 'normal', 'denoise': 1, 'model': ['4', 0],
      'positive': ['6', 0], 'negative': ['7', 0], 'latent_image': ['5', 0] } },
    '4': { 'class_type': 'CheckpointLoaderSimple', 'inputs': { 'ckpt_name': 'sd_xl_base.safetensors' } },
    '5': { 'class_type': 'EmptyLatentImage', 'inputs': { 'width': 1024, 'height': 1024, 'batch_size': 1 } },
    '6': { 'class_type': 'CLIPTextEncode', 'inputs': { 'text': 'a photo of a cat, studio light', 'clip': ['4', 1] } },
    '7': { 'class_type': 'CLIPTextEncode', 'inputs': { 'text': 'lowres', 'clip': ['4', 1] } },
    '8': { 'class_type': 'SaveImage', 'inputs': { 'images': ['3', 0], 'filename_prefix': 'studio' } }
  };

  function mount() {
    var host = $('#studioMount');
    if (!host || $('#studioModal')) return;
    host.innerHTML =
      '<div class="ap-modal" id="studioModal" hidden>' +
        '<div class="ap-modal-mask" data-act="as-close"></div>' +
        '<div class="ap-modal-card as-card">' +
          '<div class="ap-modal-head"><strong>制作应用</strong>' +
            '<div class="as-steps" id="asSteps"></div>' +
            '<button class="ap-x" data-act="as-close" type="button">×</button></div>' +
          '<div class="ap-modal-body as-body" id="asBody"></div>' +
          '<div class="ap-modal-foot" id="asFoot"></div>' +
        '</div>' +
      '</div>';
    $('#studioModal').addEventListener('click', function (ev) {
      if (ev.target.closest('[data-act="as-close"]')) close();
      var card = ev.target.closest('[data-as-source]');
      if (card) pickSource(card.dataset.asSource);
      var parse = ev.target.closest('[data-act="as-parse"]');
      if (parse) parseDraft();
      var regext = ev.target.closest('[data-act="as-regext"]');
      if (regext && typeof window.__appsOpenExternal === 'function') {
        window.__appsOpenExternal();
      }
      var sample = ev.target.closest('[data-act="as-sample"]');
      if (sample) {
        var box = $('#asWorkflow');
        if (box) box.value = JSON.stringify(SAMPLE_WORKFLOW, null, 2);
      }
      var pub = ev.target.closest('[data-act="as-publish"]');
      if (pub) publish();
      var back = ev.target.closest('[data-act="as-back"]');
      if (back) { state.step = Math.max(1, state.step - 1); render(); }
    });
    $('#studioBtn').addEventListener('click', open);
    /* 空状态 CTA 直达指定来源（跳过第一步）；外部登记弹窗在 apps.js 侧 */
    window.__studioOpen = function (source) {
      open();
      if (source) pickSource(source);
    };
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && !$('#studioModal').hidden) close();
    });
  }

  function open() {
    state.step = 1; state.source = ''; state.draft = null; state.workflow = null;
    $('#studioModal').hidden = false;
    render();
  }
  function close() { $('#studioModal').hidden = true; }

  function paintSteps() {
    $('#asSteps').innerHTML = STEPS.map(function (label, i) {
      var n = i + 1;
      var cls = n === state.step ? 'on' : (n < state.step ? 'done' : '');
      return '<span class="as-step ' + cls + '"><i>' + n + '</i>' + esc(label) + '</span>';
    }).join('');
  }

  function render() {
    paintSteps();
    if (state.step === 1) renderSources();
    else if (state.step === 2) renderCollect();
    else renderDesign();
    paintFoot();
  }

  function paintFoot() {
    var foot = $('#asFoot');
    var back = state.step > 1 ? '<button class="btn ghost" type="button" data-act="as-back">上一步</button>' : '';
    var close = '<button class="btn ghost" type="button" data-act="as-close">关闭</button>';
    var main = '';
    if (state.step === 2 && state.source !== 'plugin') {
      main = '<button class="btn primary" type="button" data-act="as-parse"' +
        (state.busy ? ' disabled' : '') + '>解析契约</button>';
    }
    if (state.step === 3) {
      main = '<button class="btn primary" type="button" data-act="as-publish"' +
        (state.busy ? ' disabled' : '') + '>发布应用</button>';
    }
    foot.innerHTML = back + '<span class="spacer"></span>' + close + main;
  }

  /* ------------------------------ ① 选来源 ------------------------------ */

  function renderSources() {
    /* 先把「导入」和「制作应用」分清楚：导入只有一个入口（工作流互通），
       导入完这条 custom/* 记录自动就是 AI 应用，不需要再在向导里发布一次。 */
    var lead = '<div class="as-crosslink">只是把 ComfyUI 工作流接进来？去 ' +
      '<a href="/workflow-exchange?direction=import&amp;from=studio">工作流互通</a> 拖一次就够，' +
      '导入后自动成为 AI 应用。这里只负责进阶封装：补应用契约、归属与用途。</div>';
    $('#asBody').innerHTML = lead + '<div class="as-src-grid">' + SOURCE_CARDS.map(function (card) {
      return '<button type="button" class="as-src' + (state.source === card.id ? ' on' : '') +
        '" data-as-source="' + card.id + '"><b>' + esc(card.title) + '</b>' +
        '<span>' + esc(card.desc) + '</span></button>';
    }).join('') + '</div>';
  }

  function pickSource(id) { state.source = id; state.step = 2; render(); }

  /* ------------------------------ ② 收集 ------------------------------ */

  function renderCollect() {
    var body = $('#asBody');
    if (state.source === 'comfy') {
      body.innerHTML =
        '<div class="as-crosslink slim">只想接入工作流？<a href="/workflow-exchange?direction=import&amp;from=studio">去工作流互通</a>，' +
          '拖一次就同时进画布和 AI 应用库；这里发布的是带应用契约的进阶封装。</div>' +
        '<details class="as-help"><summary>❓ 怎么拿到 ComfyUI 的 API 格式工作流？</summary>' +
          '<ol><li>在 ComfyUI 里搭好工作流；</li>' +
          '<li>设置里开启「开发者模式 / Dev Mode」；</li>' +
          '<li>菜单里点「导出 (API)」得到一份 JSON——它的 inputs 是字段名明确的参数；</li>' +
          '<li>把这份 JSON 粘到下面，或直接把文件拖进来。</li></ol>' +
          '<p>UI 格式（带 nodes / links 的那种）也认，但参数按控件位置回退，建议优先 API 格式。</p></details>' +
        '<label class="ap-field"><span>工作流名称（发布后的应用名，可改）</span>' +
          '<input id="asName" type="text" maxlength="60" placeholder="比如：电商白底图"></label>' +
        '<label class="ap-field"><span>workflow JSON（建议用 ComfyUI 的「导出 API 格式」）</span>' +
          '<textarea id="asWorkflow" class="as-json" rows="10" ' +
          'placeholder=\'{"3": {"class_type": "KSampler", "inputs": {…}}}\'></textarea></label>' +
        '<div class="as-drop" id="asDrop">也可以把 .json 文件拖到这里，或 ' +
          '<label class="as-filelink">选择文件<input type="file" id="asFile" accept=".json,application/json" hidden></label>' +
          ' · <button class="as-filelink" type="button" data-act="as-sample">填入示例工作流（先试手感）</button></div>' +
        '<small class="ap-hint">解析只读不落盘；固定/隐藏的参数不会出现在画布表单里，导入后还可在参数设计器里细调。</small>';
      bindComfyCollect();
      return;
    }
    if (state.source === 'external') {
      body.innerHTML =
        '<label class="ap-field"><span>选择已登记的外部模型</span>' +
          '<select id="asModel"><option value="">读取中…</option></select></label>' +
        '<button class="btn ghost as-regext" type="button" data-act="as-regext">＋ 登记新的外部 API</button>' +
        '<small class="ap-hint">还没有模型？先登记一个（key 只写环境变量名），登记完回来选它封装成应用。</small>';
      fillModels();
      return;
    }
    renderPlugins();
  }

  function bindComfyCollect() {
    var file = $('#asFile');
    if (file) file.addEventListener('change', function () {
      var f = this.files && this.files[0];
      if (!f) return;
      var reader = new FileReader();
      reader.onload = function () { $('#asWorkflow').value = String(reader.result || ''); };
      reader.readAsText(f, 'utf-8');
      this.value = '';
    });
    var drop = $('#asDrop');
    if (drop) {
      ['dragover', 'dragenter'].forEach(function (name) {
        drop.addEventListener(name, function (ev) { ev.preventDefault(); drop.classList.add('over'); });
      });
      ['dragleave', 'drop'].forEach(function (name) {
        drop.addEventListener(name, function (ev) { ev.preventDefault(); drop.classList.remove('over'); });
      });
      drop.addEventListener('drop', function (ev) {
        var f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
        if (!f) return;
        var reader = new FileReader();
        reader.onload = function () { $('#asWorkflow').value = String(reader.result || ''); };
        reader.readAsText(f, 'utf-8');
      });
    }
  }

  async function fillModels() {
    var sel = $('#asModel');
    if (!sel) return;
    try {
      var d = await api('/api/external-models');
      var rows = (d.models || []).map(function (m) {
        return '<option value="' + esc(m.id) + '">' + esc((m.label || m.id) + ' · ' + m.id) + '</option>';
      }).join('');
      sel.innerHTML = rows || '<option value="">还没有登记的外部模型</option>';
    } catch (e) {
      sel.innerHTML = '<option value="">读取失败：' + esc(e.message) + '</option>';
    }
  }

  async function renderPlugins() {
    var body = $('#asBody');
    try {
      var d = await api('/api/gen/models');
      var rows = (d.models || []).filter(function (m) { return m.owner_appid; });
      var groups = {};
      rows.forEach(function (m) {
        (groups[m.owner_appid] = groups[m.owner_appid] || []).push(m);
      });
      var html = Object.keys(groups).sort().map(function (appid) {
        return '<div class="as-plug-group"><b>' + esc(appid) + '</b>' +
          groups[appid].map(function (m) {
            return '<div class="as-plug-row"><span>' + esc(m.label || m.id) + '</span>' +
              '<span class="as-tag">' + esc(m.id) + '</span></div>';
          }).join('') + '</div>';
      }).join('');
      body.innerHTML = (html ||
        '<div class="as-empty">还没有插件带来的 AI 应用。装一个插件包（如 ComfyUI 控制台）' +
        '并在插件界面里「导入工作流」，应用就会出现在画布模型菜单里。</div>') +
        '<div class="as-note">插件应用已直接进入画布「插件应用」分组，不需要在这里再发布。</div>';
    } catch (e) {
      body.innerHTML = '<div class="as-empty">读取失败：' + esc(e.message) + '</div>';
    }
  }

  /* ------------------------------ 解析 → ③ 设计 ------------------------------ */

  async function parseDraft() {
    if (state.busy) return;
    state.busy = true; paintFoot();
    try {
      var payload;
      if (state.source === 'comfy') {
        var raw = ($('#asWorkflow') ? $('#asWorkflow').value : '').trim();
        if (!raw) { toast('先贴一份工作流 JSON 或拖入 .json 文件', true); return; }
        var parsed;
        try { parsed = JSON.parse(raw); } catch (e) { toast('不是合法的 JSON：' + e.message, true); return; }
        state.workflow = parsed;
        payload = { source: 'comfy', workflow: parsed,
                    title: ($('#asName') ? $('#asName').value : '').trim() || '未命名应用',
                    name: ($('#asName') ? $('#asName').value : '').trim() };
      } else {
        state.modelId = $('#asModel') ? $('#asModel').value : '';
        if (!state.modelId) { toast('先选择一个外部模型', true); return; }
        payload = { source: 'external', model_id: state.modelId };
      }
      state.draft = await api('/api/apps/studio/preview', 'POST', payload);
      state.step = 3;
      render();
    } catch (e) { toast('解析失败：' + e.message, true); }
    finally { state.busy = false; paintFoot(); }
  }

  function renderDesign() {
    var d = state.draft;
    var body = $('#asBody');
    var isExternal = state.source === 'external';
    var kind = d.output_kind || 'image';
    var purposes = PURPOSES[kind] || [['', '通用']];
    var html = [];

    if (d.budget && d.budget.warn) {
      html.push('<div class="as-warn">' + esc(d.budget.warn) + '</div>');
    }
    (d.notes || []).forEach(function (note) {
      html.push('<div class="as-note">' + esc(note) + '</div>');
    });

    /* 参数区：外接 API 可编辑三态与类型；ComfyUI 只读展示（导入后进设计器细调） */
    var names = Object.keys(d.params || {});
    if (names.length) {
      html.push('<div class="as-sec"><b>' + (isExternal ? '可调参数（发布后画布按这份契约渲染控件）'
        : '自动反推的参数') + '</b>');
      if (isExternal) {
        html.push('<div class="as-params">' + names.map(function (name) {
          var p = d.params[name] || {};
          var type = String(p.type || 'text');
          var options = (p.options || []).join(', ');
          return '<div class="as-param" data-p="' + esc(name) + '">' +
            '<code>' + esc(name) + '</code>' +
            '<input data-f="label" value="' + esc(p.label || name) + '" title="显示名">' +
            '<select data-f="type">' + TYPE_OPTIONS.map(function (o) {
              return '<option value="' + o[0] + '"' + (type === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
            }).join('') + '</select>' +
            '<input data-f="default" value="' + esc(p.default === undefined ? '' : p.default) + '" placeholder="默认值">' +
            '<input data-f="options" value="' + esc(options) + '" placeholder="枚举项, 逗号分隔" ' +
              (type === 'select' ? '' : 'hidden') + '></div>';
        }).join('') + '</div>');
      } else {
        html.push('<div class="as-chips">' + names.map(function (name) {
          return '<span class="as-tag">' + esc(name) + '</span>';
        }).join('') + '</div>');
      }
      html.push('</div>');
    } else {
      html.push('<div class="as-note">这个来源没有声明可调参数，应用将按模板默认值运行。</div>');
    }

    if ((d.slots || []).length) {
      html.push('<div class="as-sec"><b>素材槽</b><div class="as-chips">' +
        d.slots.map(function (slot) {
          return '<span class="as-tag">' + esc(slot.name + ' · ' +
            (slot.mode === 'base64' ? 'base64' : 'URL')) + '</span>';
        }).join('') + '</div></div>');
    }

    if (d.body_preview) {
      html.push('<div class="as-sec"><b>将发送的请求体（干跑预览，未发真请求）</b>' +
        '<pre class="as-body-preview">' + esc(JSON.stringify(d.body_preview, null, 2)) + '</pre></div>');
    }
    if (d.response && (d.response.mode || d.response.urls)) {
      html.push('<div class="as-sec"><b>响应映射</b><div class="as-chips">' +
        '<span class="as-tag">mode: ' + esc(d.response.mode || 'sync') + '</span>' +
        (d.response.urls ? '<span class="as-tag">urls: ' + esc(d.response.urls) + '</span>' : '') +
        '</div></div>');
    }

    /* 门面字段 */
    var label = isExternal ? (d.label || state.modelId) : ($('#asName') ? $('#asName').value : '') || d.title || '';
    html.push('<div class="as-sec"><b>应用信息</b>' +
      '<label class="ap-field"><span>应用名称</span><input id="asLabel" value="' + esc(label) + '" maxlength="60"></label>' +
      '<label class="ap-field"><span>用途（画布按用途分组的依据）</span><select id="asPurpose">' +
        purposes.map(function (p) { return '<option value="' + p[0] + '">' + p[1] + '</option>'; }).join('') +
      '</select></label>' +
      '<label class="ap-field"><span>标签（逗号分隔）</span><input id="asTags" placeholder="文生图, 海报"></label>' +
      '<label class="ap-field"><span>说明（它解决什么问题）</span><textarea id="asDesc" rows="2" maxlength="300"></textarea></label>' +
      (state.source === 'comfy' ? '<label class="as-check"><input type="checkbox" id="asOverwrite">' +
        '<span>同名覆盖（重新导入时勾上）</span></label>' : '') +
      '</div>');
    body.innerHTML = html.join('');

    if (isExternal) bindParamEditor();
  }

  /* 参数编辑器：改类型时显隐枚举输入；值收集在 publish 时读 */
  function bindParamEditor() {
    var wrap = $('.as-params');
    if (!wrap) return;
    wrap.addEventListener('input', function (ev) {
      var row = ev.target.closest('.as-param');
      if (!row) return;
      if (ev.target.dataset.f === 'type') {
        var opt = row.querySelector('[data-f="options"]');
        if (opt) opt.hidden = ev.target.value !== 'select';
      }
    });
  }

  function collectParams() {
    var out = {};
    $$('.as-param').forEach(function (row) {
      var name = row.dataset.p;
      var get = function (f) {
        var el = row.querySelector('[data-f="' + f + '"]');
        return el ? el.value : '';
      };
      var type = get('type');
      var decl = { label: get('label').trim() || name, type: type };
      var def = get('default');
      if (def !== '') {
        if (type === 'number') { var n = Number(def); if (isFinite(n)) decl.default = n; }
        else if (type === 'switch') decl.default = def === 'true' || def === 'on' || def === '1';
        else decl.default = def;
      }
      if (type === 'select') {
        var options = get('options').split(/[,，]/).map(function (s) { return s.trim(); }).filter(Boolean);
        if (options.length) decl.options = options;
      }
      out[name] = decl;
    });
    return out;
  }

  /* ------------------------------ 发布 ------------------------------ */

  async function publish() {
    if (state.busy || !state.draft) return;
    state.busy = true; paintFoot();
    try {
      var label = ($('#asLabel') ? $('#asLabel').value : '').trim();
      var payload;
      if (state.source === 'comfy') {
        if (!state.workflow) { toast('工作流丢了，请回上一步重新解析', true); return; }
        payload = {
          source: 'comfy', workflow: state.workflow,
          title: label || '未命名应用', name: label || '未命名应用',
          tags: tagsOf(), description: descOf(), purpose: purposeOf(),
          overwrite: !!(($('#asOverwrite') || {}).checked)
        };
      } else {
        payload = {
          source: 'external', model_id: state.modelId,
          params: collectParams(), output_kind: state.draft.output_kind,
          purpose: purposeOf()
        };
        if (label) payload.app = { output_kind: state.draft.output_kind, label: label };
      }
      var res = await api('/api/apps/studio/publish', 'POST', payload);
      close();
      toast('已发布：' + (res.label || res.model_id));
      if (typeof window.__appsRefresh === 'function') {
        await window.__appsRefresh(res.model_id);
      } else {
        location.href = '/apps?focus=' + encodeURIComponent(res.model_id || '');
      }
    } catch (e) { toast('发布失败：' + e.message, true); }
    finally { state.busy = false; }
  }

  function tagsOf() {
    var el = $('#asTags');
    return el ? el.value.split(/[,，]/).map(function (s) { return s.trim(); }).filter(Boolean) : [];
  }
  function descOf() { var el = $('#asDesc'); return el ? el.value.trim() : ''; }
  function purposeOf() { var el = $('#asPurpose'); return el ? el.value : ''; }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount);
  } else {
    mount();
  }
})();
