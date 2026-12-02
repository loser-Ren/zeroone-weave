/* 示例插件界面：只经 postMessage 桥访问自己的配置与数据，不发起任何网络请求。 */
(function () {
  'use strict';

  var ctx = null;
  var booted = false;
  var seq = 0;
  var waits = Object.create(null);
  var currentModel = '';
  var currentTask = '';
  var timer = null;
  var currentSchema = {};

  function $(id) { return document.getElementById(id); }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function log(text) {
    var box = $('log');
    var stamp = new Date().toLocaleTimeString();
    box.textContent = ('[' + stamp + '] ' + text + '\n' + box.textContent)
      .split('\n').slice(0, 40).join('\n');
  }

  function fail(err) {
    log('失败：' + err.message);
    $('state').textContent = '桥接失败';
    $('state').className = 'pill bad';
  }

  function call(method, payload) {
    if (!ctx) { return Promise.reject(new Error('还没收到主程序握手')); }
    return new Promise(function (resolve, reject) {
      var id = 'q' + (++seq);
      waits[id] = { resolve: resolve, reject: reject };
      window.parent.postMessage({
        __libtv: 1, type: 'call', id: id,
        appid: ctx.appid, channel_id: ctx.channel_id,
        method: method, payload: payload || {}
      }, '*');
      window.setTimeout(function () {
        if (!waits[id]) { return; }
        delete waits[id];
        reject(new Error(method + ' 等待超时'));
      }, 10000);
    });
  }

  function text(id, value) { $(id).textContent = value; }

  function loadFactory() {
    return call('config.read', { rel: 'defaults.json' }).then(function (res) {
      var parsed;
      try { parsed = JSON.parse(res.content || '{}'); }
      catch (exc) { parsed = res.content || '{}'; }
      text('factory', res.exists ? JSON.stringify(parsed, null, 2) : '（包内没有这份配置）');
      text('factorySrc', res.source === 'runtime' ? '来源：我的配置' :
        res.source === 'package' ? '来源：包内出厂' : '来源：无');
    });
  }

  function loadUserConfig() {
    return call('config.read', { rel: 'user.json' }).then(function (res) {
      $('userConfig').value = res.content || '';
      text('configSrc', res.source === 'runtime' ? '已保存到我的配置目录' : '还没有保存过');
    });
  }

  function loadNotes() {
    return call('data.read', { rel: 'notes.json' }).then(function (res) {
      $('notes').value = res.content || '';
      text('dataSrc', res.exists ? '已保存到我的数据目录' : '还没有保存过');
    });
  }

  function loadModels() {
    return call('gen.models.read', {}).then(function (res) {
      var rows = res.models || [];
      if (!rows.length) { $('models').innerHTML = '<li>模型目录为空</li>'; return; }
      var html = rows.slice(0, 12).map(function (row) {
        return '<li><strong>' + esc(row.label || row.id || '未命名') + '</strong>' +
          '<span>' + esc(row.capability || '') + ' · ' + esc(row.billing || '') + '</span></li>';
      }).join('');
      if (res.total > 12) {
        html += '<li class="more">共 ' + esc(res.total) + ' 项，这里只显示前 12 项</li>';
      }
      $('models').innerHTML = html;
    });
  }

  function warn(err) {
    log('提示：' + (err && err.message ? err.message : err));
  }

  function hasPerm(name) {
    return ((ctx && ctx.permissions) || []).indexOf(name) >= 0;
  }

  /* apps.import 会把自动反推的参数 schema 回给插件；渲染成可编辑控件，
     提交时收进 vars。只传 prompt 会让工作流按原始大尺寸跑（带放大节点时
     真机实测 211 秒仍 running），参数可见可改才跑得动。 */
  function renderParams(schema) {
    currentSchema = schema || {};
    var names = Object.keys(currentSchema).filter(function (name) {
      var row = currentSchema[name] || {};
      var type = String(row.type || '').toLowerCase();
      return name !== 'prompt' && !row.hidden &&
        ['image', 'audio', 'video', 'file', 'slot'].indexOf(type) < 0;
    });
    var box = $('paramRows');
    if (!names.length) {
      box.innerHTML = '<span class="src">这份工作流没有可改的参数</span>';
      return;
    }
    box.innerHTML = names.map(function (name) {
      var row = currentSchema[name] || {};
      var isNum = String(row.type || '').toLowerCase() === 'number';
      var attrs = isNum
        ? ' type="number" step="' + esc(row.step == null ? 1 : row.step) + '"' +
          (row.min == null ? '' : ' min="' + esc(row.min) + '"') +
          (row.max == null ? '' : ' max="' + esc(row.max) + '"')
        : ' type="text"';
      return '<label class="mini" for="prm-' + esc(name) + '">' +
        esc(row.label || name) + '</label>' +
        '<input id="prm-' + esc(name) + '" data-param="' + esc(name) + '"' + attrs +
        ' value="' + esc(row.default == null ? '' : row.default) + '">';
    }).join('');
    log('已带出参数：' + names.join('、'));
  }

  function collectVars() {
    var vars = {};
    Array.prototype.forEach.call(
      document.querySelectorAll('#paramRows [data-param]'), function (el) {
        var name = el.getAttribute('data-param');
        var raw = String(el.value || '').trim();
        if (!raw) { return; }
        var row = currentSchema[name] || {};
        vars[name] = String(row.type || '').toLowerCase() === 'number'
          ? Number(raw) : raw;
      });
    return vars;
  }

  function doImport() {
    var raw = $('wfJson').value.trim();
    var slug = ($('wfSlug').value || 'demo').trim();
    if (!raw) { return Promise.reject(new Error('先粘贴工作流 JSON')); }
    if (!hasPerm('apps.import')) {
      return Promise.reject(new Error('这个插件没声明 apps.import 权限'));
    }
    $('importState').textContent = '正在引入…';
    return call('apps.import', {
      workflow: raw, slug: slug, title: '插件引入 · ' + slug
    }).then(function (res) {
      currentModel = res.model_id || '';
      renderParams(res.param_schema || {});
      $('importState').textContent = '已引入 ' + currentModel +
        '（参数：' + (res.params || []).join('、') + '）';
      $('btnSubmit').disabled = !hasPerm('gen.tasks.submit');
      log('引入成功：' + currentModel + '；工作流 ' + (res.workflow || ''));
    });
  }

  function stopPolling() {
    if (timer) { window.clearInterval(timer); timer = null; }
  }

  function renderTask(res) {
    var state = res.status || 'queued';
    $('taskState').textContent = (currentTask || '') + ' · ' + state +
      (res.error ? ' · ' + res.error : '');
    var rows = [];
    var result = res.result || {};
    Object.keys(result).forEach(function (kind) {
      (result[kind] || []).forEach(function (url) {
        rows.push('<li><strong>' + esc(kind) + '</strong><span>' +
          esc(url) + '</span></li>');
      });
    });
    $('taskResult').innerHTML = rows.length ? rows.join('') : '<li>暂无产物</li>';
    if (['succeeded', 'failed', 'cancelled'].indexOf(state) >= 0) {
      stopPolling();
      log('任务 ' + currentTask + ' 结束：' + state);
    }
  }

  function pollTask() {
    if (!currentTask || !hasPerm('gen.tasks.read')) { return; }
    call('gen.tasks.read', { task_id: currentTask }).then(renderTask).catch(warn);
  }

  function doSubmit() {
    if (!currentModel) {
      return Promise.reject(new Error('先把工作流引入成 AI 应用'));
    }
    if (!hasPerm('gen.tasks.submit')) {
      return Promise.reject(new Error('这个插件没声明 gen.tasks.submit 权限'));
    }
    return call('gen.tasks.submit', {
      model_id: currentModel, prompt: $('taskPrompt').value.trim(),
      vars: collectVars()
    }).then(function (res) {
      currentTask = res.task_id || '';
      $('taskState').textContent = currentTask + ' · ' + (res.status || 'queued');
      $('taskResult').innerHTML = '<li>任务已提交，等待产物…</li>';
      $('btnTaskRefresh').disabled = !hasPerm('gen.tasks.read');
      log('已提交任务 ' + currentTask + '，主程序里也能查：' + (res.task_url || ''));
      stopPolling();
      if (hasPerm('gen.tasks.read')) {
        timer = window.setInterval(pollTask, 2500);
        pollTask();
      }
    });
  }

  function readPackaged(rel) {
    return call('config.read', { rel: rel }).then(function (res) {
      if (!res.exists) { throw new Error('包内缺文件：' + rel); }
      return JSON.parse(res.content || '{}');
    });
  }

  function renderApps(res) {
    var rows = res.apps || [];
    if (!rows.length) {
      $('appList').innerHTML = '<li>还没有对外封装的应用</li>';
      return;
    }
    $('appList').innerHTML = rows.map(function (row) {
      return '<li><strong>' + esc(row.label || row.model_id) + '</strong>' +
        '<span>' + esc(row.output_kind || 'image') + ' · ' +
        (row.enabled ? '已上架' : '已下架') + ' · ' + esc(row.model_id || '') + '</span>' +
        '<button type="button" class="ghost mini-btn" data-revoke="' +
        esc(row.model_id || '') + '">撤下</button></li>';
    }).join('');
  }

  function loadApps() {
    if (!hasPerm('apps.list')) {
      $('appList').innerHTML = '<li>这个插件没声明 apps.list 权限</li>';
      return Promise.resolve();
    }
    return call('apps.list', {}).then(renderApps);
  }

  function loadAppContract() {
    return readPackaged('apps/t2i.json').then(function (decl) {
      $('appContract').textContent = JSON.stringify(decl, null, 2);
      text('packState', '包内契约：' + (decl.output_kind || 'image') +
        ' · ' + (decl.inputs || []).join('、'));
    });
  }

  function doPackImport() {
    if (!hasPerm('apps.import')) {
      return Promise.reject(new Error('这个插件没声明 apps.import 权限'));
    }
    $('packState').textContent = '正在封装…';
    return readPackaged('apps/t2i.json').then(function (decl) {
      return call('apps.import', {
        rel: 'workflows/sample-t2i.json', slug: 't2i',
        title: decl.label || '文生图 · 插件示例', app: decl, overwrite: true
      });
    }).then(function (res) {
      currentModel = res.model_id || currentModel;
      renderParams(res.param_schema || {});
      $('btnSubmit').disabled = !hasPerm('gen.tasks.submit');
      $('packState').textContent = '已封装 ' + currentModel;
      log('包内工作流已封装成 AI 应用：' + currentModel);
      return loadApps();
    });
  }

  function doRevoke(modelId) {
    if (!hasPerm('apps.revoke')) {
      return Promise.reject(new Error('这个插件没声明 apps.revoke 权限'));
    }
    return call('apps.revoke', { model_id: modelId }).then(function () {
      log('已撤下应用 ' + modelId);
      return loadApps();
    });
  }

  function loadAll() {
    Promise.all([loadFactory(), loadUserConfig(), loadNotes(), loadModels(),
                 loadAppContract(), loadApps()])
      .then(function () { log('初始数据读取完成'); })
      .catch(fail);
  }

  function onMessage(ev) {
    if (ev.source !== window.parent) { return; }
    var msg = ev.data;
    if (!msg || msg.__libtv !== 1) { return; }
    if (msg.type === 'hello') {
      if (!msg.appid || !msg.channel_id) { return; }
      ctx = { appid: msg.appid, channel_id: msg.channel_id,
              permissions: msg.permissions || [] };
      $('state').textContent = '沙箱已连接 · ' + msg.appid;
      $('state').className = 'pill ok';
      if (!booted) {
        booted = true;
        log('握手完成，可用接口：' + (msg.permissions || []).join(' / '));
        if (!hasPerm('apps.import')) {
          $('btnImport').disabled = true;
          $('importState').textContent = '这个插件没声明 apps.import 权限';
        }
        loadAll();
      }
      return;
    }
    if (msg.type !== 'result') { return; }
    var job = waits[msg.id];
    if (!job) { return; }
    delete waits[msg.id];
    if (msg.ok) { job.resolve(msg.data || {}); }
    else {
      log('接口返回错误：' + (msg.error || ''));
      job.reject(new Error(msg.error || '调用失败'));
    }
  }

  function bind(id, handler) { $(id).addEventListener('click', handler); }

  window.addEventListener('message', onMessage);
  bind('btnFactory', function () { loadFactory().catch(fail); });
  bind('btnConfigSave', function () {
    call('config.write', { rel: 'user.json', content: $('userConfig').value })
      .then(function () { log('配置已写入我的配置目录'); return loadUserConfig(); })
      .catch(fail);
  });
  bind('btnConfigLoad', function () { loadUserConfig().catch(fail); });
  bind('btnDataSave', function () {
    call('data.write', { rel: 'notes.json', content: $('notes').value })
      .then(function () { log('数据已写入我的数据目录'); return loadNotes(); })
      .catch(fail);
  });
  bind('btnDataLoad', function () { loadNotes().catch(fail); });
  bind('btnModels', function () { loadModels().catch(fail); });
  bind('btnPackImport', function () { doPackImport().catch(fail); });
  bind('btnAppList', function () { loadApps().catch(fail); });
  $('appList').addEventListener('click', function (ev) {
    var btn = ev.target.closest('[data-revoke]');
    if (btn) { doRevoke(btn.getAttribute('data-revoke')).catch(fail); }
  });
  bind('btnImport', function () { doImport().catch(fail); });
  bind('btnSubmit', function () { doSubmit().catch(fail); });
  bind('btnTaskRefresh', function () { pollTask(); });
  window.parent.postMessage({ __libtv: 1, type: 'ready' }, '*');
})();
