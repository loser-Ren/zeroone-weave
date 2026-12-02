/* 画布统一视频模型选择器（独立组件，h3.html 末尾追加一行，不改 h3-canvas.js/css 基线）
 *
 * 解决的「麻烦」：以前视频节点有两个互不相干的下拉——上游 #modelPill 只有 5 个写死的
 * 本地 H3 模板，而「接入模型」胶囊又另列 /api/gen/models 全部模型；设置页选的默认视频
 * 工作流跟画布也不联动。现在点 #modelPill 直接弹一个统一选择器：
 *   - 读 GET /api/gen/models/presets（一份数据：按用途分组 → 按来源分节 → 带计费/默认/推荐）；
 *   - 选中本地 H3 → 写 n.workflow（沿用画布原生提交链路），选中云端/外部 → 写
 *     n.customModel（复用 canvas-model-menu.js 的提交改写，能真正跑云端模型）；
 *   - 设置页的默认作为新节点初始值，画布上临时改的只影响当前节点，不写回全局默认。
 *
 * 拦截方式：document capture 阶段截 #modelPill 的点击并 stopImmediatePropagation，
 * 上游 h3-canvas.js 的 onclick 就不会再弹那个 5 项菜单。图片/语音节点不拦截。
 */
(function () {
  'use strict';

  var API = '/api/gen/models/presets';
  var state = { presets: null, open: false, anchorRect: null };
  window.__canvasVideoModels = state;

  var PURPOSE_ICON = {
    t2v: '<path d="M4 6h16M4 12h10M4 18h13"/>',
    i2v: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M4 16l5-5 4 4 3-3 4 4"/>',
    lipsync: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0013 0M12 17.5V21"/>',
    anchor: '<path d="M4 12h9M13 6l6 6-6 6"/><circle cx="4" cy="12" r="2"/>',
    general: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>'
  };
  var SOURCE_LABEL = { builtin: '内置', local: '本地', imported: '已接入',
                       cloud: '云端', external: '外部 API' };

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function icon(body) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">' + body + '</svg>';
  }
  function h3() { return window.__h3; }
  function currentNode() {
    var h = h3();
    if (!h || !h.state) return null;
    return h.nodeById(h.state.panelId);
  }
  function isVideoNode(n) {
    if (!n) return false;
    // 与 canvas-model-menu 的 kindOf 同口径：视频生成节点 type=minimax
    return String(n.type || '') === 'minimax' || String(n.type || '') === 'video';
  }
  function toast(msg) {
    try { if (window.toast) window.toast(msg); } catch (e) { /* 可选 */ }
  }

  function injectStyle() {
    if (document.getElementById('cvmStyle')) return;
    var s = document.createElement('style');
    s.id = 'cvmStyle';
    s.textContent = [
      '.cvm-menu{position:fixed;z-index:10040;width:min(560px,calc(100vw - 24px));max-height:min(70vh,640px);',
      'background:#17171c;border:1px solid #34343f;border-radius:14px;box-shadow:0 24px 70px rgba(0,0,0,.6);',
      'display:flex;flex-direction:column;overflow:hidden;color:#e8e8ef;font-size:12.5px}',
      '.cvm-head{display:flex;align-items:center;gap:8px;padding:11px 13px;border-bottom:1px solid #2b2b34}',
      '.cvm-head b{font-size:13px;font-weight:600}.cvm-head .sp{flex:1}',
      '.cvm-head small{color:#8b8b98;font-size:11px}',
      '.cvm-search{margin:9px 11px;padding:0 10px;height:30px;border-radius:8px;background:#202028;',
      'border:1px solid #33333e;display:flex;align-items:center;gap:7px;color:#8b8b98}',
      '.cvm-search input{flex:1;min-width:0;background:none;border:0;outline:none;color:#e8e8ef;font-size:12px}',
      '.cvm-body{flex:1;min-height:0;overflow:auto;padding:0 7px 10px}',
      '.cvm-purpose{margin-top:8px}',
      '.cvm-purpose-h{display:flex;align-items:center;gap:7px;padding:7px 7px 5px;color:var(--tone-info);font-size:11.5px}',
      '.cvm-purpose-h svg{width:14px;height:14px;flex:none}.cvm-purpose-h em{font-style:normal;color:#6f6f7d;font-size:10.5px}',
      '.cvm-src{display:flex;align-items:center;gap:6px;padding:4px 7px 2px;color:#7e7e8c;font-size:10.5px;letter-spacing:.04em}',
      '.cvm-src:after{content:"";flex:1;height:1px;background:#2b2b34}',
      '.cvm-item{display:flex;align-items:center;gap:9px;width:100%;padding:7px 9px;border-radius:8px;text-align:left;color:#d8d8e2}',
      '.cvm-item:hover{background:#23232d;color:#fff}.cvm-item.on{background:rgba(91,140,255,.14);color:var(--tone-info)}',
      '.cvm-item .cvm-main{flex:1;min-width:0}',
      '.cvm-item b{display:block;font-size:12px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.cvm-item span{display:block;font-size:10.5px;color:#8b8b98;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '.cvm-tag{flex:none;font-size:10px;border-radius:4px;padding:1px 6px;background:#2a2a34;color:#9a9aa8}',
      '.cvm-tag.free{background:rgba(65,209,154,.14);color:#7ee2b8}',
      '.cvm-tag.credits{background:rgba(239,159,39,.15);color:var(--tone-warn)}',
      '.cvm-tag.ext{background:rgba(155,110,255,.17);color:#d3baff}',
      '.cvm-tag.default{background:rgba(91,140,255,.2);color:var(--tone-info)}',
      '.cvm-flag{position:absolute;right:10px;top:10px;font-size:10px;color:#8b8b98}',
      '.cvm-foot{padding:8px 13px;border-top:1px solid #2b2b34;color:#7e7e8c;font-size:10.5px;line-height:1.5}',
      '.cvm-foot a{color:#8fb0ff;text-decoration:none}',
      '.cvm-empty{padding:30px 10px;text-align:center;color:#8b8b98;font-size:11.5px}'
    ].join('');
    document.head.appendChild(s);
  }

  function billTag(m) {
    if (m.billing === 'free') return '<i class="cvm-tag free">免费</i>';
    if (m.billing === 'credits') return '<i class="cvm-tag credits">需积分</i>';
    return '';
  }
  function srcTag(m) {
    if (m.source_kind === 'external') return '<i class="cvm-tag ext">外部 API</i>';
    return '';
  }

  function itemHtml(m, currentId) {
    var hint = m.credit_hint || m.description || (m.provider_label || m.provider || '');
    var flags = (m.default ? '<i class="cvm-tag default">默认</i>' :
                 (m.recommended ? '<i class="cvm-tag">推荐</i>' : ''));
    return '<button type="button" class="cvm-item' + (m.id === currentId ? ' on' : '') +
      '" data-id="' + esc(m.id) + '" title="' + esc(m.label + (hint ? ' · ' + hint : '')) + '">' +
      '<div class="cvm-main"><b>' + esc(m.label) + '</b><span>' + esc(hint || '—') + '</span></div>' +
      billTag(m) + srcTag(m) + flags + '</button>';
  }

  function currentModelId(n) {
    if (n.customModel && n.customModel.id) return n.customModel.id;
    var wf = String(n.workflow || '');
    var p = state.presets;
    if (!p || !wf) return '';
    for (var g of p.groups) {
      for (var m of g.models) {
        if (m.workflow && m.workflow === wf) return m.id;
      }
    }
    return '';
  }

  function renderBody(menu, q) {
    var body = menu.querySelector('.cvm-body');
    var p = state.presets;
    if (!p) { body.innerHTML = '<div class="cvm-empty">目录读取中…</div>'; return; }
    var n = currentNode();
    var cur = currentModelId(n || {});
    q = String(q || '').trim().toLowerCase();
    var html = '';
    p.groups.forEach(function (g) {
      var models = g.models.filter(function (m) {
        return !q || (m.label + ' ' + m.id + ' ' + m.description).toLowerCase().indexOf(q) >= 0;
      });
      if (!models.length) return;
      html += '<div class="cvm-purpose"><div class="cvm-purpose-h">' +
        icon(PURPOSE_ICON[g.id] || PURPOSE_ICON.general) + '<b>' + esc(g.name) + '</b>' +
        '<em>' + esc(g.desc) + ' · ' + models.length + ' 个</em></div>';
      var lastSrc = '';
      models.forEach(function (m) {
        var src = SOURCE_LABEL[m.source_kind] || m.source_kind || '其他';
        if (src !== lastSrc) { html += '<div class="cvm-src">' + esc(src) + '</div>'; lastSrc = src; }
        html += itemHtml(m, cur);
      });
      html += '</div>';
    });
    body.innerHTML = html || '<div class="cvm-empty">没有匹配的视频模型</div>';
  }

  function placeMenu(menu) {
    var r = state.anchorRect;
    if (!r) return;
    requestAnimationFrame(function () {
      if (!menu.isConnected) return;
      var h = menu.getBoundingClientRect().height;
      var below = r.bottom + 8;
      var top = (below + h > window.innerHeight - 12)
        ? Math.max(10, r.top - h - 8) : below;
      menu.style.top = top + 'px';
      menu.style.left = Math.max(10, Math.min(r.left, window.innerWidth - 570)) + 'px';
    });
  }

  function closeMenu() {
    var m = document.getElementById('cvmMenu');
    if (m) m.remove();
    state.open = false;
  }

  function applyModel(id) {
    var n = currentNode();
    if (!n) return;
    var p = state.presets;
    var hit = null;
    for (var g of (p ? p.groups : [])) {
      for (var m of g.models) { if (m.id === id) { hit = m; break; } }
      if (hit) break;
    }
    if (!hit) return;
    if (hit.local && hit.workflow) {
      // 本地 H3：写回画布原生 workflow 字段，清掉自定义模型标记
      n.workflow = hit.workflow;
      delete n.customModel;
      delete n.customParams;
      toast('视频模型：' + hit.label);
    } else {
      // 云端 / 外部：交给 canvas-model-menu 的提交改写链路
      n.customModel = { id: hit.id, label: hit.label, kind: 'video' };
      n.customParams = {};
      delete n.workflow;
      toast('视频模型：' + hit.label + '（' +
        (hit.billing === 'credits' ? '需积分' : '免费') + '）');
    }
    var h = h3();
    try {
      if (h && h.scheduleSave) h.scheduleSave();
      // 通知「接入模型」胶囊重绘参数区（它监听 state 变化；缺失时也不影响）
      if (window.__canvasModelMenu) window.__canvasModelMenu.renderedFor = '';
    } catch (e) { /* 落盘/重绘失败不打断选择 */ }
    refreshPill(n);
  }

  /* 让 #modelPill 文案反映当前选中的模型（覆盖上游写死的 "MiniMax H3"） */
  function refreshPill(n) {
    var pill = document.getElementById('modelPill');
    if (!pill || !isVideoNode(n)) return;
    var p = state.presets;
    var id = currentModelId(n);
    var label = '', src = '';
    for (var g of (p ? p.groups : [])) {
      for (var m of g.models) {
        if (m.id === id) { label = m.label; src = SOURCE_LABEL[m.source_kind] || ''; break; }
      }
      if (label) break;
    }
    if (!label && p && p.default_id) {
      for (var g2 of p.groups) for (var m2 of g2.models) {
        if (m2.id === p.default_id) { label = m2.label; src = '默认'; }
      }
    }
    if (!label) return;
    var html = '<b>' + esc(label) + '</b><span style="opacity:.55">' + esc(src) +
      '</span><span class="h3-caret">▾</span>';
    // 幂等：内容已一致就不写，否则 MutationObserver 会被自己的写入反复触发 → 死循环。
    // 比对实际 DOM（上游 renderPanel 会重设 innerHTML 覆盖我们的文案，属性法会漏修）。
    if (pill.innerHTML === html) return;
    pill.innerHTML = html;
    pill.title = '视频模型（点开按用途切换）：' + label;
  }

  function openMenu(anchor) {
    closeMenu();
    injectStyle();
    var menu = document.createElement('div');
    menu.id = 'cvmMenu';
    menu.className = 'cvm-menu';
    menu.innerHTML =
      '<div class="cvm-head">' + icon('<path d="M4 7h16M4 12h10M4 17h13"/>') +
      '<b>选择视频模型</b><span class="sp"></span><small>按用途分组 · 标积分</small></div>' +
      '<label class="cvm-search">' + icon('<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>') +
      '<input type="search" placeholder="搜模型名 / 用途 / 服务商"></label>' +
      '<div class="cvm-body"><div class="cvm-empty">目录读取中…</div></div>' +
      '<div class="cvm-foot">本地模型走画布原生 H3 模板（免费）；云端/外部模型走统一任务通道（可能需积分）。' +
      '当前选择只影响这个节点，<a href="/model-providers" target="_blank">去模型接入</a>改全局默认。</div>';
    document.body.appendChild(menu);
    state.anchorRect = anchor.getBoundingClientRect();
    state.open = true;
    placeMenu(menu);

    menu.querySelector('.cvm-search input').addEventListener('input', function (ev) {
      renderBody(menu, ev.target.value);
    });
    menu.querySelector('.cvm-body').addEventListener('click', function (ev) {
      var item = ev.target.closest('.cvm-item');
      if (!item) return;
      applyModel(item.dataset.id);
      closeMenu();
    });
    setTimeout(function () { menu.querySelector('.cvm-search input').focus(); }, 30);

    if (state.presets) { renderBody(menu, ''); return; }
    fetch(API, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) { state.presets = d; renderBody(menu, ''); refreshPill(currentNode() || {}); })
      .catch(function () {
        menu.querySelector('.cvm-body').innerHTML =
          '<div class="cvm-empty">模型目录读不到，请确认服务已重启（新增 /api/gen/models/presets）</div>';
      });
  }

  function onCapture(ev) {
    var pill = ev.target.closest && ev.target.closest('#modelPill');
    if (!pill) return;
    var n = currentNode();
    if (!isVideoNode(n)) return;      // 图片 / 语音节点交给上游原逻辑
    ev.preventDefault();
    ev.stopImmediatePropagation();     // 拦掉上游 h3-canvas.js 的 5 项菜单
    if (state.open) { closeMenu(); return; }
    openMenu(pill);
  }

  function onDocClick(ev) {
    if (!state.open) return;
    var menu = document.getElementById('cvmMenu');
    if (menu && !menu.contains(ev.target) && !(ev.target.closest && ev.target.closest('#modelPill'))) {
      closeMenu();
    }
  }
  function onKey(ev) { if (ev.key === 'Escape') closeMenu(); }

  function boot() {
    document.addEventListener('click', onCapture, true);
    document.addEventListener('click', onDocClick, true);
    document.addEventListener('keydown', onKey, true);
    // 面板重绘后把 pill 文案同步成当前模型（上游每次 renderPanel 都会覆盖）。
    // 用 rAF 合帧 + 重入锁：refreshPill 自身也改 DOM，不能让 observer 自激循环。
    var queued = false;
    var mo = new MutationObserver(function () {
      if (queued) return;
      queued = true;
      requestAnimationFrame(function () {
        queued = false;
        var n = currentNode();
        if (n && isVideoNode(n) && state.presets) refreshPill(n);
      });
    });
    var panel = document.getElementById('panel') || document.body;
    try { mo.observe(panel, { childList: true, subtree: true }); } catch (e) { /* 可选 */ }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else { boot(); }
})();
