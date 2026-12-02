/* 应用侧「执行渠道」（AGENTS 13.1）
 *
 * 由 apps.js 在渲染右栏详情后调用 window.AppExec.render(modelId, app)。
 * 默认什么都不用配：不写任何字段，跟随全局默认渠道。
 * 想单独指定就选一个渠道；想加远端机器，在这里填地址一次建完并选中。
 * 「逐台勾选节点」收进高级折叠区，只给确实需要的场景。
 */
(function () {
  'use strict';

  var state = { modelId: '', data: null, dirty: false, creating: false };

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function box() { return document.getElementById('appExecBox'); }

  function toast(msg, bad) {
    var el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg;
    el.style.borderColor = bad ? 'var(--danger)' : 'var(--line2)';
    el.hidden = false;
    // 应用页用 .ap-toast + hidden，模型应用页用 shell.css 的 .toast + .show；都兼容
    el.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () {
      el.hidden = true;
      el.classList.remove('show');
    }, 3600);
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

  function rowHtml(ep, picked) {
    var on = picked.indexOf(ep.key) >= 0;
    return '<label class="ap-exec-row' + (on ? ' on' : '') + '">' +
      '<input type="checkbox" class="ap-exec-check" value="' + esc(ep.key) + '"' +
      (on ? ' checked' : '') + '>' +
      '<span class="ap-exec-row-main"><b>' + esc(ep.label) + '</b>' +
        (ep.default ? '<span class="ap-exec-tag default">默认 · 本机</span>' : '') +
        '<small>' + esc(ep.url) + ' · 并发 ' + esc(ep.concurrency) + '</small></span>' +
      '</label>';
  }

  function advancedHtml(d) {
    var groups = (d.options && d.options.plugins) || [];
    if (!groups.length) return '';
    var list = groups.map(function (g) {
      return '<div class="ap-exec-group"><div class="ap-exec-group-head"><b>' +
        esc(g.plugin) + '</b>' + (g.builtin ? '<span class="ap-exec-tag">内置</span>' : '') +
        '</div>' + (g.endpoints || []).map(function (ep) {
          return rowHtml(ep, d.targets || []);
        }).join('') + '</div>';
    }).join('');
    return '<details class="ap-exec-advanced"><summary>高级：逐台勾选节点</summary>' +
      '<p class="ap-exec-hint">一般不用。勾选后会按「这个应用指定节点」执行，不再跟随渠道；' +
      '渠道或全局默认变更对它不再生效。</p>' +
      '<div class="ap-exec-groups">' + list + '</div>' +
      '<div class="ap-exec-acts"><button class="ap-btn" type="button" data-exec="save-advanced">保存逐台选择</button></div>' +
      '</details>';
  }

  function newFormHtml() {
    return '<div class="ap-exec-new" id="apExecNew">' +
      '<div class="ap-exec-new-row"><input id="apExecNewName" placeholder="渠道名称（可留空，按地址命名）">' +
      '<input id="apExecNewUrl" placeholder="http://远端主机:8188"></div>' +
      '<div class="ap-exec-new-row"><input id="apExecNewToken" type="password"' +
        ' autocomplete="new-password" placeholder="Token（可选；远端镜像要口令时才填）"></div>' +
      '<div class="ap-exec-acts">' +
        '<button class="ap-btn primary" type="button" data-exec="create">创建并选用</button>' +
        '<button class="ap-btn" type="button" data-exec="test-new">测试连接</button>' +
        '<button class="ap-btn" type="button" data-exec="cancel-new">取消</button>' +
        '<span class="ap-exec-state" id="apExecTestState"></span>' +
      '</div><p class="ap-exec-hint">创建后本机节点不受影响，这个应用会跑在新渠道的节点上。</p>' +
      '</div>';
  }

  function fixedHtml(d) {
    var ch = (d.channels || []).filter(function (c) {
      return c.id === d.effective_channel;
    })[0] || {};
    var models = ch.models || [];
    return '<div class="ap-detail-sec-head"><b>执行渠道</b>' +
      '<span>外部 API 应用固定在所属渠道</span></div>' +
      '<div class="ap-exec-chan"><b>' + esc(d.channel_name || ch.name || '未绑定渠道') + '</b>' +
        '<span class="ap-exec-tag">外部 API</span></div>' +
      '<p class="ap-exec-hint">这个应用走自己的 REST 接口，固定在它所属的外部 API 渠道上' +
        (ch.base ? '（' + esc(ch.base) + '）' : '') + '，不能换成 ComfyUI 渠道。' +
        (models.length > 1 ? ' 同一渠道下还有 ' + (models.length - 1) + ' 个模型。' : '') + '</p>' +
      '<div class="ap-exec-acts"><a class="ap-btn" href="/channels">去渠道页管理</a></div>';
  }

  function html(d) {
    if (d.kind === 'external') return fixedHtml(d);
    // 外部 API 渠道只服务外部模型应用，不出现在 ComfyUI 应用的候选里
    var channels = (d.channels || []).filter(function (c) {
      return c.protocol !== 'external';
    });
    var selected = d.channel_id || '';
    var defName = d.default_channel_name || '本机 ComfyUI';
    var head = '<div class="ap-detail-sec-head"><b>执行渠道</b>' +
      '<span>什么都不用配，默认跟随全局渠道</span></div>';
    var opts = '<option value="">跟随全局默认（' + esc(defName) + '）</option>' +
      channels.map(function (c) {
        return '<option value="' + esc(c.id) + '"' + (c.id === selected ? ' selected' : '') + '>' +
          esc(c.name) + ' · ' + esc(c.node_count) + ' 台' +
          (c.is_default ? '（全局默认）' : '') + '</option>';
      }).join('');
    var nodes = (d.effective_channel
      ? (channels.filter(function (c) { return c.id === d.effective_channel; })[0] || {}).live_nodes
      : null) || [];
    var live = nodes.slice(0, 3).map(function (n) { return esc(n.url); }).join('、');
    var label = d.using === 'channel' ? '当前：指定渠道'
      : d.using === 'custom' ? '当前：逐台勾选' : '当前：跟随全局默认';
    return head +
      '<div class="ap-exec-chan"><select id="apExecChannel">' + opts + '</select>' +
        '<span class="ap-exec-tag' + (d.using === 'default' ? ' default' : '') + '">' +
        label + '</span></div>' +
      '<p class="ap-exec-hint">' +
        (live ? '当前可用节点：' + live + (nodes.length > 3 ? ' 等 ' + nodes.length + ' 台' : '') + '。'
              : '还没有可用节点，先新建一个渠道。') +
        '任务会自动选最闲的一台，一次任务的提交 / 轮询 / 下载锁在同一台。</p>' +
      '<div class="ap-exec-acts">' +
        '<button class="ap-btn primary" type="button" data-exec="save">保存</button>' +
        '<button class="ap-btn" type="button" data-exec="reset">恢复跟随全局</button>' +
        '<button class="ap-btn" type="button" data-exec="new">＋ 新建渠道</button>' +
        '<span class="ap-exec-state" id="apExecState">' +
          (d.using === 'default' ? '全局默认改了，这里自动跟着变' : '已单独指定') + '</span>' +
      '</div>' +
      (state.creating ? newFormHtml() : '') +
      advancedHtml(d);
  }

  async function render(modelId, app) {
    var host = box();
    if (!host) return;
    state.dirty = false;
    state.creating = false;
    if (!modelId) { host.innerHTML = ''; state.data = null; return; }
    state.modelId = modelId;
    host.innerHTML = '<div class="ap-detail-sec-head"><b>执行渠道</b>' +
      '<span>读取中…</span></div>';
    try {
      var d = await api('/api/app-exec?model_id=' + encodeURIComponent(modelId));
      if (state.modelId !== modelId || !box()) return;   // 期间切换了应用
      state.data = d;
      host.innerHTML = html(d);
    } catch (e) {
      host.innerHTML = '<div class="ap-detail-sec-head"><b>执行渠道</b>' +
        '<span>读取失败</span></div><p class="ap-exec-hint">' + esc(e.message) + '</p>';
    }
  }

  async function reload() {
    state.data = await api('/api/app-exec?model_id=' + encodeURIComponent(state.modelId));
    var host = box();
    if (host) host.innerHTML = html(state.data);
    state.dirty = false;
  }

  function markDirty() {
    state.dirty = true;
    var el = document.getElementById('apExecState');
    if (el) el.textContent = '有未保存的修改';
  }

  async function saveChannel(reset) {
    if (!state.modelId) return;
    var sel = document.getElementById('apExecChannel');
    var cid = reset ? '' : (sel ? sel.value : '');
    try {
      await api(reset ? '/api/app-exec/reset' : '/api/app-exec/channel',
        reset ? 'POST' : 'PUT', { model_id: state.modelId, channel_id: cid });
      toast(reset ? '已恢复跟随全局默认渠道' : '执行渠道已保存');
      await reload();
    } catch (e) { toast('保存失败：' + e.message, true); }
  }

  async function saveAdvanced() {
    var keys = Array.prototype.slice.call(
      document.querySelectorAll('#appExecBox .ap-exec-check:checked')
    ).map(function (el) { return el.value; });
    try {
      await api('/api/app-exec', 'PUT', { model_id: state.modelId, targets: keys });
      toast('逐台选择已保存');
      await reload();
    } catch (e) { toast('保存失败：' + e.message, true); }
  }

  async function createChannel() {
    var name = (document.getElementById('apExecNewName') || {}).value || '';
    var url = (document.getElementById('apExecNewUrl') || {}).value || '';
    var token = (document.getElementById('apExecNewToken') || {}).value || '';
    if (!url.trim()) { toast('填一个 ComfyUI 地址', true); return; }
    var node = { url: url.trim() };
    if (name.trim()) node.label = name.trim();
    if (token.trim()) node.token = token.trim();
    try {
      var out = await api('/api/exec-channels', 'POST', {
        name: name.trim(), new_nodes: [node]
      });
      await api('/api/app-exec/channel', 'PUT',
        { model_id: state.modelId, channel_id: out.channel });
      state.creating = false;
      toast('渠道已创建并选用');
      await reload();
    } catch (e) { toast('创建失败：' + e.message, true); }
  }

  async function testNew() {
    var url = (document.getElementById('apExecNewUrl') || {}).value || '';
    var token = (document.getElementById('apExecNewToken') || {}).value || '';
    var out = document.getElementById('apExecTestState');
    if (!url.trim()) { toast('先填地址再测试', true); return; }
    try {
      if (out) out.textContent = '测试中…';
      var r = await api('/api/exec-channels/test', 'POST',
        { url: url.trim(), token: token.trim() });
      if (out) out.textContent = r.ok ? '连接成功' : '连不上：' + r.detail;
      toast(r.url + ' · ' + r.detail, !r.ok);
    } catch (e) { toast('测试失败：' + e.message, true); }
  }

  document.addEventListener('change', function (ev) {
    if (!ev.target || !ev.target.classList) return;
    if (ev.target.id === 'apExecChannel' ||
        ev.target.classList.contains('ap-exec-check')) {
      var row = ev.target.closest('.ap-exec-row');
      if (row) row.classList.toggle('on', ev.target.checked);
      markDirty();
    }
  });

  document.addEventListener('click', function (ev) {
    var btn = ev.target && ev.target.closest && ev.target.closest('[data-exec]');
    if (!btn) return;
    var act = btn.getAttribute('data-exec');
    if (act === 'save') saveChannel(false);
    else if (act === 'reset') saveChannel(true);
    else if (act === 'save-advanced') saveAdvanced();
    else if (act === 'new') { state.creating = true; if (box()) box().innerHTML = html(state.data); }
    else if (act === 'cancel-new') { state.creating = false; if (box()) box().innerHTML = html(state.data); }
    else if (act === 'create') createChannel();
    else if (act === 'test-new') testNew();
  });

  window.AppExec = { render: render };
})();
