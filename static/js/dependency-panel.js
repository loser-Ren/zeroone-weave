/* 依赖清单面板：导入后说清「要哪些权重/节点、本机有没有、放哪里、能不能直接下」。
 *
 * 独立组件：任何导入流程拿到接口返回的 dependencies 都能
 *   window.__depsOpen(report, { title, appId })
 * 打开它。
 *
 * 下载来源来自 ComfyUI 官方约定——工作流节点的 `properties.models[]`
 * （name / url / directory）。面板只把清单里已有的 url 提交给后端，
 * 不搜索、不猜测；没有来源的条目只给「放入路径」，让用户自己拿文件。
 *
 * 样式运行时注入，版本戳走 window.__ASSET_V__（R16：源码不写死 ?v=）。
 */
(function () {
  'use strict';
  var doc = document;
  var root = window;

  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function mb(bytes) {
    var value = Number(bytes) || 0;
    if (value < 1024 * 1024) return Math.max(1, Math.round(value / 1024)) + ' KB';
    return (value / 1048576).toFixed(value < 10485760 ? 1 : 0) + ' MB';
  }

  var cssLoaded = false;
  function ensureCss() {
    if (cssLoaded) return;
    cssLoaded = true;
    var v = root.__ASSET_V__ || '';
    var link = doc.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/css/dependency-panel.css' + (v ? '?v=' + v : '');
    doc.head.appendChild(link);
  }

  var BADGE = {
    ready: ['已就绪', 'ready'], elsewhere: ['别处已有', 'info'],
    linked: ['已关联', 'ready'], missing: ['缺失', 'missing'],
    unknown: ['未检查', 'info']
  };

  function badge(status) {
    var item = BADGE[status] || ['?', 'info'];
    return '<span class="dp-badge dp-' + item[1] + '">' + item[0] + '</span>';
  }

  function sizeText(size) {
    if (!size || size <= 0) return '';
    return ' · 约 ' + mb(size);
  }

  function modelRow(item, appId) {
    var action = '';
    if (item.status === 'elsewhere' && item.found) {
      action = '<button class="dp-btn dp-mini" data-link="' + esc(item.file) +
        '" data-role="' + esc(item.role) + '" data-path="' + esc(item.found) +
        '">关联</button>';
    } else if (item.status === 'missing') {
      // 只有清单里带来源的才给下载：来源是包里/工作流里声明的，不靠猜
      action = item.url
        ? '<button class="dp-btn dp-mini dp-primary dp-dl" data-dl="' + esc(item.file) +
          '" data-role="' + esc(item.role) + '" data-url="' + esc(item.url) +
          '" data-dir="' + esc(item.dir || '') + '" data-sha="' + esc(item.sha256 || '') +
          '">下载</button>'
        : '<span class="dp-note">无下载来源</span>';
    }
    var detail = esc(item.dir || item.file) + sizeText(item.size);
    if (item.found) detail += ' · 本机：' + esc(item.found);
    else if (item.status === 'missing' && !item.url && item.source) {
      detail += ' · 来源：' + esc(item.source);
    }
    return '<div class="dp-row" data-row="' + esc(item.file) + '">' + badge(item.status) +
      '<div class="dp-row-main"><div class="dp-row-name">' + esc(item.file) + '</div>' +
      '<div class="dp-row-sub">' + detail + '</div>' +
      '<div class="dp-prog" data-prog hidden>' +
      '<div class="dp-bar"><i></i></div><span></span></div>' +
      '<div class="dp-row-err" data-err hidden></div></div>' + action + '</div>';
  }

  function nodeRow(item) {
    var detail = item.source
      ? esc(item.source)
      : '请到 ComfyUI 节点管理器按类名搜索';
    return '<div class="dp-row">' + badge(item.status) +
      '<div class="dp-row-main"><div class="dp-row-name">' + esc(item.class_type) + '</div>' +
      '<div class="dp-row-sub">' + detail + '</div></div></div>';
  }

  function section(title, rows, extra) {
    if (!rows.length) return '';
    return '<div class="dp-sec"><div class="dp-sec-title">' + esc(title) + ' · ' + rows.length +
      (extra || '') + '</div>' + rows.join('') + '</div>';
  }

  function downloadables(report) {
    return (report.models || []).filter(function (m) {
      return m.status === 'missing' && m.url;
    });
  }

  function buildBody(report, appId) {
    var models = report.models || [];
    var nodes = report.nodes || [];
    if (!models.length && !nodes.length) {
      return '<p class="dp-empty">这个应用没有声明外部模型或节点依赖，可以直接使用。</p>';
    }
    var s = report.summary || {};
    var tips = [];
    if (s.models_missing) tips.push(s.models_missing + ' 个权重缺失');
    if (s.models_elsewhere) tips.push(s.models_elsewhere + ' 个权重在别的目录已有');
    if (s.models_linked) tips.push(s.models_linked + ' 个已关联');
    if (!report.nodes_checked) tips.push('执行端没开，节点状态未检查');
    else if (s.nodes_missing) tips.push(s.nodes_missing + ' 个节点缺失');
    var head = tips.length
      ? '<div class="dp-tip">已扫描 ' + ((report.roots || []).length) +
        ' 个模型目录：' + esc(tips.join(' · ')) + '。缺失项不影响导入，可稍后补齐。</div>'
      : '<div class="dp-tip dp-tip-ok">依赖已全部就绪，可以直接生成。</div>';
    var todo = downloadables(report);
    var bulk = todo.length
      ? '<button class="dp-btn dp-mini" data-dlall>全部下载 · ' + todo.length + '</button>'
      : '';
    return head + section('模型权重', models.map(function (m) {
      return modelRow(m, appId);
    }), bulk) + section('自定义节点', nodes.map(nodeRow));
  }

  function makeModal() {
    var wrap = doc.createElement('div');
    wrap.className = 'dp-mask';
    wrap.innerHTML =
      '<div class="dp-modal" role="dialog" aria-modal="true">' +
      '<div class="dp-head"><div><div class="dp-title">依赖检查</div>' +
      '<div class="dp-subtitle" data-dp="subtitle"></div></div>' +
      '<button class="dp-x" data-dp="close" title="关闭">×</button></div>' +
      '<div class="dp-body" data-dp="body"></div>' +
      '<div class="dp-foot"><span class="dp-foot-note" data-dp="note">' +
      '缺失项可在应用里随时补齐</span>' +
      '<button class="dp-btn" data-dp="copy">复制清单</button>' +
      '<button class="dp-btn dp-primary" data-dp="close">完成</button></div>' +
      '</div>';
    return wrap;
  }

  function api(path, method, body) {
    return fetch(path, {
      method: method,
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (res.ok) return data;
        var detail = data && data.detail;
        var message = typeof detail === 'string' ? detail
          : (detail && detail.message) || ('HTTP ' + res.status);
        var err = new Error(message);
        err.detail = detail;
        throw err;
      });
    });
  }

  function open(report, meta) {
    meta = meta || {};
    ensureCss();
    var appId = meta.appId || '';
    var wrap = makeModal();
    var body = wrap.querySelector('[data-dp="body"]');
    var note = wrap.querySelector('[data-dp="note"]');
    wrap.querySelector('[data-dp="subtitle"]').textContent =
      (meta.title || '已导入的应用') + ' · 依赖关系';
    body.innerHTML = buildBody(report, appId);
    doc.body.appendChild(wrap);

    var polling = {};      // file → timer
    var running = 0;       // 正在下载的数量，用于批量按钮防重

    function close() {
      Object.keys(polling).forEach(function (key) { clearInterval(polling[key]); });
      polling = {};
      wrap.remove();
    }

    function row(file) {
      return body.querySelector('[data-row="' + (root.CSS && CSS.escape
        ? CSS.escape(file) : file) + '"]');
    }

    function setNote(text) { note.textContent = text; }

    function fail(file, message, detail) {
      var holder = row(file);
      if (!holder) return;
      var err = holder.querySelector('[data-err]');
      err.hidden = false;
      var prog = holder.querySelector('[data-prog]');
      prog.hidden = true;
      var btn = holder.querySelector('[data-dl]');
      if (btn) { btn.disabled = false; btn.textContent = '重试'; }
      if (detail && detail.code === 'exists') {
        // 同名冲突：覆盖 / 旧文件改名，两个都要用户明说，绝不替他决定
        err.innerHTML = esc(message) +
          '<span class="dp-conflict">' +
          '<button class="dp-btn dp-mini dp-primary" data-retry="overwrite" data-file="' +
          esc(file) + '">覆盖旧文件</button>' +
          '<button class="dp-btn dp-mini" data-retry="backup" data-file="' + esc(file) +
          '">旧文件改名备份</button>' +
          '<button class="dp-btn dp-mini" data-retry="cancel" data-file="' + esc(file) +
          '">取消</button></span>';
      } else {
        err.textContent = message;
      }
    }

    function succeed(file, job) {
      var dest = (job && job.dest) || '';
      report.models.forEach(function (m) {
        if (m.file === file) { m.status = 'ready'; m.found = dest || ''; }
      });
      var holder = row(file);
      if (holder) {
        holder.querySelector('[data-prog]').hidden = true;
        var err = holder.querySelector('[data-err]');
        err.hidden = true;
        var btn = holder.querySelector('[data-dl]');
        if (btn) btn.remove();
        var tag = holder.querySelector('.dp-badge');
        if (tag) { tag.className = 'dp-badge dp-ready'; tag.textContent = '已就绪'; }
        var sub = holder.querySelector('.dp-row-sub');
        if (sub) sub.textContent = '已下载到 ' + dest;
        if (job && job.backup) {
          err.hidden = false;
          err.textContent = '旧文件已改名备份为 ' + job.backup.split(/[\\/]/).pop();
        }
      }
      recount();
    }

    function recount() {
      var left = downloadables(report).length;
      var bulk = body.querySelector('[data-dlall]');
      if (bulk) {
        if (left) bulk.textContent = '全部下载 · ' + left;
        else bulk.remove();
      }
      if (!left && running === 0) setNote('权重已全部就位');
    }

    function poll(file, jobId) {
      polling[file] = setInterval(function () {
        api('/api/apps/dependencies/download/' + encodeURIComponent(jobId), 'GET')
          .then(function (job) {
            var holder = row(file);
            if (holder) {
              var prog = holder.querySelector('[data-prog]');
              prog.hidden = false;
              prog.querySelector('i').style.width = (job.percent || 0) + '%';
              prog.querySelector('span').textContent = job.total
                ? job.percent + '% · ' + mb(job.received) + ' / ' + mb(job.total) +
                  (job.mirror ? ' · 镜像' : '')
                : mb(job.received) + ' · ' + (job.state === 'running' ? '下载中' : job.state);
            }
            if (job.state === 'done') {
              clearInterval(polling[file]); delete polling[file];
              running = Math.max(0, running - 1);
              succeed(file, job);
            } else if (job.state === 'failed' || job.state === 'cancelled') {
              clearInterval(polling[file]); delete polling[file];
              running = Math.max(0, running - 1);
              fail(file, job.state === 'cancelled' ? '已取消，下次会从断点续传'
                : (job.error || '下载失败'));
              recount();
            }
          })
          .catch(function () { /* 网络抖动：下一轮再试 */ });
      }, 800);
    }

    function start(item, mode) {
      var holder = row(item.file);
      var btn = holder && holder.querySelector('[data-dl]');
      if (btn) { btn.disabled = true; btn.textContent = '准备…'; }
      if (holder) {
        var err = holder.querySelector('[data-err]');
        err.hidden = true;
        err.textContent = '';
        holder.querySelector('[data-prog]').hidden = false;
        holder.querySelector('[data-prog] span').textContent = '连接中…';
      }
      running += 1;
      return api('/api/apps/dependencies/download', 'POST', {
        file: item.file, role: item.role, url: item.url, dir: item.dir,
        sha256: item.sha256 || '', on_conflict: mode || 'skip'
      }).then(function (job) {
        if (btn) btn.textContent = mode === 'overwrite' ? '覆盖中'
          : (mode === 'backup' ? '下载中' : '下载中');
        poll(item.file, job.id);
      }).catch(function (e) {
        running = Math.max(0, running - 1);
        fail(item.file, e.message || '下载失败', e.detail);
        recount();
        throw e;
      });
    }

    function startAll() {
      // 串行：一次一个，别把带宽和磁盘同时打满；失败就跳过继续下一个
      var queue = downloadables(report).slice();
      (function next() {
        var item = queue.shift();
        if (!item) return;
        start(item).then(next, next);
      })();
    }

    wrap.addEventListener('click', function (ev) {
      if (ev.target === wrap || ev.target.closest('[data-dp="close"]')) { close(); return; }

      var link = ev.target.closest('[data-link]');
      if (link) {
        link.disabled = true;
        api('/api/apps/dependencies/relink', 'POST', {
          file: link.getAttribute('data-link'), role: link.getAttribute('data-role'),
          path: link.getAttribute('data-path')
        }).then(function () {
          report.models.forEach(function (m) {
            if (m.file === link.getAttribute('data-link')) {
              m.status = 'linked';
              m.found = link.getAttribute('data-path');
            }
          });
          body.innerHTML = buildBody(report, appId);
        }).catch(function (e) { link.disabled = false; alert('关联失败：' + e.message); });
        return;
      }

      var retry = ev.target.closest('[data-retry]');
      if (retry) {
        var name = retry.getAttribute('data-file');
        var mode = retry.getAttribute('data-retry');
        var picked = (report.models || []).filter(function (m) {
          return m.file === name;
        })[0];
        if (mode === 'cancel' || !picked) {
          var holder = row(name);
          var err = holder && holder.querySelector('[data-err]');
          if (err) { err.hidden = true; err.textContent = ''; }
          return;
        }
        start(picked, mode).catch(function () { /* 已显示在行内 */ });
        return;
      }

      var dl = ev.target.closest('[data-dl]');
      if (dl) {
        start({
          file: dl.getAttribute('data-dl'), role: dl.getAttribute('data-role'),
          url: dl.getAttribute('data-url'), dir: dl.getAttribute('data-dir'),
          sha256: dl.getAttribute('data-sha') || ''
        }).catch(function () { /* 已显示在行内 */ });
        return;
      }

      if (ev.target.closest('[data-dlall]')) startAll();
    });

    wrap.querySelector('[data-dp="copy"]').addEventListener('click', function () {
      var lines = [];
      (report.models || []).forEach(function (m) {
        var mark = m.status === 'missing' ? '缺' : (BADGE[m.status] || ['?'])[0];
        lines.push('[' + mark + '] ' + m.file + ' → 放入 ' + (m.dir || m.file) +
          (m.url ? ' · ' + m.url : ''));
      });
      (report.nodes || []).forEach(function (n) {
        lines.push('[节点 ' + (BADGE[n.status] || ['?'])[0] + '] ' + n.class_type +
          (n.source ? ' · ' + n.source : ''));
      });
      var text = lines.join('\n');
      var copyBtn = wrap.querySelector('[data-dp="copy"]');
      var done = function () { copyBtn.textContent = '已复制'; };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done);
      } else {
        var ta = doc.createElement('textarea');
        ta.value = text; doc.body.appendChild(ta); ta.select();
        try { doc.execCommand('copy'); } catch (e) { /* 忽略 */ }
        ta.remove(); done();
      }
    });
    return { close: close };
  }

  root.__depsOpen = open;
  root.__depsFromApp = function (appId, title) {
    if (!appId) return;
    api('/api/apps/' + encodeURIComponent(appId) + '/dependencies', 'GET')
      .then(function (report) { open(report, { title: title || appId, appId: appId }); })
      .catch(function () { /* 重查失败不打扰用户 */ });
  };
})();
