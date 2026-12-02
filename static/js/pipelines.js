/* AI 助手页（/pipelines）。
 *
 * 这一页回答两个问题：**助手是谁**（用哪个模型、能改画布到什么程度）、
 * **它按什么配方干活**（流程 = 有序步骤 + 步骤挂的提示词模板）。
 *
 * 流程那一半：每一步挂三个可换的旋钮——技能（提示词配方）、厂商、模型。
 * 留空 = 跟全局默认走，全局也空 = 按能力自动挑。
 *
 * 流程区交互只做一件事：**改完即存**。用户来这儿就是为了换一家厂商试试，
 * 多一步确认就多一份「我到底存没存」的疑惑。因此每次 change 立刻 PUT 整条流程，
 * 回来后重渲染，屏幕上的值永远等于磁盘上的值。
 *
 * 助手区相反：模型 / 名称 / 提示词 / 能力位是一整套配置，攒着等「保存助手」
 * 一起提交——分开存容易存出「新模型配旧提示词」这种半套状态。
 */
(function () {
  'use strict';

  var API = '/api';
  var state = { data: null, draftSkill: null, busy: false, open: {}, orig: {} };

  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function $(id) { return document.getElementById(id); }
  function flash(text, bad) {
    var el = $('plSaved');
    if (!el) return;
    el.textContent = text || '';
    el.className = 'pl-saved' + (bad ? ' bad' : '');
    clearTimeout(flash.timer);
    flash.timer = setTimeout(function () { el.textContent = ''; }, 2600);
  }

  function findPipe(id) {
    return ((state.data && state.data.pipelines) || []).filter(function (p) { return p.id === id; })[0];
  }
  function engines() { return (state.data && state.data.engines) || []; }
  function providerIds() {
    var seen = {}, out = [];
    engines().forEach(function (e) {
      if (!e.provider || seen[e.provider]) return;
      seen[e.provider] = 1;
      out.push({ id: e.provider, label: e.provider_label || e.provider });
    });
    return out;
  }
  function modelsOf(pid) {
    return engines().filter(function (e) { return !pid || e.provider === pid; });
  }

  /* ------------------------------------------------------------ 技能卡状态 */

  /* 这个技能被几个步骤引用。0 引用不是错，但要写出来：助手只按「步骤引用的技能」
     执行，没挂上去的配方它只会看到名字。 */
  function refCount(sid) {
    var n = 0;
    ((state.data && state.data.pipelines) || []).forEach(function (pipe) {
      (pipe.steps || []).forEach(function (step) { if (step.skill === sid) n += 1; });
    });
    return n;
  }

  /* 额度来自后端（GET /api/agents/pipelines 的 limits），页面不另存一份。 */
  function limitOf(key) {
    var limits = (state.data && state.data.limits) || {};
    return Number(limits[key] || 0);
  }

  function hintOf(len) {
    var cap = limitOf('context');
    var text = '共 ' + len + ' 字';
    if (!cap) return text;
    return text + ' · 助手每轮读前 ' + cap + ' 字'
      + (len > cap ? '（超出的部分它读不到）' : '');
  }

  function skillBox(id) {
    return document.querySelector('.pl-skill[data-skill="' + id + '"]');
  }

  function fieldsOf(box) {
    var autoEl = box.querySelector('[data-role="auto"]');
    var targets = [];
    Array.prototype.forEach.call(box.querySelectorAll('[data-role="target"]:checked'),
      function (x) { targets.push(x.value); });
    return {
      name: ((box.querySelector('[data-role="name"]') || {}).value || '').trim(),
      prompt: ((box.querySelector('[data-role="prompt"]') || {}).value || ''),
      auto: !!(autoEl && autoEl.checked),
      targets: targets
    };
  }

  /* 「改了没存」用值与磁盘那份比对来判断，不靠事件标记：
     用户来回删改成原样，标记会留在「未保存」上，一直骗自己。 */
  function isDirty(box) {
    var old = state.orig[box.getAttribute('data-skill')]
      || { name: '', prompt: '', auto: false, targets: [] };
    var now = fieldsOf(box);
    return now.name !== old.name || now.prompt.trim() !== old.prompt
      || now.auto !== !!old.auto
      || now.targets.join(',') !== (old.targets || []).join(',');
  }

  function markState(box, dirty) {
    box.classList.toggle('is-dirty', !!dirty);
    var badge = box.querySelector('[data-role="state"]');
    if (badge) badge.textContent = dirty ? '未保存' : '';
    Array.prototype.forEach.call(
      box.querySelectorAll('[data-act="save-skill-body"], [data-act="revert-skill"]'),
      function (btn) { btn.disabled = !dirty; });
  }

  function refreshHint(box) {
    var hint = box.querySelector('[data-role="hint"]');
    if (hint) hint.textContent = hintOf(fieldsOf(box).prompt.length);
  }

  /* 改名后步骤里的下拉还挂着旧标签，会显示成「选了一个不存在的东西」。就地改字。 */
  function renameInOptions(id, name) {
    Array.prototype.forEach.call(
      document.querySelectorAll('#plDefSkill, select[data-role="skill"]'),
      function (sel) {
        Array.prototype.forEach.call(sel.options, function (opt) {
          if (opt.value === id) opt.textContent = name;
        });
      });
  }

  /* ------------------------------------------------------------ 助手配置 */

  /* 这一块是 2026-11-23 从画布面板的齿轮里搬出来的「主入口」：用户要在同一页
     看到「助手用哪个模型」和「它按什么配方干活」。数据只走 /api/agents，
     不在这里另存一份——画布面板的齿轮仍是同一份配置的高级编辑（温度、Key、测连接）。

     模型下拉只列 `model_options`（后端按「对话用途」筛过）。生成模型一个都不出现：
     生图和助手本来就是两套脑子，混在一个下拉里选错只会换来一句 400。 */
  var agentState = { agents: [], id: '' };

  function agentById(id) {
    return agentState.agents.filter(function (a) { return a.id === id; })[0] || null;
  }
  function agentNow() { return agentById(agentState.id); }

  function agentModelOptions(agent) {
    return (agent && agent.model_options) || [];
  }

  function loadAgents() {
    return fetch(API + '/agents')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        agentState.agents = (d.agents || []).filter(function (a) { return a && a.id; });
        if (!agentById(agentState.id)) {
          agentState.id = (agentState.agents[0] || {}).id || '';
        }
        fillAgentSelect();
        fillAgentFields();
        return agentState.agents;
      })
      .catch(function (e) { flash('助手配置读取失败：' + (e && e.message || e), true); });
  }

  function fillAgentSelect() {
    var sel = $('plAgentSel');
    if (!sel) return;
    sel.innerHTML = agentState.agents.length
      ? agentState.agents.map(function (a) {
        return '<option value="' + esc(a.id) + '"' +
          (a.id === agentState.id ? ' selected' : '') + '>' + esc(a.name || a.id) + '</option>';
      }).join('')
      : '<option value="">（还没有助手，点「新建助手」）</option>';
  }

  /* 模型那一行下面挂一句实话：这个模型到底能吃什么。用户勾了「图片」才说能看图，
     没勾就明说「图片只给文件名」——不然他会传一张图进去，然后等一句「我没看到图」。 */
  function fillAgentNote() {
    var note = $('plAgentNote');
    if (!note) return;
    var a = agentNow();
    if (!a) {
      note.className = 'pl-note';
      note.textContent = '还没有助手：点右上角「新建助手」，会自动挂上第一个对话模型。';
      return;
    }
    var sel = $('plAgentModel');
    var want = sel ? sel.value : '';
    var row = agentModelOptions(a).filter(function (m) {
      return String(m.id || m.name) === String(want);
    })[0];
    if (!row) {
      note.className = 'pl-note warn';
      note.textContent = '这条连接下还没有对话模型：到「设置 → 模型接入」给模型勾上「对话」用途。';
      return;
    }
    var can = (row.domains_label || []).join('、') || '文字';
    note.className = 'pl-note' + (row.vision ? '' : ' warn');
    note.textContent = '这个模型能吃：' + can
      + (row.vision ? '　能看图，导入的图片会直接发给它。'
        : '　看不了图，图片只把文件名和尺寸写进提示词。')
      // 窗口按「已保存的那个模型」算：下拉里刚换成别的模型时后端还没算过它，
      // 先不显示别人的窗口数字，免得用户照着错的预算去传稿子。
      + (String(want) === String(a.model_ref || '') ? ctxLine(a.context) : '');
  }

  /* 上下文窗口那一行：窗口多大、预算多少字、这个数字从哪来。
     不写这句，用户只会看到「稿子被截断」，却不知道该去模型接入里核对窗口。 */
  function ctxLine(ctx) {
    if (!ctx || !ctx.window) return '';
    var chars = Number(ctx.budget_chars || 0);
    var text = chars >= 10000 ? Math.round(chars / 1000) + ' 千字' : chars + ' 字';
    var origin = ctx.source === 'model' ? '你在模型接入里填的'
      : ctx.source === 'family' ? ctx.source_note
        : '认不出这个模型，按 32000 估';
    return '　窗口 ' + (ctx.window_text || ctx.window) + ' token（' + origin
      + '）→ 本轮可读约 ' + text + '。';
  }

  function fillAgentFields() {
    var a = agentNow();
    var rows = agentModelOptions(a);
    var names = ['plAgentName', 'plAgentModel', 'plAgentPrompt', 'plAgentCtx',
      'plCapRead', 'plCapWrite', 'plCapDelete'];
    if (!a) {
      names.forEach(function (id) { if ($(id)) $(id).value = ''; });
      if ($('plAgentModel')) $('plAgentModel').innerHTML = '<option value="">（无）</option>';
      fillAgentNote();
      return;
    }
    $('plAgentName').value = a.name || '';
    $('plAgentModel').innerHTML = rows.length
      ? rows.map(function (m) {
        var tags = (m.domains || []).map(function (k) {
          return { text: '文', image: '图', video: '视', audio: '音' }[k] || '';
        }).filter(Boolean).join('');
        var head = m.label && m.label !== m.name ? m.name + '（' + m.label + '）' : m.name;
        return '<option value="' + esc(m.id || m.name) + '"' +
          (String(a.model_ref || '') === String(m.id || m.name) ? ' selected' : '') + '>' +
          esc(head + (tags ? ' · ' + tags : '')) + '</option>';
      }).join('')
      : '<option value="">（这条连接下没有对话模型）</option>';
    $('plCapRead').checked = !!(a.capabilities || {}).read;
    $('plCapWrite').checked = !!(a.capabilities || {}).write;
    $('plCapDelete').checked = !!(a.capabilities || {}).delete;
    $('plAgentPrompt').value = a.system_prompt || '';
    // 0 显示成空：留空＝跟随模型窗口。占位符显示自动算出来的字数，
    // 用户一眼看到「不填就是这么多」，也就不会再手填一个更小的值。
    var chars = Number((a.context || {}).budget_chars || 0);
    $('plAgentCtx').value = Number(a.max_context_chars || 0) || '';
    $('plAgentCtx').placeholder = chars ? String(chars) : '0';
    fillAgentNote();
  }

  function saveAgent() {
    var a = agentNow();
    if (!a) { flash('先新建一个助手', true); return Promise.resolve(null); }
    var model = $('plAgentModel').value;
    var caps = { read: $('plCapRead').checked, write: $('plCapWrite').checked,
      delete: $('plCapDelete').checked };
    var payload = {
      name: ($('plAgentName').value || '').trim() || a.name || '新助手',
      model_ref: model,
      system_prompt: $('plAgentPrompt').value || '',
      max_context_chars: Math.max(0, Number($('plAgentCtx').value || 0) || 0),
      capabilities: caps
    };
    return send('PUT', API + '/agents/' + encodeURIComponent(a.id), payload)
      .then(function () {
        // 重读一遍：模型换了之后 `model_options` 与派生字段都要跟着变，
        // 就地 merge 会把「刚存的模型」和「旧的能吃什么」留在同一屏上。
        return loadAgents();
      })
      .then(function () { flash('助手已保存'); })
      .catch(function (e) { flash('没保存：' + e.message, true); });
  }

  /* 新建：先找「模型接入」里第一个对话模型，直接关联好，用户不必先去别处点一遍。 */
  function createAgent() {
    return fetch(API + '/model-providers')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var provs = (d.providers || []).filter(function (p) { return p.enabled !== false; });
        var hit = null;
        (d.models || []).some(function (m) {
          if (m.enabled === false) return false;
          if ((m.uses || []).indexOf('chat') < 0) return false;
          var owner = provs.filter(function (p) { return p.id === m.provider; })[0];
          if (!owner) return false;
          hit = { provider: owner.id, model: m.id };
          return true;
        });
        if (!hit) {
          flash('先到「设置 → 模型接入」登记一个对话模型（给模型勾上「对话」用途）', true);
          return null;
        }
        return send('POST', API + '/agents', {
          name: '新助手', provider_ref: hit.provider, model_ref: hit.model,
          system_prompt: '', capabilities: { read: true, write: true, delete: false }
        });
      })
      .then(function (res) {
        var saved = (res && res.agent) || {};
        if (!saved.id) return null;
        agentState.id = saved.id;
        return loadAgents().then(function () { flash('已新建「' + saved.name + '」'); });
      })
      .catch(function (e) { flash('没建成：' + (e && e.message || e), true); });
  }

  /* ---------------------------------------------------------------- 渲染 */

  function optionList(rows, cur, emptyLabel) {
    var h = '<option value=""' + (cur ? '' : ' selected') + '>' + esc(emptyLabel) + '</option>';
    rows.forEach(function (row) {
      var v = String(row.value != null ? row.value : row.id || '');
      h += '<option value="' + esc(v) + '"' + (v === String(cur || '') ? ' selected' : '') + '>'
        + esc(row.label || v) + '</option>';
    });
    return h;
  }

  function stepRow(pipe, step) {
    var res = step.resolved || {};
    var pid = step.provider || '';
    var hint = '跟全局默认';
    if (res.model) hint = res.source === 'step' ? '本步指定' : (res.source === 'global' ? '全局默认' : '自动挑选');
    return '<div class="pl-step" data-step="' + esc(step.id) + '" data-name="' + esc(step.name) + '"'
      + ' data-cap="' + esc(step.capability || '') + '">'
      + '<label class="pl-on"><input type="checkbox" data-role="enabled"' + (step.enabled === false ? '' : ' checked') + '></label>'
      + '<div class="pl-step-name"><b>' + esc(step.name || step.id) + '</b>'
      + '<span class="pl-step-id">' + esc(step.id) + (step.capability ? ' · ' + esc(step.capability) : '') + '</span></div>'
      + '<label class="pl-step-field"><span>技能</span><select data-role="skill">'
      + optionList(((state.data && state.data.skills) || []).map(function (s) {
        return { id: s.id, label: s.name || s.id };
      }), step.skill, '不指定')
      + '</select></label>'
      + '<label class="pl-step-field"><span>厂商</span><select data-role="provider">'
      + optionList(providerIds(), pid, hint)
      + '</select></label>'
      + '<label class="pl-step-field"><span>模型</span><select data-role="model">'
      + optionList(modelsOf(pid), step.model, pid ? '自动挑' : hint)
      + '</select></label>'
      + '<span class="pl-step-hint' + (res.source === 'none' ? ' bad' : '') + '">'
      + esc(res.model ? (res.model_label || res.model) + ' · ' + (res.source_label || '') : '未配置')
      + '</span></div>';
  }

  function pipelineCard(pipe) {
    var steps = (pipe.steps || []).map(function (s) { return stepRow(pipe, s); }).join('');
    return '<div class="pl-card" data-pipe="' + esc(pipe.id) + '">'
      + '<div class="pl-card-h"><div><h4>' + esc(pipe.name || pipe.id) + '</h4>'
      + '<p>' + esc(pipe.desc || '') + '</p></div>'
      + '<button class="btn ghost sm" type="button" data-act="add-step" data-pipe="' + esc(pipe.id) + '">加一步</button>'
      + '<button class="btn ghost sm danger" type="button" data-act="del-pipe" data-pipe="' + esc(pipe.id) + '">删除</button>'
      + '</div><div class="pl-steps">' + steps + '</div></div>';
  }

  /* 卡片摘要上的徽章：不展开也看得出「会不会自动生效、管哪种载体」。 */
  function tagsOf(skill) {
    var out = [];
    if (skill.auto === true) out.push('<span class="pl-tag auto">自动内嵌</span>');
    var ts = skill.targets || [];
    if (ts.length) {
      ts.forEach(function (t) {
        out.push('<span class="pl-tag">' + esc(t === 'h3' ? '视频' : (t === 'image' ? '图片' : t)) + '</span>');
      });
    } else {
      out.push('<span class="pl-tag">全部载体</span>');
    }
    if (skill.source) out.push('<span class="pl-tag src">' + esc(skill.source) + '</span>');
    return out.join('');
  }

  function skillCard(skill) {
    var id = skill.id;
    var refs = refCount(id);
    var body = skill.prompt || '';
    var ts = skill.targets || [];
    return '<details class="pl-skill"' + (state.open[id] ? ' open' : '')
      + ' data-skill="' + esc(id) + '">'
      + '<summary><b>' + esc(skill.name || id) + '</b>'
      + '<span class="pl-step-id">' + esc(id) + '</span>'
      + '<span class="pl-tags" data-role="tags">' + tagsOf(skill) + '</span>'
      + '<span class="pl-skill-ref' + (refs ? '' : (skill.auto === true ? '' : ' bad')) + '">'
      + (refs ? '被 ' + refs + ' 个步骤引用'
        : (skill.auto === true ? '画布自动内嵌中 · 助手按配方写'
                               : '未挂步骤 · 可在画布或对话中点名'))
      + '</span>'
      + '<span class="pl-skill-state" data-role="state"></span></summary>'
      + '<div class="pl-skill-body">'
      + '<label class="pl-skill-name"><span>显示名</span>'
      + '<input type="text" data-role="name" maxlength="40" value="' + esc(skill.name || id) + '"></label>'
      + '<div class="pl-skill-auto">'
      + '<label><input type="checkbox" data-role="auto"'
      + (skill.auto === true ? ' checked' : '') + '> 自动内嵌</label>'
      + '<span class="pl-auto-targets">'
      + '<label><input type="checkbox" data-role="target" value="h3"'
      + (ts.indexOf('h3') >= 0 ? ' checked' : '') + '> 视频</label>'
      + '<label><input type="checkbox" data-role="target" value="image"'
      + (ts.indexOf('image') >= 0 ? ' checked' : '') + '> 图片</label></span>'
      + '<span class="pl-auto-note">勾上「自动内嵌」后，画布提示词框不指定技能时会按载体自动用这条；'
      + '载体两个都不勾＝不限制。</span>'
      + '</div>'
      + '<textarea data-role="prompt" rows="6" placeholder="这一步的提示词配方">'
      + esc(body) + '</textarea>'
      + '<div class="pl-skill-foot">'
      + '<span class="pl-skill-hint" data-role="hint">' + esc(hintOf(body.length)) + '</span>'
      + '<button class="btn ghost sm" type="button" data-act="revert-skill"'
      + ' data-skill="' + esc(id) + '" disabled>撤销改动</button>'
      + '<button class="btn sm" type="button" data-act="save-skill-body"'
      + ' data-skill="' + esc(id) + '" disabled>保存</button>'
      + '<button class="btn ghost sm danger" type="button" data-act="del-skill"'
      + ' data-skill="' + esc(id) + '">删除</button>'
      + '</div></div></details>';
  }

  function draftSkillCard() {
    if (!state.draftSkill) return '';
    return '<div class="pl-skill draft">'
      + '<div class="pl-draft-row"><input data-role="new-id" placeholder="技能 id（小写字母/数字/-/_）">'
      + '<input data-role="new-name" placeholder="显示名"></div>'
      + '<textarea data-role="new-prompt" rows="4" placeholder="这一步的提示词配方"></textarea>'
      + '<div class="pl-skill-foot">'
      + '<button class="btn ghost sm" type="button" data-act="cancel-skill">取消</button>'
      + '<button class="btn sm" type="button" data-act="save-skill">保存技能</button>'
      + '</div></div>';
  }

  /* 重绘前先把「改了还没存」的正文捞出来，画完再贴回去。
     不捞的话，去上面动一个下拉（会整页重载）就把正在写的配方冲掉了——
     用户不知道是「重绘」干的，只会觉得这框根本存不住。 */
  function pendingEdits() {
    var out = {};
    Array.prototype.forEach.call(
      document.querySelectorAll('.pl-skill:not(.draft)'),
      function (box) {
        if (!isDirty(box)) return;
        out[box.getAttribute('data-skill')] = fieldsOf(box);
      });
    return out;
  }

  function restoreEdits(pending) {
    Object.keys(pending).forEach(function (id) {
      var box = skillBox(id);
      if (!box) return;
      var nameEl = box.querySelector('[data-role="name"]');
      var ta = box.querySelector('[data-role="prompt"]');
      if (nameEl) nameEl.value = pending[id].name;
      if (ta) ta.value = pending[id].prompt;
      var autoEl = box.querySelector('[data-role="auto"]');
      if (autoEl) autoEl.checked = !!pending[id].auto;
      Array.prototype.forEach.call(box.querySelectorAll('[data-role="target"]'),
        function (x) { x.checked = (pending[id].targets || []).indexOf(x.value) >= 0; });
      refreshHint(box);
      markState(box, true);
    });
  }

  /* 顶部概览：不用滚到页面底部也能知道哪几条在自动生效。 */
  function renderAutoBrief() {
    var el = $('plAutoBrief');
    if (!el) return;
    var rows = ((state.data && state.data.skills) || []).filter(function (s) {
      return s.auto === true;
    });
    var by = { h3: [], image: [] };
    rows.forEach(function (s) {
      var ts = s.targets && s.targets.length ? s.targets : ['h3', 'image'];
      ts.forEach(function (t) { if (by[t]) by[t].push(s.name || s.id); });
    });
    var parts = [];
    if (!rows.length) {
      parts.push('<span class="pl-auto-empty">还没有自动内嵌技能：画布提示词框目前只用通用写法。</span>');
    } else {
      parts.push('<b>自动内嵌</b>');
      if (by.h3.length) parts.push('<span>视频 → ' + esc(by.h3.join('、')) + '</span>');
      if (by.image.length) parts.push('<span>图片 → ' + esc(by.image.join('、')) + '</span>');
    }
    parts.push('<button class="btn ghost sm" type="button" data-act="goto-skills">管理技能 ↓</button>');
    el.innerHTML = parts.join('');
  }

  function render() {
    var d = state.data;
    if (!d) return;
    var pending = $('plSkills').children.length ? pendingEdits() : {};
    $('plCount').textContent = (d.pipelines || []).length + ' 条流程 · '
      + (d.skills || []).length + ' 个技能';

    $('plDefSkill').innerHTML = optionList((d.skills || []).map(function (s) {
      return { id: s.id, label: s.name || s.id };
    }), d.defaults.skill, '不指定');
    $('plDefProvider').innerHTML = optionList(providerIds(), d.defaults.provider, '自动挑一个可用厂商');
    $('plDefModel').innerHTML = optionList(modelsOf(d.defaults.provider), d.defaults.model,
      d.defaults.provider ? '自动挑' : '先选厂商');

    $('plList').innerHTML = (d.pipelines || []).map(pipelineCard).join('')
      || '<div class="pl-empty">还没有流程。点右上角「新增流程」。</div>';
    // 磁盘那份留底：判断「改了没存」、点「撤销改动」都回到这里
    state.orig = {};
    (d.skills || []).forEach(function (s) {
      state.orig[s.id] = { name: s.name || s.id, prompt: s.prompt || '',
        auto: s.auto === true, targets: s.targets || [] };
    });
    $('plSkills').innerHTML = (d.skills || []).map(skillCard).join('') + draftSkillCard();
    restoreEdits(pending);
    renderAutoBrief();
  }

  /* ---------------------------------------------------------------- 读写 */

  function load() {
    return fetch(API + '/agents/pipelines')
      .then(function (r) { return r.json(); })
      .then(function (d) { state.data = d; render(); })
      .catch(function (e) { flash('读取失败：' + (e && e.message || e), true); });
  }
  function send(method, url, body) {
    if (state.busy) return Promise.reject(new Error('上一次还没存完'));
    state.busy = true;
    return fetch(url, {
      method: method, headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined
    }).then(function (r) {
      state.busy = false;
      if (r.ok) return r.json();
      return r.json().catch(function () { return {}; }).then(function (err) {
        throw new Error(err.detail || ('HTTP ' + r.status));
      });
    }).catch(function (e) {
      state.busy = false;
      throw e;
    });
  }

  /* 从 DOM 读回整条流程：屏幕上看到什么就存什么。
     每个 select 都是受控值，不存在「页面改了但 payload 没跟上」的中间态。 */
  function collect(pipeId) {
    var pipe = findPipe(pipeId);
    var card = document.querySelector('[data-pipe="' + pipeId + '"]');
    if (!pipe || !card) return null;
    var old = {};
    (pipe.steps || []).forEach(function (s) { old[s.id] = s; });
    var steps = [];
    Array.prototype.forEach.call(card.querySelectorAll('[data-step]'), function (row) {
      var id = row.getAttribute('data-step');
      var prev = old[id] || {};
      steps.push({
        id: id,
        name: row.getAttribute('data-name') || id,
        capability: row.getAttribute('data-cap') || '',
        enabled: row.querySelector('[data-role="enabled"]').checked,
        skill: row.querySelector('[data-role="skill"]').value,
        provider: row.querySelector('[data-role="provider"]').value,
        model: row.querySelector('[data-role="model"]').value,
        params: prev.params || {}
      });
    });
    return { id: pipe.id, name: pipe.name, desc: pipe.desc, steps: steps };
  }

  function savePipeline(pipeId) {
    var payload = collect(pipeId);
    if (!payload) return;
    return send('PUT', API + '/agents/pipelines', payload)
      .then(function () { flash('已保存'); return load(); })
      .catch(function (e) { flash('没保存：' + e.message, true); return load(); });
  }

  function addStep(pipeId) {
    var pipe = findPipe(pipeId);
    if (!pipe) return;
    var steps = [];
    (pipe.steps || []).forEach(function (s) {
      steps.push({ id: s.id, name: s.name, skill: s.skill, capability: s.capability,
        provider: s.provider, model: s.model, params: s.params || {}, enabled: s.enabled });
    });
    var n = steps.length + 1;
    var id = 'step' + n;
    while (steps.some(function (s) { return s.id === id; })) { n += 1; id = 'step' + n; }
    steps.push({ id: id, name: '新步骤 ' + n, skill: '', capability: '', provider: '', model: '' });
    send('PUT', API + '/agents/pipelines',
      { id: pipe.id, name: pipe.name, desc: pipe.desc, steps: steps })
      .then(load)
      .catch(function (e) { flash('没保存：' + e.message, true); });
  }

  /* ---------------------------------------------------------------- 事件 */

  function onDefaultChange() {
    send('PUT', API + '/agents/pipelines/defaults', {
      provider: $('plDefProvider').value,
      model: $('plDefModel').value,
      skill: $('plDefSkill').value
    }).then(function () { flash('已保存'); return load(); })
      .catch(function (e) { flash('没保存：' + e.message, true); return load(); });
  }

  function saveDraftSkill() {
    var idEl = document.querySelector('.pl-skill.draft [data-role="new-id"]');
    var nameEl = document.querySelector('.pl-skill.draft [data-role="new-name"]');
    var promptEl = document.querySelector('.pl-skill.draft [data-role="new-prompt"]');
    var id = (idEl && idEl.value || '').trim();
    var prompt = (promptEl && promptEl.value || '').trim();
    if (!id) { flash('技能 id 不能为空', true); return; }
    if (!prompt) { flash('技能要有提示词', true); return; }
    send('PUT', API + '/agents/pipelines/skills',
      { id: id, name: (nameEl && nameEl.value || '').trim() || id, prompt: prompt })
      .then(function () { state.draftSkill = null; flash('已新建技能'); return load(); })
      .catch(function (e) { flash('没保存：' + e.message, true); });
  }

  /* 一个技能一次提交：显示名 + 正文走同一个 PUT。
     存完就地改 DOM（标题、下拉里的标签、状态角标），不整页重绘——
     重绘会把光标、滚动位置、展开状态一起丢掉，用户会以为页面在跟他抢。 */
  function saveSkillBox(box, attempt) {
    if (!box) return Promise.resolve(null);
    // 失焦自动存和「点保存」会挨在一起触发（点按钮先失焦）：让后一次等前一次写完再走，
    // 直接拒掉的话会弹一句「上一次还没存完」，用户看到红字以为没存上。
    if (state.busy) {
      if ((attempt || 0) < 12) {
        return new Promise(function (done) { setTimeout(done, 120); })
          .then(function () { return saveSkillBox(box, (attempt || 0) + 1); });
      }
      flash('还有一次保存没写完，稍等一下再试', true);
      return Promise.resolve(null);
    }
    var id = box.getAttribute('data-skill');
    var now = fieldsOf(box);
    if (!now.prompt.trim()) {
      flash('技能要有提示词，空的不给存', true);
      return Promise.resolve(null);
    }
    return send('PUT', API + '/agents/pipelines/skills',
      { id: id, name: now.name || id, prompt: now.prompt,
        auto: now.auto, targets: now.targets })
      .then(function (res) {
        var skill = (res && res.skill)
          || { id: id, name: now.name || id, prompt: now.prompt.trim(),
               auto: now.auto, targets: now.targets };
        state.orig[id] = { name: skill.name, prompt: skill.prompt,
          auto: skill.auto === true, targets: skill.targets || [] };
        var tagsEl = box.querySelector('[data-role="tags"]');
        if (tagsEl) tagsEl.innerHTML = tagsOf(skill);
        renderAutoBrief();
        var title = box.querySelector('summary b');
        if (title) title.textContent = skill.name;
        var nameEl = box.querySelector('[data-role="name"]');
        if (nameEl) nameEl.value = skill.name;
        var ta = box.querySelector('[data-role="prompt"]');
        if (ta && ta.value !== skill.prompt) ta.value = skill.prompt;
        renameInOptions(id, skill.name);
        refreshHint(box);
        markState(box, false);
        flash('已保存「' + skill.name + '」');
        return skill;
      })
      .catch(function (e) { flash('没保存：' + e.message, true); return null; });
  }

  function revertSkillBox(box) {
    if (!box) return;
    var old = state.orig[box.getAttribute('data-skill')];
    if (!old) return;
    var nameEl = box.querySelector('[data-role="name"]');
    var ta = box.querySelector('[data-role="prompt"]');
    if (nameEl) nameEl.value = old.name;
    if (ta) ta.value = old.prompt;
    refreshHint(box);
    markState(box, false);
    flash('已还原到上次保存的内容');
  }

  /* 技能导入 / 内置安装：都写进同一份技能库，成功后整页重读，
     避免「导入完了但下拉里还是没有」的半刷新状态。 */
  function installBuiltins() {
    send('POST', API + '/prompt-skills/install').then(function (res) {
      var n = (res.added || []).length;
      flash(n ? ('装入 ' + n + ' 个内置技能') : '内置技能都已存在，没有覆盖');
      return load();
    }).catch(function (e) { flash('装入失败：' + e.message, true); });
  }

  function uploadSkillFile(file) {
    var fd = new FormData();
    fd.append('file', file);
    fetch(API + '/prompt-skills/upload', { method: 'POST', body: fd })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (box) {
          if (!r.ok) throw new Error(box.detail || ('HTTP ' + r.status));
          return box;
        });
      })
      .then(function (box) {
        flash('已导入技能「' + ((box.skill && box.skill.name) || '?') + '」');
        return load();
      })
      .catch(function (e) { flash('导入失败：' + e.message, true); });
  }

  function bind() {
    var fileEl = $('plSkillFile');
    if (fileEl) fileEl.addEventListener('change', function () {
      var f = this.files && this.files[0];
      if (f) uploadSkillFile(f);
      this.value = '';
    });
    $('plDefSkill').addEventListener('change', onDefaultChange);
    $('plDefProvider').addEventListener('change', onDefaultChange);
    $('plDefModel').addEventListener('change', onDefaultChange);

    // 助手这一块：换助手 = 整个表单跟着换；换模型只改下面那句「能吃啥」，
    // 不当场保存——模型和提示词通常是一起改的，分开存会存出半套配置。
    if ($('plAgentSel')) {
      $('plAgentSel').addEventListener('change', function () {
        agentState.id = this.value;
        fillAgentFields();
      });
    }
    if ($('plAgentModel')) {
      $('plAgentModel').addEventListener('change', fillAgentNote);
    }

    document.addEventListener('change', function (e) {
      var sel = e.target.closest && e.target.closest('select[data-role]');
      if (!sel) return;
      var card = sel.closest('[data-pipe]');
      if (!card) return;
      var role = sel.getAttribute('data-role');
      if (role === 'provider') {
        /* 换厂商后原来的模型 id 大概率不存在了：先清空再存，否则会留下一对
           「厂商 A + 模型 B」的组合，页面上还会显示成裸 id。 */
        var row = sel.closest('[data-step]');
        var modelSel = row && row.querySelector('[data-role="model"]');
        if (modelSel) modelSel.value = '';
      }
      savePipeline(card.getAttribute('data-pipe'));
    });

    document.addEventListener('click', function (e) {
      var btn = e.target.closest && e.target.closest('[data-act]');
      if (!btn) return;
      var act = btn.getAttribute('data-act');
      var pid = btn.getAttribute('data-pipe');
      if (act === 'agent-new') { createAgent(); return; }
      if (act === 'agent-save') { saveAgent(); return; }
      if (act === 'add-step') { addStep(pid); return; }
      if (act === 'del-pipe') {
        send('DELETE', API + '/agents/pipelines?pipeline_id=' + encodeURIComponent(pid))
          .then(function () { flash('已删除'); return load(); })
          .catch(function (err) { flash('没删掉：' + err.message, true); });
        return;
      }
      if (act === 'goto-skills') {
        var target = $('plSkills');
        if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        return;
      }
      if (act === 'install-skills') { installBuiltins(); return; }
      if (act === 'upload-skill') {
        var fi = $('plSkillFile'); if (fi) fi.click();
        return;
      }
      if (act === 'add-skill') { state.draftSkill = {}; render(); return; }
      if (act === 'cancel-skill') { state.draftSkill = null; render(); return; }
      if (act === 'save-skill') { saveDraftSkill(); return; }
      if (act === 'save-skill-body') { saveSkillBox(btn.closest('.pl-skill')); return; }
      if (act === 'revert-skill') { revertSkillBox(btn.closest('.pl-skill')); return; }
      if (act === 'del-skill') {
        var sid = btn.getAttribute('data-skill');
        send('DELETE', API + '/agents/pipelines/skills?skill_id=' + encodeURIComponent(sid))
          .then(function () { flash('已删除（引用它的步骤已解绑）'); return load(); })
          .catch(function (err) { flash('没删掉：' + err.message, true); });
        return;
      }
      if (act === 'reset') {
        send('POST', API + '/agents/pipelines/reset')
          .then(function () { flash('已恢复内置'); return load(); })
          .catch(function (err) { flash('没恢复：' + err.message, true); });
      }
    });

    // 技能卡：输入就标「未保存」；保存按钮、Ctrl+S、点到卡外、收起卡片都会存。
    // 自动存只对「真的改了」的卡触发——每点开又点走都写一遍盘，是把磁盘当草稿纸。
    document.addEventListener('input', function (e) {
      var box = e.target.closest && e.target.closest('.pl-skill:not(.draft)');
      if (!box || !e.target.matches('[data-role="name"], [data-role="prompt"]')) return;
      refreshHint(box);
      markState(box, isDirty(box));
    });

    document.addEventListener('keydown', function (e) {
      if (!(e.ctrlKey || e.metaKey) || String(e.key).toLowerCase() !== 's') return;
      var box = e.target.closest && e.target.closest('.pl-skill:not(.draft)');
      if (!box) return;
      e.preventDefault();
      if (isDirty(box)) saveSkillBox(box);
    });

    // details 的展开状态不落在 DOM 之外的地方，重绘一次就全忘了；记在 state 里带回去
    document.addEventListener('toggle', function (e) {
      var box = e.target;
      if (!box || !box.classList || !box.classList.contains('pl-skill')) return;
      var id = box.getAttribute('data-skill');
      state.open[id] = !!box.open;
      // 收起来等于「这卡我看完了」：有改动就顺手存掉，别让它烂在文本框里
      if (!box.open && !box.classList.contains('draft') && isDirty(box)) saveSkillBox(box);
    }, true);

    document.addEventListener('blur', function (e) {
      var box = e.target.closest && e.target.closest('.pl-skill:not(.draft)');
      if (!box || !e.target.matches('[data-role="name"], [data-role="prompt"]')) return;
      // 焦点还在这一张卡里（点保存/撤销/删除、或去点摘要）：交给那个动作处理，
      // 否则「点撤销」会先被自动存一遍，撤销就变成空操作。
      var next = e.relatedTarget;
      if (next && next.closest && next.closest('.pl-skill') === box) return;
      if (isDirty(box)) saveSkillBox(box);
    }, true);

    document.querySelector('[data-act="add-pipeline"]').addEventListener('click', function () {
      var n = ((state.data && state.data.pipelines) || []).length + 1;
      var id = 'flow' + n;
      var ids = ((state.data && state.data.pipelines) || []).map(function (p) { return p.id; });
      while (ids.indexOf(id) >= 0) { n += 1; id = 'flow' + n; }
      send('PUT', API + '/agents/pipelines', {
        id: id, name: '新流程 ' + n, desc: '',
        steps: [
          { id: 'extract', name: '提取资产', capability: 'text', skill: '' },
          { id: 'art', name: '资产图', capability: 'image', skill: '' },
          { id: 'clip', name: '镜头视频', capability: 'video', skill: '' }
        ]
      }).then(function () { flash('已新建流程'); return load(); })
        .catch(function (e) { flash('没建成：' + e.message, true); });
    });
  }

  bind();
  load();
  // 助手配置单独一条请求：流程读失败不该让它一起空着（两块数据互不依赖）
  loadAgents();
})();
