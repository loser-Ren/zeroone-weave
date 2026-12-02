/* 画布补丁：自定义节点参数区的唯一实现（展示型 / 生成型共用）。
 *
 * 之前这件事写了两遍：canvas-ext-nodes.js 里一份（笔记卡的字段），
 * canvas-custom-node.js 里一份（带 runtime 的节点）。两份的控件集合还不一样，
 * 于是「同一个类型写一行 type 却有两种长相」，加一种控件要改两处、改漏一处就静默。
 * 更糟的是自定义节点那份只认 #panel —— 节点坞一接管（panel.hidden），
 * 参数区就永远不渲染，合成台的六个参数在界面上一个都填不了。
 *
 * 这份补丁把「在哪儿画」和「怎么画」都收成一份：
 *   1. host()      锚点：节点坞优先（常态），完整面板兜底；
 *   2. sectionsOf() 分组：ui.sections 为准，没写就按字段顺序平铺 —— 分组写错不该让
 *                  整个参数区变成空白（空数组也算「没写」）；
 *   3. mount()     渲染 + 取值 + 写回 node.params，控件类型与后端 FIELD_TYPES 对齐。
 *   4. actions     字段旁的动作按钮：声明只写 action:"audio-trim"，实现由业务模块
 *                  注册进 nf.actions，参数区不需要知道「裁剪」是什么东西。
 *
 * 关掉：window.__nodeFields.off = true（两份节点都退回各自原来的表现）。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-node-fields.css?v=' + (window.__ASSET_V__ || '');
  var SKIP = { prompt: 1 };   /* 提示词归基线那个编辑框，别出现两个输入口 */

  var nf = {
    off: false,
    css: injectCss,
    host: host,
    sectionsOf: sectionsOf,
    mount: mount,
    unmount: unmount,
    refresh: refresh,
    /* 字段动作注册表：声明里写 action:"xxx"，这里注册同名函数即可长出按钮。
       字段模块不知道自己画的是什么业务 —— 音频裁剪、选素材、取色都走同一个口，
       加一种动作只改一个文件，不用再往参数区里塞 if。 */
    actions: {},
    action: function (id, fn) {
      if (!id || typeof fn !== 'function') return;
      nf.actions[String(id)] = fn;
    },
    /* 后端 FIELD_TYPES 的前端镜像：加控件先在这里加一行，两种节点同时生效 */
    TYPES: { text: 1, textarea: 1, number: 1, int: 1, bool: 1, select: 1,
             media: 1, model: 1, aspect: 1, json: 1 }
  };
  window.__nodeFields = nf;

  function h3() { return window.__h3 || null; }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function injectCss() {
    if (document.querySelector('link[data-nf-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-nf-css', '1');
    document.head.appendChild(link);
  }

  /* ------------------------------------------------------------ 锚点 */

  /* 坞优先：它是常态编辑入口，而且坞一开基线会把 #panel 收回（syncPanelTakeover），
     只看面板等于永远看不到参数区。两处都返回「插到谁前面 / 后面」，由 mount 决定。 */
  function host() {
    var dock = document.querySelector('.nd-dock');
    var wrap = dock && !dock.hidden ? dock.querySelector('.nd-prompt-wrap') : null;
    if (wrap && wrap.parentNode) return { el: wrap, mode: 'before', host: 'dock' };
    var panel = document.getElementById('panel');
    if (panel && !panel.hidden) {
      var prompt = panel.querySelector('.h3-panel-prompt');
      if (prompt && prompt.parentNode) return { el: prompt, mode: 'after', host: 'panel' };
      return { el: panel, mode: 'append', host: 'panel' };
    }
    return null;
  }

  /* ------------------------------------------------------------ 分组 */

  /* 只认 ui.sections（后端 validate_ui 已把 ui.groups 别名归一到这里）。
     但**空数组等于没写**：以前 `sections: []` 会让参数区整块空白，
     声明里字段一堆、界面上一个都没有 —— 这种情况一律退回「按字段顺序平铺」。 */
  function sectionsOf(decl) {
    var fields = (decl && decl.fields) || [];
    var byKey = {};
    fields.forEach(function (f) { if (f && f.key && !SKIP[f.key]) byKey[f.key] = f; });
    var sections = (decl && decl.ui && decl.ui.sections) || [];
    var used = {};
    var out = [];
    sections.forEach(function (sec) {
      if (!sec || !sec.fields) return;
      var keys = sec.fields.filter(function (k) {
        if (!byKey[k] || used[k]) return false;
        used[k] = 1;
        return true;
      });
      if (keys.length) out.push({ title: sec.title || '', note: sec.note || '', fields: keys });
    });
    /* 分组漏掉的字段仍然要能编辑：没被任何 section 收进去的补到末尾，
       否则「加了字段但界面不显示」又会变成一次静默失败。 */
    var rest = Object.keys(byKey).filter(function (k) { return !used[k]; });
    if (rest.length) out.push({ title: out.length ? '其他' : '', note: '', fields: rest });
    return out;
  }

  /* ------------------------------------------------------------ 取值 / 控件 */

  function valueOf(n, f) {
    if (f.key === 'title') return String((n && n.title) || '') || (f.default == null ? '' : f.default);
    var bag = (n && n.params) || {};
    if (Object.prototype.hasOwnProperty.call(bag, f.key)) return bag[f.key];
    if (n && Object.prototype.hasOwnProperty.call(n, f.key)) return n[f.key];
    return f.default;
  }

  function asText(v) {
    if (v == null) return '';
    if (typeof v === 'object') { try { return JSON.stringify(v); } catch (e) { return ''; } }
    return String(v);
  }

  var PLACEHOLDER = {
    media: '图片/视频/音频 URL，留空用上游连线',
    model: '工具 / 模型 id，留空用默认',
    aspect: '画幅，如 16:9 / 9:16 / 1:1',
    json: '{"key": "value"}'
  };

  function control(f, n) {
    var raw = valueOf(n, f);
    var type = nf.TYPES[f.type] ? f.type : 'text';   /* 不认识的控件退成单行文本 */
    var v = asText(raw);
    var id = 'nf-' + f.key;
    var hint = f.note ? esc(f.note) : '';
    var ph = esc(f.note || PLACEHOLDER[type] || '');
    var attrs = ' id="' + id + '" data-nf-field="' + esc(f.key) + '"'
      + ' data-nf-type="' + type + '"'
      + (hint ? ' title="' + hint + '"' : '');
    var input;
    if (type === 'textarea' || type === 'json') {
      input = '<textarea' + attrs + ' rows="' + (type === 'json' ? 3 : 2) + '"'
        + (ph ? ' placeholder="' + ph + '"' : '') + '>' + esc(v) + '</textarea>';
    } else if (type === 'select') {
      var opts = (f.options || []).map(function (opt) {
        return '<option value="' + esc(opt) + '"'
          + (String(opt) === String(raw) ? ' selected' : '') + '>' + esc(opt) + '</option>';
      }).join('');
      input = '<select' + attrs + (hint ? ' title="' + hint + '"' : '') + '>' + opts + '</select>';
    } else if (type === 'bool') {
      input = '<input' + attrs + ' type="checkbox"' + (raw ? ' checked' : '') + '>';
    } else if (type === 'number' || type === 'int') {
      input = '<input' + attrs + ' type="number"'
        + (f.min != null ? ' min="' + esc(f.min) + '"' : '')
        + (f.max != null ? ' max="' + esc(f.max) + '"' : '')
        + (f.step != null ? ' step="' + esc(f.step) + '"' : '')
        + (type === 'int' ? ' step="' + esc(f.step != null ? f.step : 1) + '"' : '')
        + (ph ? ' placeholder="' + ph + '"' : '') + ' value="' + esc(v) + '">';
    } else {
      input = '<input' + attrs + ' type="text"'
        + (ph ? ' placeholder="' + ph + '"' : '') + ' value="' + esc(v) + '">';
    }
    var wide = type === 'textarea' || type === 'json';
    /* 动作按钮：声明里给了 action 才出现。没有对应注册项时按钮仍在 ——
       它是「这里本该能做什么」的可见提示，点了会明说没加载，而不是静默消失。 */
    var act = f.action
      ? '<button type="button" class="nf-act" data-nf-act="' + esc(f.action) + '"'
        + ' data-nf-act-field="' + esc(f.key) + '"'
        + (f.actionTitle ? ' title="' + esc(f.actionTitle) + '"' : '')
        + '>' + esc(f.actionLabel || '…') + '</button>'
      : '';
    return '<div class="nf-row' + (wide ? ' nf-row-wide' : '') + (act ? ' nf-row-act' : '') + '">'
      + '<label class="nf-label" for="' + id + '">' + esc(f.label || f.key)
      + (f.required ? '<i class="nf-req">*</i>' : '') + '</label>'
      + input + act + '</div>';
  }

  function bodyHtml(decl, node) {
    var byKey = {};
    ((decl && decl.fields) || []).forEach(function (f) { if (f && f.key) byKey[f.key] = f; });
    return sectionsOf(decl).map(function (sec) {
      var rows = sec.fields.map(function (k) { return control(byKey[k], node); }).join('');
      return '<div class="nf-sec">'
        + (sec.title ? '<div class="nf-sec-title">' + esc(sec.title) + '</div>' : '')
        + rows
        + (sec.note ? '<div class="nf-note">' + esc(sec.note) + '</div>' : '')
        + '</div>';
    }).join('');
  }

  /* ------------------------------------------------------------ 挂载 */

  function onInput(ev) {
    var el = ev.target;
    var key = el && el.getAttribute && el.getAttribute('data-nf-field');
    if (!key) return;
    var box = el.closest('.nf-wrap');
    var n = box && box._nfNode;
    if (!n) return;
    var type = el.getAttribute('data-nf-type') || 'text';
    var val;
    if (type === 'bool') val = !!el.checked;
    else if (type === 'number' || type === 'int') val = el.value === '' ? '' : Number(el.value);
    else if (type === 'json') {
      var text = el.value.trim();
      if (!text) val = '';
      else {
        try { val = JSON.parse(text); }
        catch (e) { val = el.value; }    /* 半截 JSON 先按原文存，别把用户输入吃掉 */
      }
    } else val = el.value;
    if (key === 'title') {
      n.title = String(val || '').slice(0, 24);
      scheduleRender();
    } else {
      n.params = n.params || {};
      n.params[key] = val;
    }
    var H = h3();
    if (H && H.scheduleSave) H.scheduleSave();
    /* 参数变了不等于「卡片知道参数变了」：依赖参数的补丁（合成台的自动重拼）
       要靠这个信号重算签名，否则改了帧率/字幕还得手动点一次生成。 */
    try {
      document.dispatchEvent(new CustomEvent('canvas:node-params', {
        detail: { nodeId: n.id, key: key, value: val }
      }));
    } catch (e) { /* 老浏览器没有 CustomEvent 构造器：轮不到这条，忽略 */ }
  }

  var titleTimer = 0;
  function scheduleRender() {
    if (titleTimer) return;
    titleTimer = setTimeout(function () {
      titleTimer = 0;
      var H = h3();
      if (H && H.render) H.render();   /* 卡片标题、坞标题都从 nodeTitle(n) 现取 */
    }, 200);
  }

  function toast(msg, bad) {
    var H = h3();
    if (H && H.toast) { H.toast(msg, bad); return; }
    if (window.__mt && window.__mt.toast) window.__mt.toast(msg, bad);
  }

  /* 值变了但签名没变（动作写回了 params）时，控件要跟着刷新。
     innerHTML 重画会把焦点、光标位置、未提交的输入全冲掉，所以只同步 value。 */
  function refresh(boxId) {
    var box = typeof boxId === 'string' ? document.getElementById(boxId) : boxId;
    if (!box) return;
    var decl = box._nfDecl, node = box._nfNode;
    if (!decl || !node) return;
    var byKey = {};
    ((decl && decl.fields) || []).forEach(function (f) { if (f && f.key) byKey[f.key] = f; });
    Array.prototype.forEach.call(box.querySelectorAll('[data-nf-field]'), function (el) {
      var f = byKey[el.getAttribute('data-nf-field')];
      if (!f) return;
      var raw = valueOf(node, f);
      var type = el.getAttribute('data-nf-type') || 'text';
      if (type === 'bool') el.checked = !!raw;
      else if (type === 'select') el.value = asText(raw);
      else el.value = asText(raw);
    });
  }

  /* 动作按钮：注册表里取同名函数，拿到节点、字段和按钮本身。
     返回 Promise 时按钮进入忙碌态，结束后自动回写一次的控件值 ——
     否则「点了裁剪、弹窗里裁完、字段还是旧的」，用户会以为没生效。 */
  function onAction(ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('[data-nf-act]') : null;
    if (!btn) return;
    ev.preventDefault();
    ev.stopPropagation();
    var box = btn.closest('.nf-wrap');
    var node = box && box._nfNode;
    var id = btn.getAttribute('data-nf-act');
    var key = btn.getAttribute('data-nf-act-field');
    var fn = nf.actions[id];
    if (!node) return;
    if (!fn) {
      toast('动作「' + id + '」没有实现，刷新页面再试', true);
      return;
    }
    var decl = box._nfDecl || null;
    var field = null;
    ((decl && decl.fields) || []).forEach(function (f) { if (f && f.key === key) field = f; });
    var label = btn.textContent;
    btn.disabled = true;
    btn.classList.add('is-busy');
    if (label) btn.textContent = '…';
    Promise.resolve(fn(node, { key: key, field: field, decl: decl, btn: btn, box: box }))
      .catch(function (err) {
        var msg = err && err.message ? err.message : String(err);
        toast('「' + (field && field.actionLabel || id) + '」失败：' + msg, true);
      })
      .then(function () {
        btn.disabled = false;
        btn.classList.remove('is-busy');
        if (label) btn.textContent = label;
        refresh(box);
      });
  }

  function signature(decl, node) {
    return String(decl && decl.id || '') + '|' + String(node && node.id || '') + '|'
      + ((decl && decl.fields) || []).map(function (f) {
        return f.key + ':' + f.type + (f.action ? '@' + f.action : '');
      }).join(',')
      + '||' + JSON.stringify(((decl && decl.ui && decl.ui.sections) || []).map(function (s) {
        return [s.title || '', s.fields || []];
      }));
  }

  /* 渲染到当前锚点。boxId 由调用方给（各自一份 DOM id，方便关掉补丁时互不影响）。
     返回 null 表示「这里不该有参数区」—— 调用方不必再判断节点类型。 */
  function mount(boxId, opts) {
    if (nf.off) return null;
    opts = opts || {};
    var decl = opts.decl;
    var node = opts.node;
    var box = document.getElementById(boxId);
    if (!decl || !node || !sectionsOf(decl).length) { if (box) box.hidden = true; return null; }
    var spot = host();
    if (!spot) { if (box) box.hidden = true; return null; }
    injectCss();
    if (!box) {
      box = document.createElement('div');
      box.id = boxId;
      box.className = 'nf-wrap' + (opts.className ? ' ' + opts.className : '');
      box.addEventListener('input', onInput);
      box.addEventListener('change', onInput);
      box.addEventListener('click', onAction);
    }
    if (spot.mode === 'before') spot.el.parentNode.insertBefore(box, spot.el);
    else if (spot.mode === 'after') spot.el.insertAdjacentElement('afterend', box);
    else if (spot.mode === 'append') spot.el.appendChild(box);
    box._nfNode = node;
    box._nfDecl = decl;
    box.setAttribute('data-nf-host', spot.host);
    var sig = signature(decl, node);
    if (box.getAttribute('data-nf-sig') !== sig) {
      box.setAttribute('data-nf-sig', sig);
      box.innerHTML = bodyHtml(decl, node);
    }
    box.hidden = false;
    /* 参数区把坞撑高了：坞是 fixed 定位、left/top 按高度算，不叫它重排一次
       就会停在“放得下时”的坐标上，底部溢出屏幕（2026-11-20 实测：573 高的框
       贴在 742 起，视口 1000 直接切掉三分之一）。 */
    if (window.__ndWake) { try { window.__ndWake(3); } catch (e) { } }
    return box;
  }

  function unmount(boxId) {
    var box = document.getElementById(boxId);
    if (box) box.hidden = true;
  }
})();
