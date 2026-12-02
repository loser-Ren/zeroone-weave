/* 插件管理（独立组件，只往本页容器里写 DOM，不碰画布与其它页面脚本）
 *
 * 后端：/api/channel-plugins/* 与 /api/channels
 * 能力探测：/api/status 的 features 带 channel-plugins 才允许写（旧进程只读兜底）
 * 交互：拖入 ZIP → 校验预览 → 确认安装 → 插件设置 → 连接检查 → 启用 / 停用
 */
(function () {
  'use strict';

  var $ = function (sel) { return document.querySelector(sel); };
  var state = { plugins: [], selected: '', defaultId: '', ready: false, zip: null, preview: null };

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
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
    box.classList.toggle('error', !!bad);
    box.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { box.hidden = true; }, 3600);
  }

  function status(message, kind) {
    var box = $('#pmStatus');
    box.textContent = message || '就绪';
    box.className = 'pm-status' + (kind ? ' ' + kind : '');
  }

  function current() {
    return state.plugins.filter(function (p) { return p.id === state.selected; })[0] || null;
  }

  function renderList() {
    var host = $('#pluginList');
    if (!state.plugins.length) {
      host.innerHTML = '<div class="pm-alert">还没有导入的插件。拖入一个 ZIP 包即可接入新渠道；' +
        '本机 ComfyUI 执行端在上方「ComfyUI 设置」里管理。</div>';
      return;
    }
    host.innerHTML = state.plugins.map(function (p) {
      var tags = '<em class="pm-state ' + esc(p.state) + '">' + esc(p.label) + '</em>';
      if (p.default) tags += '<em class="pm-default">默认执行端</em>';
      tags += p.builtin ? '<em class="pm-builtin">内置</em>' : '<em class="pm-builtin alt">插件包</em>';
      return '<button class="pm-card' + (p.id === state.selected ? ' on' : '') +
        '" type="button" data-id="' + esc(p.id) + '">' +
        '<span class="pm-card-top"><b>' + esc(p.name) + '</b><small>v' + esc(p.version) + '</small></span>' +
        '<span class="pm-card-tags">' + tags + '</span></button>';
    }).join('');
  }

  function renderDetail() {
    var host = $('#pluginDetail');
    var p = current();
    if (!p) {
      host.innerHTML = '<div class="pm-alert">选择左侧插件查看详情。</div>';
      return;
    }
    var rows = [
      ['版本', 'v' + esc(p.version) + ' · ' + esc(p.vendor || 'community')],
      ['类型', (p.builtin ? '内置执行端' : '导入插件') + ' · ' + esc(p.protocol)],
      ['分类', esc(p.group) + ' · ' + esc(p.capability_label) + ' · ' + p.models + ' 项模型'],
      ['能力', (p.capabilities || []).join(' / ') || '未声明'],
      ['状态', esc(p.label) + ' · ' + (p.configured ? '设置已填' : '待配置') +
        ' · ' + (p.verified ? '连接已验证' : '连接待验证')],
      ['适配器', esc(p.driver || '—')]
    ];
    if (Number(p.version) >= 2 && !p.builtin) {
      var dirs = p.dirs || {};
      rows.push(['appid', esc(p.appid || p.id)]);
      rows.push(['前端界面', esc(p.entry || '—')]);
      rows.push(['权限', (p.permissions || []).join(' / ') || '未声明']);
      rows.push(['注册密钥', p.key_issued ?
        esc(p.key_env) + ' · 已签发（明文不回显）' : '未签发']);
      rows.push(['数据目录', esc(dirs.data_dir || '—')]);
      rows.push(['配置目录', esc(dirs.config_dir || '—')]);
    }
    var meta = rows.map(function (r) {
      return '<dt>' + r[0] + '</dt><dd>' + r[1] + '</dd>';
    }).join('');
    var defaultLink = '';
    if (p.protocol === 'comfyui' && p.enabled && !p.default && state.ready) {
      defaultLink = '<button class="btn ghost pm-default-link" type="button" data-act="default">设为默认执行端</button>';
    }
    var openLink = '';
    if (Number(p.version) >= 2 && !p.builtin && p.entry) {
      openLink = '<a class="btn ghost pm-default-link" href="/plugin/' +
        encodeURIComponent(p.appid || p.id) + '/">打开插件界面</a>';
    }
    var appsLink = Number(p.version) >= 2 && !p.builtin ?
      '<a class="btn ghost pm-default-link" href="/apps?source=plugin">查看插件提供的 AI 应用</a>' : '';
    // 渠道页管「哪几台机器」，应用页管「这个应用用哪个渠道」。
    var rootsLink = p.protocol === 'comfyui' ?
      '<a class="btn ghost pm-default-link" href="/channels">渠道与节点</a>' : '';
    host.innerHTML = '<h3>' + esc(p.name) + '<em class="pm-state ' + esc(p.state) + '">' +
      esc(p.label) + '</em></h3><dl class="pm-meta">' + meta + '</dl>' +
      '<p class="pm-desc">' + esc(p.description || '这个插件没有写说明。') + '</p>' +
      defaultLink + openLink + appsLink + rootsLink;
  }

  function renderActions() {
    var p = current();
    var box = $('#pluginActions');
    var buttons = box.querySelectorAll('[data-act]');
    Array.prototype.forEach.call(buttons, function (btn) {
      var act = btn.getAttribute('data-act');
      var usable = state.ready && !!p;
      if (act === 'toggle') {
        usable = usable && p.id !== 'builtin.comfyui';
        btn.textContent = p && p.enabled ? '停用插件' : '启用插件';
      }
      if (act === 'remove') usable = usable && !p.builtin;
      btn.disabled = !usable;
    });
  }

  async function load() {
    try {
      var d = await api('/api/channel-plugins');
      /* 本机 ComfyUI 合进「设置 → ComfyUI」那一栏（AGENTS 9.5 同一口径）：
         注册表里它仍是兜底执行端、仍是 resolve() 的真相源，一律不动；
         这里只是不把它当插件单列——地址/Token 在 ComfyUI 页已经能改，
         两处都摆一张卡只会让人以为是两个东西。 */
      state.plugins = (d.plugins || []).filter(function (p) {
        return p.id !== 'builtin.comfyui';
      });
      state.defaultId = d.default_id || '';
      if (!state.selected || !current()) state.selected = state.plugins.length ? state.plugins[0].id : '';
      var enabled = state.plugins.filter(function (p) { return !!p.enabled; }).length;
      var models = state.plugins.reduce(function (n, p) { return n + (Number(p.models) || 0); }, 0);
      $('#pluginCount').textContent = state.plugins.length + ' 个插件 · ' +
        enabled + ' 已启用 · ' + models + ' 项模型';
      renderList();
      renderDetail();
      renderActions();
      await loadEngine();
    } catch (e) {
      status('读取插件列表失败：' + e.message, 'error');
    }
  }

  /* 跳到 ComfyUI 设置：嵌在设置弹窗里时让父窗口切到 comfy 栏（不叠第二层），
     独立打开 /plugins 时才整页跳过去。 */
  function gotoComfy() {
    try {
      if (window.parent && window.parent !== window && window.parent.__settingsModal) {
        window.parent.__settingsModal.open('comfy');
        return;
      }
    } catch (e) { /* 跨域取不到父窗口就走整页跳转 */ }
    window.location.href = '/comfy-simple';
  }

  async function loadEngine() {
    try {
      var s = await api('/api/comfy-status');
      $('#engineText').textContent = (s.online ? '执行端在线' : '执行端离线') +
        ' · ' + (s.channel_name || '本机');
      $('#engineDot').classList.toggle('ok', !!s.online);
    } catch (e) {
      $('#engineText').textContent = '执行端状态未知';
    }
  }

  // ---------------------------------------------------------------- 导入

  async function inspectZip(file) {
    if (!file) return;
    if (!/\.zip$/i.test(file.name || '')) {
      toast('请选择 .zip 插件包', true);
      return;
    }
    state.zip = file;
    $('#dropHint').textContent = '正在校验 ' + file.name + ' …';
    status('正在校验 ' + file.name + ' …');
    try {
      var form = new FormData();
      form.append('file', file);
      var res = await fetch('/api/channel-plugins/install?confirm=0', { method: 'POST', body: form });
      var data = await res.json();
      if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
      state.preview = data.preview;
      showPreview(data.preview);
      $('#dropHint').textContent = '校验通过，等待确认';
      status('校验通过：' + data.preview.name + '（v' + data.preview.version + '），请在弹窗里确认导入');
    } catch (e) {
      $('#dropHint').textContent = '校验失败';
      status('导入失败：' + e.message, 'error');
      toast('导入失败：' + e.message, true);
    }
  }

  function showPreview(p) {
    var v2 = Number(p.version) >= 2;
    var dirs = p.default_dirs || {};
    var rows = [
      ['名称', esc(p.name) + '（' + esc(p.id) + '）'],
      ['版本', 'v' + esc(p.version) + (v2 ? ' · 自带前端界面' : '')],
      ['协议 / 适配器', esc(p.protocol)],
      ['能力', (p.capabilities || []).join(' / ') || '未声明'],
      ['模型', p.models + ' 项'],
      ['包内文件', p.files + ' 个 · ' + p.size_kb + ' KB'],
      ['SHA-256', esc(String(p.sha256 || '').slice(0, 24)) + '…']
    ];
    if (v2) {
      rows.push(['appid', esc(p.appid || '')]);
      rows.push(['入口页', esc(p.entry || '')]);
      rows.push(['权限', (p.permissions || []).join(' / ') || '未声明']);
    }
    var options = '';
    if (v2) {
      options = '<div class="pm-subhead">导入选项（留空用默认路径）</div>' +
        '<label class="pm-field"><span>数据存储路径</span>' +
        '<input id="pmDataDir" type="text" placeholder="' + esc(dirs.data_dir || '') + '"></label>' +
        '<label class="pm-field"><span>配置存储路径</span>' +
        '<input id="pmConfigDir" type="text" placeholder="' + esc(dirs.config_dir || '') + '"></label>' +
        '<label class="pm-check"><input id="pmOverwrite" type="checkbox">' +
        ' 覆盖同名 appid（停用旧插件并移入回收站）</label>' +
        '<p class="pm-muted">留空时数据落在运行数据目录；外部路径会做越界校验。' +
        '注册密钥由主程序生成，不在这里填写。</p>';
    }
    $('#previewBody').innerHTML = '<dl class="pm-preview-grid">' + rows.map(function (r) {
      return '<dt>' + r[0] + '</dt><dd>' + r[1] + '</dd>';
    }).join('') + '</dl>' + options + '<div class="pm-alert">' + esc(p.note || '') + '</div>';
    $('#previewMask').hidden = false;
    $('#previewModal').hidden = false;
  }

  async function confirmInstall() {
    if (!state.zip) return;
    try {
      var form = new FormData();
      form.append('file', state.zip);
      var dataDir = $('#pmDataDir');
      var configDir = $('#pmConfigDir');
      var overwrite = $('#pmOverwrite');
      if (dataDir) form.append('data_dir', dataDir.value.trim());
      if (configDir) form.append('config_dir', configDir.value.trim());
      var query = '/api/channel-plugins/install?confirm=1' +
        (overwrite && overwrite.checked ? '&overwrite=1' : '');
      var res = await fetch(query, { method: 'POST', body: form });
      var data = await res.json();
      if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
      closeModals();
      state.selected = data.id;
      state.zip = null;
      $('#dropHint').textContent = '等待导入';
      status('已安装 ' + data.id + '（未启用）：请先「打开插件设置」，再做「检查连接配置」。', 'ok');
      toast('插件已安装（未启用）');
      await load();
    } catch (e) {
      status('安装失败：' + e.message, 'error');
      toast('安装失败：' + e.message, true);
    }
  }

  // ---------------------------------------------------------------- 弹层

  function closeModals() {
    ['#previewMask', '#previewModal', '#settingsMask', '#settingsModal'].forEach(function (sel) {
      $(sel).hidden = true;
    });
  }

  async function openSettings() {
    var p = current();
    if (!p) return;
    try {
      var d = await api('/api/channel-plugins/' + encodeURIComponent(p.id) + '/settings');
      var fields = (d.schema || []).map(function (row) {
        var value = d.values ? d.values[row.key] : '';
        if (value == null) value = '';
        var control;
        if (row.type === 'select' && (row.options || []).length) {
          control = '<select data-key="' + esc(row.key) + '">' + row.options.map(function (o) {
            var v = typeof o === 'string' ? o : (o.value || '');
            var label = typeof o === 'string' ? o : (o.label || v);
            return '<option value="' + esc(v) + '"' + (String(value) === String(v) ? ' selected' : '') +
              '>' + esc(label) + '</option>';
          }).join('') + '</select>';
        } else {
          control = '<input data-key="' + esc(row.key) + '" type="' +
            (row.type === 'number' ? 'number' : 'text') + '" value="' + esc(value) +
            '" placeholder="' + esc(row.hint || '') + '">';
        }
        return '<label class="pm-field"><span>' + esc(row.label) +
          (row.required ? ' *' : '') + '</span>' + control +
          (row.hint ? '<small>' + esc(row.hint) + '</small>' : '') + '</label>';
      }).join('');
      $('#settingsBody').innerHTML = fields || '<div class="pm-alert">这个插件没有可配置项。</div>';
      $('#settingsMask').hidden = false;
      $('#settingsModal').hidden = false;
    } catch (e) {
      toast('读取设置失败：' + e.message, true);
    }
  }

  async function saveSettings() {
    var p = current();
    if (!p) return;
    var values = {};
    Array.prototype.forEach.call($('#settingsBody').querySelectorAll('[data-key]'), function (el) {
      values[el.getAttribute('data-key')] = el.value;
    });
    try {
      await api('/api/channel-plugins/' + encodeURIComponent(p.id) + '/settings', 'PUT', { settings: values });
      closeModals();
      status(p.name + ' 的插件设置已保存。', 'ok');
      toast('插件设置已保存');
      await load();
    } catch (e) {
      toast('保存失败：' + e.message, true);
    }
  }

  async function verify() {
    var p = current();
    if (!p) return;
    status('正在检查连接配置…');
    try {
      var d = await api('/api/channel-plugins/' + encodeURIComponent(p.id) + '/verify', 'POST', {});
      var detail = (d.checks || []).map(function (c) {
        return c.name + '：' + c.detail;
      }).join('；');
      status(detail + ' · ' + (d.note || ''), d.ok ? 'ok' : 'error');
      toast(d.note, !d.ok);
      await load();
    } catch (e) {
      status('检查失败：' + e.message, 'error');
      toast('检查失败：' + e.message, true);
    }
  }

  async function toggle() {
    var p = current();
    if (!p) return;
    var action = p.enabled ? 'disable' : 'enable';
    try {
      var d = await api('/api/channel-plugins/' + encodeURIComponent(p.id) + '/' + action, 'POST', {});
      status(d.note || (p.enabled ? '已停用' : '已启用'), 'ok');
      toast(d.note || '已更新');
      await load();
    } catch (e) {
      status((p.enabled ? '停用' : '启用') + '失败：' + e.message, 'error');
      toast('操作失败：' + e.message, true);
      await load();
    }
  }

  async function remove() {
    var p = current();
    if (!p || p.builtin) return;
    const okDel = window.siteConfirm
      ? await window.siteConfirm({
        title: '卸载插件',
        message: '确定卸载「' + p.name + '」？',
        note: '配置会移进回收站，之后重新导入 zip 就能恢复。',
        okText: '卸载', danger: true
      })
      : window.confirm('确定卸载「' + p.name + '」？配置会移进回收站，可以重新导入 zip 恢复。');
    if (!okDel) return;
    try {
      var d = await api('/api/channel-plugins/' + encodeURIComponent(p.id), 'DELETE');
      status(d.note || '已卸载', 'ok');
      state.selected = '';
      await load();
    } catch (e) {
      toast('卸载失败：' + e.message, true);
    }
  }

  async function setDefault() {
    var p = current();
    if (!p) return;
    try {
      var d = await api('/api/channels/default', 'POST', { id: p.id });
      status('默认执行端已切到 ' + p.name + '（' + d.base + '）', 'ok');
      await load();
    } catch (e) {
      toast('切换失败：' + e.message, true);
    }
  }

  async function exportConfig() {
    try {
      var d = await api('/api/channel-plugins/config');
      var body = JSON.stringify(d, null, 2);
      if (window.TingyinSave) {
        await window.TingyinSave.text(body, 'channel-plugins.json');
      } else {
        var blob = new Blob([body], { type: 'application/json' });
        var url = URL.createObjectURL(blob);
        var link = document.createElement('a');
        link.href = url;
        link.download = 'channel-plugins.json';
        link.click();
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      }
      status('配置已导出（不含密钥值，只有环境变量名）。', 'ok');
    } catch (e) {
      toast('导出失败：' + e.message, true);
    }
  }

  async function importConfig(file) {
    if (!file) return;
    try {
      var payload = JSON.parse(await file.text());
      var d = await api('/api/channel-plugins/config', 'POST', payload);
      status('配置已导入：恢复 ' + d.restored + ' 条设置与启用状态。', 'ok');
      await load();
    } catch (e) {
      toast('导入配置失败：' + e.message, true);
    }
  }

  // ---------------------------------------------------------------- 绑定

  function bind() {
    $('#btnPick').addEventListener('click', function () { $('#zipFile').click(); });
    var gotoBtn = $('#btnGotoComfy');
    if (gotoBtn) gotoBtn.addEventListener('click', gotoComfy);
    $('#zipFile').addEventListener('change', function (e) { inspectZip(e.target.files[0]); e.target.value = ''; });
    var zone = $('#dropZone');
    ['dragenter', 'dragover'].forEach(function (name) {
      zone.addEventListener(name, function (e) { e.preventDefault(); zone.classList.add('over'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
      zone.addEventListener(name, function (e) { e.preventDefault(); zone.classList.remove('over'); });
    });
    zone.addEventListener('drop', function (e) { inspectZip(e.dataTransfer.files[0]); });

    $('#pluginList').addEventListener('click', function (e) {
      var card = e.target.closest('.pm-card');
      if (!card) return;
      state.selected = card.getAttribute('data-id');
      renderList(); renderDetail(); renderActions();
    });
    $('#pluginDetail').addEventListener('click', function (e) {
      var btn = e.target.closest('[data-act="default"]');
      if (btn) setDefault();
    });
    $('#pluginActions').addEventListener('click', function (e) {
      var btn = e.target.closest('[data-act]');
      if (!btn || btn.disabled) return;
      var act = btn.getAttribute('data-act');
      if (act === 'settings') openSettings();
      else if (act === 'verify') verify();
      else if (act === 'toggle') toggle();
      else if (act === 'remove') remove();
    });
    $('#previewConfirm').addEventListener('click', confirmInstall);
    $('#settingsSave').addEventListener('click', saveSettings);
    $('#btnExportConfig').addEventListener('click', exportConfig);
    $('#btnImportConfig').addEventListener('click', function () { $('#configFile').click(); });
    $('#configFile').addEventListener('change', function (e) { importConfig(e.target.files[0]); e.target.value = ''; });
    Array.prototype.forEach.call(document.querySelectorAll('[data-act="close"]'), function (btn) {
      btn.addEventListener('click', closeModals);
    });
    ['#previewMask', '#settingsMask'].forEach(function (sel) {
      $(sel).addEventListener('click', closeModals);
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeModals();
    });
  }

  async function boot() {
    try {
      var info = await api('/api/status');
      state.ready = (info.features || []).indexOf('channel-plugins') >= 0;
      $('#appVersion').textContent = 'v' + (info.version || '0.1.0');
      if (info.author) $('#appAuthor').textContent = info.author;
    } catch (e) {
      state.ready = false;
    }
    if (!state.ready) {
      $('#backendAlert').hidden = false;
      status('后端未带 channel-plugins 能力，页面只读；请重启服务。', 'error');
    }
    await load();
    bind();
  }

  boot();
})();
