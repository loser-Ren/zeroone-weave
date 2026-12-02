/* 任务记录（任务中心）：所有渠道共用一本账。
 *
 * 这一屏只做四件事：
 *   1. 拉列表（关键词 / 状态 / 来源 / 时间范围）——后端 tasks.search 一份过滤实现；
 *   2. 渲染行：状态颜色、来源徽标、时长/积分等宽数字；
 *   3. 抽屉看一条的出入参 + 审计报文 + 状态流水（排错全靠它）；
 *   4. 还在跑的任务每 3 秒自动刷新（关掉就不再打扰）。
 *
 * 不做的事：不在这里拼任务号、不猜状态。异步任务的一切都以 /api/task-center 为准。
 */
(function () {
  'use strict';

  var API = '/api/task-center/tasks';
  var LEGACY_CANCEL = '/api/gen/tasks/';
  var PAGE_SIZE = 20;

  var state = {
    q: '', source: '', status: '', range: '', from: '', to: '',
    page: 0, limit: PAGE_SIZE,
    items: [], total: 0, summary: null,
    auto: true, timer: 0, loading: false,
    openId: '', detailBusy: false
  };

  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }

  function toast(msg, bad) {
    var el = $('toast');
    if (!el) return;
    el.textContent = msg;
    el.classList.toggle('err', !!bad);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.classList.remove('show'); }, bad ? 4600 : 2600);
  }

  /* ------------------------------ 格式化 ------------------------------ */

  function fmtTime(sec) {
    if (!sec) return '—';
    var d = new Date(sec * 1000);
    return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' '
      + pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  function fmtClock(sec) {
    if (!sec) return '—';
    var d = new Date(sec * 1000);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  /* 时长：<60s 给秒，<1h 给 m:ss，再长给 h:mm:ss —— 和 RunningHub 的读法一致 */
  function fmtDur(sec) {
    if (sec == null || sec === '') return '—';
    var s = Math.max(0, Math.round(Number(sec) || 0));
    if (s < 60) return s + 's';
    var m = Math.floor(s / 60), rest = s % 60;
    if (m < 60) return m + ':' + pad2(rest);
    return Math.floor(m / 60) + ':' + pad2(m % 60) + ':' + pad2(rest);
  }
  function fmtCost(v) {
    var n = Number(v || 0);
    return n ? (Math.round(n * 100) / 100).toString() : '—';
  }
  function isActive(row) {
    return row.status === 'queued' || row.status === 'submitting' || row.status === 'running';
  }
  function shortId(id) {
    var s = String(id || '');
    // task_ 前缀对人是噪声，留着反而挤掉真正区分的十六进制段
    s = s.replace(/^task_/, '');
    return s.slice(0, 10);
  }
  /* ------------------------------ 拉数据 ------------------------------ */

  function sinceOf() {
    var now = new Date();
    var day = 86400;
    if (state.range === 'today') {
      var start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      return Math.floor(start.getTime() / 1000);
    }
    if (state.range === '7' || state.range === '30') {
      return Math.floor(now.getTime() / 1000) - day * Number(state.range);
    }
    if (state.range === 'custom' && state.from) {
      var f = new Date(state.from + 'T00:00:00');
      if (!isNaN(f.getTime())) return Math.floor(f.getTime() / 1000);
    }
    return 0;
  }
  function untilOf() {
    if (state.range !== 'custom' || !state.to) return 0;
    var t = new Date(state.to + 'T00:00:00');
    if (isNaN(t.getTime())) return 0;
    return Math.floor(t.getTime() / 1000) + 86399;
  }

  function load() {
    if (state.loading) return;
    state.loading = true;
    var params = new URLSearchParams();
    if (state.q.trim()) params.set('q', state.q.trim());
    if (state.status) params.set('status', state.status);
    if (state.source) params.set('source', state.source);
    var since = sinceOf(), until = untilOf();
    if (since) params.set('since', since);
    if (until) params.set('until', until);
    params.set('limit', state.limit);
    params.set('offset', state.page * state.limit);

    fetch(API + '?' + params.toString(), { headers: { 'Accept': 'application/json' } })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .then(function (data) {
        state.loading = false;
        state.items = data.items || [];
        state.total = data.total || 0;
        state.summary = data.summary || null;
        renderRows();
        renderSummary();
        renderPager();
        scheduleAuto();
        // 抽屉开着的那条还在跑：静默换掉里面的流水，不打断阅读
        if (state.openId) {
          var row = findRow(state.openId);
          if (row && isActive(row)) loadDetail(state.openId, true);
        }
      })
      .catch(function (err) {
        state.loading = false;
        $('tcRows').innerHTML = '<tr><td colspan="8" class="tc-empty">读不到任务记录：'
          + esc(err.message || err) + '（服务重启后再刷一次）</td></tr>';
        $('tcCount').textContent = '读取失败';
        scheduleAuto(6000);
      });
  }

  function findRow(id) {
    for (var i = 0; i < state.items.length; i++) {
      if (state.items[i].task_id === id || state.items[i].id === id) return state.items[i];
    }
    return null;
  }

  function scheduleAuto(delay) {
    clearTimeout(state.timer);
    if (!state.auto) return;
    var active = state.summary && state.summary.active > 0;
    if (!active && !delay) return;                 // 没有在跑的任务就不打扰
    state.timer = setTimeout(load, delay || 3000);
  }

  /* ------------------------------ 渲染列表 ------------------------------ */

  function statusCell(row) {
    var cls = row.status || 'queued';
    var label = row.status_label || cls;
    if (row.status === 'failed' && row.cancelled) label = '已取消';
    var extra = '';
    if (row.interrupted) extra = '<i class="tc-badge bad">中断</i>';
    else if (row.retry_count) extra = '<i class="tc-badge">重试 ' + esc(row.retry_count) + '</i>';
    var prog = (isActive(row) && row.progress_text)
      ? '<small class="tc-prog">' + esc(row.progress_text) + '</small>' : '';
    return '<span class="tc-status-wrap"><span class="tc-status-line">'
      + '<span class="tc-status ' + esc(cls) + '"><i class="dot"></i>' + esc(label) + '</span>'
      + extra + '</span>' + prog + '</span>';
  }

  function durCell(row) {
    if (isActive(row)) {
      var elapsed = row.elapsed_s != null ? row.elapsed_s : 0;
      var p = row.progress || {};
      var text = p.text ? esc(p.text) : '运行中';
      return '<span class="tc-dur" title="' + text + '">' + fmtDur(elapsed) + '</span>';
    }
    return '<span class="tc-dur">' + fmtDur(row.run_s) + '</span>';
  }

  function actsCell(row) {
    var out = ['<button class="btn ghost" data-act="detail" data-id="' + esc(row.task_id) + '">详情</button>'];
    if (row.can_retry) {
      out.push('<button class="btn ghost" data-act="retry" data-id="' + esc(row.task_id) + '">重新生成</button>');
    }
    if (isActive(row)) {
      out.push('<button class="btn ghost danger" data-act="cancel" data-id="' + esc(row.task_id) + '">取消</button>');
    }
    return '<div class="tc-acts">' + out.join('') + '</div>';
  }

  function renderRows() {
    var body = $('tcRows');
    if (!state.items.length) {
      body.innerHTML = '<tr><td colspan="8" class="tc-empty">这个筛选条件下没有任务。'
        + '去画布或 AI 应用提一条，或把时间范围放开。</td></tr>';
      return;
    }
    var html = [];
    for (var i = 0; i < state.items.length; i++) {
      var row = state.items[i];
      var isErr = !!(row.error && row.status === 'failed');
      var sub = isErr ? row.error : row.prompt;
      html.push('<tr data-id="' + esc(row.task_id) + '">'
        + '<td><button class="tc-idbtn" type="button" data-act="copy" data-id="' + esc(row.task_id)
        + '" title="点击复制完整任务号：' + esc(row.task_id) + '"><span>' + esc(shortId(row.task_id)) + '</span></button></td>'
        + '<td class="tc-ts" title="发起于 ' + esc(fmtTime(row.created_at)) + '">' + fmtTime(row.created_at) + '</td>'
        + '<td><div class="tc-name"><b>' + esc(row.name || '—') + '</b>'
        + (sub ? '<small' + (isErr ? ' class="bad"' : '') + ' title="' + esc(sub) + '">' + esc(sub) + '</small>' : '') + '</div></td>'
        + '<td><span class="tc-src ' + esc(row.source) + '"'
        + (row.endpoint ? ' title="' + esc(row.endpoint) + '"' : '') + '>'
        + esc(row.source_label) + '</span></td>'
        + '<td>' + statusCell(row) + '</td>'
        + '<td>' + durCell(row) + '</td>'
        + '<td class="tc-cost">' + fmtCost(row.cost) + '</td>'
        + '<td>' + actsCell(row) + '</td>'
        + '</tr>');
    }
    body.innerHTML = html.join('');
  }

  function renderSummary() {
    var s = state.summary || {};
    var by = s.by_status || {};
    var done = (by.succeeded || 0) + (by.failed || 0);
    var rate = done ? Math.round(((by.succeeded || 0) / done) * 100) + '%' : '—';
    $('statTotal').textContent = s.count != null ? s.count : state.total;
    $('statActive').textContent = s.active || 0;
    $('statOk').textContent = rate;
    $('statCost').textContent = Math.round((s.cost || 0) * 100) / 100;
    $('tcCount').textContent = state.total ? ('共 ' + state.total + ' 条') : '暂无任务';
    $('tcSummary').innerHTML = '共 <b>' + (s.count || 0) + '</b> 条'
      + '<i>·</i> 成功 <b>' + (by.succeeded || 0) + '</b>'
      + '<i>·</i> 失败 <b>' + (by.failed || 0) + '</b>'
      + '<i>·</i> 运行中 <b>' + (s.active || 0) + '</b>'
      + '<i>·</i> 执行时长合计 <b>' + fmtDur(s.run_s) + '</b>'
      + '<i>·</i> 积分合计 <b>' + fmtCost(s.cost) + '</b>';
  }

  function renderPager() {
    var pages = Math.max(1, Math.ceil(state.total / state.limit));
    var page = Math.min(state.page, pages - 1);
    $('tcPager').innerHTML = '<span>' + state.limit + ' 条/页</span><span class="spacer"></span>'
      + '<span>第 <b>' + (state.total ? page + 1 : 0) + '</b> / ' + pages + ' 页</span>'
      + '<button class="btn ghost" type="button" data-act="prev"' + (page <= 0 ? ' disabled' : '') + '>上一页</button>'
      + '<button class="btn ghost" type="button" data-act="next"' + (page >= pages - 1 ? ' disabled' : '') + '>下一页</button>';
  }

  /* ------------------------------ 详情抽屉 ------------------------------ */

  function loadDetail(id, silent) {
    if (state.detailBusy && !silent) return;
    state.detailBusy = true;
    if (!silent) {
      $('tcDTitle').textContent = '任务详情';
      $('tcDSub').textContent = id;
      $('tcDBody').innerHTML = '<p class="tc-hint">读取中…</p>';
      $('tcDrawer').hidden = false;
    }
    fetch(API + '/' + encodeURIComponent(id), { headers: { 'Accept': 'application/json' } })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .then(function (data) {
        state.detailBusy = false;
        state.openId = id;
        renderDetail(data, silent);
      })
      .catch(function (err) {
        state.detailBusy = false;
        if (silent) return;
        $('tcDBody').innerHTML = '<p class="tc-err">读不到这条任务：' + esc(err.message || err) + '</p>';
      });
  }

  function kv(rows) {
    var html = ['<dl class="tc-kv">'];
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (!row || row[1] == null || row[1] === '') continue;
      html.push('<dt>' + esc(row[0]) + '</dt><dd' + (row[2] ? ' class="mono"' : '') + '>'
        + (row[3] ? row[1] : esc(row[1])) + '</dd>');
    }
    html.push('</dl>');
    return html.join('');
  }

  function jsonBlock(value, label) {
    var text = '';
    try { text = JSON.stringify(value, null, 2); } catch (e) { text = String(value); }
    if (!text || text === '{}' || text === 'null') text = '（空）';
    return '<h3><span>' + esc(label) + '</span><span class="spacer"></span>'
      + '<button class="btn ghost tc-mini" type="button" data-act="copy-json" data-json="'
      + esc(text) + '">复制</button></h3><pre class="tc-json">' + esc(text) + '</pre>';
  }

  function refsBlock(refs) {
    if (!refs || !refs.length) return '<p class="tc-hint">这条任务没有参考素材。</p>';
    var html = ['<div class="tc-thumbs">'];
    for (var i = 0; i < refs.length; i++) {
      var src = String(refs[i].src || '');
      var isUrl = /^(\/|https?:)/.test(src);
      html.push('<div class="tc-thumb" title="' + esc(src) + '">'
        + (isUrl && !/\.(mp4|webm|mov|mp3|wav|m4a)$/i.test(src)
          ? '<img src="' + esc(src) + '" alt="" loading="lazy">'
          : '<em style="position:static;background:none;color:var(--text3)">' + esc(refs[i].name || '素材') + '</em>')
        + '<em>' + esc(refs[i].kind || 'image') + '</em></div>');
    }
    html.push('</div>');
    return html.join('');
  }

  function fileNameOf(url) {
    var raw = String(url || '');
    var named = /[?&]filename=([^&]*)/.exec(raw);   // /api/view?filename=... 老记录
    if (named) {
      try { return decodeURIComponent(named[1]); } catch (e) { return named[1]; }
    }
    var name = raw.split('?')[0].split('/').pop() || '产物';
    try { return decodeURIComponent(name); } catch (e) { return name; }
  }
  /* 出参预览分型：items.kind 优先，URL 后缀兜底（老记录没有 kind）。
     text / file 不塞 <img>，否则浏览器显示一张破图，看着像产物丢了。 */
  function previewKind(kind, name) {
    var k = String(kind || '');
    if (k === 'video' || /\.(mp4|webm|mov|m4v)$/i.test(name)) return 'video';
    if (k === 'audio' || /\.(mp3|wav|flac|ogg|m4a|aac)$/i.test(name)) return 'audio';
    if (k === 'text' || /\.(txt|json|srt|vtt|md|csv)$/i.test(name)) return 'text';
    if (k === 'file') return 'file';
    return 'image';
  }

  /* 出参缩略图：每张都给显式的「预览 / 下载」两个入口。
     旧版整块是 <a target="_blank">，按钮塞进去会变成嵌套交互元素，
     点按钮还会顺带开新标签；这里改成 div 容器，各走各的事件。 */
  function outputsBlock(items, urls) {
    /* items 带 kind/name，outputs 里还会多出文本产物：两边合并去重，
       旧版「有 items 就完全丢掉 outputs」会让字幕/转写这类文本产物看不见。 */
    var list = [], seen = {};
    (items || []).forEach(function (item) {
      if (!item) return;
      var url = typeof item === 'string' ? item : String(item.url || '');
      if (!url || seen[url]) return;
      seen[url] = 1;
      list.push(typeof item === 'string' ? { url: url, name: fileNameOf(url) } : item);
    });
    (urls || []).forEach(function (u) {
      if (!u || seen[u]) return;
      seen[u] = 1;
      list.push({ url: u, name: fileNameOf(u) });
    });
    if (!list.length) return '<p class="tc-hint">没有产物（失败或还在跑）。</p>';
    var html = ['<div class="tc-thumbs tc-outs">'];
    for (var i = 0; i < list.length; i++) {
      var item = list[i], url = String(item.url || '');
      var name = String(item.name || fileNameOf(url));
      var kind = previewKind(item.kind, name);
      var media = kind === 'video'
        ? '<video src="' + esc(url) + '" muted playsinline preload="metadata"></video>'
        : kind === 'image'
          ? '<img src="' + esc(url) + '" alt="' + esc(name) + '" loading="lazy">'
          : '<span class="tc-out-icon">' + (kind === 'audio' ? '♪' : kind === 'text' ? '≡' : '▣') + '</span>'
            + '<span class="tc-out-name" title="' + esc(name) + '">' + esc(name) + '</span>';
      html.push('<div class="tc-thumb tc-out tc-out-' + kind + '" title="' + esc(name) + '">'
        + media + '<em>' + esc(kind) + '</em>'
        + '<div class="tc-out-acts">'
        + '<button type="button" class="tc-out-act" data-act="preview" data-url="' + esc(url)
        + '" data-kind="' + esc(kind) + '" data-name="' + esc(name)
        + '" title="预览 ' + esc(name) + '">预览</button>'
        + '<a class="tc-out-act" href="' + esc(url) + '" download="' + esc(name)
        + '" title="下载 ' + esc(name) + '">下载</a>'
        + '</div></div>');
    }
    html.push('</div>');
    return html.join('');
  }

  function timelineBlock(events) {
    if (!events || !events.length) return '<p class="tc-hint">这条任务是旧记录，没有留下状态流水。</p>';
    var html = ['<ul class="tc-timeline">'];
    for (var i = 0; i < events.length; i++) {
      var ev = events[i];
      html.push('<li class="' + esc(ev.status || '') + '">'
        + '<time>' + fmtClock(ev.at) + '</time>'
        + '<b>' + esc(ev.note || ev.status || '') + '</b></li>');
    }
    html.push('</ul>');
    return html.join('');
  }

  function renderDetail(data, silent) {
    var row = data.row || {};
    var io = data.io || { in: {}, out: {} };
    var audit = data.audit || {};
    $('tcDTitle').textContent = row.name || '任务详情';
    $('tcDSub').textContent = row.task_id || '';
    $('tcDrawer').hidden = false;

    var sections = [];

    sections.push('<div class="tc-sec">' + kv([
      ['状态', statusCell(row), true, true],
      ['来源', row.source_label, false, false],
      ['执行端', row.endpoint || '本机默认', false, false],
      ['模型', (row.name || '') + (row.model_id && row.model_id !== row.name ? '（' + row.model_id + '）' : '')],
      ['发起', fmtTime(row.created_at)],
      ['开始', row.started_at ? fmtTime(row.started_at) : ''],
      ['结束', row.finished_at ? fmtTime(row.finished_at) : ''],
      ['排队', row.queued_s != null ? fmtDur(row.queued_s) : ''],
      ['执行', row.run_s != null ? fmtDur(row.run_s) : (row.elapsed_s != null ? fmtDur(row.elapsed_s) + '（进行中）' : '')],
      ['积分', row.cost ? fmtCost(row.cost) : ''],
      ['远端任务', row.remote_task_id],
      ['快照', row.snapshot_id],
    ]) + '</div>');

    if (io.out && io.out.degraded) {
      sections.push('<div class="tc-sec"><h3>兜底产物（不是本次生成的）</h3><div class="tc-err">'
        + '这条任务按失败计：云端没有产出。'
        + esc(io.out.note || '这是该工作流预览里已有的成片，不是本次生成的')
        + (io.out.degraded_reason ? '<br>原因：' + esc(io.out.degraded_reason) : '')
        + '<br>下面的「出参」里挂着这条兜底视频，仅供下载参考。'
        + '</div></div>');
    }

    if (row.error) {
      sections.push('<div class="tc-sec"><h3>报错</h3><div class="tc-err">' + esc(row.error) + '</div></div>');
    }

    var inArgs = ['<div class="tc-sec"><h3>入参<span class="spacer"></span>'
      + '<button class="btn ghost tc-mini" type="button" data-act="copy-json" data-json="'
      + esc(JSON.stringify({ prompt: io.in.prompt, params: io.in.params, vars: io.in.vars,
        ui_options: io.in.ui_options, output_route: io.in.output_route }))
      + '">复制入参</button></h3>'];
    inArgs.push(kv([
      ['提示词', io.in.prompt],
      ['参数', io.in.params && Object.keys(io.in.params).length
        ? Object.keys(io.in.params).map(function (k) { return k + '=' + JSON.stringify(io.in.params[k]); }).join('  ')
        : ''],
      ['变量', io.in.vars && Object.keys(io.in.vars).length
        ? Object.keys(io.in.vars).map(function (k) { return k + '=' + JSON.stringify(io.in.vars[k]); }).join('  ')
        : ''],
      ['输出路由', io.in.output_route],
      ['工作流', io.in.workflow_name],
    ]));
    if (io.in.params && Object.keys(io.in.params).length) {
      inArgs.push(jsonBlock(io.in.params, '参数原文'));
    }
    if (io.in.vars && Object.keys(io.in.vars).length) {
      inArgs.push(jsonBlock(io.in.vars, '变量原文（seed 这类运行期变量）'));
    }
    if (io.in.ui_options && Object.keys(io.in.ui_options).length) {
      inArgs.push(jsonBlock(io.in.ui_options, '用户当时选的那份选项'));
    }
    inArgs.push('<h3><span>参考素材</span></h3>' + refsBlock(io.in.refs));
    if (io.in.workflow && Object.keys(io.in.workflow).length) {
      inArgs.push(jsonBlock(io.in.workflow, '最终 workflow（吃进 ComfyUI 的那一份）'));
    } else {
      inArgs.push('<p class="tc-hint">没有 workflow 快照：外部/云端任务发的是请求报文，见下面的「审计报文」。</p>');
    }
    inArgs.push('</div>');
    sections.push(inArgs.join(''));

    sections.push('<div class="tc-sec"><h3>出参</h3>'
      + outputsBlock(io.out.items, io.out.outputs)
      + (io.out.usage && Object.keys(io.out.usage).length ? jsonBlock(io.out.usage, '本次消耗') : '')
      + '</div>');

    var hasAudit = audit && (audit.request || audit.response);
    if (hasAudit) {
      sections.push('<div class="tc-sec"><h3>审计报文（已脱敏）</h3>'
        + jsonBlock(audit.request || {}, '发出去的请求')
        + jsonBlock(audit.response || {}, '对方返回')
        + '</div>');
    } else if (row.source === 'external' || row.source === 'cloud') {
      sections.push('<div class="tc-sec"><h3>审计报文</h3><p class="tc-hint">'
        + '这条外部任务没留下报文（提交阶段就失败了）。先看上面的报错，再去「渠道」页点一次「测试」。</p></div>');
    } else {
      /* local 与 comfy-cloud 都没有第三方报文：吃进引擎的那份在快照里。
         别写死「本机」——云端 ComfyUI 任务看这句话会以为跑错了机器。 */
      sections.push('<div class="tc-sec"><h3>审计报文</h3><p class="tc-hint">'
        + (row.source === 'comfy-cloud' ? '云端' : '本机')
        + ' ComfyUI 任务没有第三方报文：入参（提示词/参数/素材）加上面的最终 workflow，'
        + '就是这次吃进 ComfyUI 的全部内容。'
        + (row.endpoint ? ' 执行端：' + esc(row.endpoint) : '') + '</p></div>');
    }

    sections.push('<div class="tc-sec"><h3>状态流水</h3>' + timelineBlock(data.events) + '</div>');

    var actHtml = '<div class="tc-sec"><h3>操作</h3><div class="tc-acts">'
      + (row.can_retry ? '<button class="btn" data-act="retry" data-id="' + esc(row.task_id) + '">重新生成</button>' : '')
      + (isActive(row) ? '<button class="btn ghost danger" data-act="cancel" data-id="' + esc(row.task_id) + '">取消这条</button>' : '')
      + '<button class="btn ghost" data-act="copy" data-id="' + esc(row.task_id) + '">复制任务号</button>'
      + '</div></div>';
    sections.push(actHtml);

    var body = $('tcDBody');
    var keep = silent ? body.scrollTop : 0;
    body.innerHTML = sections.join('');
    if (silent) body.scrollTop = keep;
  }

  /* ------------------------------ 交互 ------------------------------ */

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { toast('已复制'); });
    }
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast('已复制'); } catch (e) { toast('复制失败', true); }
    document.body.removeChild(ta);
    return Promise.resolve();
  }

  function cancelTask(id) {
    fetch(LEGACY_CANCEL + encodeURIComponent(id) + '/cancel', { method: 'POST' })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        toast('已取消，执行端会收到停止请求');
        setTimeout(load, 300);
        if (state.openId === id) loadDetail(id, true);
      })
      .catch(function (err) { toast('取消失败：' + (err.message || err), true); });
  }

  function retryTask(id) {
    fetch(API + '/' + encodeURIComponent(id) + '/retry', { method: 'POST' })
      .then(function (res) {
        return res.json().then(function (data) { return { ok: res.ok, data: data, status: res.status }; });
      })
      .then(function (res) {
        if (!res.ok) {
          throw new Error((res.data && res.data.detail) || ('HTTP ' + res.status));
        }
        toast('已重新提交：' + shortId(res.data.task_id));
        state.page = 0;
        load();
      })
      .catch(function (err) { toast('重跑失败：' + (err.message || err), true); });
  }

  /* 出参预览灯箱：图片/视频/音频/文本都在抽屉上方看，不跳走也不另开标签。
     和 AI 应用页的 genLightbox 各管各的 DOM，互不抢事件。 */
  function previewBox() {
    var box = $('tcPreview');
    if (box) return box;
    box = document.createElement('div');
    box.id = 'tcPreview';
    box.className = 'tc-preview';
    box.hidden = true;
    box.innerHTML = '<div class="tc-preview-card" role="dialog" aria-label="出参预览">'
      + '<div class="tc-preview-bar"><b class="tc-preview-name"></b><span class="spacer"></span>'
      + '<a class="tc-mini tc-preview-dl" href="#" download>下载原文件</a>'
      + '<button type="button" class="tc-mini" data-act="preview-close" title="关闭（Esc）">关闭 ×</button>'
      + '</div><div class="tc-preview-stage">'
      + '<img class="tc-preview-img" alt="出参预览">'
      + '<video class="tc-preview-video" controls playsinline preload="metadata"></video>'
      + '<audio class="tc-preview-audio" controls preload="metadata"></audio>'
      + '<pre class="tc-preview-text"></pre>'
      + '<div class="tc-preview-other">这个文件不能在线预览，请下载后查看。</div>'
      + '</div></div>';
    document.body.appendChild(box);
    box.addEventListener('click', function (ev) {
      if (ev.target === box || (ev.target.closest && ev.target.closest('[data-act="preview-close"]'))) {
        closePreview();
      }
    });
    return box;
  }

  function closePreview() {
    var box = $('tcPreview');
    if (!box || box.hidden) return;
    box.hidden = true;
    ['video', 'audio'].forEach(function (tag) {
      var el = box.querySelector('.tc-preview-' + tag);
      if (el) { try { el.pause(); } catch (e) {} el.removeAttribute('src'); }
    });
    var text = box.querySelector('.tc-preview-text');
    if (text) text.textContent = '';
  }

  function openPreview(url, kind, name) {
    var box = previewBox();
    var img = box.querySelector('.tc-preview-img');
    var video = box.querySelector('.tc-preview-video');
    var audio = box.querySelector('.tc-preview-audio');
    var text = box.querySelector('.tc-preview-text');
    var other = box.querySelector('.tc-preview-other');
    var dl = box.querySelector('.tc-preview-dl');
    var label = name || fileNameOf(url);
    box.querySelector('.tc-preview-name').textContent = label;
    dl.href = url;
    dl.setAttribute('download', label);
    [img, video, audio, text, other].forEach(function (el) { el.hidden = true; });
    if (kind === 'video') {
      video.src = url; video.hidden = false;
    } else if (kind === 'audio') {
      audio.src = url; audio.hidden = false;
    } else if (kind === 'text') {
      text.textContent = '读取中…';
      text.hidden = false;
      fetch(url, { headers: { 'Accept': 'text/plain' } })
        .then(function (res) {
          if (!res.ok) throw new Error('HTTP ' + res.status);
          return res.text();
        })
        .then(function (body) { text.textContent = body; })
        .catch(function (err) { text.textContent = '读不到文本：' + (err.message || err); });
    } else if (kind === 'file') {
      other.hidden = false;
    } else {
      img.src = url; img.hidden = false;
    }
    box.hidden = false;
  }

  function bind() {
    var q = $('tcQ');
    var timer = 0;
    q.addEventListener('input', function () {
      // 输入即筛，但别每敲一个字就打一次后端
      clearTimeout(timer);
      timer = setTimeout(function () { state.q = q.value; state.page = 0; load(); }, 300);
    });
    q.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { clearTimeout(timer); state.q = q.value; state.page = 0; load(); }
    });

    $('tcSource').addEventListener('change', function () {
      state.source = this.value; state.page = 0; load();
    });
    $('tcStatus').addEventListener('change', function () {
      state.status = this.value; state.page = 0; load();
    });
    $('tcRange').addEventListener('change', function () {
      state.range = this.value;
      $('tcDates').hidden = this.value !== 'custom';
      state.page = 0;
      load();
    });
    ['tcFrom', 'tcTo'].forEach(function (id) {
      $(id).addEventListener('change', function () {
        state.from = $('tcFrom').value;
        state.to = $('tcTo').value;
        state.page = 0;
        load();
      });
    });
    $('tcQuery').addEventListener('click', function () {
      state.q = q.value; state.page = 0; load();
    });
    $('tcReset').addEventListener('click', function () {
      state.q = ''; state.source = ''; state.status = ''; state.range = '';
      state.from = ''; state.to = ''; state.page = 0;
      q.value = ''; $('tcSource').value = ''; $('tcStatus').value = '';
      $('tcRange').value = ''; $('tcDates').hidden = true;
      $('tcFrom').value = ''; $('tcTo').value = '';
      load();
    });
    $('tcRefresh').addEventListener('click', function () { load(); });
    $('tcAuto').addEventListener('click', function () {
      state.auto = !state.auto;
      this.textContent = '自动刷新 · ' + (state.auto ? '开' : '关');
      this.setAttribute('aria-pressed', state.auto ? 'true' : 'false');
      if (state.auto) load(); else clearTimeout(state.timer);
    });

    document.addEventListener('click', function (e) {
      var act = e.target.closest ? e.target.closest('[data-act]') : null;
      if (!act) return;
      var kind = act.getAttribute('data-act');
      var id = act.getAttribute('data-id') || '';
      if (kind === 'close') { closePreview(); $('tcDrawer').hidden = true; state.openId = ''; return; }
      if (kind === 'detail') { loadDetail(id); return; }
      if (kind === 'retry') { retryTask(id); return; }
      if (kind === 'cancel') { cancelTask(id); return; }
      if (kind === 'copy') { copyText(id); return; }
      if (kind === 'copy-json') { copyText(act.getAttribute('data-json') || ''); return; }
      if (kind === 'preview') {
        openPreview(act.getAttribute('data-url') || '', act.getAttribute('data-kind') || 'image',
          act.getAttribute('data-name') || '');
        return;
      }
      if (kind === 'preview-close') { closePreview(); return; }
      if (kind === 'prev') { if (state.page > 0) { state.page -= 1; load(); } return; }
      if (kind === 'next') { state.page += 1; load(); return; }
    });

    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      var box = $('tcPreview');
      if (box && !box.hidden) { closePreview(); return; }   // 先关灯箱，抽屉留着
      if (!$('tcDrawer').hidden) {
        closePreview();
        $('tcDrawer').hidden = true;
        state.openId = '';
      }
    });
  }

  /* 页面首帧：先画空表（不是「读取中」转圈），再拉数据 */
  bind();
  load();
})();
