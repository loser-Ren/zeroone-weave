/* 执行端池组件：一份实现，两处挂载（AGENTS 9.5）
 *
 *   · /comfy-simple 的「执行端」段 —— 设置弹窗 ComfyUI 那一栏就是它（紧凑模式）
 *   · /channels 独立视图 —— 任务记录 / AI 应用 / 插件管理的深链还指到这里
 *
 * 为什么要抽出来：4.25 那版 ComfyUI 页只有一行「默认执行端 + 地址」，增删改还得跳
 * 另一页；用户口径「执行端全部放到 comfyui 设置里面」。搬整页进 iframe 会在设置
 * 弹窗里再套一层滚动（弹窗本身已经 iframe 了），复制一份表单又变成两处各长一半。
 * 所以把 ch-* 那套列表 / 表单 / 测试 / 显存收成可挂载组件，页面只决定挂在哪。
 *
 * 数据边界不变：真源仍是 `data/channels.json`，全部走 /api/exec-channels；
 * 组件自己不落盘任何东西，也不认环境变量。
 *
 * 用法：
 *   window.__execPool.mount(hostEl, { intro, foot, toast, onData })
 *     intro   —— 画顶部说明 + 三段计数（独立页用）
 *     foot    —— 画底部口径说明（独立页用）
 *     toast   —— (msg, bad) 提示；不传就用自带的浮层
 *     onData  —— (data) 每次刷新后回调，页面拿同一份数据更新自己的顶栏 / 摘要
 *   返回 { refresh() }
 */
