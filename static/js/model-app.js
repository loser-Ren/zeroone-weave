/* hardcode-audit: ui-form —— 结果分组是界面形态；审计跳过，新增模型/模板清单不在此列 */
/* 模型应用详情页：像用 App 一样跑一个接入的模型。
 * 左边表单完全按目录里的声明渲染（params / inputs），右边是效果示例与运行结果。
 * 提交走 /api/gen/tasks（与画布、外部脚本同一条契约），不做任何节点号猜测。 */
(function () {
  'use strict';

  var $ = function (sel) { return document.querySelector(sel); };
  var KIND_LABEL = { video: '视频', image: '图片', audio: '音频' };
  var SLOT_LABEL = { images: '参考图', videos: '参考视频', audios: '参考音频' };
  /* 同一份 Qwen2.1 Turbo 九步工作流的五种玩法。切模式只是换模型 id，
     参数表/参考槽由各自目录条目渲染，不在这里复制第二套表单。 */
  var QWEN_TURBO_MODES = [
    ['t2i', '生图'], ['edit', '多图编辑'], ['inpaint', '局部重绘'],
    ['remove', '元素移除'], ['outpaint', '扩图']
  ];
  var SLOT_BUCKETS = ['images', 'videos', 'audios'];
  /* 产物格式不一样，必须分类渲染：视频/图片/音频各自有播放器，文本与其余文件给出处。 */
  var RESULT_GROUPS = [
    { key: 'videos', label: '视频' },
    { key: 'images', label: '图片' },
    { key: 'audios', label: '音频' },
    { key: 'texts', label: '文本' },
    { key: 'files', label: '其它文件' }
  ];
  var ITEM_KIND_GROUP = { image: 'images', video: 'videos', audio: 'audios',
    text: 'texts', file: 'files' };
  var MODE_TEXT = {
    image: { run: '生成图片', hint: '填好左边，点「生成图片」',
      prompt: '比如：时尚杂志海报，冷色调，专业布光' },
    video: { run: '生成视频', hint: '填好左边，点「生成视频」',
      prompt: '比如：镜头缓慢推近，女孩回头，海边逆光' },
    audio: { run: '生成音频', hint: '填好左边，点「生成音频」',
      prompt: '比如：温柔女声念白，慢速，带一点气声' }
  };

  /* lastRun：提交那一刻的提示词/参数快照。生成结果要「存到资产」时用它，
     不读当前表单（用户可能已经改了提示词，存进去的就对不上这张图）。
     taskId：本次提交的任务号，取消要认它（超时后页面不再等，任务还在后台跑，这时也得能停）。 */
  var state = { model: null, slots: {}, running: false, lastRun: null, runChannel: '',
    taskId: '', cancelBusy: false, recentTasks: [] };

  function toast(msg, isErr) {
    var el = $('#toast');
    el.textContent = msg;
    el.classList.toggle('err', !!isErr);
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.classList.remove('show'); }, isErr ? 5200 : 2400);
  }

  async function api(url, opt) {
    var res = await fetch(url, opt || {});
    var data = null;
    try { data = await res.json(); } catch (e) { /* 空响应 */ }
    if (!res.ok) {
      var detail = data && data.detail;
      throw new Error(typeof detail === 'string' ? detail : '请求失败（' + res.status + '）');
    }
    return data || {};
  }

  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  /* 槽位副标题：云端工作流的槽是「58.image」这种节点键，直接摆出来像报错，
     统一写成「节点 58」；其余契约名（start_image 之类）原样显示。 */
  function slotText(slot) {
    if (!slot) return '由后端按契约顺序接入';
    if (slot === 'input_image') return '底图 · 透明区=要改的区域';
    if (slot === 'ref_image_2') return '参考图 2（可选）';
    if (slot === 'ref_image_3') return '参考图 3（可选）';
    var matched = /^(\d+)(?:\.\w+)?$/.exec(String(slot));
    return matched ? '节点 ' + matched[1] : String(slot);
  }

  /* ----------------------------- 启动 ----------------------------- */

  async function boot() {
    var qs = new URLSearchParams(location.search);
    var id = qs.get('id') || '';
    if (!id) return notFound();
    try {
      var data = await api('/api/gen/models');
      var model = (data.models || []).find(function (row) { return row.id === id; });
      if (!model) return notFound();
      // 从模板跳转过来时带 prompt/negative/width/height：写进对应 param 的 default，
      // 复用既有渲染逻辑预填，用户看到的就是模板生成好的提示词。
      var prefill = { prompt: 'prompt', negative: 'negative_prompt',
                      width: 'width', height: 'height' };
      Object.keys(prefill).forEach(function (key) {
        var value = qs.get(key);
        var name = prefill[key];
        if (value && model.params && model.params[name]) {
          model.params[name].default = /^(width|height)$/.test(name) ? Number(value) || model.params[name].default : value;
        }
      });
      state.model = model;
      renderModel();
      loadRunChannels();
      bindRecent();
      loadRecent();
    } catch (e) {
      toast(e.message, true);
      notFound();
    }
  }

  /* 调试运行的执行渠道只选本次：选项来自 /api/app-exec（和上一页同一份配置），
     选中值放 state.runChannel，提交时作为 channel_id 带过去，后端临时展开不落盘。
     刷新页面就回到应用自己的设置；要长期改去上一页保存。 */
  async function loadRunChannels() {
    var sel = $('#runChannelSelect');
    var hint = $('#runChannelHint');
    if (!sel) return;
    var link = $('#execSaveLink');
    if (link && state.model) {
      link.href = '/apps?focus=' + encodeURIComponent(state.model.id);
    }
    state.runChannel = '';
    try {
      var d = await api('/api/app-exec?model_id=' + encodeURIComponent(state.model.id));
      var channels = (d.channels || []).filter(function (c) {
        return c.protocol !== 'external';
      });
      var current = d.channel_name || d.effective_channel || '应用默认';
      var opts = ['<option value="">跟随应用设置（' + esc(current) + '）</option>'];
      channels.forEach(function (c) {
        opts.push('<option value="' + esc(c.id) + '">' + esc(c.name) +
          ' · ' + esc(c.node_count) + ' 台</option>');
      });
      sel.innerHTML = opts.join('');
      sel.value = '';
      sel.disabled = false;
      if (hint) hint.textContent = '本次将用：' + current + '（只影响这一次运行）。';
      sel.onchange = function () {
        state.runChannel = sel.value;
        var picked = channels.filter(function (c) { return c.id === sel.value; })[0];
        if (hint) {
          hint.textContent = '本次将用：' +
            (picked ? picked.name + ' · ' + picked.node_count + ' 台' : current) +
            '（只影响这一次运行）。';
        }
      };
    } catch (e) {
      sel.innerHTML = '<option value="">跟随应用设置</option>';
      sel.disabled = true;
      if (hint) hint.textContent = '渠道信息读取失败：' + e.message + '；本次按应用默认执行。';
    }
  }

  /* ----------------------------- 最近任务（任务审计入口） ----------------------------- */

  var STATUS_TEXT = { queued: '排队中', submitting: '提交中', running: '运行中',
                      succeeded: '成功', failed: '失败', canceled: '已取消',
                      interrupted: '已中断' };
  var STATUS_CLS = { succeeded: 'ok', failed: 'bad', canceled: 'off', interrupted: 'warn' };

  /* 中断 ≠ 失败：任务是被服务重启/进程退出弄丢的，重提一次就好，
     别让用户去查模型、模板和 ComfyUI。 */
  function statusText(t) {
    if (t.interrupted) return STATUS_TEXT.interrupted;
    return STATUS_TEXT[t.status] || t.status || '';
  }
  function statusCls(t) {
    if (t.interrupted) return STATUS_CLS.interrupted;
    return STATUS_CLS[t.status] || '';
  }
  function endpointText(url) {
    /* 一屏里全是长 URL 没法读：本机显示「本机」，云端取 host 的前两段。
       完整地址留在 title / 展开详情里，排障时照样能抄。 */
    var s = String(url || '');
    if (/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?/i.test(s)) return '本机';
    var m = s.match(/^https?:\/\/([^/?#]+)/i);
    if (!m) return s.slice(0, 24);
    var parts = m[1].split('.');
    return parts.length > 2 ? parts.slice(-2).join('.') : m[1];
  }

  async function loadRecent() {
    var block = $('#recentBlock'), list = $('#recentList');
    if (!block || !state.model) return;
    try {
      var d = await api('/api/gen/tasks?model_id=' + encodeURIComponent(state.model.id) + '&limit=10');
      var rows = d.tasks || [];
      state.recentTasks = rows;
      block.hidden = !rows.length;
      list.innerHTML = rows.map(recentRowHtml).join('');
    } catch (e) { block.hidden = true; }
  }

  function recentRowHtml(t) {
    var when = t.created_at ? new Date(t.created_at * 1000) : null;
    var time = when ? ('0' + when.getHours()).slice(-2) + ':' +
      ('0' + when.getMinutes()).slice(-2) : '';
    var dur = [];
    if (t.queued_s !== null && t.queued_s !== undefined) dur.push('排队 ' + t.queued_s + 's');
    if (t.run_s !== null && t.run_s !== undefined) dur.push('运行 ' + t.run_s + 's');
    var cls = statusCls(t);
    /* comfy-local 只是 provider 类别，同一条工作流可以落本机也可以落云端：
       真正跑在哪看 t.endpoint（执行池 lease 写进任务的）。没它就会把云端任务
       显示成「本地工作流」，用户拿错机器排查。 */
    var where = t.endpoint ? endpointText(t.endpoint) : '';
    /* 成功任务带结果产物时给整行挂「回放」入口：点一下把图送到右侧大图 + 结果区，
       和报文详情共存（详情仍靠点行展开）。序列化放 data 属性，别塞进可见文案。 */
    var rp = t.result_preview || {};
    var replay = statusCls(t) === 'ok' && (rp.images || rp.videos || rp.audios || rp.texts || rp.files || []).length
      ? ' data-replay="' + esc(JSON.stringify(rp)) + '"' : '';
    return '<div class="recent-row' + (replay ? ' has-replay' : '') + '" data-tid="' + esc(t.task_id) + '"' + replay + '>' +
      '<span class="recent-dot ' + cls + '"></span>' +
      '<span class="recent-status' + (t.interrupted ? ' interrupted' : '') + '">' + esc(statusText(t)) + '</span>' +
      '<span class="recent-time">' + time + '</span>' +
      '<span class="recent-dur">' + esc(dur.join(' · ')) + '</span>' +
      (where ? '<span class="recent-endpoint" title="' + esc(t.endpoint) + '">' + esc(where) + '</span>' : '') +
      '<span class="recent-prompt">' + esc(t.prompt || '') + '</span>' +
      '<div class="recent-detail" hidden>' +
        (t.error ? '<div class="recent-err">' + esc(t.error) + '</div>' : '') +
        (where ? '<div class="recent-where">执行端：' + esc(t.endpoint) + '</div>' : '') +
        (t.audit && t.audit.request
          ? '<pre>提交：' + esc(t.audit.request.endpoint || '') + '\n' + esc(t.audit.request.body || '') + '</pre>' : '') +
        (t.audit && t.audit.response ? '<pre>响应：' + esc(t.audit.response) + '</pre>' : '') +
        (!t.audit || (!t.audit.request && !t.audit.response)
          ? '<div class="recent-none">' + (t.snapshot_id
              ? '这条链路没有报文留痕：吃进引擎的那一份看「提交快照」 '
                + esc(t.snapshot_id) + '（工作流 + 参数 + 变量）。'
              : '这条链路没有报文留痕（ComfyUI 任务看「提交快照」）。') + '</div>' : '') +
      '</div></div>';
  }

  function bindRecent() {
    var list = $('#recentList');
    if (!list) return;
    list.addEventListener('click', function (ev) {
      var row = ev.target.closest('.recent-row');
      if (!row) return;
      var detail = row.querySelector('.recent-detail');
      if (detail) detail.hidden = !detail.hidden;
      /* 有产物的历史行：把生图结果送到右侧大图 + 结果区。
         data-replay 是后端 result_preview 的 JSON（分类 URL），失败/无产物行没这个属性。 */
      if (row.dataset.replay) {
        try {
          var result = JSON.parse(row.dataset.replay);
          var t = state.recentTasks.filter(function (x) {
            return String(x.task_id) === row.dataset.tid;
          })[0];
          var note = '历史任务结果' + (t && t.prompt ? ' · ' + t.prompt.slice(0, 40) : '');
          replayResult(result, note);
          list.querySelectorAll('.recent-row').forEach(function (r) { r.classList.remove('is-replaying'); });
          row.classList.add('is-replaying');
        } catch (e) { /* 数据坏了只影响回放，别把详情展开也带崩 */ }
      }
    });
  }

  function notFound() {
    $('#pageBody').hidden = true;
    $('#notFound').hidden = false;
    $('#modelName').textContent = '模型应用';
  }

  /* 侧栏底部的「版本号 + 下载客户端」由 side-dist.js 统一填（各页同一份实现，
     链接只从 /api/dist 取）。本页只留挂载点，不在这里再写一套。 */

  /* ----------------------------- 渲染 ----------------------------- */

  function renderQwenModes(model) {
    var box = $('#qwenModes');
    if (!box) return;
    var hit = /^builtin\/qwen21-turbo-([a-z]+)$/.exec(String(model.id || ''));
    box.hidden = !hit;
    if (!hit) { box.innerHTML = ''; return; }
    var active = hit[1];
    box.innerHTML = '<span class="qm-label">九步工作流 · 切换玩法</span>' +
      QWEN_TURBO_MODES.map(function (row) {
        var key = row[0], label = row[1];
        var href = '/model-app.html?id=' + encodeURIComponent('builtin/qwen21-turbo-' + key);
        return '<a href="' + href + '"' + (key === active ? ' class="is-on"' : '') + '>' +
          esc(label) + '</a>';
      }).join('');
  }

  function renderModel() {
    var model = state.model;
    var kind = model.output_kind || model.mode || 'image';
    var text = MODE_TEXT[kind] || MODE_TEXT.image;
    $('#modelName').textContent = model.label || model.id;
    var badge = $('#modelKind');
    badge.hidden = false;
    badge.className = 'kind-badge ' + kind;
    badge.textContent = KIND_LABEL[kind] || kind;
    document.title = (model.label || model.id) + ' · 模型应用';
    $('#promptInput').placeholder = text.prompt;
    $('#runHint').textContent = text.hint;
    var btn = $('#runBtn');
    if (btn.lastChild && btn.lastChild.nodeType === 3) btn.lastChild.textContent = text.run;

    renderQwenModes(model);
    renderSlots(model.inputs || {});
    renderPrompt(model.params || {});
    renderParams(model.params || {});
    renderShow(model);
    $('#pageBody').hidden = false;
  }

  function renderSlots(inputs) {
    var box = $('#slotBlocks');
    var html = '';
    var notes = [];
    SLOT_BUCKETS.forEach(function (bucket) {
      var decl = inputs[bucket];
      if (!decl) return;
      /* 目录带 slots 就用真实槽名；空数组 = 模板没有契约，不能让用户白传；
         没带 slots（引擎/云端）则按 max 渲染，提交时不带 slot，由执行端按契约顺序接入。 */
      var declared = Array.isArray(decl.slots) ? decl.slots : null;
      if (declared && !declared.length) {
        notes.push((decl.label || SLOT_LABEL[bucket]) + '：模板未声明素材槽，上传不会生效，请到「模型接入」补契约');
        return;
      }
      /* 旁路节点（云端标了 bypassed）的槽位照旧渲染：工作流里本来就占位，
         只是本次运行不生效，标出来让用户知道别白传。 */
      var off = Array.isArray(decl.bypassed) ? decl.bypassed.map(String) : [];
      var list = declared
        ? declared.map(function (name) { return { slot: name, off: off.indexOf(String(name)) >= 0 }; })
        : implicitSlots(bucket, decl);
      list.forEach(function (item, index) {
        var key = bucket + '#' + (index + 1);
        html += '<div class="form-block' + (item.off ? ' is-bypassed' : '') + '"><div class="fb-head">' +
          '<strong>' + esc(decl.label || bucket) + ' ' + (index + 1) + '</strong>' +
          '<small>' + esc(slotText(item.slot)) +
          (item.off ? '（离线节点，本次不生效）' : '') + '</small></div>' +
          '<div class="slot-row"><div class="slot-up" data-key="' + esc(key) + '"' +
          ' data-slot="' + esc(item.slot) + '" data-accept="' + bucket + '">' +
          esc(slotPlaceholder(bucket)) + '</div></div></div>';
      });
    });
    if (notes.length) {
      html += '<div class="slot-note">' + notes.map(esc).join('<br>') + '</div>';
    }
    box.innerHTML = html;
    box.hidden = !html.length;
    wireSlots(box);
  }

  /* 槽位占位文案：首次渲染 / 移除后 / 上传失败回退三处共用，
     否则失败一次就退成「点击或拖入素材」，参考图/参考视频的字样丢了。 */
  function slotPlaceholder(accept) {
    return '点击或拖入' + (SLOT_LABEL[accept] || '素材') + '（可选）';
  }

  function implicitSlots(bucket, decl) {
    var count = Math.max(1, Math.min(Number(decl.max || 1), 9));
    var out = [];
    for (var i = 1; i <= count; i++) out.push({ slot: '' });
    return out;
  }

  function wireSlots(box) {
    box.querySelectorAll('.slot-up').forEach(function (zone) {
      var input = document.createElement('input');
      input.type = 'file';
      input.hidden = true;
      input.accept = zone.dataset.accept === 'images' ? 'image/*'
        : zone.dataset.accept === 'videos' ? 'video/*' : 'audio/*';
      zone.parentNode.appendChild(input);
      zone.addEventListener('click', function () { input.click(); });
      input.addEventListener('change', function () {
        if (input.files && input.files[0]) uploadSlot(zone, input.files[0]);
      });
      ['dragover', 'dragenter'].forEach(function (name) {
        zone.addEventListener(name, function (ev) { ev.preventDefault(); zone.classList.add('is-drag'); });
      });
      zone.addEventListener('drop', function (ev) {
        ev.preventDefault();
        zone.classList.remove('is-drag');
        var file = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
        if (file) uploadSlot(zone, file);
      });
    });
  }

  async function uploadSlot(zone, file) {
    zone.textContent = '上传中…';
    var form = new FormData();
    form.append('files', file, file.name);
    try {
      var out = await api('/api/upload', { method: 'POST', body: form });
      /* 后端 /api/upload 返回 {files:[...]}（与 apps.js / 画布各处的解析一致）。
         这里历史上一度读 results，字段对不上就恒抛「上传失败」——两个键都收，别再退回去。 */
      var item = (out.files || out.results || [])[0] || {};
      var url = item.url || '';
      if (!url) throw new Error(item.error || '上传失败');
      state.slots[zone.dataset.key] = {
        url: url, accept: zone.dataset.accept, slot: zone.dataset.slot || ''
      };
      zone.classList.add('has-file');
      zone.innerHTML = '';
      /* 参考素材传完就能确认内容：图片缩略，音/视频直接给播放器（别只显示文件名，
         用户得再去猜传的是哪一段）。控件点击不冒泡到槽位，否则点播放会把选文件弹窗带出来。 */
      if (zone.dataset.accept === 'images') {
        var img = document.createElement('img');
        img.src = url;
        img.alt = '参考图预览';
        zone.appendChild(img);
      } else if (zone.dataset.accept === 'videos' || zone.dataset.accept === 'audios') {
        var media = document.createElement(zone.dataset.accept === 'videos' ? 'video' : 'audio');
        media.src = url;
        media.controls = true;
        media.preload = 'metadata';
        if (zone.dataset.accept === 'videos') media.playsInline = true;
        media.addEventListener('click', function (ev) { ev.stopPropagation(); });
        zone.appendChild(media);
      }
      zone.insertAdjacentHTML('beforeend',
        esc(file.name) + '<button class="link clear-slot">移除</button>');
      zone.querySelector('.clear-slot').addEventListener('click', function (ev) {
        ev.stopPropagation();
        delete state.slots[zone.dataset.key];
        zone.classList.remove('has-file');
        zone.innerHTML = esc(slotPlaceholder(zone.dataset.accept));
      });
    } catch (e) {
      zone.classList.remove('has-file');
      zone.textContent = slotPlaceholder(zone.dataset.accept);
      toast(e.message, true);
    }
  }

  function renderPrompt(params) {
    var block = $('#promptBlock');
    if (!params.prompt) { block.hidden = true; return; }
    block.hidden = false;
    $('#promptInput').value = params.prompt.default || '';
  }

  /* 下拉选项两种写法都收：目录里的旧声明是 ["2","4"]，新声明（分辨率预设）
   * 是 [{value:"1344x768", label:"1344×768 · 横屏 16:9 · 1.0MP"}]。
   * 标签含中文与乘号，绝不能拿标签文本当提交值。 */
  function paramOptions(decl) {
    return (decl.options || []).map(function (opt) {
      if (opt && typeof opt === 'object') {
        var value = opt.value !== undefined ? opt.value : opt.label;
        return { value: String(value), label: String(opt.label !== undefined ? opt.label : value) };
      }
      return { value: String(opt), label: String(opt) };
    });
  }

  /* 数量档：标准口径 1 / 2 / 4。本地工作流常把 batch_size 声明成 number
     （只有 min/max/step，没有 options），直接走 paramOptions 会得到空数组——
     胶囊和内核 select 一起空掉，提交时数量字段也跟着丢。这里按区间挑标准档，
     既不臆造模型跑不动的值，也不让数量旋钮凭空消失。 */
  function countOptionsOf(decl) {
    var opts = paramOptions(decl);
    if (opts.length) return opts;
    var min = decl && decl.min !== undefined ? Number(decl.min) : 1;
    var max = decl && decl.max !== undefined ? Number(decl.max) : 4;
    if (!Number.isFinite(min)) min = 1;
    if (!Number.isFinite(max)) max = 4;
    var picked = ['1', '2', '4'].filter(function (v) {
      return Number(v) >= min && Number(v) <= max;
    });
    return (picked.length ? picked : [String(min)]).map(function (v) {
      return { value: v, label: v };
    });
  }

  /* 时长档：标准口径 5 / 10 / 15 秒。H3 这类 number 声明没有 options，
     按 min/max 挑标准档；只列模板跑得到的秒数，避免胶囊点了提交被拒。 */
  function durationOptionsOf(decl) {
    var opts = paramOptions(decl);
    if (opts.length) return opts;
    var min = decl && decl.min !== undefined ? Number(decl.min) : 1;
    var max = decl && decl.max !== undefined ? Number(decl.max) : 30;
    if (!Number.isFinite(min)) min = 1;
    if (!Number.isFinite(max)) max = 30;
    return [5, 10, 15].filter(function (v) { return v >= min && v <= max; })
      .map(function (v) { return { value: String(v), label: v + 's' }; });
  }

  function paramLabel(name, decl) {
    return '<label title="' + esc(name) + (decl.hint ? ' · ' + esc(decl.hint) : '') + '">' +
      esc(decl.label || name) + '</label>';
  }

  /* ------------------ 比例 / 清晰度：同一份档位表的两个维度 ------------------
     后端 `decl.groups` 已经按「比例 → 该比例的清晰度档」归好组。旧缓存或第三方
     声明没有 groups 时按档位自带的 aspect_value 现归一次，两处口径必须一致。 */
  /* 比例的可比形态：`16:9` / `横屏 16:9` / `16 / 9` / `16∶9`（全角冒号）都归一成
     `16:9`。只做「能被认出来的比例」，认不出就原样返回，交给精确比较。 */
  function ratioKey(value) {
    var text = String(value === undefined || value === null ? '' : value).trim();
    var hit = text.match(/(\d{1,2})\s*[:：∶/]\s*(\d{1,2})/);
    if (!hit) return text;
    return Number(hit[1]) + ':' + Number(hit[2]);
  }

  function ratioValue(value) {
    var key = ratioKey(value);
    var parts = key.split(':');
    var a = Number(parts[0]), b = Number(parts[1]);
    return a > 0 && b > 0 ? a / b : 0;
  }

  /* 后端的 groups 是「比例 → 该比例的档位」，理论上与 options 同源。但缓存里的旧
     声明、第三方契约、以及改版前的页面都可能出现两种错位：value 写成标签文案
     （`横屏 16:9`）、或某个分组 tiers 是空的。这里统一收口：按归一化后的比例合并
     分组，空分组用 options 里同比例的档补回来。否则前端按 value 精确比较会认不出
     用户刚选的那一项，只能静默退回「按模板尺寸」——用户看到的就是「比例选了，宽高
     没动」。 */
  function normalizeGroups(raw, options) {
    var order = [];
    var map = {};
    (raw || []).forEach(function (group) {
      if (!group) return;
      var key = ratioKey(group.value || group.label || '');
      if (!key) return;
      if (!map[key]) {
        map[key] = { value: String(group.value || key), label: String(group.label || key),
                     tiers: [] , key: key };
        order.push(map[key]);
      }
      (group.tiers || []).forEach(function (tier) { map[key].tiers.push(tier); });
    });
    /* 空分组兜底：按 options 自带的 aspect_value 归组，规则与 sizeGroupsOf 的降级
       分支完全一致（同一个比例键），不引入第二套归组口径。 */
    (options || []).forEach(function (opt) {
      if (!opt || typeof opt !== 'object' || !opt.aspect_value) return;
      var key = ratioKey(opt.aspect_value);
      var group = map[key];
      if (!group) {
        group = { value: String(opt.aspect_value || key),
                  label: String(opt.aspect_label || key), tiers: [], key: key };
        map[key] = group;
        order.push(group);
      }
      var has = group.tiers.some(function (tier) {
        return String(tier.value) === String(opt.value);
      });
      if (!has) {
        group.tiers.push({ value: String(opt.value), mp: Number(opt.mp) || 0,
                           mp_label: String(opt.mp_label || ''),
                           pixels: String(opt.pixels || ''), tier: String(opt.tier || ''),
                           over_cap: !!opt.over_cap });
      }
    });
    return order.filter(function (group) { return (group.tiers || []).length; });
  }

  function sizeGroupsOf(decl) {
    if (!decl) return [];
    if (decl.groups && decl.groups.length) {
      var merged = normalizeGroups(decl.groups, decl.options);
      if (merged.length) return merged;
    }
    return normalizeGroups([], decl.options);
  }

  function sizeRowHtml(name, decl) {
    var groups = sizeGroupsOf(decl);
    var ratios = groups.map(function (group) {
      return '<option value="' + esc(group.value) + '">' +
        esc(group.label || group.value) + '</option>';
    }).join('');
    /* 隐藏的原下拉保留全部档位：提交、selectedResolutionVars、collectPayload 都还在
       按 data-param="resolution" 取值。拆的只是 UI，协议一个字没动。
       本地模板没有 default，第一项留空——否则浏览器默认选第一档，等于每次打开就
       悄悄改了模板尺寸。外部模型（如 A2A Fans）明确声明了 default，就按它预填，
       否则页面显示「按模板尺寸」，用户以为根本没有分辨率旋钮。 */
    var currentRes = (decl.default !== undefined && decl.default !== null)
      ? String(decl.default) : '';
    var flat = '<option value=""' + (currentRes ? '' : ' selected') + '>按模板默认（不改尺寸）</option>' +
      paramOptions(decl).map(function (opt) {
        return '<option value="' + esc(opt.value) + '"' +
          (currentRes && String(opt.value) === currentRes ? ' selected' : '') + '>' +
          esc(opt.label) + '</option>';
      }).join('');
    /* 标准生图模式（image-gen-standard/v1）：比例 / 分辨率 / 数量三组胶囊 + 汇总行。
       画质本地固定标准档，不显示。可见的是胶囊，底下三个 data-size-* / data-param
       内核下拉照旧存在并参与所有联动与提交——胶囊只派发 change，不改协议。 */
    if (isStandardImageMode()) {
      return standardSizeHtml(name, decl, groups, currentRes, flat);
    }
    if (isStandardVideoMode()) {
      return standardVideoSizeHtml(name, decl, groups, currentRes, flat);
    }
    /* 其它产物维持原来的两组下拉，不动。 */
    return '<div class="param-row">' +
      '<label title="画面宽高比，决定形状">比例</label>' +
      '<select data-size-aspect="1"><option value="">按模板尺寸</option>' + ratios +
      '</select></div>' +
      '<div class="param-row">' +
      '<label title="按 1K / 2K / 4K 分组（长边 1024 / 2048 / 4096）；图片默认全部列出，也可自定义宽高">清晰度</label>' +
      '<select data-size-tier="1" disabled><option value="">先选比例</option></select></div>' +
      '<div class="param-hint" data-size-preview="1">按模板尺寸（不改动）</div>' +
      '<select data-param="' + esc(name) + '" hidden>' + flat + '</select>';
  }

  /* 自定义宽高：档位之外的口子。用户填多少就提交多少（WxH 走后端展开，
     不再被目录 max 静默夹小），64–4096 由后端 parse_size 校验。
     输入不挂 data-param，避免触发 SIZE_VARS 的 clearResolution 反向联动。 */
  function customSizeHtml() {
    return '<div class="gp-custom-size">' +
      '<button type="button" class="gp-pill gp-custom-toggle" data-gp-custom="1"' +
      ' title="档位之外自己填宽高，原样出图">' + '自定义' + '</button>' +
      '<div class="gp-custom-box" data-gp-custom-box hidden>' +
      '<input type="number" min="64" max="4096" step="8" data-cw placeholder="宽">' +
      '<span>×</span>' +
      '<input type="number" min="64" max="4096" step="8" data-ch placeholder="高">' +
      '<button type="button" class="gp-custom-apply" data-gp-custom-apply>应用</button>' +
      '<small>64–4096，原样出图不放大</small>' +
      '</div></div>';
  }

  /* 标准生图模式的三组胶囊皮肤。内核下拉仍在，只是收进 .std-gen-kernel 不显示。 */
  function standardSizeHtml(name, decl, groups, currentRes, flat) {
    var params = ((state.model || {}).params) || {};
    var countName = standardCountName();
    var countOpts = countName ? countOptionsOf(params[countName] || {}) : [];
    /* 只取 1 / 2 / 4 三档做胶囊（标准模式口径）；模型若只声明了别的档，照实列出 */
    var wanted = ['1', '2', '4'];
    var shown = wanted.filter(function (w) {
      return countOpts.some(function (o) { return o.value === w; });
    });
    if (!shown.length) shown = countOpts.slice(0, 4).map(function (o) { return o.value; });
    var countPills = shown.map(function (value) {
      return '<button type="button" class="gp-pill" data-gpill="count" data-value="' + esc(value) + '">' +
        '<span class="gp-num">' + esc(value) + '</span> 张</button>';
    }).join('');

    var ratioPills = groups.map(function (g) {
      var wh = String(g.value || '').match(/(\d+)\s*[:：∶/]\s*(\d+)/);
      var icon = aspectIconStyle(wh ? Number(wh[1]) / Number(wh[2]) : 1);
      return '<button type="button" class="gp-pill" data-gpill="ratio" data-value="' + esc(g.value) +
        '" title="' + esc(g.label || g.value) + '"><i class="gp-aspect" style="' + icon + '"></i>' +
        esc(ratioKey(g.value)) + '</button>';
    }).join('');

    var countDecl = countName ? (params[countName] || {}) : {};
    var countDefault = countDecl.default !== undefined && countDecl.default !== null
      ? String(countDecl.default) : '1';
    var ratios = groups.map(function (g) {
      return '<option value="' + esc(g.value) + '">' + esc(g.label || g.value) + '</option>';
    }).join('');
    var countKernel = countName
      ? '<div class="std-gen-kernel"><select data-param="' + esc(countName) + '">' +
        countOpts.map(function (o) {
          return '<option value="' + esc(o.value) + '"' +
            (o.value === countDefault ? ' selected' : '') + '>' + esc(o.label) + '</option>';
        }).join('') + '</select></div>'
      : '';

    return '<div class="gp-wrap std-gen-block" data-std-kind="image">' +
      '<div class="gp-group"><div class="gp-label">比例 <small>决定画面形状</small></div>' +
        '<div class="gp-pills" data-gp-ratios>' + ratioPills + '</div></div>' +
      '<div class="gp-group"><div class="gp-label">分辨率 <small>1K / 2K / 4K · 支持自定义宽高</small></div>' +
        '<div class="gp-pills" data-gp-tiers></div>' +
        customSizeHtml() + '</div>' +
      (countPills
        ? '<div class="gp-group"><div class="gp-label">生成数量 <small>多图结果网格展示</small></div>' +
          '<div class="gp-pills">' + countPills + '</div></div>'
        : '') +
      '<div class="std-gen-summary-row"><span class="gp-summary" data-gp-summary>' +
        gpSummarySvg() + '<span>按模板尺寸 · 1张</span></span></div>' +
      '<div class="std-gen-kernel">' +
        '<select data-size-aspect="1"><option value="">按模板尺寸</option>' + ratios + '</select>' +
        '<select data-size-tier="1" disabled><option value="">先选比例</option></select>' +
        '<select data-param="' + esc(name) + '">' + flat + '</select>' +
      '</div>' + countKernel +
      '</div>';
  }

  /* 标准生视频模式：比例 / 分辨率 / 时长（+ 可选数量）胶囊。
     内核仍是原来的 resolution / duration_seconds / batch_size 控件，
     胶囊只写回内核并派发 change，提交协议一个字没动。 */
  function standardVideoSizeHtml(name, decl, groups, currentRes, flat) {
    var params = ((state.model || {}).params) || {};
    var countName = standardCountName();
    var durDecl = params.duration_seconds || {};
    var durOpts = durationOptionsOf(durDecl);
    var durDefault = durDecl.default !== undefined && durDecl.default !== null
      ? String(durDecl.default) : '5';
    var durPills = durOpts.map(function (o) {
      return '<button type="button" class="gp-pill" data-gpill="duration" data-value="' +
        esc(o.value) + '"><span class="gp-num">' + esc(o.label) + '</span></button>';
    }).join('');

    var countOpts = countName ? countOptionsOf(params[countName] || {}) : [];
    var shown = ['1', '2', '4'].filter(function (w) {
      return countOpts.some(function (o) { return o.value === w; });
    });
    if (!shown.length) shown = countOpts.slice(0, 4).map(function (o) { return o.value; });
    var countPills = shown.map(function (value) {
      return '<button type="button" class="gp-pill" data-gpill="count" data-value="' +
        esc(value) + '"><span class="gp-num">' + esc(value) + '</span> 条</button>';
    }).join('');

    var ratioPills = groups.map(function (g) {
      var wh = String(g.value || '').match(/(\d+)\s*[:：∶/]\s*(\d+)/);
      var icon = aspectIconStyle(wh ? Number(wh[1]) / Number(wh[2]) : 1);
      return '<button type="button" class="gp-pill" data-gpill="ratio" data-value="' + esc(g.value) +
        '" title="' + esc(g.label || g.value) + '"><i class="gp-aspect" style="' + icon + '"></i>' +
        esc(ratioKey(g.value)) + '</button>';
    }).join('');

    var ratioOptions = groups.map(function (g) {
      return '<option value="' + esc(g.value) + '">' + esc(g.label || g.value) + '</option>';
    }).join('');
    var countDecl = countName ? (params[countName] || {}) : {};
    var countDefault = countDecl.default !== undefined && countDecl.default !== null
      ? String(countDecl.default) : '1';
    var countKernel = countName
      ? '<div class="std-gen-kernel"><select data-param="' + esc(countName) + '">' +
        countOpts.map(function (o) {
          return '<option value="' + esc(o.value) + '"' +
            (o.value === countDefault ? ' selected' : '') + '>' + esc(o.label) + '</option>';
        }).join('') + '</select></div>'
      : '';

    return '<div class="gp-wrap std-gen-block" data-std-kind="video">' +
      '<div class="gp-group"><div class="gp-label">比例 <small>决定画面形状</small></div>' +
        '<div class="gp-pills" data-gp-ratios>' + ratioPills + '</div></div>' +
      '<div class="gp-group"><div class="gp-label">分辨率 <small>480p / 720p / 1080p · 本地 H3 另标 MP 真值</small></div>' +
        '<div class="gp-pills" data-gp-tiers></div></div>' +
      (durPills
        ? '<div class="gp-group"><div class="gp-label">视频时长 <small>秒 · H3 按帧对齐</small></div>' +
          '<div class="gp-pills">' + durPills + '</div></div>'
        : '') +
      (countPills
        ? '<div class="gp-group"><div class="gp-label">生成数量 <small>多视频结果网格展示</small></div>' +
          '<div class="gp-pills">' + countPills + '</div></div>'
        : '') +
      '<div class="std-gen-summary-row"><span class="gp-summary" data-gp-summary>' +
        gpSummarySvg() + '<span>按模板尺寸 · 5s</span></span></div>' +
      '<div class="std-gen-kernel">' +
        '<select data-size-aspect="1"><option value="">按模板尺寸</option>' + ratioOptions + '</select>' +
        '<select data-size-tier="1" disabled><option value="">先选比例</option></select>' +
        '<select data-param="' + esc(name) + '">' + flat + '</select>' +
      '</div>' +
      '<div class="std-gen-kernel"><select data-param="duration_seconds">' +
        durOpts.map(function (o) {
          return '<option value="' + esc(o.value) + '"' +
            (o.value === durDefault ? ' selected' : '') + '>' + esc(o.label) + '</option>';
        }).join('') + '</select></div>' + countKernel +
      '</div>';
  }

  /* 标准生图模式判定：显式契约，或「图片产物 + 有分组档位」自动适配。 */
  function isStandardImageMode() {
    var m = state.model || {};
    if (m.standard_mode && String(m.standard_mode.schema || '').indexOf('image-gen-standard') === 0) return true;
    var res = ((m.params || {}).resolution) || {};
    var kind = String(m.kind || m.output_kind || m.type || '').toLowerCase();
    return kind === 'image' && sizeGroupsOf(res).length > 0;
  }

  /* 标准生视频判定：显式契约，或「视频产物 + 有分组档位」自动适配。
     H3 的 kind 是 video-h3，output_kind 才是 video，两边都要认。 */
  function isStandardVideoMode() {
    var m = state.model || {};
    if (m.standard_mode && String(m.standard_mode.schema || '').indexOf('video-gen-standard') === 0) return true;
    var res = ((m.params || {}).resolution) || {};
    var kind = String(m.output_kind || m.kind || m.type || '').toLowerCase();
    return kind.indexOf('video') >= 0 && sizeGroupsOf(res).length > 0;
  }

  function isStandardMode() { return isStandardImageMode() || isStandardVideoMode(); }

  function standardCountName() {
    var params = ((state.model || {}).params) || {};
    if (params.batch_size) return 'batch_size';
    if (params.n) return 'n';
    return '';
  }

  function aspectIconStyle(ratio) {
    var w = ratio >= 1 ? 20 : Math.max(8, Math.round(20 * ratio));
    var h = ratio >= 1 ? Math.max(8, Math.round(20 / ratio)) : 20;
    return 'width:' + w + 'px;height:' + h + 'px;';
  }

  function gpSummarySvg() {
    return '<svg class="gp-sum-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">' +
      '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18"/><path d="M9 21V9"/></svg>';
  }

  /* 胶囊皮肤全部从内核下拉读当前值：内核是唯一真相，胶囊只反映它。
     这样刷新回填 / 手改宽高 / 脚本预填一律自动同步，不会出现两处打架。 */
  function paintCapsuleSummary() {
    if (!isStandardMode()) return;
    var wrap = document.querySelector('.std-gen-block');
    if (!wrap || typeof wrap.querySelector !== 'function') return;
    var aspectSel = wrap.querySelector('select[data-size-aspect]');
    var tierSel = wrap.querySelector('select[data-size-tier]');
    var ratio = aspectSel ? String(aspectSel.value || '') : '';
    var tier = tierSel ? String(tierSel.value || '') : '';

    /* 比例胶囊高亮 */
    wrap.querySelectorAll('[data-gpill="ratio"]').forEach(function (b) {
      b.classList.toggle('on', b.getAttribute('data-value') === ratio);
    });

    /* 分辨率胶囊：直接读数据层 groups（已按能力裁剪），与内核下拉同源。
       不解析 select 的 HTML 字符串——那会让档位列表多一份靠不住的格式假设。 */
    var tierBox = wrap.querySelector('[data-gp-tiers]');
    if (tierBox) {
      var group = sizeGroupByAspect(ratio);
      /* 未选比例时也列一档（默认第一组）当预览：标准模式要开箱就能看见
         比例/分辨率/数量三组；点分辨率时会自动补选这个比例再写内核。 */
      if (!group) {
        var allGroups = sizeGroupsOf((((state.model || {}).params) || {}).resolution);
        group = allGroups.length ? allGroups[0] : null;
      }
      var tiers = (group && group.tiers) || [];
      tierBox.innerHTML = tiers.map(function (t) {
        var value = String(t.value);
        var label = t.tier ? String(t.tier) : tierLabelOf(value);
        /* over_cap = 超出这个模型声明的档位。不再隐藏（用户口径：1K/2K/4K 全部列出），
           只加角标 + title 说明代价，避免「点了必有」的错觉。 */
        var over = t.over_cap ? ' is-overcap' : '';
        var tip = t.over_cap
          ? ' title="超出该模型声明的档位：更吃显存，可能失败或画质下降"'
          : '';
        return '<button type="button" class="gp-pill' + over + (value === tier ? ' on' : '') +
          '" data-gpill="tier" data-value="' + esc(value) + '"' + tip + '>' +
          esc(label) + '</button>';
      }).join('');
    }

    /* 数量胶囊高亮 */
    var countName = standardCountName();
    var countSel = countName ? document.querySelector('[data-param="' + countName + '"]') : null;
    var count = countSel ? String(countSel.value || '1') : '1';
    wrap.querySelectorAll('[data-gpill="count"]').forEach(function (b) {
      b.classList.toggle('on', b.getAttribute('data-value') === count);
    });

    var isVideo = wrap.getAttribute('data-std-kind') === 'video';
    var duration = '';
    if (isVideo) {
      var durSel = wrap.querySelector('[data-param="duration_seconds"]');
      duration = durSel ? String(durSel.value || '5') : '5';
      wrap.querySelectorAll('[data-gpill="duration"]').forEach(function (b) {
        b.classList.toggle('on', b.getAttribute('data-value') === duration);
      });
    }

    /* 底部汇总：图片=比例·分辨率·数量；视频=比例·分辨率·时长[·数量]。
       自定义 WxH 不在档位分组里，直接读隐藏 resolution 的原文显示，别误导成模板尺寸。 */
    var sum = wrap.querySelector('[data-gp-summary]');
    if (sum) {
      var resSel = wrap.querySelector('select[data-param="resolution"]');
      var rawRes = resSel ? String(resSel.value || '') : '';
      var customHit = /^(\d{2,5})[x×](\d{2,5})$/i.exec(rawRes);
      if (customHit) {
        sum.innerHTML = gpSummarySvg() + '<b>自定义</b><span>·</span><b>' +
          esc(customHit[1] + '×' + customHit[2]) + '</b>';
        return;
      }
      var ratioText = ratio ? ratioKey(ratio) : '模板比例';
      var tierText = tier ? tierLabelOf(tier) : '模板尺寸';
      var html = gpSummarySvg() + '<b>' + esc(ratioText) + '</b><span>·</span>' +
        '<b>' + esc(tierText) + '</b><span>·</span>';
      if (isVideo) {
        html += '<b>' + esc(duration) + 's</b>';
        if (countName) html += '<span>·</span><b>' + esc(count) + '条</b>';
      } else {
        html += '<b>' + esc(count) + '张</b>';
      }
      sum.innerHTML = html;
    }
  }

  /* 从档位 value（如 2048x1152 / 1.0MP 描述）取简短档位名（1K / 2K / 4K） */
  function tierLabelOf(value) {
    var all = resolutionOptions();
    var hit = all.filter(function (o) { return String(o.value) === String(value); })[0];
    if (hit && hit.tier) return String(hit.tier);
    var text = String(value || '');
    if (/4096|4K/i.test(text)) return '4K';
    if (/2048|2K/i.test(text)) return '2K';
    if (/1024|1K/i.test(text)) return '1K';
    return text || '模板';
  }

  /* 选中项 → 分组：先精确比，再比归一化比例（`横屏 16:9` / `16∶9` 都算 16:9），
     最后按比例数值就近（容差 3%）。三级匹配是因为 select 的 value 既可能来自后端
     groups，也可能来自旧声明里把标签文案当 value 的那一份 —— 只做 `===` 时，用户
     每选一次比例都会静默失败，宽高停在上一次的值。 */
  function sizeGroupByAspect(value) {
    var groups = sizeGroupsOf((((state.model || {}).params) || {}).resolution);
    var raw = String(value === undefined || value === null ? '' : value);
    if (!raw) return null;
    var i;
    for (i = 0; i < groups.length; i++) {
      if (String(groups[i].value) === raw) return groups[i];
    }
    var key = ratioKey(raw);
    for (i = 0; i < groups.length; i++) {
      if (ratioKey(groups[i].value) === key || ratioKey(groups[i].label) === key) return groups[i];
    }
    var want = ratioValue(raw);
    if (!want) return null;
    var best = null;
    var bestGap = 0.03;
    for (i = 0; i < groups.length; i++) {
      var got = ratioValue(groups[i].value);
      if (!got) continue;
      var gap = Math.abs(got - want) / want;
      if (gap < bestGap) { bestGap = gap; best = groups[i]; }
    }
    return best;
  }

  function sizeGroupByTier(value) {
    var groups = sizeGroupsOf((((state.model || {}).params) || {}).resolution);
    for (var i = 0; i < groups.length; i++) {
      var tiers = groups[i].tiers || [];
      for (var j = 0; j < tiers.length; j++) {
        if (String(tiers[j].value) === String(value)) return groups[i];
      }
    }
    return null;
  }

  /* 清晰度按 1K / 2K / 4K 分组（用户口径：分辨率还是分为 1k、2k、4k）。
     后端给每档打了 tier（长边就近：1024/2048/4096），这里用 optgroup 分三组；
     细分档照旧列在组内，value 不变、提交协议不变。没有 tier 的旧缓存退回单组。 */
  var TIER_ORDER = ['1K', '2K', '4K'];
  function sizeTierOptions(group) {
    var tiers = (group && group.tiers) || [];
    var labelled = tiers.filter(function (t) { return TIER_ORDER.indexOf(t.tier) >= 0; });
    if (!labelled.length) {
      return tiers.map(function (tier) {
        var label = String(tier.mp_label || '') + (tier.pixels ? ' · ' + tier.pixels : '');
        return '<option value="' + esc(tier.value) + '">' + esc(label.trim()) + '</option>';
      }).join('');
    }
    return TIER_ORDER.map(function (tierName) {
      var rows = tiers.filter(function (t) { return t.tier === tierName; });
      if (!rows.length) return '';
      var opts = rows.map(function (tier) {
        var label = tier.pixels ? String(tier.pixels) : String(tier.mp_label || tier.value);
        return '<option value="' + esc(tier.value) + '">' + esc(label) + '</option>';
      }).join('');
      return '<optgroup label="' + esc(tierName) + '">' + opts + '</optgroup>';
    }).join('');
  }

  /* 推荐档 = 该比例下最接近 1MP 的那档（后端标 standard）。选比例但没选清晰度时
     直接落到推荐档，否则组合不出像素，用户选的比例会静默失效。 */
  function sizeRecommended(group) {
    var tiers = (group && group.tiers) || [];
    for (var i = 0; i < tiers.length; i++) if (tiers[i].standard) return tiers[i];
    return tiers[0] || null;
  }

  /* 唯一写入口：两个可见下拉都落到隐藏的 resolution 上，展开逻辑全部复用 */
  function setResolution(value) {
    var sel = document.querySelector('select[data-param="resolution"]');
    if (sel) sel.value = value || '';
    syncFromResolution();
    paintSizePreview();
  }

  /* 自定义宽高：写进隐藏 resolution，走和档位完全一样的展开/提交链路。
     填的值优于任何档位，所以直接 setResolution；摘要显示实际像素。 */
  function applyCustomSize() {
    var wrap = document.querySelector('.std-gen-block');
    if (!wrap) return;
    var wEl = wrap.querySelector('[data-cw]');
    var hEl = wrap.querySelector('[data-ch]');
    var w = Number(wEl && wEl.value), h = Number(hEl && hEl.value);
    if (!(w >= 64 && w <= 4096 && h >= 64 && h <= 4096)) {
      toast('宽高需在 64–4096 之间');
      return;
    }
    wEl.value = String(w); hEl.value = String(h);
    setResolution(w + 'x' + h);
    var preview = document.querySelector('[data-size-preview]');
    if (preview) preview.textContent = '自定义输出 ' + w + ' × ' + h + '（原样提交，不放大）';
    toast('已设为自定义尺寸 ' + w + ' × ' + h);
  }

  /* `custom` 只由「手改宽高」这条路径传 true：那时 resolution 是空的，但面板上
     明明写着一组具体的宽高，再显示「按模板尺寸」就是在骗人 —— 用户会以为自己的
     输入被忽略了，也就是他说的「比例和高宽没联动」。 */
  function paintSizePreview(custom) {
    paintCapsuleSummary();
    var box = document.querySelector('[data-size-preview]');
    if (!box) return;
    var sel = document.querySelector('select[data-param="resolution"]');
    var value = sel ? sel.value : '';
    if (!value) {
      if (custom) {
        var w = document.querySelector('[data-param="width"]');
        var h = document.querySelector('[data-param="height"]');
        var dw = w ? Number(w.value) : 0;
        var dh = h ? Number(h.value) : 0;
        if (dw > 0 && dh > 0) {
          box.textContent = '按宽高 ' + dw + ' × ' + dh + '（手填值，不锁比例）';
          return;
        }
      }
      box.textContent = '按模板尺寸（不改动）';
      return;
    }
    var hit = resolutionOptions().filter(function (opt) {
      return String(opt.value) === String(value);
    })[0];
    var pixels = hit && (hit.pixels || hit.value) ? String(hit.pixels || hit.value) : value;
    box.textContent = '实际输出 ' + pixels +
      (hit && hit.mp_label ? ' · ' + String(hit.mp_label) : '');
  }

  function onSizeAspect(sel) {
    var group = sizeGroupByAspect(sel.value);
    var tierSel = document.querySelector('select[data-size-tier]');
    if (!tierSel) return;
    if (!group) {
      /* 认不出这个比例时别再假装「按模板尺寸」—— 那会把用户刚选的形状静默丢掉，
         宽高停在上一次的值，看上去就是「比例和高宽没联动」。说清楚为什么。 */
      tierSel.disabled = true;
      tierSel.innerHTML = '<option value="">这个比例暂无档位</option>';
      setResolution('');
      var box = document.querySelector('[data-size-preview]');
      if (box) box.textContent = '这个比例没有可用档位，换一个比例或直接填宽高';
      return;
    }
    tierSel.disabled = false;
    tierSel.innerHTML = sizeTierOptions(group);
    var pick = sizeRecommended(group);
    tierSel.value = pick ? String(pick.value) : '';
    setResolution(tierSel.value);
  }

  /* 渲染后按 resolution 现值回填两个可见下拉：刷新页面时浏览器会恢复隐藏下拉的
     值却不派发 change，只靠事件联动会出现「下面写着 1344×768、上面写着按模板」。 */
  function paintSizeControls() {
    var aspectSel = document.querySelector('select[data-size-aspect]');
    var tierSel = document.querySelector('select[data-size-tier]');
    if (!aspectSel || !tierSel) return;
    var sel = document.querySelector('select[data-param="resolution"]');
    var value = sel ? String(sel.value || '') : '';
    var group = value ? sizeGroupByTier(value) : null;
    if (!group) {
      aspectSel.value = '';
      tierSel.disabled = true;
      tierSel.innerHTML = '<option value="">先选比例</option>';
      paintSizePreview();
      return;
    }
    aspectSel.value = group.value;
    tierSel.disabled = false;
    tierSel.innerHTML = sizeTierOptions(group);
    tierSel.value = value;
    paintSizePreview();
  }

  /* 「分辨率」展开后写的就是这些变量（画幅 / 清晰度 / 宽高）：给它们挂「随分辨率」
     标记，用户才知道这两个控件是一回事，而不是两套尺寸各填各的。 */
  /* 标准变量 = 通用参数；其余是模型自己开放的自定义参数（c_* 等）。
     两个前端同一份白名单，参数分区才不会一个页一个样。 */
  var STANDARD_PARAMS = ['resolution', 'aspect_ratio', 'megapixels', 'width', 'height',
    'seed', 'steps', 'cfg', 'duration_seconds', 'total_frames', 'guidance_strength',
    'batch_size', 'negative_prompt', 'fps'];

  function isStandardParam(name) {
    return STANDARD_PARAMS.indexOf(name) >= 0;
  }

  function isResolutionTarget(name) {
    var info = (state.model && state.model.resolution) || {};
    return (info.targets || []).indexOf(name) >= 0;
  }

  function rowLabel(name, decl) {
    if (!isResolutionTarget(name)) return paramLabel(name, decl);
    /* label 列只有 96px，「随分辨率」四个字会被裁；用虚线下划线 + title 示意联动，
       说明写在分辨率那一行的 hint 里 */
    return '<label class="is-derived" title="' + esc(name) + '：由上面的分辨率联动' +
      (decl.hint ? ' · ' + esc(decl.hint) : '') + '">' + esc(decl.label || name) + '</label>';
  }

  function renderParams(params) {
    var box = $('#paramBlocks');
    /* 素材槽在 params 里是 text（值是文件名），但它归左边的上传区：
     * 契约的 inputs.*.slots 才是权威清单，别在参数表单里再摆一排空文本框。 */
    var slots = [];
    var inputs = (state.model && state.model.inputs) || {};
    Object.keys(inputs).forEach(function (bucket) {
      ((inputs[bucket] || {}).slots || []).forEach(function (name) { slots.push(String(name)); });
    });
    /* 派生尺寸（画幅 / 清晰度 / 宽 / 高）不单独出控件：选「画面尺寸 / 分辨率」
       那一档时后端会把它们一起换算写回，面板上再摆一遍只会让两处值打架 */
    var hidden = ((state.model && state.model.panel && state.model.panel.hidden) || [])
      .map(String);
    var standardMode = isStandardMode();
    var stdVideo = standardMode && isStandardVideoMode();
    var countName = standardMode ? standardCountName() : '';
    var names = Object.keys(params).filter(function (name) {
      if (name === 'prompt') return false;
      if (hidden.indexOf(name) >= 0) return false;
      if (slots.indexOf(name) >= 0) return false;
      /* 标准模式：画质固定标准档不显示；数量已并入胶囊组，别再单画一行。
         视频的派生尺寸与帧数由 resolution / duration_seconds 统一展开，
         原本 H3 目录里裸着的 aspect_ratio / megapixels 输入框也一并收口。 */
      if (standardMode && name === 'quality') return false;
      if (stdVideo && ['aspect_ratio', 'megapixels', 'width', 'height',
        'total_frames', 'fps', 'duration_seconds'].indexOf(name) >= 0) return false;
      if (countName && name === countName) return false;
      /* 素材类参数归左边的上传区，别在参数表单里再渲染成一个文本框 */
      var type = String((params[name] || {}).type || '').toLowerCase();
      return ['image', 'audio', 'video', 'file', 'slot'].indexOf(type) < 0;
    });
    /* 分辨率是入口级参数，放最上面；它选完会展开成下面的画幅/清晰度或宽高 */
    names.sort(function (a, b) {
      if (a === 'resolution') return -1;
      if (b === 'resolution') return 1;
      return 0;
    });
    var resInfo = (state.model && state.model.resolution) || {};
    var resNote = (resInfo.mode === 'fixed' || resInfo.mode === 'none') && resInfo.note && resInfo.note.indexOf('非本地') !== 0
      ? '<div class="param-hint param-note">' + esc(resInfo.note) + '</div>' : '';
    if (!names.length && !resNote) { box.hidden = true; return; }
    box.hidden = false;
    var rows = {};
    names.forEach(function (name) { rows[name] = paramRowHtml(name, params[name] || {}); });
    /* 参数面板设计器给的 group：有就按分组渲染，没有就维持原来的平铺 */
    var panel = (state.model && state.model.panel) || null;
    var body;
    if (panel && panel.groups && panel.groups.length) {
      var placed = {};
      body = panel.groups.map(function (group, index) {
        var listed = (group.names || []).map(String);
        var inner = listed.filter(function (name) {
          if (!rows[name]) return false;
          placed[name] = true;
          return true;
        }).map(function (name) { return rows[name]; }).join('');
        /* 尺寸入口必须置顶：设计器的分组里没有这个虚拟参数（它同时管着宽/高/
           画幅/清晰度），跟着「未分组」落到「其他」的话，用户要翻到最后才看到
           比例。第一组里没显式列过它就插到组首，列过就按设计器的位置来。 */
        if (index === 0 && rows.resolution && listed.indexOf('resolution') < 0) {
          inner = rows.resolution + inner;
          placed.resolution = true;
        }
        return inner ? '<div class="param-group"><h4>' + esc(group.label || group.id) +
          '</h4>' + inner + '</div>' : '';
      }).join('');
      var rest = names.filter(function (name) { return !placed[name]; })
        .map(function (name) { return rows[name]; }).join('');
      if (rest) body += '<div class="param-group"><h4>其他</h4>' + rest + '</div>';
    } else {
      /* 与画布参数区同一口径：先通用参数（标准变量），再自定义参数
         （模型自己开放的 c_* 等），不让两类字段混在一起。 */
      var stdNames = names.filter(function (name) { return isStandardParam(name); });
      var customNames = names.filter(function (name) { return !isStandardParam(name); });
      body = '';
      if (stdNames.length) {
        body += '<div class="param-group"><h4>通用参数</h4>' +
          stdNames.map(function (name) { return rows[name]; }).join('') + '</div>';
      }
      if (customNames.length) {
        body += '<div class="param-group"><h4>自定义参数</h4>' +
          customNames.map(function (name) { return rows[name]; }).join('') + '</div>';
      }
    }
    box.innerHTML = '<div class="fb-head"><strong>参数</strong><small>已按模板默认值预填，可修改</small>' +
      paramEditLink() + '</div>' + resNote + body;
    /* 刷新页面时浏览器会恢复下拉的上次选中值，但不派发 change：只靠事件联动的话，
       会出现「分辨率写着 1:1、下面还是 16:9 / 0.7」，提交时旧默认值把档位盖掉。
       参数区重画完补一次同步（提交前 collectPayload 还有一道兜底）。 */
    syncFromResolution();
    paintSizeControls();
  }

  /* 本地工作流的参数面板由设计器决定：给一个入口，别让人去翻文档才知道能改 */
  function paramEditLink() {
    var model = state.model || {};
    if (!model.workflow || String(model.provider || '').indexOf('comfy') < 0) return '';
    return '<a class="param-edit" href="/param-panel?source=' +
      encodeURIComponent('model|' + (model.id || '')) + '" title="决定哪些参数给用户调、哪些固定">调整面板</a>';
  }

  function paramRowHtml(name, decl) {
    var current = (decl.default !== undefined && decl.default !== null) ? decl.default : '';
    var hasDefault = current !== '' && current !== null;
    var label = rowLabel(name, decl);
    var hint = name === 'resolution' && decl.hint
      ? '<div class="param-hint">' + esc(decl.hint) + '</div>' : '';
    /* 比例与清晰度分成两个下拉：原来一个「16:9 横屏 · 1376×768 · 1.0MP」把形状和
       像素量绑死，想换清晰度得在六种画幅的 18 条里翻。拆开后换比例不动清晰度、
       换清晰度不动比例，选出来的组合仍合成同一个 resolution 值交给后端展开。 */
    if (name === 'resolution' && sizeGroupsOf(decl).length) {
      return sizeRowHtml(name, decl) + hint;
    }
    if (decl.type === 'select') {
      var head = '<option value=""' + (hasDefault ? '' : ' selected') + '>' +
        esc(decl.placeholder || '按模板默认') + '</option>';
      var options = paramOptions(decl).map(function (opt) {
        return '<option value="' + esc(opt.value) + '"' +
          (hasDefault && String(opt.value) === String(current) ? ' selected' : '') + '>' +
          esc(opt.label) + '</option>';
      }).join('');
      return '<div class="param-row">' + label +
        '<select data-param="' + esc(name) + '">' + head + options + '</select></div>' + hint;
    }
    if (decl.type === 'switch') {
      var on = hasDefault && (current === true || current === 'true');
      var offSel = hasDefault && (current === false || current === 'false') ? ' selected' : '';
      return '<div class="param-row">' + label +
        '<select data-param="' + esc(name) + '"><option value="">按模板默认</option>' +
        '<option value="true"' + (on ? ' selected' : '') + '>开</option>' +
        '<option value="false"' + (offSel) + '>关</option></select></div>';
    }
    /* 种子预填模板值：目录里只写「-1 = 每次随机」，但模板本身往往是个好种子。
       预填它，点一下生成就是 ComfyUI 里那张；想换一张点旁边的「随机」。 */
    var shown = current;
    if (decl.type === 'number' && (shown === '' || Number(shown) < 0) &&
        typeof decl.template === 'number' && decl.template >= 0) {
      shown = decl.template;
    }
    var dice = name === 'seed'
      ? '<button type="button" class="param-dice" data-seed-random="1"' +
        ' title="改成 -1：每次生成换一个种子">随机</button>' : '';
    var input = '<input data-param="' + esc(name) + '" type="' +
      (decl.type === 'number' ? 'number' : 'text') + '" value="' + esc(shown) + '"' +
      (decl.min !== undefined ? ' min="' + esc(decl.min) + '"' : '') +
      (decl.max !== undefined && Number(decl.max) < 1e6 ? ' max="' + esc(decl.max) + '"' : '') +
      (decl.step !== undefined ? ' step="' + esc(decl.step) + '"' : '') +
      ' placeholder="按模板默认">';
    return '<div class="param-row">' + label + input + dice + '</div>';
  }

  function mediaKind(url) {
    var clean = String(url || '').toLowerCase().split('?')[0];
    if (/\.(mp4|webm|mov|m4v)$/.test(clean)) return 'video';
    if (/\.(mp3|wav|flac|ogg|m4a|aac)$/.test(clean)) return 'audio';
    return 'image';
  }

  /* 图片角标写文件真实像素，不写档位标称值：ResolutionSelector 按 32 倍数网格
     把 1.05MP 取整成 1056×1056，标 1024×1024 反而会被误读成「分辨率没生效」。
     同一张图换 src 只绑一次 load，避免重复渲染叠出一串监听器。 */
  function bindDimTag(img, tag) {
    if (!img || !tag) return;
    var paint = function () {
      var w = img.naturalWidth || img.videoWidth || 0;
      var h = img.naturalHeight || img.videoHeight || 0;
      tag.textContent = w && h ? (w + ' × ' + h) : '';
      tag.hidden = !(w && h);
    };
    if (!img.__dimBound) {
      img.__dimBound = true;
      img.addEventListener('load', paint);
      img.addEventListener('loadedmetadata', paint);
      img.addEventListener('error', function () { tag.hidden = true; });
    }
    paint();
  }

  function renderShow(model) {
    var stage = $('#showStage');
    stage.querySelectorAll('.cover-media').forEach(function (el) { el.remove(); });
    /* 换模型 / 换效果示例时清掉上一次的生成状态，别让旧耗时挂在新模型上 */
    resetLive();
    /* 效果示例下载：cover 是本站 /assets/ 地址（PATCH 已校验），同源 download 落盘。
       文件名从 URL 取，别写死 —— 换示例后文件名跟着变。 */
    var showDl = $('#showDownload');
    if (showDl) {
      showDl.hidden = !model.cover;
      if (model.cover) {
        showDl.href = model.cover;
        showDl.setAttribute('download', fileNameOf(model.cover));
      }
    }
    if (model.cover) {
      var kind = mediaKind(model.cover);
      $('#coverImg').hidden = kind !== 'image';
      if (kind === 'image') {
        $('#coverImg').src = model.cover;
        bindDimTag($('#coverImg'), $('#showDim'));
      } else {
        $('#showDim').hidden = true;
        /* 效果示例也可能是视频/音频，不能用 <img> 硬套 */
        var player = document.createElement(kind);
        player.className = 'cover-media';
        player.src = model.cover;
        player.controls = true;
        player.preload = 'metadata';
        if (kind === 'video') player.playsInline = true;
        stage.insertBefore(player, stage.firstChild);
      }
      $('#showEmpty').hidden = true;
      $('#showSub').textContent = kind === 'image' ? '这张图就是它该出的效果'
        : (kind === 'video' ? '这段视频是它的效果示例' : '这段音频是它的效果示例');
    } else {
      $('#coverImg').hidden = true;
      $('#showDim').hidden = true;
      $('#showEmpty').hidden = false;
    }
    var tags = (model.tags || []).map(function (tag) {
      return '<span class="tag tag-cat">' + esc(tag) + '</span>';
    }).join('');
    // 厂商口径与应用库一致：这里只回答「谁家的模型」，不再写「已接入 / 云端」。
    // 接入方式对用户没有决策价值，厂商名 + 计费才是点「运行」前要看的两件事。
    var vendor = model.vendor_label || model.provider_label || model.provider || '';
    var vendorKey = String(model.vendor || model.provider || '').toLowerCase();
    var cap = { image: '图片', video: '视频', text: '文本', audio: '音频', multimodal: '多模态' }[
      String(model.capability || '')] || '';
    var bill = model.billing === 'free' ? '免费'
      : model.billing === 'credits'
        ? ('需积分' + (model.credit_hint ? ' · ' + model.credit_hint : '')) : '';
    var metaBits = [];
    if (cap) metaBits.push('<span class="tag">' + esc(cap) + '</span>');
    if (vendor) metaBits.push('<span class="tag tag-cat" data-v="' + esc(vendorKey) + '">' +
      esc(vendor) + '</span>');
    if (bill) metaBits.push('<span class="tag tag-bill' +
      (model.billing === 'free' ? ' is-free' : '') + '">' + esc(bill) + '</span>');
    $('#showMeta').innerHTML = tags + metaBits.join('') +
      '<span class="mid" title="' + esc(model.id) + '">' + esc(model.id) + '</span>' +
      (model.description ? '<span class="tag">' + esc(model.description) + '</span>' : '');
    if (model.enabled === false) {
      $('#runBtn').disabled = true;
      $('#runHint').textContent = '这个模型已停用，去接入页开启后再运行';
    }
  }

  /* ----------------------------- 运行 ----------------------------- */

  function collectPayload() {
    var params = {};
    /* 提示词走顶层 prompt，和画布补丁 / 外部脚本 / H3 引擎同一条契约。
     * 放进 params 会被无契约模板当成节点补丁名、被 H3 引擎直接忽略（点运行必 400）。 */
    var prompt = $('#promptInput').value.trim();
    [...document.querySelectorAll('[data-param]')].forEach(function (input) {
      var raw = input.value.trim();
      if (raw === '') return;
      var number = Number(raw);
      params[input.dataset.param] = Number.isFinite(number) && /^-?\d/.test(raw) ? number : raw;
    });
    /* 提交前归一化：分辨率档是用户这次明确选的尺寸，派生变量以它为准重写。
       只在 change 里联动是不够的（表单恢复 / 脚本回填 / 跨入口预填都不会派发
       change），后端 expand() 又是「显式同名参数优先」，只要下面还留着模板
       默认值，选的档位就会被静默丢弃：选 1024×1024 却照旧出 1136×640。
       手改下面时 clearResolution() 已清空下拉，这里自然不会覆盖手填值。 */
    var resVars = selectedResolutionVars();
    if (resVars) {
      Object.keys(resVars).forEach(function (name) { params[name] = resVars[name]; });
    }
    var refs = { images: [], videos: [], audios: [] };
    Object.keys(state.slots).forEach(function (key) {
      var item = state.slots[key];
      if (!refs[item.accept]) return;
      /* 有真实槽名就带 slot；引擎/云端模型不带，交给执行端按契约顺序接入 */
      refs[item.accept].push(item.slot
        ? { slot: item.slot, url: item.url } : { url: item.url });
    });
    var payload = { model_id: state.model.id, params: params, snapshot: { label: '模型应用' } };
    // 调试页选的渠道只作用于本次提交；后端临时展开，不写应用配置
    if (state.runChannel) payload.channel_id = state.runChannel;
    if (prompt) payload.prompt = prompt;
    if (refs.images.length || refs.videos.length || refs.audios.length) payload.refs = refs;
    return payload;
  }

  async function run() {
    if (state.running || !state.model) return;
    /* H3 引擎把空提示词判成硬错误，别等提交后才弹 400 */
    if (state.model.provider === 'h3' && !$('#promptInput').value.trim()) {
      $('#runError').textContent = 'H3 视频模型需要先写提示词';
      $('#runError').hidden = false;
      return;
    }
    state.running = true;
    $('#runBtn').disabled = true;
    $('#runError').hidden = true;
    $('#runProgress').hidden = false;
    /* 右侧同步开场：点下去就显示「已提交」，不用等 1.5s 后第一次轮询才有反馈 */
    var live = $('#showLive');
    if (live) { live.hidden = false; live.classList.remove('is-done', 'is-fail'); }
    paintProgress('已提交，正在排队…', undefined, '', '');
    var runStart = Date.now();
    var settled = false;          // 任务真收尾了吗（超时/提交失败都不算：任务可能还在后台跑）
    try {
      var payload = collectPayload();
      state.lastRun = { prompt: payload.prompt || '', params: payload.params || {},
        model: state.model };
      var task = await api('/api/gen/tasks', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      state.taskId = task.task_id;
      showCancel(true);
      var done = await waitTask(task.task_id);
      settled = true;
      /* 自己点的取消不是「生成失败」：别弹一屏审计报文，一句话说清就行 */
      if (done.cancelled) {
        paintProgress('已取消 · 已停止等待', undefined, '', 'is-fail');
        toast('已取消这次生成');
        return;
      }
      if (done.status !== 'succeeded') {
        showRunFailure(done);
        return;
      }
      /* 生成成功：结果图直接顶到右侧大图区，不用再手动点缩略图设置。 */
      replayResult(done.result || {}, '本次生成 · ' + $('#modelName').textContent);
      toast('完成 · 总用时 ' + fmtElapsed(Date.now() - runStart));
    } catch (e) {
      $('#runError').textContent = e.message;
      $('#runError').hidden = false;
      /* 提交就失败（没进轮询）也要在右侧留个红条，否则那边会永远停在「已提交」 */
      paintProgress('提交失败 · ' + e.message, undefined, '', 'is-fail');
    } finally {
      state.running = false;
      $('#runBtn').disabled = state.model && state.model.enabled === false;
      $('#runProgress').hidden = true;
      /* 只有真收尾才把任务号丢掉：超时那条任务可能还在后台跑，取消按钮得留着 */
      if (settled) { state.taskId = ''; showCancel(false); }
      /* 左侧进度条收起，右侧终态条继续留着（完成/失败 + 用时），看结果时能回顾 */
      loadRecent();
    }
  }

  /* 失败不只给一句 error：排队/运行耗时 + 提交报文 + 原始响应（后端已脱敏截断），
     排错时先看「到底发了什么、对方回了什么」，再怀疑自己的映射配置。 */
  function showRunFailure(task) {
    var audit = task.audit || {};
    var secs = function (from, to) {
      if (!from || !to || to < from) return '';
      return ' · 耗时 ' + Math.round(to - from) + 's';
    };
    var html = '<b>' + esc(task.error || '任务没有成功') + '</b>' +
      '<div class="run-audit-meta">' +
      (task.started_at && task.created_at
        ? '排队 ' + Math.max(0, Math.round(task.started_at - task.created_at)) + 's' : '') +
      secs(task.started_at, task.finished_at) +
      (audit.submit_ms !== undefined ? ' · 提交 ' + audit.submit_ms + 'ms' : '') +
      (audit.poll_ms !== undefined ? ' · 轮询全程 ' + Math.round(audit.poll_ms / 1000) + 's' : '') +
      '</div>';
    if (audit.request) {
      html += '<pre class="run-audit-pre">提交：' + esc(audit.request.endpoint || '') + '\n' +
        esc(audit.request.body || '') + '</pre>';
    }
    if (audit.response) {
      html += '<pre class="run-audit-pre">响应：' + esc(audit.response) + '</pre>';
    }
    if (audit.diagnosis && audit.diagnosis.kind === 'config') {
      /* 映射没配、节点没装这类错误停在提交之前，本来就没有 ComfyUI 报文。
         这时说「没有留痕」等于把人劝退：直接点明是配置问题、改完不用重试等报文。 */
      html += '<div class="run-audit-meta">这是配置问题：工作流没提交到 ComfyUI，'
        + '所以没有提交报文。按上面的提示改完配置、重启服务，再点一次生成。</div>';
    } else if (!audit.request && !audit.response) {
      html += '<div class="run-audit-meta">这条执行链路没有留痕报文（ComfyUI 任务看「提交快照」）。</div>';
    }
    /* 云端没跑成但预览里有片：任务照样判失败，兜底视频只当参考，别让人以为生成成功 */
    var res = task.result || {};
    if (res.degraded) {
      var fallback = (res.videos || [])[0] || '';
      html += '<div class="run-audit-meta">兜底产物：'
        + esc(res.note || '工作流预览里已有的成片，不是本次生成的')
        + (fallback ? ' · <a href="' + esc(fallback) + '" target="_blank" rel="noopener">打开视频</a>' : '')
        + '</div>';
    }
    var box = $('#runError');
    box.innerHTML = html;
    box.hidden = false;
  }

  /* 用时展示：秒级起步，超过一分钟换「x分x秒」，别刷成一长串数字 */
  function fmtElapsed(ms) {
    var s = Math.max(0, Math.round(ms / 1000));
    return s >= 60 ? Math.floor(s / 60) + '分' + (s % 60) + '秒' : s + 's';
  }

  /* 进度只算一次、左右两侧一起画。左侧表单下方的 run-progress 和右侧效果面板的
     show-live 是同一份数据：不能一边显示「生成中」另一边还停在「已提交」。
     pct 为 undefined（执行端没报百分比）时两条进度条都藏起来，只留状态与耗时，
     别画一条空条让人以为卡在 0%。 */
  function paintProgress(text, pct, elapsed, cls) {
    var pt = $('#progressText'), lt = $('#liveText'), le = $('#liveElapsed');
    if (pt) pt.textContent = text;
    if (lt) lt.textContent = text;
    if (le) {
      le.textContent = elapsed || '';
      le.hidden = !elapsed;
    }
    var show = pct !== undefined && pct !== null;
    var width = show ? Math.min(100, Math.max(0, pct)) + '%' : '0';
    [['#progressTrack', '#progressFill'], ['#liveTrack', '#liveFill']].forEach(function (pair) {
      var track = $(pair[0]), fill = $(pair[1]);
      if (!track || !fill) return;
      track.hidden = !show;
      fill.style.width = width;
    });
    var live = $('#showLive');
    if (live) {
      live.classList.remove('is-done', 'is-fail');
      if (cls) live.classList.add(cls);
    }
  }

  function resetLive() {
    var live = $('#showLive');
    if (live) { live.hidden = true; live.classList.remove('is-done', 'is-fail'); }
  }

  /* 取消按钮跟「有没有一条没收尾的任务」走，不跟 running 走：
     前端等得不耐烦停了轮询，后端可能还在跑，那会儿才是最需要能停下来的时刻。 */
  function showCancel(on) {
    var btn = $('#runCancel');
    if (!btn) return;
    btn.hidden = !on;
    if (on) return;
    btn.disabled = false;                       // 收尾了就把按钮复位，下次提交能再点
    btn.textContent = btn.dataset.idle || '取消这次生成';
  }

  /* 取消的语义要按渠道分开说：本地 ComfyUI 是真删队列项 / 打断执行；
     云端 / 外部 API 没有取消接口，停了只是本地不再等，平台侧照样跑完并计费。 */
  async function cancelRun() {
    var taskId = state.taskId;
    if (!taskId || state.cancelBusy) return;
    state.cancelBusy = true;
    var btn = $('#runCancel');
    if (btn) { btn.disabled = true; btn.textContent = '取消中…'; }
    try {
      /* 后端在 cancel_detail 里自己说了这次是「真停」（ComfyUI 删队列/打断）
         还是「只停本地等待」（云端没取消接口，平台侧照样跑完并计费），照抄它的口径 */
      var res = await api('/api/gen/tasks/' + encodeURIComponent(taskId) + '/cancel',
        { method: 'POST' });
      var remote = res && res.cancel_detail && res.cancel_detail.remote;
      toast(remote ? '已停止本地等待；云端仍会跑完并计费' : '已取消，已通知执行端停止');
      if (state.running) {
        paintProgress('已取消 · 正在收尾…', undefined, '', 'is-fail');
      } else {
        state.taskId = '';                      // 早就超时不再轮询了：没有后续回调，就地收尾
        showCancel(false);
      }
    } catch (e) {
      toast('取消失败：' + e.message, true);
    } finally {
      state.cancelBusy = false;
      if (btn && !btn.hidden) {
        btn.disabled = false;
        btn.textContent = btn.dataset.idle || '取消这次生成';
      }
    }
  }

  /* 轮询上限对齐后端，而不是自己拍一个数：本地 ComfyUI 的历史超时是 60 分钟
     （COMFY_HISTORY_TIMEOUT），云端 / 外部 API 按各自通道的超时（默认 30 分钟）。
     原来这里 400 次 × 1.5s = 10 分钟就判「等待超时」，可后端还在老老实实跑——
     红条一出，用户以为失败了又点一次生成，等于白烧一遍额度。
     真要提前收手，现在有「取消这次生成」，别再拿超时当取消用。 */
  var MAX_WAIT_TRIES = 2600;      /* 2600 × 1.5s ≈ 65 分钟 */
  var SLOW_WAIT_TRIES = 400;      /* 10 分钟：只加一句「还在跑」，不判失败 */

  function waitTask(taskId) {
    var startedAt = Date.now();
    return new Promise(function (resolve, reject) {
      var tries = 0;
      var timer = setInterval(async function () {
        tries += 1;
        try {
          var cur = await api('/api/gen/tasks/' + encodeURIComponent(taskId));
          var used = fmtElapsed(Date.now() - startedAt);
          var pct = cur.progress && cur.progress.percent;
          if (cur.status === 'running') {
            paintProgress('生成中…' +
              (pct !== undefined ? ' ' + Math.round(pct) + '%' : '') + ' · 已用时 ' + used +
              (tries > SLOW_WAIT_TRIES ? ' · 还在跑，要停就点「取消这次生成」' : ''),
              pct, '已用时 ' + used, '');
          } else if (['succeeded', 'failed', 'canceled'].indexOf(cur.status) >= 0) {
            /* 终态也在右侧留痕：成功绿、失败红，耗时停在最后一轮的值不再跳 */
            paintProgress((cur.status === 'succeeded' ? '完成 · 总用时 ' : '失败 · 用时 ') + used,
              cur.status === 'succeeded' ? 100 : pct, used,
              cur.status === 'succeeded' ? 'is-done' : 'is-fail');
          } else {
            paintProgress('已提交，正在排队… 已等待 ' + used, undefined, '已等待 ' + used, '');
          }
          if (['succeeded', 'failed', 'canceled'].indexOf(cur.status) >= 0) {
            clearInterval(timer);
            resolve(cur);
          }
        } catch (e) {
          clearInterval(timer);
          reject(e);
        }
        if (tries > MAX_WAIT_TRIES) {
          clearInterval(timer);
          reject(new Error('等待超时（超过 65 分钟）：后台可能仍在跑，'
            + '到「任务」页看状态或取消，别急着重新提交'));
        }
      }, 1500);
    });
  }

  function fileNameOf(url) {
    var name = String(url || '').split('?')[0].split('/').pop() || String(url || '');
    try { return decodeURIComponent(name); } catch (e) { return name; }
  }

  function guessGroup(url) {
    var clean = String(url || '').toLowerCase().split('?')[0];
    if (/\.(mp4|webm|mov|m4v|gif)$/.test(clean)) return 'videos';
    if (/\.(mp3|wav|flac|ogg|m4a|aac)$/.test(clean)) return 'audios';
    if (/\.(txt|json|srt|vtt|md|csv)$/.test(clean)) return 'texts';
    if (/\.(png|jpe?g|webp|bmp|svg)$/.test(clean)) return 'images';
    return 'files';
  }

  /** 产物分桶：items 里的 kind 优先，再补目录桶与 outputs，最后按扩展名兜底。 */
  function groupResult(result) {
    var groups = {};
    var seen = {};
    RESULT_GROUPS.forEach(function (g) { groups[g.key] = []; });
    function push(key, url) {
      if (!url || seen[url] || !groups[key]) return;
      seen[url] = 1;
      groups[key].push(url);
    }
    (result.items || []).forEach(function (item) {
      var url = typeof item === 'string' ? item : (item && item.url);
      var kind = (item && typeof item === 'object') ? item.kind : '';
      push(ITEM_KIND_GROUP[kind] || guessGroup(url), url);
    });
    RESULT_GROUPS.forEach(function (g) {
      (result[g.key] || []).forEach(function (url) { push(g.key, url); });
    });
    (result.outputs || []).forEach(function (url) { push(guessGroup(url), url); });
    return groups;
  }

  /* 下载链接：产物都在本站 assets/output（同源），<a download> 直接落盘。
     文件名取 URL 末段，和「文件」类那套一致；不写死中文名避免编码问题。 */
  function dlLink(url, cls, text) {
    return '<a class="' + cls + '" href="' + esc(url) + '" download="' +
      esc(fileNameOf(url)) + '" title="下载 ' + esc(fileNameOf(url)) + '">' + text + '</a>';
  }

  function resultGroupHtml(group, urls) {
    /* 图片/视频/音频给「存到资产」：生成产物默认只落 assets/output，进库由用户点 */
    var saveBtn = /^(images|videos|audios)$/.test(group.key)
      ? '<button type="button" class="btn ghost res-save" data-save="' + group.key +
        '" title="把这一组产物存进资产库（带提示词与生成参数）">存到资产</button>'
      : '';
    var head = '<div class="res-group"><div class="res-head"><strong>' + group.label +
      '</strong><small>' + urls.length + ' 个</small>' + saveBtn + '</div>';
    var body;
    if (group.key === 'videos') {
      /* 多视频友好展示：与多图同款网格 + 序号角标，单条保持原来的整行播放器 */
      if (urls.length > 1) {
        body = '<div class="res-grid video-grid">' + urls.map(function (url, i) {
          return '<div class="res-video-card">' +
            '<span class="res-index">' + (i + 1) + ' / ' + urls.length + '</span>' +
            '<video src="' + esc(url) + '" controls playsinline preload="metadata"></video>' +
            '<button type="button" class="res-zoom" data-zoom="' + esc(url) +
            '" title="放大查看">⤢</button>' +
            dlLink(url, 'res-dl', '↓') + '</div>';
        }).join('') + '</div><div class="res-url">' + esc(urls[0]) + '</div>';
      } else {
        body = urls.map(function (url) {
          return '<div class="res-video"><video src="' + esc(url) +
            '" controls playsinline preload="metadata"></video>' +
            '<div class="res-url">' + esc(url) + dlLink(url, 'res-dl-inline', '下载') + '</div></div>';
        }).join('');
      }
    } else if (group.key === 'images') {
      /* 多图友好展示：网格 + 序号角标（>1 张才编号）+ 真实像素角标 + 点图放大 */
      body = '<div class="res-grid img-grid">' + urls.map(function (url, i) {
        var index = urls.length > 1
          ? '<span class="res-index">' + (i + 1) + ' / ' + urls.length + '</span>' : '';
        /* 缩略图自带分辨率角标：本次跑完就能对上左边选的尺寸档 */
        return '<div class="res-thumb">' + index + '<img src="' + esc(url) +
          '" alt="结果 ' + (i + 1) + '" title="点击设为效果示例" data-cover="' + esc(url) +
          '"><span class="res-dim" hidden></span>' +
          '<button type="button" class="res-zoom" data-zoom="' + esc(url) +
          '" title="放大查看">⤢</button>' + dlLink(url, 'res-dl', '↓') + '</div>';
      }).join('') + '</div><div class="res-url">' + esc(urls[0]) + '</div>';
    } else if (group.key === 'audios') {
      body = urls.map(function (url) {
        return '<div class="res-audio"><div class="res-name">♪ ' + esc(fileNameOf(url)) +
          '</div><audio src="' + esc(url) + '" controls preload="metadata"></audio>' +
          '<div class="res-url">' + esc(url) + dlLink(url, 'res-dl-inline', '下载') + '</div></div>';
      }).join('');
    } else {
      body = urls.map(function (url) {
        return '<div class="res-file"><a href="' + esc(url) +
          '" target="_blank" rel="noopener" download>' + esc(fileNameOf(url)) +
          '</a><div class="res-url">' + esc(url) + '</div></div>';
      }).join('');
    }
    return head + body + '</div>';
  }

  function showResult(result) {
    var box = $('#showResult');
    var body = $('#resultBody');
    var groups = groupResult(result);
    var filled = RESULT_GROUPS.filter(function (g) { return groups[g.key].length; });
    if (!filled.length) { box.hidden = true; return; }
    var total = filled.reduce(function (sum, g) { return sum + groups[g.key].length; }, 0);
    box.hidden = false;
    var credits = result && result.usage ? result.usage.credits : null;
    var usageText = (credits !== null && credits !== undefined && credits !== '')
      ? ' · 本次消耗 ' + credits + ' 积分' : '';
    $('#resultMeta').textContent = total + ' 个产物 · ' + filled.map(function (g) {
      return g.label + ' ' + groups[g.key].length;
    }).join(' · ') + ' · 已落 assets/output/' + usageText;
    body.innerHTML = filled.map(function (g) {
      return resultGroupHtml(g, groups[g.key]);
    }).join('');
    body.querySelectorAll('.res-thumb img').forEach(function (img) {
      var thumb = img.parentElement;
      bindDimTag(img, thumb && thumb.querySelector('.res-dim'));
    });
    body.querySelectorAll('img[data-cover]').forEach(function (img) {
      img.addEventListener('click', function () { setCover(img.dataset.cover); });
    });
    body.querySelectorAll('[data-zoom]').forEach(function (btn) {
      btn.addEventListener('click', function (ev) { ev.stopPropagation(); openLightbox(btn.dataset.zoom); });
    });
    body.querySelectorAll('[data-save]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        saveResults(btn.dataset.save, groups[btn.dataset.save] || []);
      });
    });
    if (!state.model.cover && groups.images.length) {
      $('#showSub').textContent = '点运行结果里的图片即可设为效果示例';
    }
  }

  /* 把结果里的第一份媒体画到右侧大图区（效果示例位），本次生成与历史回放共用。
     只展示不改 state.model.cover —— 那是模型门面，要改得用户显式点「设为效果示例」。
     视频/音频用 <video>/<audio> 承载，先清掉上一次回放留下的节点。 */
  function showOnStage(result, note) {
    var stage = $('#showStage');
    if (!stage) return;
    stage.querySelectorAll('.cover-media').forEach(function (el) { el.remove(); });
    var groups = groupResult(result || {});
    var pick = ['images', 'videos', 'audios'].filter(function (k) {
      return groups[k] && groups[k].length;
    })[0];
    if (!pick) return;   /* 只有文本/文件时大图维持现状，别拿文件图标当效果示例 */
    var url = groups[pick][0];
    var kind = mediaKind(url);
    var img = $('#coverImg');
    var dim = $('#showDim');
    img.hidden = kind !== 'image';
    if (kind === 'image') {
      img.src = url;
      bindDimTag(img, dim);
    } else {
      dim.hidden = true;
      var player = document.createElement(kind);
      player.className = 'cover-media';
      player.src = url;
      player.controls = true;
      player.preload = 'metadata';
      if (kind === 'video') player.playsInline = true;
      stage.insertBefore(player, stage.firstChild);
    }
    $('#showEmpty').hidden = true;
    $('#showSub').textContent = note || '本次生成的结果';
    /* 下载入口跟着展示的媒体走，文件名取 URL 末段 */
    var dl = $('#showDownload');
    if (dl) {
      dl.hidden = false;
      dl.href = url;
      dl.setAttribute('download', fileNameOf(url));
    }
  }

  /* 一次结果的完整回放：下方分组结果 + 右侧大图。生成成功和历史点选都走这里。 */
  function replayResult(result, note) {
    showResult(result || {});
    showOnStage(result, note);
  }

  /* 生成结果入库：来源 = 应用页，提示词与参数取提交那一刻的快照（state.lastRun）。
     同一组一次全部存；重复点不会翻倍（capture 按 URL/sha1 去重）。 */
  var GROUP_SAVE_KIND = { images: 'image', videos: 'video', audios: 'audio' };
  var GEN_PARAM_KEYS = ['width', 'height', 'aspect_ratio', 'megapixels',
    'steps', 'cfg', 'seed', 'fps'];

  function genSnapshot(kind) {
    var run = state.lastRun || {};
    var model = run.model || state.model || {};
    var gen = { kind: kind };
    if (model.label || model.title) gen.model = model.label || model.title;
    if (model.id) gen.model_key = model.id;
    if (model.provider) gen.engine = model.provider;
    var params = run.params || {};
    GEN_PARAM_KEYS.forEach(function (key) {
      if (params[key] !== undefined && params[key] !== '') gen[key] = params[key];
    });
    if (params.duration_seconds !== undefined && params.duration_seconds !== '') {
      gen.duration = params.duration_seconds;
    }
    return gen;
  }

  async function saveResults(groupKey, urls) {
    if (!urls || !urls.length) return;
    var run = state.lastRun || {};
    var gen = genSnapshot(GROUP_SAVE_KIND[groupKey] || mediaKind(urls[0]));
    var saved = 0;
    var failed = 0;
    for (var i = 0; i < urls.length; i++) {
      try {
        await api('/api/hooks/capture', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            url: urls[i], source: 'app', name: fileNameOf(urls[i]),
            prompt: run.prompt || '', tags: ['应用'], gen: gen
          })
        });
        saved += 1;
      } catch (e) { failed += 1; }
    }
    toast(saved
      ? ('已存 ' + saved + ' 个到资产库' + (failed ? '，' + failed + ' 个失败' : ''))
      : '存入资产库失败', !saved);
  }

  /* 多图结果放大查看：点缩略图仍是「设为效果示例」，⤢ 走这里看大图，互不抢事件。 */
  function openLightbox(url) {
    var box = document.getElementById('genLightbox');
    if (!box) {
      box = document.createElement('div');
      box.id = 'genLightbox';
      box.className = 'gen-lightbox';
      box.hidden = true;
      box.innerHTML = '<button type="button" class="gen-lb-close" title="关闭">×</button>' +
        '<img class="gen-lb-img" alt="放大预览">' +
        '<video class="gen-lb-video" controls playsinline preload="metadata"></video>' +
        '<a class="gen-lb-dl" download title="下载原文件">下载原文件</a>';
      document.body.appendChild(box);
      box.addEventListener('click', function (ev) {
        if (ev.target === box || ev.target.closest('.gen-lb-close')) box.hidden = true;
      });
      document.addEventListener('keydown', function (ev) {
        if (ev.key === 'Escape' && !box.hidden) box.hidden = true;
      });
    }
    var img = box.querySelector('.gen-lb-img');
    var video = box.querySelector('.gen-lb-video');
    var dl = box.querySelector('.gen-lb-dl');
    var isVideo = mediaKind(url) === 'video';
    img.hidden = isVideo;
    video.hidden = !isVideo;
    if (isVideo) { video.src = url; video.pause && video.pause(); }
    else img.src = url;
    dl.href = url;
    dl.setAttribute('download', fileNameOf(url));
    box.hidden = false;
  }

  async function setCover(url) {
    /* 效果示例用 <img> 承载，只收图片；视频/音频留在运行结果里用对应播放器看 */
    if (mediaKind(url) !== 'image') {
      toast('效果示例只收图片；视频/音频在运行结果里直接查看', true);
      return;
    }
    try {
      var updated = await api('/api/gen/models/' + encodeURIComponent(state.model.id), {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cover: url })
      });
      /* PATCH 只回门面字段，保留目录里的 output_kind / inputs 等声明 */
      state.model = Object.assign({}, state.model, updated);
      renderShow(state.model);
      toast('已把这张结果设为效果示例');
    } catch (e) {
      toast(e.message, true);
    }
  }

  /* 分辨率 ↔ 画幅 / 清晰度联动。
     这两个控件是同一尺寸的两种说法：各显示各的值时，提交的显式参数优先，用户选的
     那档会被静默覆盖（选 1024×1024 却仍按 16:9 / 0.7MP 出图）。三道防线：
     选档位 → 同步下面；手改下面 → 清空档位；提交前 → 按档位重写派生变量。
     最后一道不能省：浏览器刷新会恢复下拉值却不派发 change。 */
  var SIZE_VARS = ['aspect_ratio', 'megapixels', 'width', 'height'];

  function resolutionOptions() {
    var decl = (((state.model || {}).params) || {}).resolution || {};
    return (decl.options || []).filter(function (opt) { return opt && typeof opt === 'object'; });
  }

  /* 当前选中的档位展开成哪些契约变量；没选（按模板默认）返回 null。
     用 document 查询而不是 #paramBlocks.querySelector：参数区重画前/测试桩里
     也能安全返回 null，不会因为容器还没有子节点就抛错。 */
  function selectedResolutionVars() {
    var sel = document.querySelector('select[data-param="resolution"]');
    if (!sel || !sel.value) return null;
    var hit = resolutionOptions().filter(function (opt) {
      return String(opt.value) === String(sel.value);
    })[0];
    return (hit && hit.vars) || null;
  }

  function syncFromResolution() {
    var vars = selectedResolutionVars();
    if (!vars) return;      /* 空值 = 按模板默认，下面的值保持原样 */
    Object.keys(vars).forEach(function (name) {
      var input = document.querySelector('[data-param="' + name + '"]');
      if (!input) return;
      input.value = String(vars[name]);
      if (input.dispatchEvent) {
        input.dispatchEvent(new Event('input', { bubbles: true }));
      }
    });
  }

  function clearResolution() {
    var sel = document.querySelector('select[data-param="resolution"]');
    if (sel && sel.value) sel.value = '';
    /* 拆开后的两个可见下拉要跟着回「按模板」：否则面板上还写着 16:9 / 1.0MP，
       实际提交的是手填的宽高，两处说的不是一回事。 */
    var aspectSel = document.querySelector('select[data-size-aspect]');
    var tierSel = document.querySelector('select[data-size-tier]');
    if (aspectSel && aspectSel.value) aspectSel.value = '';
    if (tierSel) {
      tierSel.disabled = true;
      tierSel.innerHTML = '<option value="">先选比例</option>';
    }
    paintSizePreview(true);
  }

  $('#paramBlocks').addEventListener('change', function (ev) {
    var el = ev.target;
    if (el && el.dataset) {
      if (el.dataset.sizeAspect !== undefined) { onSizeAspect(el); return; }
      if (el.dataset.sizeTier !== undefined) { setResolution(el.value); return; }
    }
    var name = el && el.dataset ? el.dataset.param : '';
    if (!name) return;
    if (name === 'resolution') { syncFromResolution(); return; }
    if (SIZE_VARS.indexOf(name) >= 0) clearResolution();
  });

  $('#runBtn').addEventListener('click', run);
  $('#runCancel').addEventListener('click', cancelRun);
  /* 种子「随机」按钮：只改同行的输入框，不动别的参数 */
  $('#paramBlocks').addEventListener('click', function (ev) {
    /* 自定义宽高：切换输入框 / 应用写了就走隐藏 resolution 的同一条链路 */
    var customToggle = ev.target.closest('[data-gp-custom]');
    if (customToggle) {
      var box = customToggle.closest('.gp-custom-size').querySelector('[data-gp-custom-box]');
      if (box) box.hidden = !box.hidden;
      return;
    }
    if (ev.target.closest('[data-gp-custom-apply]')) { applyCustomSize(); return; }
    /* 标准生图胶囊：点选后写回内核下拉并派发 change，复用既有联动与提交链路 */
    var pill = ev.target.closest('[data-gpill]');
    if (pill) {
      var value = pill.getAttribute('data-value') || '';
      var kind = pill.getAttribute('data-gpill');
      var wrapEl = pill.closest('.std-gen-block') || document;
      var kernel;
      if (kind === 'ratio') kernel = document.querySelector('select[data-size-aspect]');
      else if (kind === 'tier') {
        /* 分辨率档位是按当前比例分组的；没选比例先自动补第一组，否则
           tier 内核下拉还是 disabled，写 value 也写不进去。 */
        var arSel = document.querySelector('select[data-size-aspect]');
        if (arSel && !arSel.value) {
          var groups = sizeGroupsOf((((state.model || {}).params) || {}).resolution);
          if (groups.length) {
            arSel.value = groups[0].value;
            arSel.dispatchEvent(new Event('change', { bubbles: true }));
          }
        }
        kernel = document.querySelector('select[data-size-tier]');
      } else if (kind === 'duration') kernel = wrapEl.querySelector('[data-param="duration_seconds"]');
      else if (kind === 'count') kernel = document.querySelector('[data-param="' + standardCountName() + '"]');
      if (kernel) {
        kernel.value = value;
        kernel.dispatchEvent(new Event('change', { bubbles: true }));
      }
      paintCapsuleSummary();
      return;
    }
    var btn = ev.target.closest('[data-seed-random]');
    if (!btn) return;
    var row = btn.closest('.param-row');
    var input = row && row.querySelector('input[data-param]');
    if (!input) return;
    input.value = '-1';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    toast('本次将使用随机种子');
  });
  $('#editBtn').addEventListener('click', function () {
    // 编辑门面已并入「模型接入与互通」页尾的模型表（?edit= 会直接打开那张弹窗）
    location.href = '/workflow-exchange?edit=' +
      encodeURIComponent(state.model ? state.model.id : '') + '#models';
  });

  boot();
})();
