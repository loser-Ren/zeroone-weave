/* 参数面板设计器。
 *
 * 页面只做三件事：把工作流的每个输入画成节点卡片、让每项在「开放/固定/不暴露」之间
 * 切换、实时渲染用户端看到的简化面板。规则全在服务端：这里提交 design，拿回契约。
 *
 * 不猜节点号、不反推契约：节点图、推荐处置、配额都来自 /api/workflow-exchange/panel。
 */
(function () {
  'use strict';

  var $ = function (sel) { return document.querySelector(sel); };
  var $$ = function (sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); };
  var ROLE_LABEL = { model: '模型', text: '文本', media: '素材', sample: '采样',
                     size: '尺寸', post: '后处理', output: '输出', other: '其他' };
  var CORE_VARS = ['prompt', 'negative_prompt', 'resolution', 'width', 'height',
                   'aspect_ratio', 'megapixels', 'seed', 'steps', 'cfg',
                   'duration_seconds', 'total_frames', 'input_image'];
  var CARD_LIMIT = 7;
  var ZOOM_MIN = 40, ZOOM_MAX = 250;

  var state = {
    sources: null, ref: null, cat: null,
    design: { fields: {}, order: [], groups: [] },
    tab: 'vars', focusNode: '', role: 'all', search: '',
    saved: null,
    pick: { q: '', kind: '', idx: 0, items: [] },  // 来源选择器：搜索词 / 类型 / 高亮项
    zoom: 100,                 // 节点图缩放百分比（40~250）
    expand: {},                // 临时展开字段的卡片：定位到 CARD_LIMIT 之后的字段时用
    hits: [], hitIdx: -1,      // 搜索命中（字段 id），Enter 依次跳过去
    drag: null, dragged: false // 拖拽平移
  };

  /* ------------------------------- 基础 ------------------------------- */

  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function fmt(value) {
    if (value === null || value === undefined || value === '') return '—';
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
  }

  function toast(msg, isErr) {
    var el = $('#toast');
    el.textContent = msg;
    el.classList.toggle('err', !!isErr);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.classList.remove('show'); }, isErr ? 5600 : 2400);
  }

  function humanize(message) {
    var text = String(message || '');
    if (text.indexOf('配额') >= 0) return text + '（把不太重要的项改成「固定」或「不暴露」腾位）';
    if (text.indexOf('自定义参数命名') >= 0) return '自定义参数名只能是 c_ 开头的英文小写：' + text;
    return text || '出了点问题，看一眼服务端日志。';
  }

  async function api(url, opt) {
    var res = await fetch(url, opt || {});
    var data = null;
    try { data = await res.json(); } catch (e) { /* 空响应 */ }
    if (!res.ok) {
      var detail = data && data.detail;
      throw new Error(typeof detail === 'string' ? detail :
                      (detail && detail.message) || ('请求失败（' + res.status + '）'));
    }
    return data || {};
  }

  function postJSON(url, body) {
    return api(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify(body) });
  }

  /* ------------------------------- 来源 ------------------------------- */

  function refOf(value) {
    var bits = String(value || '').split('|');
    if (bits[0] === 'model') return { kind: 'model', id: bits[1] || '' };
    if (bits[0] === 'workflow') return { kind: 'workflow', name: bits.slice(1).join('|') };
    if (bits[0] === 'canvas_node')
      return { kind: 'canvas_node', canvas_id: bits[1] || '', node_id: bits[2] || '' };
    return null;
  }

  function refValue(ref) {
    if (!ref) return '';
    if (ref.kind === 'model') return 'model|' + ref.id;
    if (ref.kind === 'workflow') return 'workflow|' + ref.name;
    return 'canvas_node|' + ref.canvas_id + '|' + ref.node_id;
  }

  async function loadSources() {
    var data = await api('/api/workflow-exchange/sources');
    state.sources = data;
    var html = '';
    function group(label, rows, make) {
      if (!rows || !rows.length) return;
      html += '<optgroup label="' + esc(label) + '">' + rows.map(function (row) {
        var item = make(row);
        return '<option value="' + esc(item.value) + '">' + esc(item.label) + '</option>';
      }).join('') + '</optgroup>';
    }
    group('模型目录', data.models || [], function (m) {
      return { value: 'model|' + m.id, label: m.label + ' · ' + m.id };
    });
    group('工作流文件', data.workflows || [], function (f) {
      return { value: 'workflow|' + f.name, label: f.title + ' · ' + f.name };
    });
    group('画布节点内嵌', data.canvas_nodes || [], function (n) {
      return { value: 'canvas_node|' + n.canvas_id + '|' + n.node_id,
               label: n.canvas_title + ' / ' + n.label };
    });
    $('#ppSource').innerHTML = html;
    var query = new URLSearchParams(location.search);
    var wanted = query.get('source') || '';
    if (wanted && $$('#ppSource option').some(function (o) { return o.value === wanted; }))
      $('#ppSource').value = wanted;
    else if (query.get('model') && $$('#ppSource option').some(function (o) {
      return o.value === 'model|' + query.get('model');
    })) $('#ppSource').value = 'model|' + query.get('model');
    buildPickItems();
    updatePickBtn();
  }

  /* --------------------- 来源选择器（可搜索 / 按类型筛） ---------------------
     模型目录会越来越长（内置模板 + 导入的 + 画布内嵌图），原生下拉只能滚动找 id。
     这里在同一个 select 上套一层弹层：搜索框过滤名称/id/标记，三个类型开关分组，
     ↑↓ / Enter / Esc 全程可用。select 仍然是唯一的值容器，URL 与 change 逻辑不变。 */

  var PICK_KIND_LABEL = { model: '模型', workflow: '工作流', canvas_node: '画布节点' };
  var MODEL_KIND_LABEL = { image: '图片', video: '视频', audio: '音频', upscale: '放大' };

  function modelKindLabel(kind) {
    var text = String(kind || '');
    return MODEL_KIND_LABEL[text] || MODEL_KIND_LABEL[text.split('-')[0]] || '';
  }

  function buildPickItems() {
    var sources = state.sources || {};
    var items = [];
    (sources.models || []).forEach(function (m) {
      var kindText = modelKindLabel(m.kind);
      items.push({
        value: 'model|' + m.id, kind: 'model',
        label: m.label || m.id, sub: m.id,
        meta: kindText ? '模型 · ' + kindText : '模型',
        search: ((m.label || '') + ' ' + m.id + ' ' + kindText + ' ' +
                 (m.note || '')).toLowerCase()
      });
    });
    (sources.workflows || []).forEach(function (f) {
      items.push({
        value: 'workflow|' + f.name, kind: 'workflow',
        label: f.title || f.name, sub: f.name, meta: '工作流',
        search: ((f.title || '') + ' ' + f.name).toLowerCase()
      });
    });
    (sources.canvas_nodes || []).forEach(function (n) {
      var label = (n.canvas_title || '') + ' / ' + (n.label || n.node_id);
      var kindText = MODEL_KIND_LABEL[n.output_kind] || '';
      items.push({
        value: 'canvas_node|' + n.canvas_id + '|' + n.node_id, kind: 'canvas_node',
        label: label, sub: String(n.canvas_id || '').slice(0, 8) + ' · ' + n.node_id,
        meta: kindText ? '画布节点 · ' + kindText : '画布节点',
        search: (label + ' ' + (n.node_id || '') + ' ' + (n.canvas_title || '')).toLowerCase()
      });
    });
    state.pick.items = items;
    return items;
  }

  function pickRows() {
    var q = String(state.pick.q || '').trim().toLowerCase();
    return state.pick.items.filter(function (item) {
      if (state.pick.kind && item.kind !== state.pick.kind) return false;
      return !q || item.search.indexOf(q) >= 0;
    });
  }

  function renderPickList() {
    var rows = pickRows();
    var current = $('#ppSource').value;
    if (state.pick.idx >= rows.length) state.pick.idx = Math.max(0, rows.length - 1);
    $('#ppPickCount').textContent = rows.length + ' 项';
    if (!rows.length) {
      $('#ppPickList').innerHTML =
        '<div class="pp-pick-empty">没有匹配的来源：换个关键词，或把类型切到「全部」。</div>';
      return;
    }
    var html = '';
    var lastKind = '';
    rows.forEach(function (item, index) {
      if (item.kind !== lastKind) {
        html += '<div class="pp-pick-group">' +
          esc(PICK_KIND_LABEL[item.kind] || item.kind) + '</div>';
        lastKind = item.kind;
      }
      html += '<button type="button" role="option" class="pp-pick-item' +
        (item.value === current ? ' current' : '') +
        (index === state.pick.idx ? ' active' : '') +
        '" data-value="' + esc(item.value) + '">' +
        '<b title="' + esc(item.label) + '">' + esc(item.label) + '</b>' +
        '<small title="' + esc(item.sub) + '">' + esc(item.sub) + '</small>' +
        '<em>' + esc(item.meta) + '</em></button>';
    });
    var list = $('#ppPickList');
    list.innerHTML = html;
    var active = list.querySelector('.pp-pick-item.active');
    if (active) active.scrollIntoView({ block: 'nearest' });
  }

  function updatePickBtn() {
    var value = $('#ppSource').value;
    var item = state.pick.items.filter(function (x) { return x.value === value; })[0];
    $('#ppPickLabel').textContent = item ? item.label : '选择来源';
    $('#ppPickKind').textContent = item ? item.meta : '';
    $('#ppPicker').classList.toggle('empty', !item);
    $('#ppPickBtn').title = item
      ? item.meta + '：' + item.sub : '选择要设计参数的工作流';
  }

  function openPicker() {
    state.pick.q = '';
    state.pick.kind = '';
    $('#ppPickSearch').value = '';
    $$('#ppPickKinds [data-kind]').forEach(function (btn) {
      btn.classList.toggle('on', !btn.dataset.kind);
    });
    var rows = pickRows();
    var current = rows.findIndex(function (item) { return item.value === $('#ppSource').value; });
    state.pick.idx = current >= 0 ? current : 0;
    $('#ppPickPop').hidden = false;
    $('#ppPickBtn').setAttribute('aria-expanded', 'true');
    renderPickList();
    setTimeout(function () { $('#ppPickSearch').focus(); }, 10);
  }

  function closePicker() {
    $('#ppPickPop').hidden = true;
    $('#ppPickBtn').setAttribute('aria-expanded', 'false');
  }

  function pickValue(value) {
    var sel = $('#ppSource');
    closePicker();
    if (sel.value === value) return;
    sel.value = value;
    updatePickBtn();
    loadPanel();
  }

  function bindPicker() {
    $('#ppPickBtn').addEventListener('click', function (ev) {
      ev.stopPropagation();
      if ($('#ppPickPop').hidden) openPicker(); else closePicker();
    });
    $('#ppPickPop').addEventListener('click', function (ev) {
      ev.stopPropagation();
      var chip = ev.target.closest('#ppPickKinds [data-kind]');
      if (chip) {
        state.pick.kind = chip.dataset.kind || '';
        state.pick.idx = 0;
        $$('#ppPickKinds [data-kind]').forEach(function (btn) {
          btn.classList.toggle('on', btn === chip);
        });
        renderPickList();
        return;
      }
      var item = ev.target.closest('.pp-pick-item');
      if (item) pickValue(item.dataset.value);
    });
    $('#ppPickSearch').addEventListener('input', function () {
      state.pick.q = this.value;
      state.pick.idx = 0;
      renderPickList();
    });
    $('#ppPickSearch').addEventListener('keydown', function (ev) {
      var rows = pickRows();
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (!rows.length) return;
        state.pick.idx = ev.key === 'ArrowDown'
          ? (state.pick.idx + 1) % rows.length
          : (state.pick.idx - 1 + rows.length) % rows.length;
        renderPickList();
      } else if (ev.key === 'Enter') {
        ev.preventDefault();
        if (rows[state.pick.idx]) pickValue(rows[state.pick.idx].value);
      } else if (ev.key === 'Escape') {
        ev.preventDefault();
        closePicker();
        $('#ppPickBtn').focus();
      }
    });
    document.addEventListener('click', function (ev) {
      if (!$('#ppPickPop').hidden && !$('#ppPicker').contains(ev.target)) closePicker();
    });
  }

  /* ------------------------------- 读取 ------------------------------- */

  async function loadPanel() {
    var ref = refOf($('#ppSource').value);
    if (!ref) return;
    state.ref = ref;
    state.focusNode = '';
    $('#ppStat').textContent = '读取中…';
    try {
      var cat = await postJSON('/api/workflow-exchange/panel', { ref: ref });
      state.cat = cat;
      // 换来源就是另一张图：缩放 / 展开 / 搜索命中都归零，别沿用上一张的视图
      state.zoom = 100; state.expand = {}; state.hits = []; state.hitIdx = -1;
      state.search = ''; $('#ppSearch').value = '';
      initDesign(cat);
      renderAll();
    } catch (e) {
      $('#ppStat').textContent = '读取失败';
      $('#ppNodes').innerHTML = '<div class="pp-empty">' + esc(humanize(e.message)) + '</div>';
      toast(humanize(e.message), true);
    }
  }

  function initDesign(cat) {
    var fields = {}, order = [], groups = {};
    (cat.fields || []).forEach(function (f) {
      if (f.wired) return;
      order.push(f.id);
      fields[f.id] = {
        mode: f.mode === 'wired' ? 'hidden' : (f.mode || 'hidden'),
        var: f.var || '',
        custom: !!f.custom || (f.mode === 'open' && !f.var),
        // derived = 尺寸族里的换算项（画幅 / 清晰度 / 宽 / 高）：仍在契约里，
        // 但不单独出控件，由「画面尺寸」那一个下拉统一写回。
        derived: !!f.derived,
        label: f.label || f.input,
        group: f.group || '',
        widget: f.widget || '',
        value: (f.raw_value !== null && f.raw_value !== undefined) ? f.raw_value : f.value,
        reason: f.mode === 'fixed' ? (f.reason || '') : '',
        hint: f.hint || ''
      };
      if (fields[f.id].mode === 'open') {
        var g = fields[f.id].group || 'other';
        groups[g] = (groups[g] || 0) + 1;
      }
    });
    // 已有 ui 段时按保存过的顺序排；没有就按后端的重要度顺序
    var uiOrder = ((cat.ui || {}).order) || [];
    if (uiOrder.length) {
      order.sort(function (a, b) {
        var ia = uiOrder.indexOf(a), ib = uiOrder.indexOf(b);
        return (ia < 0 ? 9999 : ia) - (ib < 0 ? 9999 : ib);
      });
    }
    state.design = {
      fields: fields, order: order,
      groups: ((cat.ui || {}).groups || []).slice()
    };
  }

  function fieldOf(id) {
    var list = (state.cat && state.cat.fields) || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  function ensure(id) {
    if (!state.design.fields[id]) {
      var f = fieldOf(id) || {};
      state.design.fields[id] = { mode: 'hidden', var: '', custom: false,
                                  label: f.label || f.input, group: '', widget: '',
                                  value: f.raw_value !== undefined ? f.raw_value : f.value,
                                  reason: '' };
    }
    return state.design.fields[id];
  }

  function stats() {
    var open = 0, fixed = 0, custom = 0, hidden = 0;
    state.design.order.forEach(function (id) {
      var d = state.design.fields[id];
      if (!d) return;
      if (d.mode === 'open') { open += 1; if (!d.var) custom += 1; }
      else if (d.mode === 'fixed') fixed += 1;
      else hidden += 1;
    });
    var s = (state.cat && state.cat.stats) || {};
    return { open: open, fixed: fixed, custom: custom, hidden: hidden,
             quota: s.custom_quota || 2, standardQuota: s.standard_quota || 24 };
  }

  /* ------------------------------- 节点图 ------------------------------- */

  function modeOf(id) {
    var d = state.design.fields[id];
    return (d && d.mode) || 'hidden';
  }

  function cardHtml(node) {
    var fields = ((state.cat.fields || []).filter(function (f) {
      return f.node === node.id && !f.wired;
    }));
    var expanded = !!state.expand[node.id];
    var shown = expanded ? fields : fields.slice(0, CARD_LIMIT);
    var rows = shown.map(function (f) {
      var d = state.design.fields[f.id] || {};
      var mode = modeOf(f.id);
      var label = (mode === 'open' && d.label) ? d.label : f.input;
      var custom = mode === 'open' && !d.var;
      return '<li class="pp-card-row" data-field="' + esc(f.id) + '" data-node="' + esc(node.id) +
        '" data-mode="' + esc(mode) + '" data-custom="' + (custom ? '1' : '0') + '">' +
        '<i class="dot ' + esc(mode) + '"></i>' +
        '<span class="pp-card-name">' + esc(label) + '</span>' +
        (custom ? '<i class="pp-cflag" title="自定义参数：不映射标准变量">C</i>' : '') +
        '<em class="pp-card-value">' + esc(fmt(f.value)) + '</em></li>';
    }).join('');
    var more = fields.length > shown.length
      ? '<button class="pp-card-more" type="button" data-more="' + esc(node.id) + '">' +
        (expanded ? '收起字段' : '还有 ' + (fields.length - shown.length) + ' 项 · 点开') + '</button>' : '';
    return '<article class="pp-node" data-node="' + esc(node.id) + '" data-role="' + esc(node.role) + '">' +
      '<header><b>' + esc(node.id) + '</b><span title="' + esc(node.class_type) + '">' +
      esc(node.class_type) + '</span><em>' + esc(ROLE_LABEL[node.role] || node.role) + '</em></header>' +
      '<ul>' + (rows || '<li class="pp-card-row"><span class="pp-card-name">没有可写字段</span></li>') + '</ul>' +
      more + '</article>';
  }

  function renderGraph() {
    var cat = state.cat;
    if (!cat) return;
    var nodes = (cat.nodes || []).filter(function (n) {
      return state.role === 'all' || n.role === state.role;
    });
    var byDepth = {};
    nodes.forEach(function (n) { (byDepth[n.depth] = byDepth[n.depth] || []).push(n); });
    var html = Object.keys(byDepth).sort(function (a, b) { return a - b; }).map(function (depth) {
      return '<div class="pp-col" data-depth="' + esc(depth) + '">' +
        byDepth[depth].map(cardHtml).join('') + '</div>';
    }).join('');
    var graph = $('#ppGraph');
    var keepX = graph.scrollLeft, keepY = graph.scrollTop;
    var box = $('#ppNodes');
    box.innerHTML = html || '';
    $('#ppGraphEmpty').hidden = !!html;

    // 列宽随内容走：先插进 DOM 量一遍，再累计 x（offset* 是布局尺寸，不受 scale 影响）
    var cursor = 16;
    $$('#ppNodes .pp-col').forEach(function (col) {
      col.style.left = cursor + 'px';
      cursor += col.offsetWidth + 56;
    });
    box.style.width = Math.max(cursor, 320) + 'px';
    box.style.height = Math.max.apply(null, [280].concat(
      $$('#ppNodes .pp-col').map(function (col) { return col.offsetHeight + 28; }))) + 'px';
    applyZoom(state.zoom);       // 重建 DOM 后把缩放与 sizer 一起还原
    graph.scrollLeft = keepX; graph.scrollTop = keepY;
    drawWires();
    // 字体/滚动条落位后再量一次，避免首帧量到的宽度比最终值小，线端点对不齐卡片
    requestAnimationFrame(drawWires);
    highlightFocus();
    syncSearchHits();
  }

  function drawWires() {
    var svg = $('#ppWires');
    var box = $('#ppNodes');
    var base = box.getBoundingClientRect();
    var s = state.zoom / 100;
    var w = box.offsetWidth, h = box.offsetHeight;
    // 主题里有全局 `svg{width:16px;height:16px}`，只写属性不生效，样式也得压过去。
    // 宽高同时写 style 与属性：style 赢过样式表，属性留作无 CSS 时的兜底。
    svg.style.width = w + 'px';
    svg.style.height = h + 'px';
    svg.setAttribute('width', w);
    svg.setAttribute('height', h);
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    var paths = [];
    var cards = {};
    $$('#ppNodes .pp-node').forEach(function (card) { cards[card.dataset.node] = card; });
    ((state.cat && state.cat.links) || []).forEach(function (link) {
      var from = cards[link.from], to = cards[link.to];
      if (!from || !to) return;
      var a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
      // getBoundingClientRect 拿到的是缩放后的屏幕坐标，svg 用的是布局坐标，
      // 所以这里必须除回 scale，否则一放大连线就跟卡片错开。
      var x1 = (a.right - base.left) / s, y1 = (a.top - base.top) / s + 22;
      var x2 = (b.left - base.left) / s, y2 = (b.top - base.top) / s + 22;
      var mid = Math.max(28, (x2 - x1) / 2);
      paths.push('<path d="M' + x1 + ' ' + y1 + ' C' + (x1 + mid) + ' ' + y1 + ',' +
                 (x2 - mid) + ' ' + y2 + ',' + x2 + ' ' + y2 + '"' +
                 ' data-from="' + esc(link.from) + '" data-to="' + esc(link.to) + '"/>');
    });
    svg.innerHTML = paths.join('');
  }

  function highlightFocus() {
    $$('#ppNodes .pp-node').forEach(function (card) {
      card.classList.toggle('on', card.dataset.node === state.focusNode);
    });
    $$('#ppWires path').forEach(function (path) {
      path.classList.toggle('on', !!state.focusNode &&
        (path.dataset.from === state.focusNode || path.dataset.to === state.focusNode));
    });
  }

  /* --------------------------- 缩放 / 定位 ---------------------------
     节点图是一块「画布」：滚轮缩放、按住拖拽平移、Enter 依搜索结果逐项跳。
     transform 不改变布局尺寸，所以 sizer 单独撑出缩放后的滚动范围。 */

  function scaleNow() { return state.zoom / 100; }

  function sizeSizer() {
    var box = $('#ppNodes'), sizer = $('#ppGraphSizer'), canvas = $('#ppGraphCanvas');
    if (!box || !sizer) return;
    var s = scaleNow();
    canvas.style.width = box.offsetWidth + 'px';
    canvas.style.height = box.offsetHeight + 'px';
    sizer.style.width = (box.offsetWidth * s) + 'px';
    sizer.style.height = (box.offsetHeight * s) + 'px';
  }

  function applyZoom(next, anchor) {
    var graph = $('#ppGraph'), canvas = $('#ppGraphCanvas');
    if (!graph || !canvas) return;
    var old = scaleNow();
    var value = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Math.round(next)));
    if (value === state.zoom && canvas.style.transform === 'scale(' + (value / 100) + ')') {
      sizeSizer(); return;
    }
    var rect = graph.getBoundingClientRect();
    // 缩放锚点：鼠标位置（滚轮）或视图中心（按钮）。锚点下的内容不跑掉。
    var px = anchor ? anchor.x - rect.left : rect.width / 2;
    var py = anchor ? anchor.y - rect.top : rect.height / 2;
    var wx = (graph.scrollLeft + px) / old, wy = (graph.scrollTop + py) / old;
    state.zoom = value;
    var s = scaleNow();
    canvas.style.transform = 'scale(' + s + ')';
    sizeSizer();
    graph.scrollLeft = Math.max(0, wx * s - px);
    graph.scrollTop = Math.max(0, wy * s - py);
    $('#ppZoomLabel').textContent = value + '%';
    $('#ppZoomIn').disabled = value >= ZOOM_MAX;
    $('#ppZoomOut').disabled = value <= ZOOM_MIN;
    requestAnimationFrame(drawWires);
  }

  function zoomFit() {
    var graph = $('#ppGraph'), box = $('#ppNodes');
    var w = (graph.clientWidth - 32) / Math.max(1, box.offsetWidth);
    var h = (graph.clientHeight - 32) / Math.max(1, box.offsetHeight);
    // 下限 55：图很宽时缩到 40% 字就看不清了，「适应」要收得下还要看得见
    var value = Math.max(55, Math.min(100, Math.floor(Math.min(w, h) * 100)));
    applyZoom(value);
    graph.scrollLeft = 0; graph.scrollTop = 0;
    toast('已收进窗口（' + value + '%）· 继续缩小用 −');
  }

  function graphRow(id) {
    var rows = $$('#ppNodes .pp-card-row[data-field]');
    for (var i = 0; i < rows.length; i++) if (rows[i].dataset.field === id) return rows[i];
    return null;
  }

  function flash(el, cls) {
    if (!el) return;
    el.classList.remove(cls);
    void el.offsetWidth;              // 重启动画，连续按 Enter 也能看见
    el.classList.add(cls);
    setTimeout(function () { el.classList.remove(cls); }, 1400);
  }

  function panIntoView(el) {
    var graph = $('#ppGraph'), a = el.getBoundingClientRect(), g = graph.getBoundingClientRect();
    graph.scrollLeft += (a.left + a.width / 2) - (g.left + g.width / 2);
    graph.scrollTop += (a.top + a.height / 2) - (g.top + g.height / 2);
  }

  /* 右栏字段 → 左边节点图；图上字段 → 右栏行（在 bindGraph 里）。
     折叠超过 CARD_LIMIT 的卡片、角色筛选、节点聚焦都会挡住目标，先拆掉再定位。 */
  function locateField(id) {
    var f = fieldOf(id);
    if (!f) return;
    if (state.role !== 'all' && (state.cat.nodes || []).some(function (n) {
      return n.id === f.node && n.role !== state.role;
    })) { state.role = 'all'; renderRoleChips(); renderGraph(); }
    if (state.focusNode && state.focusNode !== f.node) focusNode(f.node);
    var all = (state.cat.fields || []).filter(function (x) { return x.node === f.node && !x.wired; });
    if (!state.expand[f.node] && all.length > CARD_LIMIT) {
      state.expand[f.node] = true; renderGraph();
    }
    if (state.tab !== 'vars') setTab('vars');
    if (state.zoom < 70) applyZoom(80);
    var row = graphRow(id);
    if (row) {
      panIntoView(row);
      flash(row, 'flash');
      flash(row.closest('.pp-node'), 'flash');
    }
    var listRow = $('#ppList .pp-row[data-id="' + id.replace(/"/g, '\\"') + '"]');
    if (listRow) {
      listRow.scrollIntoView({ block: 'center', behavior: 'smooth' });
      flash(listRow, 'flash');
    }
  }

  function fieldHay(f) {
    var d = state.design.fields[f.id] || {};
    return (f.id + ' ' + f.node + ' ' + f.input + ' ' + (d.label || '') + ' ' +
            (f.label || '') + ' ' + (d.var || '')).toLowerCase();
  }

  function fieldMatches(f, keyword) {
    return !keyword || fieldHay(f).indexOf(keyword) >= 0;
  }

  function syncSearchHits() {
    var keyword = state.search.trim().toLowerCase();
    var cardHits = {}, onGraph = {};
    $$('#ppNodes .pp-card-row[data-field]').forEach(function (row) {
      var f = fieldOf(row.dataset.field);
      onGraph[row.dataset.field] = true;
      var hit = !!keyword && !!f && fieldMatches(f, keyword);
      row.classList.toggle('hit', hit);
      if (hit) cardHits[row.dataset.node] = true;
      else row.classList.remove('flash');
    });
    $$('#ppNodes .pp-node').forEach(function (card) {
      card.classList.toggle('has-hit', !!cardHits[card.dataset.node]);
    });
    // 可定位列表 = 右栏可见 ∩ 图上已渲染；折叠项先点开，再进列表
    state.hits = visibleFields().map(function (f) { return f.id; })
      .filter(function (id) { return !!onGraph[id]; });
    if (state.hitIdx >= state.hits.length) state.hitIdx = -1;
    var note = $('#ppGraphMatch');
    if (note) note.textContent = keyword
      ? (state.hits.length ? '匹配 ' + state.hits.length + ' 项 · Enter 依次定位' : '没有匹配字段')
      : '滚轮缩放 · 拖拽平移 · Enter 定位';
  }

  function renderRoleChips() {
    var roles = { all: 0 };
    (state.cat.nodes || []).forEach(function (n) {
      roles[n.role] = (roles[n.role] || 0) + 1;
    });
    var html = Object.keys(roles).filter(function (role) {
      return role === 'all' || roles[role];
    }).map(function (role) {
      var label = role === 'all' ? '全部' : (ROLE_LABEL[role] || role);
      return '<button class="pp-chip' + (state.role === role ? ' on' : '') +
        '" data-role="' + esc(role) + '">' + esc(label) +
        '<em>' + (role === 'all' ? state.cat.nodes.length : roles[role]) + '</em></button>';
    }).join('');
    $('#ppRoleFilter').innerHTML = html;
  }

  /* ------------------------------- 变量表 ------------------------------- */

  function visibleFields() {
    var keyword = state.search.trim().toLowerCase();
    return (state.cat.fields || []).filter(function (f) {
      if (f.wired) return false;
      if (state.focusNode && f.node !== state.focusNode) return false;
      if (keyword && !fieldMatches(f, keyword)) return false;
      return true;
    });
  }

  function varOptions(current) {
    var vars = (state.cat.standard_vars || []).slice();
    vars.sort(function (a, b) {
      return (b.allowed ? 1 : 0) - (a.allowed ? 1 : 0);
    });
    return '<option value="">自定义参数（不映射标准变量）</option>' + vars.map(function (v) {
      return '<option value="' + esc(v.id) + '"' + (v.id === current ? ' selected' : '') +
        '>' + esc(v.label + ' · ' + v.id + (v.allowed ? '' : '（不在开放面）')) + '</option>';
    }).join('');
  }

  function groupOptions(current) {
    return (state.cat.groups || []).map(function (g) {
      return '<option value="' + esc(g.id) + '"' + (g.id === current ? ' selected' : '') +
        '>' + esc(g.label) + '</option>';
    }).join('');
  }

  function rowHtml(f) {
    var d = state.design.fields[f.id] || {};
    var mode = d.mode || 'hidden';
    var seg = ['open', 'fixed', 'hidden'].map(function (m) {
      return '<button data-mode="' + m + '" class="' + (mode === m ? 'on' : '') + '">' +
        (m === 'open' ? '开放' : m === 'fixed' ? '固定' : '不暴露') + '</button>';
    }).join('');
    var body = '';
    if (mode === 'open') {
      var isCustom = !!d.custom || !d.var;
      body += '<div class="pp-field"><label>映射</label><select data-k="var">' +
        varOptions(d.var) + '</select></div>';
      body += '<div class="pp-field"><label>显示名</label>' +
        '<input data-k="label" value="' + esc(d.label || f.label || f.input) + '" maxlength="40"></div>';
      body += '<div class="pp-field"><label>分组</label><select data-k="group">' +
        groupOptions(d.group || f.group || 'other') + '</select></div>';
      if (isCustom) {
        body += '<div class="pp-field pp-field-num"><label>范围</label>' +
          '<input data-k="min" type="number" step="any" placeholder="min" value="' +
          esc(d.min != null ? d.min : '') + '">' +
          '<input data-k="max" type="number" step="any" placeholder="max" value="' +
          esc(d.max != null ? d.max : '') + '">' +
          '<input data-k="step" type="number" step="any" placeholder="step" value="' +
          esc(d.step != null ? d.step : '') + '"></div>';
      }
    } else if (mode === 'fixed') {
      body += '<div class="pp-field"><label>固定值</label>' +
        '<input data-k="value" value="' + esc(fmt(d.value === '—' ? f.value : d.value)) + '"></div>' +
        '<div class="pp-field"><label>原因</label>' +
        '<input data-k="reason" value="' + esc(d.reason || '') +
        '" placeholder="为什么不让改（会写进契约 locked.reason）"></div>';
    } else {
      body += '<div class="pp-field pp-note-inline">保持模板原值，不进契约、不写回；' +
        '用户和脚本都碰不到它。</div>';
    }
    var note = [];
    if (f.reason && mode !== 'open') note.push(esc(f.reason));
    if (f.hint && mode === 'open') note.push(esc(f.hint));
    if (mode === 'open' && f.suggest && f.suggest !== 'open')
      note.push('建议：' + (f.suggest === 'fixed' ? '固定' : '不暴露'));
    return '<article class="pp-row" data-id="' + esc(f.id) + '" data-mode="' + esc(mode) + '">' +
      '<div class="pp-row-head"><i class="dot ' + esc(mode) + '"></i>' +
      '<b>' + esc((mode === 'open' && d.label) ? d.label : (f.label || f.input)) + '</b>' +
      '<code>' + esc(f.id) + '</code><em class="pp-type">' + esc(f.raw_type) + '</em>' +
      '<button class="pp-locate-btn" type="button" data-locate="' + esc(f.id) +
      '" title="在节点图中定位（节点 ' + esc(f.node) + '）" aria-label="在节点图中定位">⌖</button>' +
      '<div class="spacer"></div><div class="pp-seg">' + seg + '</div></div>' +
      '<div class="pp-row-body">' + body + '</div>' +
      (note.length ? '<div class="pp-row-note">' + note.join(' · ') + '</div>' : '') +
      '</article>';
  }

  function renderList() {
    var rows = visibleFields();
    $('#ppList').innerHTML = rows.length ? rows.map(rowHtml).join('') :
      '<div class="pp-empty">没有匹配的变量。清掉搜索或点节点卡片取消筛选。</div>';
    $('#ppVarCount').textContent = state.design.order.length;
    var s = stats();
    $('#ppFixedCount').textContent = s.fixed;
    $('#ppQuota').innerHTML =
      '<span class="pp-quota-item"><b>' + s.open + '</b> 个开放</span>' +
      '<span class="pp-quota-item' + (s.custom > s.quota ? ' over' : '') + '">自定义 <b>' +
      s.custom + '/' + s.quota + '</b></span>' +
      '<span class="pp-quota-item">标准槽位上限 ' + s.standardQuota + '</span>' +
      '<span class="pp-quota-item muted">固定 <b>' + s.fixed + '</b> · 不暴露 <b>' +
      s.hidden + '</b></span>';
    var sideOpenBadge = $('#sideOpenCount');
    if (sideOpenBadge) sideOpenBadge.textContent = s.open;
    $('#ppStat').textContent = (state.cat.nodes || []).length + ' 个节点 · ' +
      (state.cat.stats || {}).total + ' 个可写字段' +
      (state.cat.writable ? '' : ' · 内嵌图（只能带走契约）');
    $('#ppGraphNote').textContent = state.focusNode
      ? '只看节点 ' + state.focusNode + '（再点一次卡片取消）'
      : '点节点卡片，右侧只留这个节点的变量';
    syncSearchHits();
  }

  function renderFixed() {
    var html = state.design.order.filter(function (id) {
      return (state.design.fields[id] || {}).mode === 'fixed';
    }).map(function (id) {
      var d = state.design.fields[id], f = fieldOf(id) || {};
      return '<div class="pp-fixed-row"><i class="dot fixed"></i>' +
        '<b>' + esc(d.label || f.label || (f.input || id)) + '</b>' +
        '<code>' + esc(id) + '</code><em>' + esc(fmt(d.value)) + '</em>' +
        '<span>' + esc(d.reason || '固定') + '</span></div>';
    }).join('');
    $('#ppFixedList').innerHTML = html ||
      '<div class="pp-empty">还没有固定项。把模型、采样器这类设置改成「固定」，它们就不会被误改。</div>';
  }

  /* ------------------------------- 简化面板预览 ------------------------------- */

  function previewGroups() {
    var groups = {}, order = [];
    state.design.order.forEach(function (id) {
      var d = state.design.fields[id];
      if (!d || d.mode !== 'open') return;
      if (d.derived) return;                   // 换算项不单独出控件
      var gid = d.group || (fieldOf(id) || {}).group || 'other';
      if (!groups[gid]) { groups[gid] = []; order.push(gid); }
      groups[gid].push(id);
    });
    var known = (state.cat.groups || []).map(function (g) { return g.id; });
    order.sort(function (a, b) {
      var ia = known.indexOf(a), ib = known.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    function label(gid) {
      var hit = (state.cat.groups || []).filter(function (g) { return g.id === gid; })[0];
      return hit ? hit.label : gid;
    }
    return order.map(function (gid) {
      return { id: gid, label: label(gid), ids: groups[gid] };
    });
  }

  function previewControl(id) {
    var d = state.design.fields[id], f = fieldOf(id) || {};
    var options = f.options || [];
    var placeholder = '按模板默认（' + fmt(f.value) + '）';
    var widget = d.widget || f.widget || f.raw_type;
    if (options.length || widget === 'select') {
      return '<select disabled><option value="">' + esc(placeholder) + '</option>' +
        options.map(function (o) {
          var value = (o && typeof o === 'object') ? o.value : o;
          var label = (o && typeof o === 'object') ? (o.label || o.value) : o;
          return '<option>' + esc(label) + '</option>';
        }).join('') + '</select>';
    }
    if (widget === 'switch')
      return '<select disabled><option>按模板默认</option><option>开</option><option>关</option></select>';
    if (widget === 'number' || f.raw_type === 'number')
      return '<input type="number" disabled placeholder="' + esc(placeholder) + '">';
    if (widget === 'textarea')
      return '<textarea disabled placeholder="' + esc(placeholder) + '"></textarea>';
    return '<input disabled placeholder="' + esc(placeholder) + '">';
  }

  /* 尺寸族收成一个控件：比例 + 档位，宽高/画幅/清晰度由它换算后一起写回。 */
  function virtualControls() {
    var hasDerived = state.design.order.some(function (id) {
      var d = state.design.fields[id];
      return d && d.derived && d.mode === 'open';
    });
    return ((state.cat && state.cat.virtual) || []).filter(function (ctl) {
      // 尺寸控件要有派生项才显示；输出路数由工作流结构决定，与派生项无关
      return ctl.name === 'output_route' || hasDerived;
    });
  }

  function groupLabel(gid) {
    var hit = (state.cat.groups || []).filter(function (g) { return g.id === gid; })[0];
    return hit ? hit.label : gid;
  }

  function virtualRow(ctl) {
    var options = (ctl.options || []).map(function (o) {
      return '<option>' + esc(o.label || o.value) + '</option>';
    }).join('');
    return '<div class="pv-row pv-row-auto"><label>' + esc(ctl.label || ctl.name) +
      '<i title="' + esc(ctl.hint || '') + '">?</i></label>' +
      '<select disabled><option value="">' + esc(ctl.placeholder || '默认') +
      '</option>' + options + '</select>' +
      (ctl.name === 'resolution' ? '<em class="pv-auto">自动换算</em>' : '') + '</div>';
  }

  /* 对外标准面的对照表：工作流是「实现」，这里是「目标」，对不上的直接说明白。 */
  function standardCard() {
    var std = state.cat && state.cat.standard;
    if (!std || !(std.rows || []).length) return '';
    var c = std.counts || {};
    var chips = { direct: '直连', convert: '换算', missing: '没有' };
    return '<div class="pp-std">' +
      '<div class="pp-std-head"><strong>对外标准面</strong>' +
      '<small>' + esc(std.kind_label || '') + ' · 直连 ' + (c.direct || 0) +
      ' · 换算 ' + (c.convert || 0) + ' · 这条工作流没有 ' + (c.missing || 0) + '</small>' +
      '<button type="button" class="pp-std-apply" id="ppStdApply">按标准一键转换</button></div>' +
      (std.rows || []).map(function (row) {
        return '<div class="pp-std-row" data-status="' + esc(row.status) + '">' +
          '<span class="pp-std-name">' + esc(row.label || row.id) + '</span>' +
          '<span class="pp-std-chip">' + esc(chips[row.status] || row.status_label) + '</span>' +
          '<span class="pp-std-hint">' + esc(row.hint || '') + '</span></div>';
      }).join('') +
      '<div class="pp-std-foot">标准面是目标，工作流是实现：形状不同的换算过去，' +
      '工作流里没有的不造假参数；转换只改设计稿，点「保存」才落盘。</div></div>';
  }

  function renderPreview() {
    var groups = previewGroups();
    var s = stats();
    var card = standardCard();
    var head = '<div class="pp-preview-head"><strong>' +
      esc((state.cat && state.cat.title) || '模型') + '</strong>' +
      '<small>' + s.open + ' 个可调参数 · ' + s.fixed + ' 项已固定</small></div>';
    if (!groups.length) {
      $('#ppPreview').innerHTML = card + head +
        '<div class="pp-empty">还没有开放任何变量。用户打开应用页会看到「无可调参数」。</div>';
      return;
    }
    var ctls = virtualControls();
    var injected = {};
    var body = groups.map(function (group) {
      var rows = group.ids.map(function (id) {
        var d = state.design.fields[id], f = fieldOf(id) || {};
        var hint = d.hint || f.hint;
        return '<div class="pv-row"><label>' + esc(d.label || f.label || f.input) +
          (hint ? '<i title="' + esc(hint) + '">?</i>' : '') + '</label>' +
          previewControl(id) + '</div>';
      });
      ctls.forEach(function (ctl, index) {
        if (injected[index]) return;
        if (group.id === ctl.group || (ctl.name === 'resolution' &&
            (group.id === 'size' || group.label === '尺寸'))) {
          rows.unshift(virtualRow(ctl));
          injected[index] = true;
        }
      });
      return '<section class="pv-group"><h4>' + esc(group.label) + '</h4>' +
        rows.join('') + '</section>';
    }).join('');
    ctls.forEach(function (ctl, index) {
      if (injected[index]) return;
      body += '<section class="pv-group"><h4>' + esc(groupLabel(ctl.group)) + '</h4>' +
        virtualRow(ctl) + '</section>';
      injected[index] = true;
    });
    $('#ppPreview').innerHTML = card + head + body +
      '<div class="pv-foot">固定项不会出现在这里，但每次生成都会按固定值写回。</div>';
  }

  async function applyStandard() {
    var btn = $('#ppStdApply');
    if (btn) { btn.disabled = true; btn.textContent = '转换中…'; }
    try {
      var out = await postJSON('/api/workflow-exchange/panel/standard',
        { ref: state.ref, contract: (state.cat && state.cat.contract) || null });
      var cat = await postJSON('/api/workflow-exchange/panel',
        { ref: state.ref, contract: out.contract });
      state.cat = cat;
      initDesign(cat);
      renderAll();
      toast('已按对外标准面转换（还没落盘）：' + ((out.notes || [])[0] || ''));
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = '按标准一键转换'; }
      toast(humanize(e.message), true);
    }
  }

  /* ------------------------------- 渲染入口 ------------------------------- */

  function renderAll() {
    renderRoleChips();
    renderList();
    renderFixed();
    renderPreview();
    renderGraph();
    syncScrollHints();
    // 字体 / 滚动条落位后再算一次，避免首帧量到的高度偏小
    requestAnimationFrame(syncScrollHints);
  }

  /* 两栏都是固定视口 + 内部滚动；深色底上滚动条不够显眼，
     用底部渐隐补一条「下面还有」的信号，滚到底自动收掉。
     右栏三个页签共用一条提示，隐藏页签的子元素 clientHeight 为 0，会自动跳过。 */
  function syncScrollHints() {
    [['#ppGraph', '#ppGraphFade'], ['#ppList', '#ppSideFade'],
     ['#ppFixedList', '#ppSideFade'], ['#ppPreview', '#ppSideFade']].forEach(function (pair) {
      var el = $(pair[0]), fade = $(pair[1]);
      if (!el || !fade || !el.clientHeight) return;
      fade.classList.toggle('more', el.scrollHeight - el.clientHeight - el.scrollTop > 4);
    });
  }

  /* 右栏一动，图上的圆点 / 显示名 / 自定义标记跟着动——两边不能各说各话。 */
  function refreshDots() {
    $$('#ppNodes .pp-card-row[data-field]').forEach(function (row) {
      var id = row.dataset.field, d = state.design.fields[id] || {}, f = fieldOf(id) || {};
      var mode = modeOf(id), custom = mode === 'open' && !d.var;
      row.dataset.mode = mode;
      row.dataset.custom = custom ? '1' : '0';
      var dot = row.querySelector('.dot');
      if (dot) dot.className = 'dot ' + mode;
      var name = row.querySelector('.pp-card-name');
      if (name) name.textContent = (mode === 'open' && d.label) ? d.label : (f.input || id);
      var flag = row.querySelector('.pp-cflag');
      if (custom && !flag) {
        flag = document.createElement('i');
        flag.className = 'pp-cflag';
        flag.title = '自定义参数：不映射标准变量';
        flag.textContent = 'C';
        if (name) name.insertAdjacentElement('afterend', flag);
      } else if (!custom && flag) {
        flag.remove();
      }
    });
    syncSearchHits();
  }

  function afterDesignChange() {
    renderList();
    renderFixed();
    renderPreview();
    refreshDots();
    syncScrollHints();
  }

  /* ------------------------------- 交互 ------------------------------- */

  function setTab(tab) {
    state.tab = tab;
    $$('#ppTabs button').forEach(function (btn) {
      btn.classList.toggle('on', btn.dataset.tab === tab);
    });
    $('#paneVars').hidden = tab !== 'vars';
    $('#paneFixed').hidden = tab !== 'fixed';
    $('#panePreview').hidden = tab !== 'preview';
    if (tab === 'preview') renderPreview();
    syncScrollHints();
  }

  function focusNode(nodeId) {
    state.focusNode = state.focusNode === nodeId ? '' : nodeId;
    highlightFocus();
    renderList();
    $('#ppGraphNote').textContent = state.focusNode
      ? '只看节点 ' + state.focusNode + '（再点一次卡片取消）'
      : '点节点卡片，右侧只留这个节点的变量';
  }

  function applyMode(id, mode) {
    var d = ensure(id), f = fieldOf(id) || {};
    d.mode = mode;
    if (mode === 'open') {
      if (!d.var && !d.custom) { d.var = f.suggest_var || ''; d.custom = !d.var; }
      if (!d.label) d.label = f.label || f.input;
      if (!d.group) d.group = f.group || 'other';
    }
    if (mode === 'fixed') {
      if (d.value === undefined || d.value === null || d.value === '—')
        d.value = f.raw_value !== undefined ? f.raw_value : f.value;
      // 不要拿 f.reason 当默认值：那是分类内核给的「为什么建议这样」，
      // 混进 locked.reason 会让人以为库里存的就是这条（例如「可映射到标准变量 steps」）。
      if (!d.reason) d.reason = '设计器固定';
    }
  }

  function bindList() {
    var list = $('#ppList');
    list.addEventListener('click', function (ev) {
      var hit = ev.target.closest('[data-locate]');
      if (hit) { ev.preventDefault(); locateField(hit.dataset.locate); return; }
      var row = ev.target.closest('.pp-row');
      if (!row) return;
      var btn = ev.target.closest('.pp-seg button');
      if (!btn) return;
      applyMode(row.dataset.id, btn.dataset.mode);
      afterDesignChange();
      var g = graphRow(row.dataset.id);
      if (g) flash(g, 'flash');
    });
    list.addEventListener('change', function (ev) {
      var row = ev.target.closest('.pp-row');
      if (!row) return;
      var key = ev.target.dataset.k;
      if (!key) return;
      var d = ensure(row.dataset.id);
      if (key === 'var') {
        d.var = ev.target.value;
        d.custom = !ev.target.value;
        var hit = (state.cat.standard_vars || []).filter(function (v) {
          return v.id === d.var;
        })[0];
        if (hit && (!d.label || d.label === (fieldOf(row.dataset.id) || {}).input)) d.label = hit.label;
      } else {
        d[key] = ev.target.value;
      }
      afterDesignChange();
    });
    list.addEventListener('input', function (ev) {
      var row = ev.target.closest('.pp-row');
      if (!row) return;
      var key = ev.target.dataset.k;
      if (!key) return;
      var d = ensure(row.dataset.id);
      if (key === 'value' || key === 'min' || key === 'max' || key === 'step') {
        var num = Number(ev.target.value);
        d[key] = ev.target.value === '' ? '' : (isNaN(num) ? ev.target.value : num);
      } else {
        d[key] = ev.target.value;
      }
      renderPreview();
      // 显示名 / 映射一改，节点图上的标签和 C 标记也要跟着变
      refreshDots();
    });
  }

  function bindGraph() {
    var graph = $('#ppGraph');
    graph.addEventListener('click', function (ev) {
      // 拖拽平移结束时浏览器还会补一个 click，别把它当成「点节点」
      if (Date.now() - (state.dragEnd || 0) < 120) { ev.preventDefault(); return; }
      var more = ev.target.closest('[data-more]');
      if (more) {
        var nid = more.dataset.more;
        if (state.expand[nid]) delete state.expand[nid]; else state.expand[nid] = true;
        renderGraph();
        return;
      }
      var fieldRow = ev.target.closest('.pp-card-row[data-field]');
      if (fieldRow) {
        var id = fieldRow.dataset.field;
        var nodeId = fieldRow.closest('.pp-node').dataset.node;
        if (state.focusNode !== nodeId) focusNode(nodeId);
        setTab('vars');
        flash(fieldRow, 'flash');
        var target = $('#ppList .pp-row[data-id="' + id.replace(/"/g, '\\"') + '"]');
        if (target) {
          target.scrollIntoView({ block: 'center', behavior: 'smooth' });
          flash(target, 'flash');
        }
        return;
      }
      var card = ev.target.closest('.pp-node');
      if (card) focusNode(card.dataset.node);
    });

    graph.addEventListener('wheel', function (ev) {
      ev.preventDefault();
      applyZoom(state.zoom + (ev.deltaY < 0 ? 12 : -12), { x: ev.clientX, y: ev.clientY });
    }, { passive: false });

    graph.addEventListener('pointerdown', function (ev) {
      if (ev.button !== 0 || ev.target.closest('button, input, select')) return;
      state.drag = { x: ev.clientX, y: ev.clientY,
                     sl: graph.scrollLeft, st: graph.scrollTop };
      state.dragged = false;
      try { graph.setPointerCapture(ev.pointerId); } catch (e) { /* 老浏览器不拦 */ }
    });
    graph.addEventListener('pointermove', function (ev) {
      if (!state.drag) return;
      var dx = ev.clientX - state.drag.x, dy = ev.clientY - state.drag.y;
      if (!state.dragged && Math.abs(dx) + Math.abs(dy) < 4) return;
      state.dragged = true;
      graph.classList.add('drag');
      graph.scrollLeft = state.drag.sl - dx;
      graph.scrollTop = state.drag.st - dy;
    });
    function endDrag() {
      if (!state.drag) return;
      if (state.dragged) state.dragEnd = Date.now();
      state.drag = null;
      graph.classList.remove('drag');
    }
    graph.addEventListener('pointerup', endDrag);
    graph.addEventListener('pointercancel', endDrag);

    $('#ppZoomIn').addEventListener('click', function () { applyZoom(state.zoom + 20); });
    $('#ppZoomOut').addEventListener('click', function () { applyZoom(state.zoom - 20); });
    $('#ppZoomLabel').addEventListener('click', function () { applyZoom(100); });
    $('#ppZoomFit').addEventListener('click', zoomFit);
    $('#ppLocateBtn').addEventListener('click', function () {
      $('#ppSearch').focus(); $('#ppSearch').select();
    });

    $('#ppRoleFilter').addEventListener('click', function (ev) {
      var btn = ev.target.closest('button[data-role]');
      if (!btn) return;
      state.role = btn.dataset.role;
      renderRoleChips();
      renderGraph();
    });
  }

  function bulk(action) {
    state.design.order.forEach(function (id) {
      var f = fieldOf(id), d = ensure(id);
      if (!f) return;
      if (action === 'suggest') {
        d.mode = f.suggest || 'hidden';
        d.var = f.suggest_var || '';
        d.custom = !!f.custom || (d.mode === 'open' && !d.var);
        d.label = f.label || f.input;
        d.group = f.group || '';
        d.reason = f.mode === 'fixed' ? (f.reason || '') : '';
      } else if (action === 'hide') {
        d.mode = 'hidden';
      } else if (action === 'core') {
        var isCore = (d.var && CORE_VARS.indexOf(d.var) >= 0);
        d.mode = isCore ? 'open' : (d.mode === 'fixed' ? 'fixed' : 'hidden');
        d.custom = false;
      }
    });
    afterDesignChange();
    renderGraph();
    toast(action === 'core' ? '已只保留入口参数，其余不暴露' :
          action === 'hide' ? '已全部不暴露（等于恢复模板原样）' : '已按建议重置');
  }

  async function save() {
    var btn = $('#ppSave');
    btn.disabled = true;
    btn.textContent = '编译中…';
    try {
      var out = await postJSON('/api/workflow-exchange/panel/save',
                               { ref: state.ref, design: state.design });
      state.saved = out;
      state.cat.stats.available_after = out.stats;
      renderResult(out);
      toast(out.saved ? '已保存到契约' : '契约已生成，可下载后随导入带上');
      await loadPanelQuiet();
    } catch (e) {
      toast(humanize(e.message), true);
    } finally {
      btn.disabled = false;
      btn.textContent = '保存到契约';
    }
  }

  async function loadPanelQuiet() {
    // 保存后重读一次：让「已固定 / 开放」以服务端编译结果为准（含降级说明）
    try {
      var cat = await postJSON('/api/workflow-exchange/panel', { ref: state.ref });
      var keepTab = state.tab, keepFocus = state.focusNode;
      state.cat = cat;
      initDesign(cat);
      state.tab = keepTab;
      state.focusNode = keepFocus && (cat.nodes || []).some(function (n) {
        return n.id === keepFocus;
      }) ? keepFocus : '';
      renderAll();
      setTab(keepTab);
    } catch (e) { /* 重读失败不影响已显示的保存结果 */ }
  }

  function renderResult(out) {
    $('#ppResult').hidden = false;
    $('#ppResultTitle').textContent = out.saved ? '已保存' : '契约已生成';
    var text = out.saved
      ? '写入 ' + out.path + '：开放 ' + out.stats.open + ' 项、固定 ' + out.stats.fixed +
        ' 项。应用页与画布下次读取就按这份面板渲染。'
      : '这份来源没有可写的工作流文件：下载契约后，在「工作流互通 → 导入」里随文件一起上传。';
    if ((out.warnings || []).length) text += ' 注意：' + out.warnings.join('；');
    $('#ppResultText').textContent = text;
    var model = state.ref && state.ref.kind === 'model' ? state.ref.id : '';
    $('#ppOpenApp').hidden = !model;
    if (model) $('#ppOpenApp').href = '/model-app?id=' + encodeURIComponent(model);
    $('#ppDownload').hidden = !out.contract_json;
  }

  function download(filename, text) {
    if (window.TingyinSave) { window.TingyinSave.text(text, filename); return; }
    var blob = new Blob([text], { type: 'application/json;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function bindEvents() {
    $('#ppTabs').addEventListener('click', function (ev) {
      var btn = ev.target.closest('button[data-tab]');
      if (btn) setTab(btn.dataset.tab);
    });
    $('#ppSource').addEventListener('change', function () {
      updatePickBtn();
      loadPanel();
    });
    bindPicker();
    $('#ppReload').addEventListener('click', loadPanel);
    $('#ppSave').addEventListener('click', save);
    $('#ppSearch').addEventListener('input', function () {
      state.search = this.value;
      state.hitIdx = -1;
      renderList();
    });
    $('#ppSearch').addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      ev.preventDefault();
      if (!state.hits.length) { toast('没有匹配的字段'); return; }
      state.hitIdx = (state.hitIdx + 1) % state.hits.length;
      locateField(state.hits[state.hitIdx]);
    });
    $$('[data-bulk]').forEach(function (btn) {
      btn.addEventListener('click', function () { bulk(btn.dataset.bulk); });
    });
    $('#ppDownload').addEventListener('click', function () {
      if (!state.saved) return;
      var name = (state.cat.workflow || 'workflow').split('/').pop().replace(/\.json$/, '');
      download(name + '.config.json', state.saved.contract_json);
    });
    $('#ppResultClose').addEventListener('click', function () { $('#ppResult').hidden = true; });
    // 「按标准一键转换」按钮随预览一起重绘，用委托绑定，避免每次渲染丢监听
    $('#ppPreview').addEventListener('click', function (ev) {
      if (ev.target && ev.target.id === 'ppStdApply') applyStandard();
    });
    ['#ppGraph', '#ppList', '#ppFixedList', '#ppPreview'].forEach(function (sel) {
      var el = $(sel);
      if (el) el.addEventListener('scroll', syncScrollHints, { passive: true });
    });
    window.addEventListener('resize', function () {
      clearTimeout(bindEvents._t);
      bindEvents._t = setTimeout(function () { drawWires(); syncScrollHints(); }, 160);
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === '/' && document.activeElement.tagName !== 'INPUT' &&
          document.activeElement.tagName !== 'TEXTAREA') {
        ev.preventDefault();
        $('#ppSearch').focus();
        return;
      }
      var tag = (ev.target && ev.target.tagName) || '';
      if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
      if (ev.key === '+' || ev.key === '=') { ev.preventDefault(); applyZoom(state.zoom + 20); }
      else if (ev.key === '-' || ev.key === '_') { ev.preventDefault(); applyZoom(state.zoom - 20); }
      else if (ev.key === '0') { ev.preventDefault(); zoomFit(); }
    });
  }

  async function loadStatus() {
    try {
      var st = await api('/api/comfy-status');
      $('#engineDot').style.background = st.online ? 'var(--ok)' : 'var(--danger)';
      $('#engineText').textContent = st.online ? 'ComfyUI 已连接' : 'ComfyUI 未连接（不影响改面板）';
    } catch (e) { $('#engineText').textContent = '状态读取失败'; }
    try {
      var ed = await api('/api/edition');
      $('#appVersion').textContent = 'v' + (ed.version || '0.1.0');
      $('#appAuthor').textContent = ed.author || 'getway';
    } catch (e) { /* 版本徽标不是关键 */ }
  }

  bindEvents();
  bindList();
  bindGraph();
  setTab('vars');
  loadStatus();
  loadSources().then(loadPanel).catch(function (e) { toast(humanize(e.message), true); });
})();