(function () {
  'use strict';

  if (window.__execPool) return;

  var PH_URL = 'http://主机:8188 或云端镜像地址';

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

  /* ------------------------------- 地址工具 ------------------------------- */

  /* 与后端 plugin_spec.normalize_base 同口径：补协议、去尾斜杠，让用户看到最终地址 */
  function normalizeUrl(value) {
    var s = String(value || '').trim();
    if (!s) return '';
    if (!/^https?:\/\//i.test(s)) s = 'http://' + s;
    return s.replace(/\/+$/, '');
  }

  function hostOf(url) {
    try { return new URL(url).host || url; } catch (e) { return url; }
  }

  function tokenTag(has) {
    return has ? '<span class="ch-tag ok">已配 Token</span>' : '';
  }

  function gb(mb) { return (Number(mb || 0) / 1024).toFixed(1) + ' GB'; }

  /* ------------------------------- 表单 ------------------------------- */

  /* 外部 API 厂商已经搬到「模型接入」：这里只新建 ComfyUI 执行端。
     老数据里的 external 行仍然渲染（只读 + 删除），但不再提供新建入口——
     同一个厂商在两个页面各登记一次，正是 4.20 重新规划要消掉的东西。 */
  function externalMovedNote() {
    return '<p class="ch-hint">外部 API 厂商（根地址 + Key + 其下模型）统一在 ' +
      '<a href="/model-providers">模型接入</a> 登记；这里只管 ComfyUI 执行端。</p>';
  }

  function newRowHtml(r) {
    return '<div class="ch-node-row" data-row>' +
      '<input class="ch-node-url" placeholder="' + esc(PH_URL) + '" value="' + esc(r.url || '') + '">' +
      '<input class="ch-node-token" type="password" autocomplete="new-password"' +
        ' placeholder="Token（可选）" value="' + esc(r.token || '') + '">' +
      '<button class="btn ghost ch-test" type="button" data-act="test">测试</button>' +
      '<button class="btn ghost" type="button" data-act="del-row">移除</button>' +
      '</div>';
  }

  function pinnedRowHtml(r) {
    return '<div class="ch-node-row is-pinned" data-row data-key="' + esc(r.key) +
        '" data-url="' + esc(r.url) + '">' +
      '<div class="ch-node-main"><b>' + esc(hostOf(r.url)) + '</b>' +
        '<small>' + esc(r.url) + '</small></div>' +
      '<input class="ch-node-token" type="password" autocomplete="new-password"' +
        ' placeholder="Token（留空＝不改）" value="">' +
      '<button class="btn ghost ch-test" type="button" data-act="test">测试</button>' +
      '<button class="btn ghost" type="button" data-act="del-row">移除</button>' +
      '</div>';
  }

  function comfyFields(d, f) {
    var pinned = f.rows.filter(function (r) { return r.key; });
    var added = f.rows.filter(function (r) { return !r.key; });
    if (!added.length) added = [{ url: '', token: '' }];
    var local = (d.nodes || [])[0];
    return (pinned.length
        ? '<div class="ch-field"><label>这个渠道已挂的节点（移除只解绑，不会删掉机器）</label>' +
          '<div class="ch-pinned">' + pinned.map(pinnedRowHtml).join('') + '</div></div>'
        : '') +
      '<div class="ch-field"><label>' + (pinned.length ? '再加一台 ComfyUI' : 'ComfyUI 地址') + '</label>' +
        '<div class="ch-rows">' + added.map(newRowHtml).join('') + '</div>' +
        '<button class="btn ghost" type="button" data-act="add-row">＋ 再加一台（并发分流）</button></div>' +
      '<details class="ch-advanced"><summary>高级设置（一般用不到）</summary>' +
        '<div class="ch-advanced-grid">' +
          '<div class="ch-field"><label>总并发</label><input id="chConcurrency" type="number" min="1" max="32" value="' +
            esc(f.advanced.concurrency || 2) + '"></div>' +
          '<div class="ch-field"><label>负载策略</label><select id="chPolicy">' +
            '<option value="least_queue">最闲优先（推荐）</option>' +
            '<option value="round_robin">轮转</option>' +
            '<option value="weighted">加权轮转</option>' +
            '<option value="first_available">最少在运行</option></select></div>' +
          '<div class="ch-field"><label>请求超时（秒）</label><input id="chReq" type="number" min="5" max="600" value="' +
            esc((f.advanced.timeouts && f.advanced.timeouts.request) || 30) + '"></div>' +
        '</div></details>' +
      '<p class="ch-hint">地址由本机后端发起连接，所以要填<b>这台电脑能访问</b>的地址：本机就是 ' +
        (local ? '<code>' + esc(local.url) + '</code>' : '本机 ComfyUI 地址') +
        '，云端镜像就粘它给你的完整 URL。' +
        '填多台就自动分发到最闲的一台；已有应用不用改，跟随全局的会自动用上新默认渠道。</p>';
  }

  function externalFields(f) {
    var none = f.auth_type === 'none';
    return '<div class="ch-field"><label>渠道 id（英文，留空自动生成）</label>' +
        '<input id="chProviderId" maxlength="40" placeholder="自动：foo-cloud" value="' +
        esc(f.provider || '') + '"' + (f.mode === 'edit' ? ' disabled' : '') + '></div>' +
      '<div class="ch-field"><label>API 根地址</label>' +
        '<input id="chBase" placeholder="https://api.foo.com" value="' + esc(f.base || '') + '"></div>' +
      '<div class="ch-field-row">' +
        '<div class="ch-field"><label>认证类型</label><select id="chAuthType">' +
          '<option value="bearer"' + (f.auth_type === 'bearer' ? ' selected' : '') + '>Bearer Token（最常见）</option>' +
          '<option value="raw"' + (f.auth_type === 'raw' ? ' selected' : '') + '>自定义前缀</option>' +
          '<option value="none"' + (none ? ' selected' : '') + '>不需要认证</option></select></div>' +
        '<div class="ch-field"><label>API Key' +
          (f.mode === 'edit' ? '（留空＝不改）' : '') + '</label>' +
          '<input id="chKey" type="password" autocomplete="new-password"' +
          ' placeholder="直接粘贴 sk-xxxx，或填 env:FOO_API_KEY"></div>' +
      '</div>' +
      '<div class="ch-field-row"' + (none ? ' hidden' : '') + ' id="chAuthAdv">' +
        '<div class="ch-field"><label>请求头 Key（一般不用改）</label>' +
          '<input id="chHeader" value="' + esc(f.auth_header || 'Authorization') + '"></div>' +
        '<div class="ch-field"><label>前缀</label>' +
          '<input id="chPrefix" value="' + esc(f.auth_prefix || (f.auth_type === 'raw' ? '' : 'Bearer ')) + '"></div>' +
      '</div>' +
      '<div class="ch-inline-act"><button class="btn ghost ch-test" type="button" data-act="test-base">测试地址</button>' +
        '<small>只验地址通不通，不校验 Key。</small></div>' +
      '<p class="ch-hint">Key 直接粘贴即可：明文只写进本机运行数据目录（0600，不入版本库），配置里只留引用；' +
        '也可以填 <code>env:变量名</code> 让值留在环境变量里。建好渠道后，到「AI 应用 → 接入外部 API」登记模型。</p>';
  }

  function formHtml(state) {
    var f = state.form;
    var isEdit = f.mode === 'edit';
    var isExternal = f.protocol === 'external';
    return '<div class="ch-form"><h3>' + (isEdit ? (isExternal ? '编辑外部 API 渠道（已迁出）' : '编辑执行端')
        : '新建执行端') + '</h3>' +
      (isExternal ? '' : externalMovedNote()) +
      '<div class="ch-field"><label>渠道名称' +
        (!isEdit && !isExternal ? '（可留空）' : '') + '</label>' +
        '<input id="chName" maxlength="40" placeholder="' +
        (isExternal ? '例如：Foo 云' : '留空就用地址命名，例如 8.140.1.2:8188') +
        '" value="' + esc(f.name) + '"></div>' +
      (isExternal ? externalFields(f) : comfyFields(state.data, f)) +
      (!isEdit ? '<label class="ch-check"><input id="chDefault" type="checkbox"' +
        (f.set_default ? ' checked' : '') + '> 同时设为全局默认渠道</label>' : '') +
      '<div class="ch-form-acts">' +
        '<button class="btn primary" type="button" data-act="save">' +
          (state.retry ? '仍然保存' : '保存渠道') + '</button>' +
        '<button class="btn ghost" type="button" data-act="cancel">取消</button>' +
        (state.retry ? '<small class="ch-warn">地址刚才没测通，确认没问题就再点一次保存。</small>' : '') +
      '</div></div>';
  }

  /* --------------------------------- 卡片 --------------------------------- */

  function extBody(c) {
    var models = c.models || [];
    var head = '<p class="ch-hint">' + esc(c.base || c.note || '') +
      (c.configured ? ' · <span class="ch-ok">Key 已配置</span>'
                    : ' · <span class="ch-warn">还没配 Key</span>') + '</p>';
    if (!models.length) {
      return head + '<p class="ch-hint">还没有登记模型。外部 API 厂商与模型已统一到「模型接入」，' +
        '这里只保留历史的只读视图。</p>';
    }
    return head + '<div class="ch-models">' + models.map(function (m) {
      return '<span class="ch-model"><b>' + esc(m.label || m.id) + '</b>' +
        '<small>' + esc(m.capability || '') + '</small></span>';
    }).join('') + '</div>';
  }

  function nodeActs(n) {
    return '<div class="ch-node-acts">' +
      '<button class="btn ghost ch-vram-btn" type="button" data-act="vram" data-node="' +
        esc(n.key) + '">释放显存</button>' +
      '<span class="ch-vram" data-vram="' + esc(n.key) + '"></span></div>';
  }

  function cardHtml(c) {
    var isExternal = c.protocol === 'external';
    var nodes = c.live_nodes || [];
    return '<article class="ch-card' + (c.is_default ? ' is-default' : '') +
        (isExternal ? ' is-external' : '') + '">' +
      '<div class="ch-card-top"><b>' + esc(c.name) + '</b>' +
        '<span class="ch-tag' + (isExternal ? ' ext' : '') + '">' +
          (isExternal ? '外部 API' : 'ComfyUI') + '</span>' +
        '<span class="ch-tag">' + (isExternal ? esc(c.model_count || 0) + ' 个模型'
                                             : esc(c.node_count) + ' 个节点') + '</span>' +
        (c.is_default ? '<span class="ch-tag default">全局默认</span>' : '') +
        (c.builtin ? '<span class="ch-tag">内置</span>' : '') +
        (c.stale ? '<span class="ch-tag warn">有节点已失效</span>' : '') +
        '<div class="ch-card-acts">' +
          (isExternal ? '' : (!c.is_default ? '<button class="btn ghost" type="button" data-act="default" data-cid="' +
            esc(c.id) + '">设为全局默认</button>' : '')) +
          (isExternal ? '<a class="btn ghost" href="/model-providers">去模型接入</a>' : '') +
          (isExternal ? '' : '<button class="btn ghost" type="button" data-act="edit" data-cid="' + esc(c.id) + '">编辑</button>') +
          (!c.builtin ? '<button class="btn ghost" type="button" data-act="del" data-cid="' +
            esc(c.id) + '">删除</button>' : '') +
        '</div></div>' +
      (isExternal ? extBody(c)
        : (nodes.length ? '<div class="ch-nodes">' + nodes.map(function (n) {
            return '<div class="ch-node"><b>' + esc(hostOf(n.url)) + tokenTag(n.has_token) +
              '</b><small>' + esc(n.url) + '</small>' + nodeActs(n) + '</div>';
          }).join('') + '</div>' : '<p class="ch-hint">这个渠道还没有可用节点。</p>')) +
      '</article>';
  }

  /* --------------------------------- 说明块 --------------------------------- */

  function introHtml() {
    return '<div class="ch-intro"><div>' +
      '<h2>粘一个地址就能用：本机 ComfyUI 已经是默认执行端。</h2>' +
      '<p>执行端只回答一件事：<b>任务往哪台机器发</b>。一组 ComfyUI 节点可以填多个地址，' +
      '自动分发到最闲的一台。外部 API 厂商（根地址 + Key + 其下模型）不在这一页登记，统一去 ' +
      '<a href="/model-providers">模型接入</a>——那里是模型与协议的唯一边界。' +
      '应用默认跟随全局执行端；只有想让某个应用单独跑在指定机器上时，才去「AI 应用」页给它选。</p>' +
      '</div><div class="ch-stat">' +
      '<div><b data-stat="channels">0</b><span>执行端</span></div>' +
      '<div><b data-stat="nodes">0</b><span>ComfyUI 节点</span></div>' +
      '<div><b data-stat="default">—</b><span>全局默认</span></div>' +
      '</div></div>';
  }

  function footHtml() {
    return '<p class="ch-foot">ComfyUI 执行端的节点地址保存在内置 ComfyUI 插件的执行池里；' +
      '节点 Token 需要口令时才填，明文只写在本机运行数据目录（0600），配置里只留文件名引用。' +
      '历史上在这里建过的「外部 API 渠道」现在只读展示，模型与 Key 一律在「模型接入」维护。' +
      '需要改并发、调度策略、四档超时，去「高级调参」。</p>';
  }

  /* -------------------------------- 自带提示 -------------------------------- */

  function floatToast(msg, bad) {
    var el = document.getElementById('chToast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'chToast';
      el.className = 'ch-toast';
      el.hidden = true;
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.className = 'ch-toast' + (bad ? ' bad' : '');
    el.hidden = false;
    clearTimeout(floatToast._t);
    floatToast._t = setTimeout(function () { el.hidden = true; }, 4200);
  }

  /* ------------------------------- 生成并发 ------------------------------- */
  /* 并发属于「执行端」的能力：这台服务同时往几台机器压任务。所以控件跟着组件走，
     两处挂载（ComfyUI 设置 / 渠道页）都有，不各写一份表单（AGENTS 9.5）。
     真源在 app/gen_concurrency.py：模式只有 serial / parallel，serial 恒等于 1 条。 */
  function concHtml() {
    return '<div class="ch-conc">' +
      '<div class="ch-conc-row"><span class="ch-conc-key">生成并发</span>' +
        '<div class="ch-conc-seg">' +
          '<button class="ch-conc-btn" type="button" data-conc-mode="serial">串行</button>' +
          '<button class="ch-conc-btn" type="button" data-conc-mode="parallel">并发</button>' +
        '</div>' +
        '<input class="ch-conc-num" data-conc-num type="number" min="1" max="32" step="1"' +
          ' value="1" aria-label="同时生成的条数">' +
        '<span class="ch-conc-unit">条同时跑</span>' +
        '<span class="ch-conc-state" data-conc-state>—</span>' +
      '</div>' +
      '<p class="ch-conc-note" data-conc-note>读取中…</p></div>';
  }

  /* -------------------------------- 一个实例 -------------------------------- */

  function create(host, opts) {
    opts = opts || {};
    var state = { data: null, form: null, retry: false };
    var toast = typeof opts.toast === 'function' ? opts.toast : floatToast;

    function q(sel) { return host.querySelector(sel); }
    function qa(sel) { return Array.prototype.slice.call(host.querySelectorAll(sel)); }
    function stat(name, v) {
      var el = q('[data-stat="' + name + '"]');
      if (el) el.textContent = v;
    }

    host.classList.add('ch-pool');
    host.innerHTML = ''
      + (opts.intro ? introHtml() : '')
      + concHtml()
      + '<div class="ch-list-head"><div class="ch-head-main"><b>全部执行端</b>'
      + '  <span class="ch-count"></span></div>'
      + '  <button class="btn primary" type="button" data-act="new">＋ 新建执行端</button></div>'
      + '<div class="ch-form-host"></div>'
      + '<div class="ch-list"><div class="ch-empty">读取中…</div></div>'
      + (opts.foot ? footHtml() : '');

    /* ------------------------------ 并发控件 ------------------------------ */
    var conc = { mode: 'serial', limit: 1, last: 1, max: 32,
                 running: 0, waiting: 0, loaded: false };

    function textOf(sel, v) {
      var el = q(sel);
      if (el) el.textContent = v;
    }

    function concNote() {
      if (conc.mode === 'serial') {
        return '一次只跑一条，后面的在自己队列里等。最稳；16G 单卡建议就用这个。';
      }
      var nodes = ((state.data && state.data.nodes) || []).length;
      if (nodes <= 1) {
        return '只有 1 个执行端还开 ' + conc.limit + ' 条：同一台 ComfyUI 会同时接 ' +
          conc.limit + ' 条，显存不够时会一起 OOM。再接一台机器再调大更稳。';
      }
      return '最多同时往 ' + nodes + ' 个执行端压 ' + conc.limit +
        ' 条，按「最闲优先」分发；每台各接几条仍看执行端自己的上限。';
    }

    function paintConc(d) {
      conc.mode = d.mode === 'parallel' ? 'parallel' : 'serial';
      conc.limit = Math.max(1, Number(d.limit || 1));
      conc.last = Math.max(1, Number(d.last_parallel_limit || d.limit || 1));
      conc.max = Math.max(1, Number(d.max_limit || 32));
      conc.running = Number(d.running || 0);
      conc.waiting = Number(d.waiting || 0);
      conc.loaded = true;

      qa('[data-conc-mode]').forEach(function (b) {
        var on = b.getAttribute('data-conc-mode') === conc.mode;
        b.className = 'ch-conc-btn' + (on ? ' on' : '');
      });
      var num = q('[data-conc-num]');
      if (num) {
        num.max = String(conc.max);
        num.disabled = conc.mode !== 'parallel';
        /* 轮询刷新时别抢用户正在输入的那个框 */
        if (document.activeElement !== num) {
          num.value = String(conc.mode === 'parallel' ? conc.limit : 1);
        }
      }
      var st = q('[data-conc-state]');
      if (st) {
        var label = '在跑 ' + conc.running + '/' + conc.limit;
        if (conc.waiting > 0) label += ' · 排队 ' + conc.waiting;
        st.textContent = label;
        st.className = 'ch-conc-state' +
          (conc.waiting > 0 ? ' warn' : (conc.running > 0 ? ' ok' : ''));
      }
      textOf('[data-conc-note]', concNote());
    }

    async function loadConc() {
      try { paintConc(await api('/api/gen-concurrency')); }
      catch (e) { textOf('[data-conc-note]', '读不到并发设置：' + e.message); }
    }

    async function saveConc(mode, limit) {
      try {
        var d = await api('/api/gen-concurrency', 'PUT', { mode: mode, limit: limit });
        paintConc(d);
        toast(mode === 'parallel'
          ? ('已切成并发 ' + d.limit + ' 条，之后提交的任务按这个上限放行')
          : '已切成串行，一次只放一条');
      } catch (e) {
        toast('并发设置没存上：' + e.message, true);
        await loadConc();     /* 退回服务器上的真值，别让界面显示一个没生效的数字 */
      }
    }

    function render() {
      var d = state.data;
      if (!d) return;
      var rows = d.channels || [];
      var ext = rows.filter(function (c) { return c.protocol === 'external'; });
      stat('channels', rows.length);
      stat('nodes', (d.nodes || []).length);
      stat('default', d.default_name || '—');
      var cnt = q('.ch-count');
      if (cnt) {
        cnt.textContent = rows.length + ' 个' +
          (ext.length ? '（含 ' + ext.length + ' 个已迁出的外部 API）' : '');
      }
      var list = q('.ch-list');
      if (list) {
        list.innerHTML = rows.length
          ? rows.map(cardHtml).join('')
          : '<div class="ch-empty">还没有执行端，点「＋ 新建执行端」粘一个地址。</div>';
      }
      var fh = q('.ch-form-host');
      if (fh) fh.innerHTML = state.form ? formHtml(state) : '';
      if (state.form) {
        var policy = q('#chPolicy');
        if (policy) policy.value = state.form.advanced.load_policy || 'least_queue';
      }
      /* 执行端数量变了，「只有一台还开 N 条」那句提醒要跟着变 */
      if (conc.loaded) textOf('[data-conc-note]', concNote());
    }

    async function refresh() {
      state.data = await api('/api/exec-channels');
      render();
      if (typeof opts.onData === 'function') opts.onData(state.data);
      return state.data;
    }

    /* ----------------------------- 表单取值/提交 ----------------------------- */

    function rowValue(row, sel) {
      var el = row.querySelector(sel);
      return el ? String(el.value || '') : '';
    }

    function collectForm() {
      var f = state.form;
      f.name = (q('#chName') || {}).value || '';
      if (f.protocol === 'external') {
        f.provider = (q('#chProviderId') || {}).value || f.provider || '';
        f.base = (q('#chBase') || {}).value || '';
        f.auth_type = (q('#chAuthType') || {}).value || 'bearer';
        f.auth_key = (q('#chKey') || {}).value || '';
        f.auth_header = (q('#chHeader') || {}).value || 'Authorization';
        f.auth_prefix = (q('#chPrefix') || {}).value || '';
      } else {
        f.rows = qa('[data-row]').map(function (row) {
          var input = row.querySelector('.ch-node-url');
          return {
            key: row.getAttribute('data-key') || '',
            url: input ? normalizeUrl(input.value) : (row.getAttribute('data-url') || ''),
            token: rowValue(row, '.ch-node-token').trim()
          };
        });
        f.advanced = {
          load_policy: (q('#chPolicy') || {}).value || 'least_queue',
          concurrency: Number((q('#chConcurrency') || {}).value || 2),
          timeouts: { request: Number((q('#chReq') || {}).value || 30) }
        };
      }
      var def = q('#chDefault');
      f.set_default = !!(def && def.checked);
      return f;
    }

    function payload(f) {
      if (f.protocol === 'external') {
        var out = { protocol: 'external', name: f.name.trim(), provider: (f.provider || '').trim(),
                    base: f.base, auth_type: f.auth_type,
                    auth_header: f.auth_header, auth_prefix: f.auth_prefix };
        if ((f.auth_key || '').trim()) out.auth_key = f.auth_key.trim();
        if (f.mode === 'create') out.set_default = f.set_default;
        return out;
      }
      var body = {
        protocol: 'comfyui', name: f.name.trim(),
        nodes: f.rows.filter(function (r) { return r.key; }).map(function (r) { return r.key; }),
        new_nodes: f.rows.filter(function (r) { return !r.key && r.url; })
          .map(function (r) { return { url: r.url, token: r.token }; }),
        advanced: { load_policy: f.advanced.load_policy,
                    concurrency: f.advanced.concurrency,
                    timeouts: { request: f.advanced.timeouts.request } }
      };
      var tokens = f.rows.filter(function (r) { return r.key && r.token; })
        .map(function (r) { return { key: r.key, token: r.token }; });
      if (tokens.length) body.node_tokens = tokens;
      if (f.mode === 'create') body.set_default = f.set_default;
      return body;
    }

    /* 保存前先测一遍新地址：连不上就只提示，用户再点一次才真存 */
    async function preflight(rows) {
      var bad = [];
      for (var i = 0; i < rows.length; i++) {
        try {
          var out = await api('/api/exec-channels/test', 'POST',
            { url: rows[i].url, protocol: 'comfyui', token: rows[i].token || '' });
          if (!out.ok) bad.push(rows[i].url + ' · ' + out.detail);
        } catch (e) { bad.push(rows[i].url + ' · ' + e.message); }
      }
      return bad;
    }

    async function save() {
      var f = collectForm();
      if (f.protocol === 'external') {
        if (!f.name.trim()) { toast('给这个外部 API 渠道起个名字', true); return; }
        if (!(f.base || '').trim()) { toast('API 根地址必填', true); return; }
        if (f.mode === 'create' && f.auth_type !== 'none' && !(f.auth_key || '').trim()) {
          toast('填一下 API Key（直接粘贴即可，也可以填 env:变量名）', true); return;
        }
      } else {
        var news = f.rows.filter(function (r) { return !r.key && r.url; });
        var pinned = f.rows.filter(function (r) { return r.key; });
        if (!news.length && !pinned.length) { toast('填一个 ComfyUI 地址', true); return; }
        if (news.length && !state.retry) {
          toast('正在测试地址…');
          var bad = await preflight(news);
          if (bad.length) {
            state.retry = true;
            render();
            toast('连不上：' + bad[0] + '（确认要存就再点一次「仍然保存」）', true);
            return;
          }
          toast('地址通，正在保存…');
        }
      }
      try {
        var res = f.mode === 'create'
          ? await api('/api/exec-channels', 'POST', payload(f))
          : await api('/api/exec-channels/' + encodeURIComponent(f.cid), 'PUT', payload(f));
        var wasExternal = f.protocol === 'external';
        state.form = null;
        state.retry = false;
        await refresh();
        if (wasExternal) toast('外部 API 渠道已保存；到「AI 应用」里登记它的模型');
        else {
          var made = (res && res.channel) || '';
          var hit = (state.data.channels || []).filter(function (c) { return c.id === made; })[0];
          toast(hit ? '执行端「' + hit.name + '」已保存' : '执行端已保存');
        }
      } catch (e) { toast('保存失败：' + e.message, true); }
    }

    function blankForm(protocol) {
      return { mode: 'create', protocol: protocol || 'comfyui', name: '',
               rows: [], base: '', provider: '', auth_type: 'bearer', auth_key: '',
               auth_header: 'Authorization', auth_prefix: 'Bearer ',
               advanced: { load_policy: 'least_queue', concurrency: 2,
                           timeouts: { request: 30 } }, set_default: false };
    }

    function editForm(c) {
      if (c.protocol === 'external') {
        var f = blankForm('external');
        f.mode = 'edit'; f.cid = c.id; f.name = c.name;
        f.provider = c.provider || ''; f.base = c.base || '';
        f.auth_type = c.auth_type || 'bearer';
        f.auth_header = c.auth_header || 'Authorization';
        f.auth_prefix = c.auth_prefix || '';
        return f;
      }
      var g = blankForm('comfyui');
      g.mode = 'edit'; g.cid = c.id; g.name = c.name;
      g.rows = (c.live_nodes || []).map(function (n) {
        return { key: n.key, url: n.url, token: '' };
      });
      return g;
    }

    /* ------------------------------ 显存（按节点） ------------------------------ */

    /* 释放是异步生效的（ComfyUI 要等这一轮 idle），立刻读往往还是旧值。
     * 所以读几次：每次把实时读数写上去，空出大半就停，最多等 9 秒。 */
    async function vramWatch(key, el, tries) {
      if (!el) return;
      for (var i = 0; i < (tries || 6); i++) {
        try {
          var m = await api('/api/comfy/memory?node=' + encodeURIComponent(key));
          if (m && m.ok) {
            el.textContent = '空闲 ' + gb(m.free_mb) + ' / ' + gb(m.total_mb);
            el.title = '显存实时读数' + (m.device ? '（' + m.device + '）' : '') +
              (m.used_mb ? '，已占用 ' + gb(m.used_mb) : '');
            el.className = 'ch-vram ok';
            if (m.total_mb && m.free_mb / m.total_mb > 0.6) return;
          } else if (i === 0) {
            el.textContent = '';
            return;
          }
        } catch (e) { /* 读不到就少显示一块，不影响已完成的释放 */ }
        await new Promise(function (r) { setTimeout(r, 1500); });
      }
    }

    async function freeVram(btn, key) {
      var box = btn.closest('.ch-node');
      var nameEl = box ? box.querySelector('b') : null;
      var name = nameEl ? String(nameEl.textContent || '').trim() : key;
      var yes = window.confirm('释放「' + name + '」的显存？\n\n' +
        '· 只卸载模型权重，执行缓存保留\n' +
        '· 下次生成要重新加载模型，会慢一些\n' +
        '· 队列里还有任务时会自动跳过，不会打断它\n\n' +
        '这是整台机器级别的操作：如果还有别人在用这台 ComfyUI，会影响他们。');
      if (!yes) return;
      var prev = btn.textContent;
      btn.disabled = true;
      btn.textContent = '释放中…';
      try {
        var out = await api('/api/comfy/free', 'POST', { node: key, mode: 'unload' });
        var el = q('[data-vram="' + key + '"]');
        if (out.skipped) {
          toast(out.reason || '队列里有任务，已跳过', true);
          if (el) { el.textContent = '队列忙，已跳过'; el.className = 'ch-vram'; }
        } else if (!out.ok) {
          toast('释放失败：' + (out.reason || '未知原因'), true);
        } else {
          var after = out.after || {};
          var before = out.before || {};
          if (el && after.ok) {
            el.textContent = '空闲 ' + gb(after.free_mb) + ' / ' + gb(after.total_mb);
            el.className = 'ch-vram ok';
          }
          toast(after.ok && before.ok
            ? '已释放 · 空闲 ' + gb(before.free_mb) + ' → ' + gb(after.free_mb)
            : '已提交释放请求');
          vramWatch(key, el);
        }
      } catch (e) {
        toast('释放失败：' + e.message, true);
      }
      btn.disabled = false;
      btn.textContent = prev;
    }

    /* --------------------------------- 交互 --------------------------------- */

    function resetRetry() {
      if (!state.retry) return;
      state.retry = false;
      var btn = q('[data-act="save"]');
      if (btn) btn.textContent = '保存渠道';
      var tip = q('.ch-form-acts .ch-warn');
      if (tip) tip.remove();
    }

    host.addEventListener('click', async function (ev) {
      var seg = ev.target && ev.target.closest ? ev.target.closest('[data-conc-mode]') : null;
      if (seg) {
        var want = seg.getAttribute('data-conc-mode');
        if (want === conc.mode) return;
        /* 切回并发时用上次的数字，不让用户每次重填 */
        await saveConc(want, want === 'parallel' ? conc.last : 1);
        return;
      }
      var btn = ev.target && ev.target.closest ? ev.target.closest('[data-act]') : null;
      if (!btn) return;
      var act = btn.getAttribute('data-act');
      var cid = btn.getAttribute('data-cid') || '';
      try {
        if (act === 'new') {
          state.form = blankForm('comfyui');
          state.retry = false;
          render();
          var first = q('#chName');
          if (first) first.focus();
        } else if (act === 'type') {
          var proto = btn.getAttribute('data-proto');
          collectForm();
          if (state.form.protocol !== proto) {
            var keep = { name: state.form.name, set_default: state.form.set_default };
            state.form = blankForm(proto);
            state.form.name = keep.name;
            state.form.set_default = keep.set_default;
          }
          state.retry = false;
          render();
        } else if (act === 'cancel') {
          state.form = null; state.retry = false; render();
        } else if (act === 'add-row') {
          collectForm();
          var blank = { key: '', url: '', token: '' };
          var at = state.form.rows.map(function (r) { return !!r.key; }).lastIndexOf(true);
          state.form.rows.splice(at + 1, 0, blank);
          render();
        } else if (act === 'del-row') {
          collectForm();
          var row = btn.closest('[data-row]');
          var index = qa('[data-row]').indexOf(row);
          if (index >= 0) state.form.rows.splice(index, 1);
          render();
        } else if (act === 'test') {
          var line = btn.closest('[data-row]');
          var addr = line.getAttribute('data-url') || normalizeUrl(rowValue(line, '.ch-node-url'));
          if (!addr) { toast('先填地址再测试', true); return; }
          var token = rowValue(line, '.ch-node-token').trim();
          var prev = btn.textContent;
          btn.textContent = '测试中…';
          var out = await api('/api/exec-channels/test', 'POST',
            { url: addr, protocol: 'comfyui', token: token });
          btn.textContent = out.ok ? '连接成功' : '连不上';
          btn.className = 'btn ghost ch-test ' + (out.ok ? 'good' : 'bad');
          toast(out.url + ' · ' + out.detail + '（' + out.elapsed_ms + 'ms）', !out.ok);
          setTimeout(function () {
            btn.textContent = prev;
            btn.className = 'btn ghost ch-test';
          }, 2600);
        } else if (act === 'test-base') {
          var base = (q('#chBase') || {}).value || '';
          if (!base.trim()) { toast('先填 API 根地址', true); return; }
          var label = btn.textContent;
          btn.textContent = '测试中…';
          var res = await api('/api/exec-channels/test', 'POST',
            { url: base.trim(), protocol: 'external' });
          btn.textContent = label;
          toast(res.url + ' · ' + res.detail + '（' + res.elapsed_ms + 'ms）', !res.ok);
        } else if (act === 'save') {
          await save();
        } else if (act === 'default') {
          await api('/api/exec-channels/' + encodeURIComponent(cid) + '/default', 'POST', {});
          await refresh(); toast('已设为全局默认，跟随全局的应用立即生效');
        } else if (act === 'vram') {
          await freeVram(btn, btn.getAttribute('data-node') || '');
        } else if (act === 'edit') {
          var c = (state.data.channels || []).filter(function (x) { return x.id === cid; })[0];
          if (!c) return;
          state.form = editForm(c);
          state.retry = false;
          render();
        } else if (act === 'del') {
          await api('/api/exec-channels/' + encodeURIComponent(cid), 'DELETE');
          await refresh(); toast('执行端已删除；引用它的应用会回落到全局默认');
        }
      } catch (e) { toast('操作失败：' + e.message, true); }
    });

    /* 地址框失焦就补全协议，让用户看到最终要连的地址 */
    host.addEventListener('blur', function (ev) {
      var el = ev.target;
      if (el && el.classList && el.classList.contains('ch-node-url')) {
        var fixed = normalizeUrl(el.value);
        if (fixed !== el.value) el.value = fixed;
      }
    }, true);

    host.addEventListener('input', function (ev) {
      var el = ev.target;
      if (!el || !el.classList) return;
      if (el.classList.contains('ch-node-url') || el.classList.contains('ch-node-token')) resetRetry();
    });

    host.addEventListener('change', function (ev) {
      var el = ev.target;
      if (!el || !el.classList) return;
      if (el.hasAttribute && el.hasAttribute('data-conc-num')) {
        /* 数量只在失焦 / 回车时提交：边打字边存会把「1→12」存成两次请求，
           中间那次 limit=1 会把池子瞬间缩回一条。 */
        var n = Math.round(Number(el.value) || 1);
        n = Math.max(1, Math.min(conc.max, n));
        el.value = String(n);
        if (conc.mode === 'parallel' && n !== conc.limit) saveConc('parallel', n);
        return;
      }
      if (el.id === 'chAuthType') {
        var adv = q('#chAuthAdv');
        if (adv) adv.hidden = el.value === 'none';
      }
    });

    (async function boot() {
      loadConc().then(function () {
        /* 在跑 / 排队要能自己变：只在页面可见时轮询，看不见就别空打接口 */
        conc.timer = setInterval(function () {
          if (document.hidden) return;
          if (!document.body || !document.body.contains(host)) {
            clearInterval(conc.timer); conc.timer = 0; return;
          }
          loadConc();
        }, 5000);
      });
      try { await refresh(); }
      catch (e) {
        var list = q('.ch-list');
        if (list) {
          list.innerHTML = '<div class="ch-empty">读取失败：' + esc(e.message) +
            '（服务是旧进程时重启一次；接口在 /api/exec-channels）</div>';
        }
      }
    })();

    return {
      refresh: refresh,
      data: function () { return state.data; }
    };
  }

  window.__execPool = {
    mount: function (host, opts) {
      if (!host) return null;
      return create(host, opts);
    }
  };
})();
