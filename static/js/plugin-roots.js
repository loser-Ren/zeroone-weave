/* 插件执行端（独立组件，只写本页容器）
 *
 * 后端：/api/plugin-roots/*（插件列表 / 执行契约 / 体检 / 负载）
 * 只管插件侧：URL、并发、线程、调度、四档超时。
 * 应用侧「这个应用允许用哪几台」在 /apps 页的 app-exec 面板里配，
 * 两边不混在一个界面里（AGENTS 11.2）。无构建链，原生 ES。
 */
(function () {
  'use strict';

  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };
  var state = { roots: [], pid: '', exec: null, stats: null, ready: false };

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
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

  function toast(message, bad) {
    var box = $('#toast');
    box.textContent = message;
    box.style.borderColor = bad ? 'var(--danger)' : 'var(--line2)';
    box.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { box.hidden = true; }, 4200);
  }

  function val(id) { var el = $('#' + id); return el ? el.value.trim() : ''; }
  function checked(id) { var el = $('#' + id); return !!(el && el.checked); }
  function num(id, fallback) { var n = Number(val(id)); return isFinite(n) && n > 0 ? n : fallback; }

  function current() {
    return state.roots.filter(function (r) { return r.id === state.pid; })[0] || null;
  }

  // ---------------------------------------------------------------- 插件列表

  function renderRoots() {
    var host = $('#rootList');
    if (!state.roots.length) {
      host.innerHTML = '<div class="pr-empty">没有 ComfyUI 执行端插件。</div>';
      return;
    }
    host.innerHTML = state.roots.map(function (r) {
      var ex = r.execution || {};
      var tags = '<span class="pr-tag ' + (r.usable ? 'ok' : 'warn') + '">' +
        (r.usable ? '可用' : '未启用') + '</span>' +
        (ex.enabled ? '<span class="pr-tag info">' + esc(ex.endpoints) + ' URL · 并发 ' +
          esc(ex.concurrency) + '</span>' : '<span class="pr-tag">单 URL</span>');
      return '<button class="pr-root-card' + (r.id === state.pid ? ' on' : '') +
        (r.usable ? '' : ' off') + '" type="button" data-pid="' + esc(r.id) + '">' +
        '<span class="pr-root-top"><b>' + esc(r.name) + '</b><small>' +
        (r.builtin ? '内置' : '插件包') + '</small></span>' +
        '<span class="pr-root-meta">' + esc(r.id) + '</span>' +
        '<span class="pr-root-tags">' + tags + '</span></button>';
    }).join('');
  }

  function renderStats() {
    var host = $('#prStats');
    if (!host) return;
    var s = state.stats;
    if (!s) {
      host.innerHTML = '<div class="pr-hint">执行池未启用：任务走单 URL 串行（与旧行为一致）。</div>';
      return;
    }
    var head = '<div class="pr-stat"><b>总闸门</b> ' + esc(s.running) + '/' + esc(s.concurrency) +
      ' 运行 · ' + esc(s.waiting) + ' 排队</div>';
    host.innerHTML = head + (s.endpoints || []).map(function (e) {
      return '<div class="pr-stat"><b>' + esc(e.label || e.url) + '</b> ' +
        esc(e.running) + '/' + esc(e.limit) + ' · 完成 ' + esc(e.done) +
        ' · 失败 ' + esc(e.failed) + ' · 选中 ' + esc(e.picked) +
        '<br><span style="color:var(--text3)">' + esc(e.url) + '</span></div>';
    }).join('');
  }

  // ---------------------------------------------------------------- 执行池表单

  function epRow(ep, index) {
    return '<tr class="pr-ep' + (ep.enabled === false ? ' off' : '') + '" data-i="' + index +
      '" data-epid="' + esc(ep.id || '') + '">' +
      '<td><input class="pr-ep-url" data-k="url" value="' + esc(ep.url || '') + '" placeholder="http(s)://主机:端口"></td>' +
      '<td><input data-k="label" value="' + esc(ep.label || '') + '" placeholder="本机 5070Ti"></td>' +
      '<td><input class="w-sm" data-k="weight" type="number" min="1" value="' + esc(ep.weight || 1) + '"></td>' +
      '<td><input class="w-sm" data-k="concurrency" type="number" min="1" value="' + esc(ep.concurrency || 1) + '"></td>' +
      '<td><input data-k="token_env" value="' + esc(ep.token_env || '') + '" placeholder="变量名"></td>' +
      '<td><input data-k="enabled" type="checkbox"' + (ep.enabled === false ? '' : ' checked') + '></td>' +
      '<td><button class="del" type="button" data-act="del-ep" data-i="' + index + '" title="移除这个 URL">×</button></td>' +
      '</tr>';
  }

  function execFields(ex) {
    var t = ex.timeouts || {};
    var policies = ex.policies || ['least_queue', 'round_robin', 'weighted', 'first_available'];
    var modes = ex.modes || ['thread', 'serial'];
    var opt = function (list, cur, labels) {
      return list.map(function (v) {
        return '<option value="' + esc(v) + '"' + (v === cur ? ' selected' : '') + '>' +
          esc((labels && labels[v]) || v) + '</option>';
      }).join('');
    };
    var policyLabels = { least_queue: '最小队列（推荐）', round_robin: '轮转',
      weighted: '加权轮转', first_available: '最空闲' };
    var modeLabels = { thread: '线程并发', serial: '串行（退回全局闸门）' };
    var field = function (id, label, value, hint, type) {
      return '<div class="pr-field"><label>' + label + '</label>' +
        '<input id="' + id + '" type="' + (type || 'number') + '" value="' + esc(value) + '">' +
        (hint ? '<small>' + hint + '</small>' : '') + '</div>';
    };
    return '' +
      '<div class="pr-fields">' +
        '<div class="pr-field"><label>调度模式</label><select id="exMode">' +
          opt(modes, ex.mode, modeLabels) + '</select><small>多 URL 对应多台 ComfyUI 进程</small></div>' +
        '<div class="pr-field"><label>负载策略</label><select id="exPolicy">' +
          opt(policies, ex.load_policy, policyLabels) + '</select></div>' +
        field('exConcurrency', '插件总并发', ex.concurrency, '同时占用的执行位上限') +
        field('exPerEndpoint', '每 URL 并发覆盖', ex.per_endpoint, '0 = 用每行自己的值') +
        field('exWorkers', '最大线程数', ex.max_workers, '本地驱动线程上限，不能小于总并发') +
        field('exQueueTimeout', '排队超时（秒）', ex.queue_timeout, '等不到执行位就明确失败') +
        '<div class="pr-field"><label>远端队列探测</label><label class="pr-switch">' +
          '<input id="exProbe" type="checkbox"' + (ex.probe_remote ? ' checked' : '') + '> 查 /queue 选最闲</label>' +
          '<small>least_queue 生效；探测失败按 0 处理</small></div>' +
        '<div class="pr-field"><label>轮询间隔（秒）</label><input id="exInterval2" type="number" step="0.1" value="' +
          esc(ex.poll_interval) + '"></div>' +
      '</div>' +
      '<div class="pr-sec-head" style="margin-top:14px;border:0;padding:4px 0"><b>四档超时</b>' +
        '<span>提交 / 轮询 / 间隔 / 下载分开配，卡住不再拖死整个 UI</span></div>' +
      '<div class="pr-fields">' +
        field('exReq', '请求（秒）', t.request || 30) +
        field('exPoll', '轮询上限（秒）', t.poll || 3600) +
        field('exInterval', '轮询间隔（秒）', t.interval || 1) +
        field('exDownload', '下载（秒）', t.download || 300) +
      '</div>' +
      '<table class="pr-ep-table"><thead><tr><th>执行端 URL</th><th>标签</th><th>权重</th>' +
        '<th>并发</th><th>Token 变量名</th><th>启用</th><th></th></tr></thead>' +
        '<tbody id="epBody">' + (ex.endpoints || []).map(epRow).join('') + '</tbody></table>' +
      '<div class="pr-actions">' +
        '<button class="btn ghost" type="button" data-act="add-ep">＋ 添加远端 ComfyUI</button>' +
        '<button class="btn primary" type="button" data-act="save-exec">保存执行配置</button>' +
        '<button class="btn ghost" type="button" data-act="check-exec">逐台体检</button>' +
        '<button class="btn ghost" type="button" data-act="refresh-stats">刷新负载</button>' +
        '<button class="btn ghost" type="button" data-act="reset-exec">恢复单 URL</button>' +
      '</div>' +
      '<div id="prChecks" class="pr-check-list"></div>' +
      '<div class="pr-hint">保存后立即生效（不用重启）：一次任务的提交 / 历史 / 取消 / 下载会锁在同一台执行端上。</div>' +
      '<div class="pr-stats" id="prStats"></div>';
  }

  function readExecution() {
    var ex = state.exec || {};
    var endpoints = $$('#epBody tr.pr-ep').map(function (row) {
      var out = { id: row.getAttribute('data-epid') || '' };
      $$('input[data-k]', row).forEach(function (input) {
        var k = input.getAttribute('data-k');
        out[k] = k === 'enabled' ? input.checked : input.value.trim();
      });
      return out;
    });
    var t = ex.timeouts || {};
    return {
      enabled: checked('exEnabled'), mode: val('exMode'), load_policy: val('exPolicy'),
      concurrency: num('exConcurrency', 1), per_endpoint: Number(val('exPerEndpoint')) || 0,
      max_workers: num('exWorkers', 2), queue_timeout: num('exQueueTimeout', 1800),
      probe_remote: checked('exProbe'), poll_interval: Number(val('exInterval2')) || 1,
      timeouts: {
        request: Number(val('exReq')) || t.request || 30,
        poll: Number(val('exPoll')) || t.poll || 3600,
        interval: Number(val('exInterval')) || t.interval || 1,
        download: Number(val('exDownload')) || t.download || 300
      },
      endpoints: endpoints
    };
  }

  function renderDetail() {
    var host = $('#rootDetail');
    var r = current();
    if (!r) { host.innerHTML = '<div class="pr-empty">选择左侧插件查看它的执行端配置。</div>'; return; }
    var ex = state.exec || {};
    host.innerHTML =
      '<div class="pr-detail-head"><div><h3>' + esc(r.name) + '</h3>' +
        '<p>appid ' + esc(r.appid) + ' · ' + (r.usable ? '已启用' : '未启用') +
        ' · ' + esc((r.execution || {}).endpoints || 0) + ' 个执行端 URL</p></div>' +
        '<span class="pr-tag ' + (r.usable ? 'ok' : 'warn') + '">' +
        (r.usable ? '可用' : '未启用') + '</span></div>' +
      '<div class="pr-hint" style="margin:0 0 12px">这里只配「插件有哪些执行端」。' +
        '哪个应用能用哪几台，去 <a href="/apps">AI 应用</a> 页勾选；' +
        '本机执行端默认自动勾上，勾多台即多机并发。</div>' +
      '<div class="pr-sec"><div class="pr-sec-head"><b>执行池 · 多 URL / 多进程并发</b>' +
        '<span>每个插件单独一份配置</span></div><div class="pr-sec-body">' +
        '<label class="pr-switch"><input id="exEnabled" type="checkbox"' +
          (ex.enabled ? ' checked' : '') + '> 启用多 URL 执行池（关闭则单 URL 串行）</label>' +
        execFields(ex) + '</div></div>';
    renderStats();
  }

  // ---------------------------------------------------------------- 动作

  async function loadAll() {
    try {
      var st = await api('/api/status');
      state.ready = (st.features || []).indexOf('plugin-roots') >= 0;
      $('#backendAlert').hidden = state.ready;
      var data = await api('/api/plugin-roots');
      state.roots = data.roots || [];
      var want = new URLSearchParams(location.search).get('pid') || state.pid;
      if (!state.roots.some(function (r) { return r.id === want; })) {
        var usable = state.roots.filter(function (r) { return r.usable; });
        want = (usable[0] || state.roots[0] || {}).id || '';
      }
      state.pid = want;
      $('#rootCount').textContent = data.ready + ' 个可用 · ' + data.total + ' 个执行端插件';
      $('#statRoots').textContent = data.ready;
      $('#statEndpoints').textContent = state.roots.reduce(function (n, r) {
        return n + ((r.execution || {}).endpoints || 0); }, 0);
      $('#statPools').textContent = state.roots.filter(function (r) {
        return (r.execution || {}).enabled; }).length;
      renderRoots();
      if (state.pid) await selectRoot(state.pid);
    } catch (e) {
      toast('读取执行端插件失败：' + e.message, true);
    }
  }

  async function selectRoot(pid) {
    state.pid = pid;
    renderRoots();
    try {
      var base = '/api/plugin-roots/' + encodeURIComponent(pid);
      var results = await Promise.all([
        api(base + '/execution'), api(base + '/execution/stats')
      ]);
      state.exec = results[0];
      state.stats = results[1].stats || null;
      renderDetail();
    } catch (e) {
      toast('读取插件配置失败：' + e.message, true);
    }
  }

  async function saveExec() {
    var payload = readExecution();
    if (payload.enabled && !payload.endpoints.some(function (e) { return e.url && e.enabled !== false; })) {
      toast('启用执行池至少需要一个有效且启用的 URL', true); return;
    }
    try {
      var out = await api('/api/plugin-roots/' + encodeURIComponent(state.pid) + '/execution',
        'PUT', { execution: payload });
      state.exec = out;
      toast('执行配置已保存，立即生效');
      await loadAll();
    } catch (e) { toast('保存失败：' + e.message, true); }
  }

  async function act(name, el) {
    var base = '/api/plugin-roots/' + encodeURIComponent(state.pid);
    try {
      if (name === 'add-ep') {
        state.exec = readExecution();
        (state.exec.endpoints || (state.exec.endpoints = [])).push(
          { url: '', label: '', weight: 1, concurrency: 1, token_env: '', enabled: true });
        renderDetail();
      } else if (name === 'del-ep') {
        state.exec = readExecution();
        state.exec.endpoints.splice(Number(el.getAttribute('data-i')), 1);
        renderDetail();
      } else if (name === 'save-exec') {
        await saveExec();
      } else if (name === 'reset-exec') {
        await api(base + '/execution/reset', 'POST', {});
        toast('已恢复单 URL 串行'); await loadAll();
      } else if (name === 'check-exec') {
        var res = await api(base + '/execution/check', 'POST', {});
        var box = $('#prChecks');
        box.innerHTML = (res.endpoints || []).map(function (e) {
          return '<div><b class="' + (e.ok ? 'ok' : 'bad') + '">' +
            (e.ok ? '在线' : '离线') + '</b> · ' + esc(e.label || e.url) +
            ' · ' + esc(e.detail) + '</div>';
        }).join('') || '<div>没有启用的执行端。</div>';
      } else if (name === 'refresh-stats') {
        var s = await api(base + '/execution/stats');
        state.stats = s.stats || null; renderStats();
      }
    } catch (e) { toast(name + ' 失败：' + e.message, true); }
  }

  function bind() {
    $('#rootList').addEventListener('click', function (ev) {
      var card = ev.target.closest('.pr-root-card');
      if (card && card.getAttribute('data-pid') !== state.pid) selectRoot(card.getAttribute('data-pid'));
    });
    $('#rootDetail').addEventListener('click', function (ev) {
      var btn = ev.target.closest('[data-act]');
      if (btn) act(btn.getAttribute('data-act'), btn);
    });
    api('/api/comfy-status').then(function (s) {
      $('#engineText').textContent = s.online ? '执行端在线' : '执行端离线';
      $('#engineDot').style.background = s.online ? 'var(--ok)' : 'var(--danger)';
    }).catch(function () { $('#engineText').textContent = '执行端状态未知'; });
  }

  bind();
  loadAll();
})();
