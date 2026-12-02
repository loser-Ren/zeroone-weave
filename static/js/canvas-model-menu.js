/* 画布补丁：让三类生成节点都能调用「已接入的模型」（模型接入页导入的 ComfyUI
 * 工作流、云端模型、内置 H3 引擎），并且能用上模型在设计器里开放的参数。
 *
 * 不动 h3-canvas.js 的提交逻辑，只做三层：
 *   1. 面板工具条多一枚「接入模型」胶囊：按当前节点类型（视频/图片/语音）列出
 *      /api/gen/models 里对应 output_kind 的模型。选中写节点字段 `n.customModel`，
 *      随画布正常落盘、导出导入都带着走。
 *   2. 面板里注入「模型参数」区：模型契约开放了什么就渲染什么（含 c_ 自定义变量）。
 *      显式填过的值存 `n.customParams`，留空就是「跟随画布 / 按模板默认」。
 *   3. 包一层 window.fetch：POST /api/canvas-comfy-tasks 时，若 snapshot.node_id 的
 *      节点有 customModel，就把请求改写成 POST /api/gen/tasks——提示词、种子、时长、
 *      画幅、宽高、参考素材按契约声明映射，模型不认识的参数一个都不传。
 *
 * 为什么按「契约声明」取值而不是写死节点号：导入的工作流节点号千变万化，写死
 * 129/132/115 只对内置 H3 成立。这里有值来源表（SOURCES），但只有模型声明了同名
 * 参数才取值；声明里没有的，说明这个模型不吃这个参数，硬塞只会 400。
 *
 * 范围：视频镜头（type=minimax）、图片生成（type=image 且非素材）、语音（type=voice）。
 * 素材节点、提示词节点不显示胶囊。清除选择 = 菜单里点「恢复内置模板」；
 * 关掉补丁 = window.__canvasModelMenu.off = true。
 */
(function () {
  'use strict';

  var LEGACY = '/api/canvas-comfy-tasks';
  var NARROW = '/api/gen/tasks';
  var state = {
    models: [], off: false, open: false, loading: false,
    renderedFor: '', paramsBusy: false,
    /* 菜单内的视图状态：搜索词、模态页签、收藏（星标）——都只活在这次打开里，
       收藏落 localStorage，刷新后还在。 */
    q: '', tab: '', fav: [],
    /* 「系列卡」的展开状态：key = 标签里「｜」前的同名前缀（Qwen2.1 Turbo 九步）。
       没记过的按「当前节点是不是就在这个系列里」决定，选中的那个系列默认摊开。 */
    series: {},
    /* 「需要参考图」分组的展开状态：默认收起，点标题展开；搜到东西时强制摊开。
       当前选中的模型恰好在这一组里时也摊开，免得「明明选了它却看不见」。 */
    fold: {},
    /* 全局默认渠道：节点不单独指定模型时，就是它在跑（渠道页统一改）。
       菜单第一行要把这个名字写出来，否则「恢复内置模板」到底跑在哪台机器上没人知道。 */
    channelDefault: '', channelProtocol: '', channelLoading: null,
    /* 渠道 id → 名字：菜单头部要写「这个节点现在跑在哪」，只存默认那一条不够
       （节点钉的是仙云宫-1，头里却写全局默认，用户会以为钉的没生效）。 */
    channelNames: {},
    /* 外部 API 厂商 id → 显示名：目录里 provider_label 是 `a2afans` 这种裸 id，
       给人看的是「A2A Fans」。这一层的唯一用途就是别再让裸 id 出现在界面上。 */
    vendorOf: {}, vendorLoading: null,
    /* 任务号 → 提交它的节点/模型：失败时要能说「是哪条渠道、哪个节点」，
       也只对远程渠道提供降级。超过 40 条自动丢最老的。 */
    taskOf: {}
  };
  window.__canvasModelMenu = state;

  var FAV_KEY = 'canvasModelFav.v1';
  var KIND_LABEL = { video: '视频', image: '图片', audio: '音频' };
  /* 模态页签：节点产物决定「能看到哪几页」——视频节点只留视频/多模态，
     图片节点只留图片/多模态（2026-11-25 用户口径：跨模态模型禁止互选）。
     multimodal 单列，因为它同时吃图/视频/文本，塞进任何一页都会被误解。 */
  var TAB_ORDER = ['video', 'image', 'audio', 'multimodal'];
  var TAB_LABEL = { video: '视频生成', image: '图片生成', audio: '音频生成',
                    multimodal: '多模态' };

  var SOURCE_LABEL = { h3: '内置', 'comfy-local': '本地', runninghub: '云端' };
  // 统一来源口径：与 /api/gen/models 的 source_kind 一致
  var SOURCE_KIND_LABEL = { builtin: '内置', local: '本地', imported: '已接入',
                            cloud: '云端', external: '外部 API' };
  var CAP_LABEL = { image: '图片', video: '视频', text: '文本', audio: '音频', multimodal: '多模态' };
  function sourceText(model) {
    /* 插件包封装的应用单独成组：来源一眼可辨，插件停用后这组会整组消失 */
    if (model.owner_appid) return '插件应用';
    if (model.promoted) return '内置';
    var sk = String(model.source_kind || '');
    if (SOURCE_KIND_LABEL[sk]) return SOURCE_KIND_LABEL[sk];
    if (String(model.id || '').indexOf('custom/') === 0) return '已接入';
    return SOURCE_LABEL[model.provider] || model.provider_label || model.provider || '模型';
  }
  function billingText(model) {
    var b = String(model.billing || '');
    if (b === 'free') return '免费';
    if (b === 'credits') return model.credit_hint ? ('≈ ' + model.credit_hint) : '按次计费';
    return '';
  }

  /* ------------------------- 收藏 / 渠道 / 可用性 ------------------------- */

  /* 星标只存 id：模型改名、换封面都不影响；重装后 id 一样就还在常用里。 */
  function loadFav() {
    try {
      var raw = JSON.parse(localStorage.getItem(FAV_KEY) || '[]');
      if (!Array.isArray(raw)) return [];
      return raw.filter(function (x) { return typeof x === 'string' && x; }).slice(0, 40);
    } catch (err) { return []; }
  }

  function saveFav() {
    try { localStorage.setItem(FAV_KEY, JSON.stringify(state.fav.slice(0, 40))); }
    catch (err) { /* 隐私模式禁写：收藏只在本次会话有效，不影响选模型 */ }
  }

  function hasFav(id) { return state.fav.indexOf(String(id)) >= 0; }

  function toggleFav(id) {
    id = String(id || '');
    if (!id) return;
    var at = state.fav.indexOf(id);
    if (at >= 0) state.fav.splice(at, 1);
    else state.fav.unshift(id);
    saveFav();
  }

  /* 渠道三件事一句话说完：跑在哪、要不要钱、现在能不能跑。
     以前只有「需配置」一处提示，用户点了外部 API 才知道余额/密钥有问题。
     外部模型标的是**厂商名**，不是笼统的「外部 API」：画布上执行渠道那颗
     pill 写的就是这个名字，两处对不上时用户会以为换了模型渠道没跟着走。 */
  function channelOf(model) {
    if (model.owner_appid) return { key: 'plugin', label: '插件', tag: 'cmm-src-plugin' };
    /* 转内置的导入模型和原生模板一样，产出的东西没有区别，标「内置」而不是「已接入」 */
    if (model.promoted) return { key: 'local', label: '内置', tag: 'cmm-src-local' };
    var sk = String(model.source_kind || '');
    if (sk === 'external') {
      var vm = String(model.provider || '');
      var vn = (vm && state.vendorOf[vm]) || '';
      return { key: 'external', label: vn || '外部 API', tag: 'cmm-src-external' };
    }
    if (sk === 'cloud') return { key: 'cloud', label: '云端', tag: 'cmm-src-cloud' };
    if (sk === 'builtin') return { key: 'local', label: '内置', tag: 'cmm-src-local' };
    if (sk === 'local' || sk === 'imported') return { key: 'local', label: '本地', tag: 'cmm-src-local' };
    return { key: 'local', label: sourceText(model), tag: 'cmm-src-local' };
  }

  /* 不可用要有具体原因：置灰却不说为什么，用户只会反复点。 */
  function availOf(model) {
    if (model.enabled === false) return { ok: false, why: '已停用' };
    if (model.needs_config) return { ok: false, why: '密钥未配' };
    return { ok: true, why: '' };
  }

  /* 模型声明的输入槽（inputs.images / videos / audios）→ 它能吃哪些素材。
     这是「有图就推荐吃图的模型」唯一靠得住的依据，不靠名字猜 t2v/i2v。 */
  function acceptsOf(model) {
    var inputs = model.inputs || {};
    var out = [];
    ['images', 'videos', 'audios'].forEach(function (bucket) {
      var row = inputs[bucket];
      if (!row) return;
      var max = Number(row.max || (row.slots || []).length || 0);
      if (max > 0) out.push({ kind: bucket.slice(0, -1), max: max, label: row.label || '' });
    });
    return out;
  }

  /* 节点上游已经连了什么（图/视频/音频）。连了图就该优先推能吃图的模型。 */
  function upstreamOf(node) {
    try {
      if (window.__h3 && window.__h3.upstreamMedia && node) {
        var up = window.__h3.upstreamMedia(node.id);
        return { image: (up.images || []).length, video: (up.videos || []).length,
                 audio: (up.audios || []).length };
      }
    } catch (err) { /* 拿不到上游就按「纯文本」推荐，不阻塞菜单 */ }
    return { image: 0, video: 0, audio: 0 };
  }

  /* 是否必须带参考图才能跑：目录的 capabilities.ops 已经写了文生 vs 图生
     （image.t2i / video.t2v 能空手生成，image.edit / i2v / flf2v / r2v 必须带素材）。
     不能只看 inputs：KREA2 人物资产流声明了 5 张参考槽，但 ops 是 image.t2i，
     它属于「可带图」而不是「没图跑不了」，不该被折叠。ops 缺失的老模板才按 inputs 猜。 */
  function needsRefOf(model) {
    var ops = (((model && model.capabilities) || {}).ops || []).map(function (x) { return String(x); });
    if (ops.some(function (op) { return /\.(t2i|t2v)$/.test(op); })) return false;
    if (ops.length) return true;
    return acceptsOf(model).length > 0;
  }

  /* 排序分：连了素材时「能吃掉」+2、吃不了 -1；没连素材时反过来——
     t2i/t2v 模型 +2（现在就能生成），必须带素材的 -1。
     旧版无素材时所有模型都算 0 分，「推荐」组永远空、一堆模型全堆「其余模型」。 */
  function fitScore(model, up) {
    var accepts = acceptsOf(model).map(function (row) { return row.kind; });
    var score = 0, hasUp = false;
    ['image', 'video', 'audio'].forEach(function (kind) {
      if (!up[kind]) return;
      hasUp = true;
      score += (accepts.indexOf(kind) >= 0) ? 2 : -1;
    });
    if (!hasUp) return needsRefOf(model) ? -1 : 2;
    return score;
  }

  function capOf(model) {
    var cap = String(model.capability || '').toLowerCase();
    if (cap) return cap;
    return String(model.output_kind || model.mode || 'image');
  }

  /* 节点能不能吃这个模型的产物。kind 为空（没选中生成节点）才不收窄；
     multimodal 是目录里同时兼容多种产物的条目，两边都留。
     这层判定同时管页签计数、搜索、星标和点选，避免只把异类置灰却还能点进去。 */
  function fitsKind(model, kind) {
    if (!kind) return true;
    var cap = capOf(model);
    /* 多模态条目两边都留（AGENTS 14 的既有口径，先短路，行为不变）。 */
    if (cap === 'multimodal') return true;
    /* 多产物模型：后端给的 `outputs`（产物模态）才是权威清单——勾了「图片＋视频」
       的模型两页都能选，只勾一个就只进那一页。拿主产物 `capability` 单值判，
       用户勾的第二项会被静默吞掉，菜单里看不到它。 */
    var outs = (Array.isArray(model.outputs) && model.outputs.length) ? model.outputs
      : ((Array.isArray(model.kinds) && model.kinds.length) ? model.kinds : null);
    if (outs) return outs.indexOf(kind) >= 0;
    return cap === kind;
  }

  /* 素材类参数归上传区，不在参数表单里再渲染一个输入框。
     negative_prompt 不在其列：它是文本参数，画布也没有对应的输入框，
     挡在这里等于让用户永远调不了它（MOSS 这类模板把它当正经旋钮）。 */
  var MEDIA_TYPES = ['image', 'audio', 'video', 'file', 'slot'];
  var MEDIA_NAMES = ['prompt', 'source_audio', 'drive_audio',
    'input_image', 'source_video', 'context_video', 'first_frame', 'last_frame'];

  function nodeById(id) {
    try {
      return (window.__h3 && window.__h3.nodeById) ? window.__h3.nodeById(id) : null;
    } catch (err) { return null; }
  }

  /* dock 接管后 panelId 会被清空，但选中的节点还在 state.selId 上：
     两处都认，胶囊和菜单才不至于「点了节点却弹出空菜单」。 */
  function currentNode() {
    try {
      var st = window.__h3 && window.__h3.state;
      if (!st) return null;
      return nodeById(st.panelId || st.selId || '');
    } catch (err) { return null; }
  }

  function modelOf(id) {
    for (var i = 0; i < state.models.length; i++) {
      if (state.models[i].id === id) return state.models[i];
    }
    return null;
  }

  /* 节点类型 → 产物类型。素材节点也是 type=image，但它不该有「接入模型」。 */
  function kindOf(node) {
    if (!node) return '';
    if (node.type === 'minimax') return 'video';
    if (node.type === 'voice') return 'audio';
    if (node.type !== 'image') return '';
    try {
      if (window.__h3 && window.__h3.isAssetNode && window.__h3.isAssetNode(node)) return '';
    } catch (err) { /* 判定失败按生成节点处理，宁可多显示一个入口 */ }
    return 'image';
  }

  function customModelOf(node) {
    var cm = node && node.customModel;
    return (cm && cm.id) ? cm : null;
  }

  /* 内置 / 本地导入的工作流不是「外部模型」：画布本来就有一条原生通道（n.workflow），
     选它只该换掉工作流字段。一旦写成 customModel，参数条就会整排让位
     （只剩「⚒ 名称 · 参数(3)」），用户切完模板发现「比例 · 清晰度 · 时长」不见了。 */
  function isLocalTool(model) {
    if (!model || !model.workflow || model.owner_appid) return false;
    var sk = String(model.source_kind || '');
    return sk === 'builtin' || sk === 'local' || sk === 'imported';
  }

  /* 节点当前跑的是哪条目录条目：自定义模型优先，其次是原生 workflow 命中的本地模板。
     返回 '' 表示「跟随全局默认」，菜单第一行才高亮。
     工具类（重绘/移除/扩图/超分）不算「选了模型」—— 它们不进下拉，
     节点上是工具跑出的产物时按「跟随默认」显示。 */
  function currentIdOf(node) {
    var cm = customModelOf(node);
    if (cm) return cm.id;
    var wf = String((node && node.workflow) || '');
    if (!wf) return '';
    var hit = null;
    state.models.forEach(function (m) {
      if (!hit && !m.tool && isLocalTool(m) && String(m.workflow || '') === wf) hit = m;
    });
    return hit ? hit.id : '';
  }

  /* 节点此刻真正在跑的那条目录条目 —— 不区分「接入了模型」还是「选了内置模板」。
     参数区、参数条、能力面都以它为准：内置模板也是模板，它的 seed / LoRA 权重
     一样该有入口，不能因为走的是 n.workflow 通道就把参数区整块关掉。 */
  function modelForNode(node) {
    var cm = customModelOf(node);
    if (cm) {
      var byId = modelOf(cm.id);
      if (byId) return byId;
    }
    var wf = String((node && node.workflow) || '');
    if (!wf && kindOf(node) === 'video') {
      /* 没显式选过模板的视频节点跑的是全局默认：参数条显示的就是它，
         参数区也得是它，否则「看着 A、调的是空」。 */
      try { wf = String((window.__h3.defaults() || {}).video || ''); } catch (err) { /* 规格没到就按无模型处理 */ }
    }
    if (!wf) return null;
    var hit = null;
    state.models.forEach(function (m) {
      if (!hit && isLocalTool(m) && String(m.workflow || '') === wf) hit = m;
    });
    return hit;
  }

  /* 契约变量名 → 画布值名（values 里叫 duration，契约里叫 duration_seconds）。
     只有这一个例外，其余同名；写在映射表里比散落各处的字符串判断好查。 */
  var VAR_TO_VALUE = { duration_seconds: 'duration' };

  /* 虚拟尺寸：外部 API 的 `resolution` 是**一个值装两件事**（比例 + 清晰度档），
     options 里每项带 aspect_value / tier / pixels，例如 a2afans 的 "1024x1024"。
     这类模型没有 aspect_ratio / megapixels 两个独立变量，按名字判 pill 会得出
     「这颗也没有那颗也没有」——于是 24 个 WxH 全塞进「参数 (N)」，必须点开才调得到
     （2026-11-28 用户：「第三方API这个参数怎么这么乱，还要单独打开一个参数？」）。
     识别出这种声明，参数条才摆得出「比例 / 清晰度」两颗，和平板模板一致。 */
  function virtualSizeOf(model) {
    var decl = ((model && model.params) || {}).resolution;
    if (!decl || typeof decl !== 'object') return null;
    var groups = sizeGroupsOfDecl(decl);
    return groups.length ? { decl: decl, groups: groups } : null;
  }

  /* 参数条那几颗档位到底能不能生效。旧版按节点类型写死「视频三颗 / 图片三颗」，
     结果模板把画幅焊死时那颗 pill 改了不生效（用户以为调过了）。现在的口径：
       · 有 writes（request.params 的真实落点）就只认它；
       · 老接口 / 云端条目没有 writes，才退回 params 声明；
       · 声明里也没有就干脆不摆 —— 摆了就是假旋钮。
     数量是画布自己循环出的张数（不是模板的 batch 变量），永远有效，不参与判定。 */
  function pillVisible(model, kind) {
    var writes = (model && Array.isArray(model.writes)) ? model.writes : [];
    var params = (model && model.params) || {};
    function landed(keys) {
      var i;
      if (writes.length) {
        for (i = 0; i < keys.length; i++) { if (writes.indexOf(keys[i]) >= 0) return true; }
        return false;
      }
      for (i = 0; i < keys.length; i++) {
        if (Object.prototype.hasOwnProperty.call(params, keys[i])) return true;
      }
      return false;
    }
    if (kind === 'image') {
      /* 虚拟 resolution：比例与清晰度都在这个值里，两颗 pill 都该摆 */
      if (virtualSizeOf(model)) {
        return { aspect: true, size: true, count: true, duration: false, vsize: true };
      }
      return { aspect: landed(['aspect_ratio', 'width']),
               size: landed(['megapixels', 'height']),
               count: true, duration: false };
    }
    if (kind === 'audio') return { aspect: false, size: false, count: false, duration: false };
    return { aspect: landed(['aspect_ratio']),
             size: landed(['megapixels']),
             duration: landed(['duration', 'duration_seconds']),
             count: false };
  }

  /* 参数条已经摆成 pill 的键：参数区不再重复摆同一个东西（一份值两个控件，
     改错的那个静默不生效）。prompt 永远归画布提示词框。 */
  function pillOwnedNames(kind, vis) {
    var owned = ['prompt'];
    var v = vis || {};
    if (kind === 'image') {
      if (v.aspect) owned.push('aspect_ratio', 'width');
      if (v.size) owned.push('megapixels', 'height');
      /* 虚拟尺寸三件套全在参数条那张卡里：比例/清晰度写 resolution，画质写
         quality，张数写 n。不在这里收走的话，参数区会再摆一套同名控件，
         一份值两个入口，改错那个静默不生效（跟当初 megapixels 重复一个道理）。 */
      if (v.vsize) owned.push('resolution', 'quality', 'n');
    } else if (kind !== 'audio') {
      if (v.aspect) owned.push('aspect_ratio');
      if (v.size) owned.push('megapixels');
      if (v.duration) owned.push('duration_seconds', 'duration');
    }
    return owned;
  }

  /* 这条模板真正能写的参数声明：params 里有、且 request.params 真的落了点。
     writes 缺失（老接口 / 云端条目）时退回全量声明，不误伤。 */
  function writableDecls(model) {
    var params = (model && model.params) || {};
    var writes = model && model.writes;
    var out = [];
    Object.keys(params).forEach(function (name) {
      if (writes && writes.length) {
        var valueName = VAR_TO_VALUE[name] || name;
        if (writes.indexOf(valueName) < 0) return;
      }
      out.push({ name: name, decl: params[name] || {} });
    });
    return out;
  }

  /* 参数条「参数 (N)」里的 N：可写的、且画布没给专用控件的那些。 */
  function extrasOf(model, kind) {
    var owned = pillOwnedNames(kind, pillVisible(model, kind));
    var slots = slotNames(model);
    return writableDecls(model).filter(function (row) {
      if (owned.indexOf(row.name) >= 0) return false;
      if (slots.indexOf(row.name) >= 0) return false;
      var type = String((row.decl || {}).type || '').toLowerCase();
      if (MEDIA_TYPES.indexOf(type) >= 0) return false;
      if (MEDIA_NAMES.indexOf(row.name) >= 0) return false;
      return true;
    });
  }

  /* 目录里写「可调 N 项」的那个 N。口径必须和参数区/参数条一致：
     声明总数里含 prompt（永远归画布提示词框）和素材槽，一律不算 —— 以前菜单数
     `Object.keys(params).length`、底部数「参数 (N)」，同一条模型两个数（4 vs 3），
     用户看到的就是「怎么说开放 4 个，点开只有 3 个」。 */
  function adjustableOf(model, kind) {
    var slots = slotNames(model);
    return writableDecls(model).filter(function (row) {
      if (row.name === 'prompt') return false;
      if (slots.indexOf(row.name) >= 0) return false;
      var type = String((row.decl || {}).type || '').toLowerCase();
      if (MEDIA_TYPES.indexOf(type) >= 0) return false;
      if (MEDIA_NAMES.indexOf(row.name) >= 0) return false;
      return true;
    }).length;
  }

  /* ------------------------- 模型目录 ------------------------- */

  function loadModels(force) {
    if (state.models.length && !force) return Promise.resolve(state.models);
    if (state.loading) return state.loading;
    state.loading = fetch('/api/gen/models', { headers: { 'Accept': 'application/json' } })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        state.models = data.models || [];
        state.loading = false;
        return state.models;
      })
      .catch(function (err) { state.loading = false; throw err; });
    return state.loading;
  }

  /* 全局默认渠道只为了「把名字写出来」：用户选「默认执行端」时，得知道那是一台
     本机 ComfyUI 还是一条外部 API。读失败不吵，按「本机」兜底。
     顺带把 id → 名字存下来：节点钉的是哪条渠道，菜单头里也要写它的名字。 */
  function loadChannels() {
    if (state.channelLoading) return state.channelLoading;
    state.channelLoading = fetch('/api/exec-channels', { headers: { 'Accept': 'application/json' } })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        state.channelLoading = null;
        var rows = (data && data.channels) || [];
        var defId = String((data && data.default) || '');
        var names = {};
        rows.forEach(function (row) {
          if (row && row.id) names[String(row.id)] = String(row.name || row.id);
        });
        state.channelNames = names;
        var hit = rows.filter(function (row) { return row && row.id === defId; })[0] || {};
        state.channelDefault = String((data && data.default_name) || '');
        state.channelProtocol = String(hit.protocol || '');
        return data;
      })
      .catch(function () { state.channelLoading = null; return null; });
    return state.channelLoading;
  }

  /* 外部 API 厂商的显示名：`/api/gen/models` 里只有裸 provider id（a2afans），
     真正给人看的是模型接入页登记的 label（A2A Fans）。 */
  function loadVendors() {
    if (state.vendorLoading) return state.vendorLoading;
    state.vendorLoading = fetch('/api/model-providers', { headers: { 'Accept': 'application/json' } })
      .then(function (res) { return res.json(); })
      .then(function (data) {
        state.vendorLoading = null;
        var map = {};
        ((data && data.providers) || []).forEach(function (p) {
          if (p && p.id) map[String(p.id)] = String(p.label || p.id);
        });
        state.vendorOf = map;
        return map;
      })
      .catch(function () { state.vendorLoading = null; return null; });
    return state.vendorLoading;
  }

  function defaultExecLabel() {
    var name = state.channelDefault || '本机 ComfyUI';
    if (state.channelProtocol === 'external') return name + '（外部 API）';
    /* 写「ComfyUI」而不是「本机」：全局默认可能是云端那台（仙云宫-1），
       一律标「本机」等于报错地址；厂商二分只有 ComfyUI / 外部 API。 */
    return name + '（ComfyUI）';
  }

  /* 执行厂商是第一层（2026-11-28 用户：「执行厂商：comfyui 或 外部API」）：
     节点上显式写了 vendor 就按它，老画布没有这个字段时用模型反推。 */
  function vendorOfNode(node) {
    var v = String((node && node.vendor) || '');
    if (v === 'comfyui' || v === 'external') return v;
    var cm = customModelOf(node);
    if (cm) {
      var model = modelOf(cm.id);
      if (model && String(model.source_kind || '') === 'external') return 'external';
    }
    return 'comfyui';
  }

  function vendorNameOf(model) {
    var pid = String((model && model.provider) || '');
    return (pid && state.vendorOf[pid]) || (model && model.provider_label) || pid || '外部 API';
  }

  /* 「这个节点现在到底跑在哪」——菜单头与外部模型行的提示共用这一句。
     模型是外部 API 时执行厂商由模型决定，画布上钉的 channelId 对这条链路无效；
     这里就不能再把渠道名报出来，否则 Menu 说「仙云宫-1」、pill 说「A2A Fans」。 */
  function execOf(node) {
    var vd = vendorOfNode(node);
    if (vd === 'external') {
      var cm = customModelOf(node);
      var model = cm ? modelOf(cm.id) : null;
      if (model) return { kind: 'external', label: vendorNameOf(model) };
      /* 厂商切了但还没挑模型：别报渠道名（这条链上它不生效），如实说等模型。 */
      return { kind: 'external', label: '外部 API · 还没选模型' };
    }
    var cid = String((node && node.channelId) || '');
    if (!cid) return { kind: 'follow', label: '跟随全局 · ' + (state.channelDefault || '本机 ComfyUI') };
    if (cid === 'any') return { kind: 'any', label: '随机可用' };
    return { kind: 'ch', id: cid, label: state.channelNames[cid] || cid };
  }

  /* ------------------------- 胶囊按钮 ------------------------- */

  function ensurePill() {
    var bar = document.querySelector('#panel .h3-panel-bar') || document.querySelector('#panel');
    if (!bar || document.getElementById('customModelPill')) return;
    var pill = document.createElement('button');
    pill.id = 'customModelPill';
    pill.className = 'h3-pill h3-pill-ghost';
    pill.title = '把这一镜交给「已接入的模型」生成；内置 H3、导入的工作流、云端模型都在里面';
    pill.addEventListener('click', function (ev) {
      ev.stopPropagation();
      state.open ? closeMenu() : openMenu(pill);
    });
    var ref = document.getElementById('modelPill');
    if (ref && ref.parentNode === bar) bar.insertBefore(pill, ref.nextSibling);
    else bar.appendChild(pill);
  }

  function paintPill() {
    var node = currentNode();
    var kind = kindOf(node);
    var pill = document.getElementById('customModelPill');
    if (pill) {
      pill.hidden = !kind;
      if (kind) {
        /* 内置模板走原生 workflow，没有 customModel 可读：这里按 workflow 反查，
           否则选完模板胶囊还写「选择模型」，看起来像没选中。 */
        var curId = currentIdOf(node);
        var cur = curId ? modelOf(curId) : null;
        var label = cur ? (cur.short || cur.label || curId) : '选择模型';
        if (pill.textContent !== label) pill.textContent = label;
        pill.style.borderColor = curId ? 'rgba(91,140,255,.55)' : '';
        pill.style.color = curId ? 'var(--st-on-accent)' : '';
      }
    }
    syncBar(node);
  }

  /* 绑定模型后底栏不该同时挂三套东西（基线模型名 / 基线参数 / 模型参数区）：
     - 基线「MiniMax H3」让位给模型胶囊，否则用户以为跑的还是 H3；
     - 基线「16:9 · 2.1MP · 5s」只在模型自己没声明尺寸/时长时保留，
       否则同一个时长有两个控件，改错的那个静默不生效。 */
  function syncBar(node) {
    var cm = customModelOf(node);
    var model = cm ? modelOf(cm.id) : null;
    var params = (model && model.params) || {};
    var ownsSize = ['duration', 'duration_seconds', 'aspect_ratio', 'resolution',
                    'width', 'height', 'megapixels'].some(function (name) {
      return !!params[name];
    });
    var modelPill = document.getElementById('modelPill');
    var paramPill = document.getElementById('paramPill');
    if (modelPill) modelPill.hidden = !!cm;
    if (paramPill) paramPill.hidden = !!(cm && ownsSize);
  }

  function openParamsPanel() {
    var node = currentNode();
    if (!node) return;
    try {
      if (window.__nd && window.__nd.openFullPanel) window.__nd.openFullPanel(node);
    } catch (err) { /* 面板打不开时参数区本来也不在，按钮只是入口 */ }
    setTimeout(function () {
      var box = document.getElementById('cmmParams');
      if (!box) return;
      box.scrollIntoView({ block: 'nearest' });
      var first = box.querySelector('[data-cp]');
      if (first && first.focus) first.focus({ preventScroll: true });
    }, 300);
  }

  /* ------------------------- 模型菜单 ------------------------- */

  function closeMenu() {
    state.open = false;
    var menu = document.getElementById('customModelMenu');
    if (menu) menu.remove();
    document.removeEventListener('click', onDocClick, true);
  }

  function onDocClick(ev) {
    var menu = document.getElementById('customModelMenu');
    if (menu && !menu.contains(ev.target)) closeMenu();
  }

  function openMenu(anchor) {
    closeMenu();
    state.open = true;
    /* 每次打开都从当前节点的产物类型落到对应页签；用户切过的页签不跨节点记忆——
       在视频节点上下次打开却停在「音频」，比每次都回到默认更让人困惑。 */
    var node = currentNode();
    state.tab = kindOf(node) || 'video';
    state.q = '';
    var menu = document.createElement('div');
    menu.id = 'customModelMenu';
    menu.innerHTML =
      '<div class="cmm-head"><b>选择要用的模型</b>' +
        '<span id="cmmHeadNote">读取模型目录…</span></div>' +
      '<div class="cmm-tools">' +
        '<label class="cmm-search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
          '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>' +
          '<input id="cmmSearch" type="text" placeholder="搜模型名 / 标签 / 渠道" autocomplete="off" spellcheck="false">' +
        '</label>' +
      '</div>' +
      '<div class="cmm-tabs" id="cmmTabs"></div>' +
      '<div class="cmm-body"><i class="cmm-loading">读取模型目录…</i></div>';
    document.body.appendChild(menu);
    var rect = anchor.getBoundingClientRect();
    menu.style.left = Math.max(10, Math.min(rect.left, window.innerWidth - 420)) + 'px';
    menu.style.top = (rect.bottom + 8) + 'px';
    menu._anchorRect = { top: rect.top, bottom: rect.bottom };
    document.addEventListener('click', onDocClick, true);

    var input = menu.querySelector('#cmmSearch');
    if (input) {
      input.addEventListener('input', function () {
        state.q = input.value || '';
        paintMenuBody();
      });
      // 输入框回车 = 选第一条可用模型，键盘一路走完
      input.addEventListener('keydown', function (ev) {
        if (ev.key !== 'Enter') return;
        var first = menu.querySelector('.cmm-item:not(.cmm-off)');
        if (first) { ev.preventDefault(); first.click(); }
      });
    }
    menu.querySelector('#cmmTabs').addEventListener('click', function (ev) {
      var btn = ev.target.closest('[data-cmm-tab]');
      if (!btn) return;
      state.tab = btn.getAttribute('data-cmm-tab');
      paintMenuBody();
    });
    menu.querySelector('.cmm-body').addEventListener('click', function (ev) {
      /* 系列卡的卡片头：只开合，不选模型（里面每一行才是模型） */
      var ser = ev.target.closest('[data-cmm-series]');
      if (ser) {
        ev.preventDefault();
        ev.stopPropagation();
        var key = ser.getAttribute('data-cmm-series');
        var card = ser.parentNode;
        state.series[key] = !(card && card.classList.contains('open'));
        paintMenuBody();
        return;
      }
      // 星标按钮不能顺带把模型选掉
      var star = ev.target.closest('[data-cmm-fav]');
      if (star) {
        ev.preventDefault();
        ev.stopPropagation();
        toggleFav(star.getAttribute('data-cmm-fav'));
        paintMenuBody();
        paintPill();
        return;
      }
      // 「需要参考图」分组头只做开合；不抢下面模型行的点击
      var fold = ev.target.closest('[data-cmm-fold]');
      if (fold) {
        ev.preventDefault();
        ev.stopPropagation();
        var fk = fold.getAttribute('data-cmm-fold');
        var fhost = fold.parentNode;
        state.fold[fk] = !(fhost && fhost.classList.contains('open'));
        paintMenuBody();
        return;
      }
      var item = ev.target.closest('.cmm-item');
      if (!item || item.classList.contains('cmm-off')) return;
      pickModel(item.dataset.id);
      closeMenu();
    });

    loadModels(true)
      .then(function () { paintMenuBody(); })
      .catch(function () {
        var body = menu.querySelector('.cmm-body');
        if (body) body.innerHTML = '<i class="cmm-loading">模型目录读不到，稍后再试</i>';
      });
    /* 渠道名只是为了那句「默认执行端 · xxx」：到了再重绘，菜单不会因此空着 */
    loadChannels().then(function (data) { if (data && state.open) paintMenuBody(); });
    /* 外部模型行要写厂商名（A2A Fans），裸 id「a2afans」没人认得出 */
    loadVendors().then(function (map) { if (map && state.open) paintMenuBody(); });
  }

  /* 目录里所有产物类型（按固定顺序），只列真的有模型的页签 */
  function tabList(rows) {
    var has = {};
    rows.forEach(function (m) {
      var cap = capOf(m);
      has[cap] = (has[cap] || 0) + 1;
    });
    var out = [{ key: '', label: '全部', count: rows.length }];
    TAB_ORDER.forEach(function (key) {
      if (has[key]) out.push({ key: key, label: TAB_LABEL[key], count: has[key] });
    });
    return out;
  }

  function renderTabs(rows) {
    var host = document.getElementById('cmmTabs');
    if (!host) return;
    var tabs = tabList(rows);
    // 当前页签在这个节点上没有模型时（比如音频节点切去看视频），自动落回「全部」
    if (!tabs.some(function (t) { return t.key === state.tab; })) state.tab = '';
    host.innerHTML = tabs.map(function (tab) {
      return '<button type="button" class="cmm-tab' + (tab.key === state.tab ? ' on' : '') +
        '" data-cmm-tab="' + esc(tab.key) + '">' + esc(tab.label) +
        '<em>' + tab.count + '</em></button>';
    }).join('');
  }

  function matchesQuery(model, q) {
    if (!q) return true;
    var hay = [model.label, model.id, model.provider_label, model.provider,
               sourceText(model), (model.tags || []).join(' '),
               model.description].join(' ').toLowerCase();
    // 空格分词，全部命中才算（「krea 高清」不会因为只中一个就跑出来）
    return q.toLowerCase().split(/\s+/).filter(Boolean).every(function (word) {
      return hay.indexOf(word) >= 0;
    });
  }

  function itemHtml(model, current, up, nodeKind, compact) {
    var ch = channelOf(model);
    var av = availOf(model);
    /* 列表已在 paintMenuBody 按节点产物收窄，这里再挡一道：视频节点选个出图模型，
       提交时产物和节点期待的两回事，报错又说不清是谁错。 */
    var mismatch = !fitsKind(model, nodeKind);
    if (mismatch && av.ok) av = { ok: false, why: '当前节点吃' + KIND_LABEL[nodeKind] + '产物' };
    var bill = billingText(model);
    var accepts = acceptsOf(model);
    var score = fitScore(model, up);
    var tags = compact ? '' : (model.tags || []).slice(0, 3).map(function (t) { return '#' + t; }).join(' ');
    var open = adjustableOf(model, nodeKind);
    // 能吃什么素材写清楚：连了图的节点一眼知道这个模型吃不吃图
    var eats = accepts.map(function (row) {
      return row.kind === 'image' ? '图' : row.kind === 'video' ? '视频' : '音频';
    }).join('/');
    /* compact = 系列卡里的一行：内联来源/计费已经写在卡片头上，这里再念五遍是噪音；
       只留「能不能跑、吃不吃素材、开几个参数」这三件逐条才不一样的事。 */
    var meta = [];
    if (!compact) {
      meta.push('<i class="cmm-src ' + ch.tag + '">' + esc(ch.label) + '</i>');
      if (bill) meta.push('<i class="cmm-bill">' + esc(bill) + '</i>');
    }
    if (!av.ok) meta.push('<i class="cmm-bad">不可用 · ' + esc(av.why) + '</i>');
    /* 文字项各自包一层：徽标之间的 gap 管不到裸文本，两段会粘成
       「可带 图/视频/音频开放 19 个参数」这种读不断句的一串。 */
    meta.push(eats ? '<span class="cmm-meta-t">可带 ' + esc(eats) + '</span>'
                   : '<span class="cmm-meta-t">纯文本</span>');
    if (open) meta.push('<span class="cmm-meta-t">可调 ' + open + ' 项</span>');
    var cls = 'cmm-item' + (model.id === current ? ' on' : '')
      + (av.ok ? '' : ' cmm-off') + (score > 0 ? ' cmm-fit' : '');
    var noUp = !up.image && !up.video && !up.audio;
    var fitTitle = noUp ? '不用连素材也能直接生成' : '和当前节点已连的素材匹配';
    /* 节点钉着 ComfyUI 渠道、却选了个外部 API 模型：这条渠道对那次提交无效
       （外部链路按模型找厂商）。不挡住选择，但要在悬停里说清会改去哪家。 */
    var pinned = String(((currentNode() && currentNode().channelId) || ''));
    var chHint = (String(model.source_kind || '') === 'external' && pinned && pinned !== 'any')
      ? '这是外部 API 模型：选它会把这个节点的执行厂商换成「' + ch.label + '」，'
        + '画布上钉的渠道对这条链路不生效'
      : '';
    var title = !av.ok ? ' title="' + esc(av.why) + '，选了也跑不了"'
      : (chHint ? ' title="' + esc(chHint) + '"' : '');
    return '<div class="cmm-row">' +
      '<button class="' + cls + '" data-id="' + (av.ok ? esc(model.id) : '') + '"' + title + '>' +
        (model.cover && !compact ? '<img class="cmm-thumb" src="' + esc(model.cover) + '" alt="">' : '') +
        '<div class="cmm-text"><b>' + esc(compact || model.label || model.id) +
          (score > 0 ? '<i class="cmm-fit-tag" title="' + esc(fitTitle) + '">适配</i>' : '') +
        '</b><em>' + meta.join('') + '</em>' +
        (model.description ? '<span>' + esc(model.description) + '</span>' : '') +
        (tags ? '<span>' + esc(tags) + '</span>' : '') +
        '</div></button>' +
      '<button class="cmm-star' + (hasFav(model.id) ? ' on' : '') + '" type="button"' +
        ' data-cmm-fav="' + esc(model.id) + '" title="' +
        (hasFav(model.id) ? '取消收藏' : '收藏，下次排最前') + '">' +
        (hasFav(model.id) ? '★' : '☆') + '</button>' +
      '</div>';
  }

  /* ---------------------------- 系列卡 ---------------------------- */

  /* 同一份工作流拆出来的几种玩法，在目录里是几条独立条目：模型 id、参数契约、
     参考槽各自成立（提交链路一个字都不用改），只是列表里不必把
     「Qwen2.1 Turbo 九步」这串前缀念五遍。这里只做显示层收口：
     按标签「｜」前的同名前缀收成一张可展开的卡，展开后仍是一行一个玩法。 */
  function seriesOf(model) {
    var label = String((model && model.label) || '');
    var at = label.indexOf('｜');
    if (at <= 0) return null;
    var key = label.slice(0, at).trim();
    var mode = label.slice(at + 1).trim();
    return (key && mode) ? { key: key, mode: mode } : null;
  }

  function seriesOpen(key, list, current) {
    if (state.q) return true;                 // 搜出来的东西不能藏在折叠里
    if (state.series[key] !== undefined) return !!state.series[key];
    // 没手动开合过：节点正在用这个系列里的某一条，就默认摊开
    return list.some(function (m) { return m.id === current; });
  }

  function seriesHtml(key, list, current, up, kind) {
    var open = seriesOpen(key, list, current);
    var inUse = list.some(function (m) { return m.id === current; });
    var head = list[0];
    var ch = channelOf(head);
    var bill = billingText(head);
    var modes = list.map(function (m) { return (seriesOf(m) || {}).mode || m.label; });
    var body = list.map(function (m, i) {
      return itemHtml(m, current, up, kind, modes[i]);
    }).join('');
    return '<div class="cmm-series-card' + (open ? ' open' : '') + (inUse ? ' on' : '') + '">' +
      '<button type="button" class="cmm-series" data-cmm-series="' + esc(key) + '"' +
        ' aria-expanded="' + (open ? 'true' : 'false') + '">' +
        '<div class="cmm-text"><b>' + esc(key) +
          '<i class="cmm-series-n">' + list.length + ' 种玩法</i></b>' +
        '<em><i class="cmm-src ' + ch.tag + '">' + esc(ch.label) + '</i>' +
          (bill ? '<i class="cmm-bill">' + esc(bill) + '</i>' : '') +
          '<span class="cmm-meta-t">' + esc(modes.join(' / ')) + '</span></em></div>' +
        '<svg class="cmm-caret" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
          'stroke-width="2"><path d="M6 9l6 6 6-6"/></svg>' +
      '</button>' +
      '<div class="cmm-series-body">' + body + '</div></div>';
  }

  /* 把一段行按系列收口；只剩一条的系列不值得做卡，退回普通行 */
  function rowsHtml(list, current, up, kind) {
    var order = [], bucket = {};
    list.forEach(function (m) {
      var s = seriesOf(m);
      if (!s) { order.push({ one: m }); return; }
      if (!bucket[s.key]) { bucket[s.key] = []; order.push({ key: s.key, list: bucket[s.key] }); }
      bucket[s.key].push(m);
    });
    return order.map(function (row) {
      if (row.list && row.list.length > 1) return seriesHtml(row.key, row.list, current, up, kind);
      return itemHtml(row.one || row.list[0], current, up, kind);
    }).join('');
  }

  /* 菜单里所有筛选（页签 → 搜索 → 节点产物）都在这一个函数里，重绘只换 body。 */
  function paintMenuBody() {
    var menu = document.getElementById('customModelMenu');
    if (!menu) return;
    var node = currentNode();
    var kind = kindOf(node);
    var current = currentIdOf(node);
    var note = menu.querySelector('#cmmHeadNote');
    var up = upstreamOf(node);
    var exec = execOf(node);
    var upText = [];
    if (up.image) upText.push('已连 ' + up.image + ' 张图');
    if (up.video) upText.push(up.video + ' 段视频');
    if (up.audio) upText.push(up.audio + ' 段音频');
    if (note) {
      note.textContent = (kind ? '当前节点吃' + KIND_LABEL[kind] + '产物 · 只列兼容模型'
                               : '未选中生成节点') +
        (upText.length ? ' · ' + upText.join('、') : ' · 还没连素材') +
        /* 执行归属写在头里：渠道与模型是同一件事的两面，菜单里不写清就得靠
           底下那颗 pill 去猜「这个模型到底跑在哪台机器 / 哪家厂商」。 */
        (exec && exec.label ? ' · 执行：' + exec.label : '');
    }

    // 目录全集按节点产物过滤：节点工具（重绘/移除/扩图/超分）不进这里。
    // 它们作用在「已经有的图」上，入口在节点右键的「图像工具」里；
    // 摆进选模型下拉会被当成「另一种生成模型」，选了还不知道该挂哪张图。
    var rows = state.models.filter(function (model) {
      if (model && model.tool) return false;
      if (String(model.kind || '') === 'upscale') return false;
      return true;
    });
    /* 2026-11-25：视频节点只列视频/多模态，图片节点只列图片/多模态。
       在 renderTabs 之前收窄：页签计数、搜索、星标、折叠都继承这份兼容子集，
       异类模型连页签都进不去，自然也选不到。没选中节点时不收窄。 */
    rows = rows.filter(function (model) { return fitsKind(model, kind); });
    /* 执行厂商是更上一层：ComfyUI 的渠道/策略跑的是画布模板，外部 API 模型根本
       不经过那些机器；反过来，选了外部 API 就不该再混着本地模板。
       （2026-11-28 用户：「执行厂商：comfyui 或 外部API … 然后根据这个策略再
       进一步筛选可用模型」）同样放在页签之前，计数与搜索一起收窄。 */
    var vd = vendorOfNode(node);
    var hiddenByVendor = 0;
    rows = rows.filter(function (model) {
      var isExt = String(model.source_kind || '') === 'external';
      if ((vd === 'external') !== isExt) { hiddenByVendor += 1; return false; }
      return true;
    });
    renderTabs(rows);

    // 页签过滤（多模态对任何页签都可见：它本来就是同时吃多种输入）
    if (state.tab) {
      rows = rows.filter(function (model) {
        var cap = capOf(model);
        return cap === state.tab || cap === 'multimodal';
      });
    }
    rows = rows.filter(function (model) { return matchesQuery(model, state.q); });

    var body = menu.querySelector('.cmm-body');
    var html = [];
    /* 第一行不是「另一个模型」，而是「不单独指定」：节点一旦手选了外部模型就
       覆盖全局默认，选回这一行才重新跟随。名字写出来，才知道跟着谁跑。 */
    html.push('<button class="cmm-item cmm-reset' + (current ? '' : ' on') + '" data-id="">' +
      '<div class="cmm-text"><b>' +
        (exec.kind === 'external' ? '换回本地模板 · ' : '默认执行端 · ') +
        esc(defaultExecLabel()) + '</b>' +
      '<em><i class="cmm-src cmm-src-default">跟随全局默认</i>按画布模板生成，不单独指定模型</em>' +
      '<span>' + (exec.kind === 'external'
        ? '现在跑的是「' + esc(exec.label) + '」的模型；选这一行会换回画布默认模板，'
          + '执行也回到渠道设置'
        : '全局默认在「渠道」页统一改；这里选过外部模型，就只覆盖这一台节点') +
      '</span></div></button>');

    if (!rows.length) {
      var emptyTip = state.q
        ? '没搜到「' + esc(state.q) + '」相关的模型'
        : (kind ? '当前节点没有可用的' + esc(KIND_LABEL[kind]) + '模型' : '这个页签下还没有模型') +
          '。去「AI 应用」导入工作流，或在「渠道」页接一个外部 API。';
      html.push('<div class="cmm-empty">' + emptyTip + '</div>');
    } else {
      /* 先挑出成系列的（同一份工作流的几种玩法），收成一张卡摆在最上面；
         它们不再进「常用/推荐/其余」三段——同一行出现在两个地方，用户会以为能选两次。 */
      var counts = {};
      rows.forEach(function (m) {
        var s = seriesOf(m);
        if (s) counts[s.key] = (counts[s.key] || 0) + 1;
      });
      var plain = [], cards = [], cardAt = {};
      rows.forEach(function (m) {
        var s = seriesOf(m);
        if (s && counts[s.key] > 1) {
          if (!cardAt[s.key]) { cardAt[s.key] = []; cards.push({ key: s.key, list: cardAt[s.key] }); }
          cardAt[s.key].push(m);
          return;
        }
        plain.push(m);
      });
      cards.forEach(function (card) {
        html.push(seriesHtml(card.key, card.list, current, up, kind));
      });

      var favRows = plain.filter(function (m) { return hasFav(m.id); });
      var fitRows = plain.filter(function (m) { return !hasFav(m.id) && fitScore(m, up) > 0; });
      var restRows = plain.filter(function (m) { return !hasFav(m.id) && fitScore(m, up) <= 0; });
      var noUp = !up.image && !up.video && !up.audio;
      /* 没连素材：图片节点当下就是文生图，把「必须带素材」的模型收进默认折叠的
         分组。默认视图只剩能直接跑的模型；要编辑时点一下标题就全回来了。 */
      var refRows = noUp ? restRows.filter(needsRefOf) : [];
      if (noUp) restRows = restRows.filter(function (m) { return !needsRefOf(m); });

      function section(title, list, hint) {
        if (!list.length) return;
        html.push('<div class="cmm-group"><div class="cmm-title">' + esc(title) +
          (hint ? '<span>' + esc(hint) + '</span>' : '') + '</div>' +
          list.map(function (m) { return itemHtml(m, current, up, kind); }).join('') + '</div>');
      }

      function foldSection(key, title, list, hint, forceOpen) {
        if (!list.length) return;
        var open = forceOpen || (state.fold[key] !== undefined ? !!state.fold[key] : false);
        html.push('<div class="cmm-fold' + (open ? ' open' : '') + '">' +
          '<button type="button" class="cmm-fold-head" data-cmm-fold="' + esc(key) + '"' +
            ' aria-expanded="' + (open ? 'true' : 'false') + '">' +
            esc(title) + '<span class="cmm-fold-n">' + list.length + '</span>' +
            '<svg class="cmm-caret" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
              'stroke-width="2"><path d="M6 9l6 6 6-6"/></svg></button>' +
          '<div class="cmm-fold-body">' +
            (hint ? '<div class="cmm-title">' + esc(hint) + '</div>' : '') +
            list.map(function (m) { return itemHtml(m, current, up, kind); }).join('') +
          '</div></div>');
      }

      section('常用', favRows, '星标置顶，换画布也记得');
      section('按当前输入推荐', fitRows, noUp ? '不连素材也能直接生成' : '能吃掉你已经连上的素材');
      /* 搜索里找到的、以及节点当前正用着的，都不能藏在折叠里 */
      foldSection('ref', '需要参考图', refRows, '连上素材后会自动排到「推荐」里',
        !!state.q || refRows.some(function (m) { return m.id === current; }));
      section('其余模型', restRows, '');
    }
    html.push('<div class="cmm-foot">不同模型开放的参数不一样，选中后底部参数栏会跟着动态变化；' +
      '本地与外部 API 的差异也在每行的标签里写清了。</div>');
    /* 被厂商策略挡掉的模型要说清「为什么没列、去哪切」：不写的话用户会以为
       模型丢了（尤其刚在参数条里把厂商切成外部 API 之后）。 */
    if (hiddenByVendor) {
      html.push('<div class="cmm-foot cmm-foot-dim">执行厂商是「'
        + (vd === 'external' ? '外部 API' : 'ComfyUI') + '」，另有 ' + hiddenByVendor
        + ' 个「' + (vd === 'external' ? '本地/内置' : '外部 API')
        + '」模型按这个策略已隐藏 —— 要换一类，点参数条上的「⇄」。'
        + '</div>');
    }
    body.innerHTML = html.join('');
    placeMenu(menu);
  }

  /* 按钮贴着画布底部时，向下弹会被视口切掉：量完真实高度再决定朝上还是朝下 */
  function placeMenu(menu) {
    var anchor = menu._anchorRect;
    if (!anchor) return;
    requestAnimationFrame(function () {
      if (!menu.isConnected) return;
      var height = menu.getBoundingClientRect().height;
      var below = anchor.bottom + 8;
      var top = (below + height > window.innerHeight - 10)
        ? Math.max(10, anchor.top - height - 8)
        : below;
      menu.style.top = top + 'px';
    });
  }

  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"]/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[ch];
    });
  }

  /* 切模型时参数该不该留：同名、同类型、新模型也认这个值，才搬过去。
     以前是一律清空——在两个视频模型之间来回比，每次都要重设 16:9 / 5s。 */
  function valueFits(decl, value) {
    var type = String(decl.type || 'text').toLowerCase();
    if (type === 'select') {
      var opts = (decl.options || []).map(function (opt) {
        return String(opt && typeof opt === 'object' ? opt.value : opt);
      });
      return opts.length ? opts.indexOf(String(value)) >= 0 : true;
    }
    if (type === 'number' || type === 'int' || type === 'float') {
      var num = Number(value);
      if (!isFinite(num)) return false;
      if (decl.min !== undefined && decl.min !== null && num < Number(decl.min)) return false;
      if (decl.max !== undefined && decl.max !== null && num > Number(decl.max)) return false;
      return true;
    }
    if (type === 'switch' || type === 'bool') {
      return value === true || value === false || value === 'true' || value === 'false';
    }
    return true;
  }

  function carryParams(node, nextModel) {
    var kept = {};
    var values = node.customParams || {};
    var prevId = (node.customModel || {}).id;
    var prev = prevId ? modelOf(prevId) : null;
    var before = (prev && prev.params) || {};
    var after = (nextModel && nextModel.params) || {};
    Object.keys(values).forEach(function (name) {
      var next = after[name];
      if (!next) return;                       // 新模型没有这个参数
      var prevDecl = before[name];
      if (prevDecl && String(prevDecl.type || '') !== String(next.type || '')) return;
      if (!valueFits(next, values[name])) return;
      kept[name] = values[name];
    });
    return kept;
  }

  /* 目录里的接续模板（purpose=anchor）：切到别的模板要放掉手工接的接续源，
     语义与「工具」下拉里换工作流一致。 */
  function anchorToolWorkflow() {
    var wf = '';
    state.models.forEach(function (m) {
      if (!wf && isLocalTool(m) && String(m.purpose || '') === 'anchor') wf = String(m.workflow || '');
    });
    return wf;
  }

  /* 换模板就换一套基线。时长用模板声明的默认值：口型对齐段会继承音频时长
     （15.0833s），切到无损融合还带着这个数，参数条写着「15.0833s」、跑起来也
     不是模板设计的那一镜。清晰度吸附到画布档位，0.71 这种脏值否则显示成「710P」。 */
  function applyTemplateBaseline(node, model) {
    var seg = null;
    if (Array.isArray(node.segments) && node.segments.length) {
      seg = node.segments.filter(function (x) { return x.id === node.selectedSegmentId; })[0]
        || node.segments[0];
    }
    var dur = Number(((((model || {}).params || {}).duration_seconds) || {}).default);
    if (isFinite(dur) && dur > 0) {
      node.duration = dur;
      if (seg) { seg.duration = dur; seg.trimOut = dur; }
    }
    var spec = (window.__h3 && window.__h3.uiSpec) ? window.__h3.uiSpec() : null;
    var tiers = ((spec || {}).megapixels) || [];
    var cur = Number(node.megapixels || (seg && seg.megapixels) || 0);
    var fitted = tiers.some(function (o) { return Math.abs(Number(o.value) - cur) < 0.01; });
    if (tiers.length && cur > 0 && !fitted) {
      var best = tiers[0];
      tiers.forEach(function (o) {
        if (Math.abs(Number(o.value) - cur) < Math.abs(Number(best.value) - cur)) best = o;
      });
      node.megapixels = Number(best.value);
      if (seg) seg.megapixels = Number(best.value);
    }
  }

  /* 换模板时参数的取舍：新模板认得的才留下。
     seed 这类通用项跟着用户走；c_lora_strength 这类某条工作流独有的，
     留给下一个模板只会在参数区装成「已填」，提交时被服务端过滤掉。 */
  function pruneParams(node, model) {
    var src = node && node.customParams;
    if (!src || typeof src !== 'object') return {};
    var keep = {};
    extrasOf(model, kindOf(node)).forEach(function (row) {
      var value = src[row.name];
      if (value !== '' && value !== null && value !== undefined) keep[row.name] = value;
    });
    return keep;
  }

  /* 目录 id（builtin/moss-t2i）→ 画布节点的短名（moss-t2i）。
     短名的规则就是「别名优先，否则 id 最后一段」，服务端 tools 响应里已经按这条
     规则算好 key，这里只做一次对照，不在前端另抄一份规则。 */
  function imageModelKeyOf(id) {
    var h3 = window.__h3;
    var list = (h3 && h3.imageModels) || [];
    var want = String(id || '');
    for (var i = 0; i < list.length; i++) {
      var row = list[i] || {};
      if (String(row.catalogId || '') === want || String(row.key || '') === want) {
        return String(row.key || '');
      }
    }
    return '';
  }

  /* forNode：渠道弹层里点「这一家的某个模型」时，弹层的宿主不一定是当前选中的
     节点（面板可以停在上一个节点上）。传进来就按它写，不传仍按选中节点。 */
  function pickModel(id, forNode) {
    var node = forNode || currentNode();
    if (!node) return;
    var model = id ? modelOf(id) : null;
    /* 兜底守卫：列表已经不列异类模型，但「默认执行端」之外仍可能有别的入口
       或竞态把 id 传进来；写节点前再判一次，视频/图片永远不串台。 */
    if (model && !fitsKind(model, kindOf(node))) return;
    if (!id) {
      /* 默认执行端：清掉显式选择，让节点回落到画布默认工作流 */
      delete node.customModel;
      delete node.customParams;
      delete node.workflow;
      /* 回到模板 = 回到 ComfyUI 这一侧（渠道策略随之重新生效）。 */
      node.vendor = 'comfyui';
    } else if (isLocalTool(model) && kindOf(node) === 'video') {
      /* 视频换内置模板 = 换工作流。走原生 n.workflow：参数条仍是
         「⚒ 短名 | ▭ 比例 · ▣ 清晰度 · ⏱ 时长」，执行也走原来的 compose 通道，
         不必绕 /api/gen/tasks 那一层改写。 */
      /* 换模板保留新模板也认的参数（seed 跟着走），别把 A 模板独有的键留给 B */
      var kept = pruneParams(node, model);
      node.workflow = model.workflow;
      delete node.customModel;
      node.customParams = kept;
      applyTemplateBaseline(node, model);
      node.vendor = 'comfyui';
      var at = anchorToolWorkflow();
      if (node.anchor && !node.anchorBuiltin && at && model.workflow !== at) delete node.anchor;
    } else if (isLocalTool(model) && kindOf(node) === 'image' && imageModelKeyOf(id)) {
      /* 图片的内置 / 本地工具 = 换「画布工具本身」（imageModel），不是「接入模型」。
         以前一律写 customModel，于是两条链各说各话：compose 仍按旧工具（qwen）把
         参数组装成 500.value / 498.aspect_ratio，补丁层却按新工具（MOSS）的契约
         （只认 prompt/seed/width/height）去翻译 —— 提示词与宽高全被过滤掉，跑出来
         是模板默认的老汉、1024×1024（2026-11-22 实测）。与视频分支同一口径。 */
      node.imageModel = imageModelKeyOf(id);
      if (model.workflow) node.workflow = model.workflow;
      delete node.customModel;
      node.customParams = pruneParams(node, model);
      node.vendor = 'comfyui';
    } else {
      var kept = carryParams(node, model);
      node.customModel = {
        id: id,
        label: (model && model.label) || id,
        kind: (model && (model.output_kind || model.mode)) || kindOf(node)
      };
      node.customParams = kept;
      /* 选外部模型 = 把执行厂商一起切过去；选接进来的本地工作流仍走 ComfyUI。 */
      node.vendor = (model && String(model.source_kind || '') === 'external')
        ? 'external' : 'comfyui';
    }
    state.renderedFor = '';
    renderParamsBlock();
    paintPill();
    /* 节点卡上的「16:9 / 710P」是画布自己画的：换模板后不重绘会停在上一条模板的
       徽标上（与底栏参数条对不上）。重绘失败不影响选择。 */
    try { if (window.__h3 && window.__h3.render) window.__h3.render(); } catch (err) { /* 忽略 */ }
    /* dock 底栏是另一套渲染（canvas-node-dock 的 paintParams）：切了工作流
       参数条得立刻重画，否则要等下一次节点同步才变成新模板。 */
    try { if (window.__nd && window.__nd.syncHost) window.__nd.syncHost(); } catch (err) { /* 无 dock 时忽略 */ }
    try {
      if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave();
    } catch (err) { /* 落盘失败不打断选择 */ }
  }

  /* ------------------------- 模型参数区 ------------------------- */

  /* 素材槽在 params 里是 text（它的值是文件名），但那是上传位不是参数：
     契约的 inputs.*.slots 才是权威清单，别在参数区摆一排空文本框。 */
  function slotNames(model) {
    var inputs = (model && model.inputs) || {};
    var out = [];
    Object.keys(inputs).forEach(function (bucket) {
      var row = inputs[bucket] || {};
      (row.slots || []).forEach(function (name) { out.push(String(name)); });
    });
    return out;
  }

  /* 面板参数区渲染哪些字段，两条通道同一个口径：参数条上一颗 pill 管的事，
     参数区不再重复摆；剩下「画布没给入口」的才进参数区。
     - 画布模板（workflow 通道）：pill 按能力面摆，剩下的进参数区；
     - 接入模型（customModel）：早先「全量渲染」是图片侧的老口径 —— 内置生图模板
       靠 /^builtin\// 前缀特判才不重复，换成新导入的图片模板又会退回去。
       现在一视同仁：能写的（writes 落了点）且 pill 没管的才出现。 */
  function panelDecls(node, model) {
    var kind = kindOf(node);
    if (!customModelOf(node)) return extrasOf(model, kind);
    var owned = pillOwnedNames(kind, pillVisible(model, kind));
    var slots = slotNames(model);
    var hidden = ((model && model.panel && model.panel.hidden) || []).map(String);
    return writableDecls(model).filter(function (row) {
      if (owned.indexOf(row.name) >= 0) return false;
      if (slots.indexOf(row.name) >= 0) return false;
      if (hidden.indexOf(row.name) >= 0) return false;
      var type = String((row.decl || {}).type || '').toLowerCase();
      if (MEDIA_TYPES.indexOf(type) >= 0) return false;
      if (MEDIA_NAMES.indexOf(row.name) >= 0) return false;
      return true;
    });
  }

  function groupOrder(model) {
    var panel = (model && model.panel) || null;
    if (!panel || !panel.groups || !panel.groups.length) return null;
    return panel.groups;
  }

  function renderParamsBlock() {
    var node = currentNode();
    var host = document.querySelector('#panel');
    if (!host) return;
    var bar = host.querySelector('.h3-panel-bar');
    var box = document.getElementById('cmmParams');
    var model = modelForNode(node);
    var rows = model ? panelDecls(node, model) : [];
    if (!model || !rows.length) {
      if (box) box.remove();
      state.renderedFor = '';
      syncBar(node);
      return;
    }
    var key = String(node.id) + '|' + (model.id || model.workflow || '');
    if (box && state.renderedFor === key) { paintParamsValues(node); return; }

    if (!box) {
      box = document.createElement('div');
      box.id = 'cmmParams';
      box.className = 'cmm-params';
      if (bar && bar.parentNode === host) host.insertBefore(box, bar);
      else host.appendChild(box);
    }
    var groups = groupOrder(model);
    var bound = !!customModelOf(node);
    var html = ['<div class="cp-head"><b>' + esc(model.label || model.id || '') + '</b>' +
      '<span>' + (bound ? '模型开放参数 · 选中才提交，「默认」跟模板'
                       : '模板参数 · 留空按模板默认，填了才随这次生成提交') + '</span>' +
      '<button class="cp-reset" data-cp-reset="1">恢复默认</button></div>',
      '<div class="cp-map">' + esc(mapSummary(kindOf(node), model)) + '</div>'];
    var byName = {};
    rows.forEach(function (row) { byName[row.name] = row; });
    var placed = {};
    function fieldOf(row) {
      placed[row.name] = true;
      return paramFieldHtml(row.name, row.decl, node);
    }
    if (groups) {
      html.push(groups.map(function (group) {
        var inner = (group.names || []).filter(function (name) {
          return byName[name];
        }).map(function (name) { return fieldOf(byName[name]); }).join('');
        return inner ? '<div class="cp-sec"><h5>' + esc(group.label || group.id) +
          '</h5>' + inner + '</div>' : '';
      }).join(''));
      var rest = rows.filter(function (row) { return !placed[row.name]; })
        .map(fieldOf).join('');
      if (rest) html.push('<div class="cp-sec"><h5>其他</h5>' + rest + '</div>');
    } else {
      /* 没有设计器分组时按「通用参数 → 自定义参数」两段排：通用是标准变量
         （画幅/清晰度/种子/时长…），自定义是模型自己开放的（c_* 之类）。 */
      var stdRows = rows.filter(function (row) { return isStandardParam(row.name); });
      var customRows = rows.filter(function (row) { return !isStandardParam(row.name); });
      if (stdRows.length) {
        html.push('<div class="cp-sec"><h5>通用参数</h5>' + stdRows.map(fieldOf).join('') + '</div>');
      }
      if (customRows.length) {
        html.push('<div class="cp-sec"><h5>自定义参数</h5>' + customRows.map(fieldOf).join('') + '</div>');
      }
    }
    box.innerHTML = html.join('');
    state.renderedFor = key;
    if (!box.dataset.bound) {
      box.dataset.bound = '1';
      box.addEventListener('input', onParamInput);
      box.addEventListener('change', onParamInput);
      box.addEventListener('click', onParamClick);
    }
    paintParamsValues(node);
    syncBar(node);
  }

  /* ---------------------- 控件：按钮网格 / 滑块（与底栏参数卡同一套） ----------------------
     用户 2026-11-15：「这个自定义的也需要和上面类似的」——接入模型的参数区原来是一排
     原生 select / input：要点开下拉才看得到有哪些档位，选完也不知道还有别的。
     改成和底栏参数卡一致：字段标题 + 可选按钮网格（画幅带等比小图标）+ 滑块，
     选中描边、点一下就地生效，不用收起面板再点第二次。 */

  /* 契约里的 label 往往很长（"1152×640 · 横屏 16:9 · 0.7MP（快速试错）"），
     网格里塞不下：拆成主文（尺寸/比例）+ 副文（备注），按钮只显主文。 */
  function optParts(label) {
    var s = String(label === null || label === undefined ? '' : label).trim();
    var m = s.match(/^(\d+(?:\.\d+)?\s*[:x×]\s*\d+(?:\.\d+)?)\s*(.*)$/i);
    if (m) {
      var ratio = m[1].replace(/\s+/g, '');
      var sub = m[2].replace(/^[（(\s·,，、\-]+/, '').replace(/[）)]\s*$/, '').trim();
      /* 纯英文括注（"16:9 (Widescreen)"）是模板自带的名字，中文界面里只是噪音，
         留着会把网格从 4 列挤成 2 列 */
      if (/^[\x20-\x7e]*$/.test(sub)) sub = '';
      /* 分辨率档位的 label 是「16:9 横屏 · 1024×576 · 试错档」：
         比值放副文、像素尺寸当主文——选分辨率时用户看的是尺寸。 */
      var dm = sub.match(/(\d{3,5})\s*[×x]\s*(\d{3,5})/i);
      if (dm) {
        var rest = sub.replace(dm[0], '').replace(/[·、,，]\s*[·、,，]/g, '·')
          .replace(/^[\s·、,，]+|[\s·、,，]+$/g, '').trim();
        return { main: dm[1] + '×' + dm[2], sub: rest, ratio: ratio };
      }
      return { main: ratio, sub: sub, ratio: ratio };
    }
    var cut = s.split(/\s*[·|]\s*/);
    if (cut.length > 1) return { main: cut[0], sub: cut.slice(1).join(' · ') };
    return { main: s, sub: '' };
  }

  /* 画幅小图标：按比例算宽高（16:9 → 18×10，9:16 → 10×18）。
     原来九宫格里全是同样大小的方块，光看图标分不出横竖。 */
  function ratioIcon(text) {
    var m = String(text || '').match(/^(\d+(?:\.\d+)?)\s*[:x×]\s*(\d+(?:\.\d+)?)$/);
    if (!m) return null;
    var a = Number(m[1]);
    var b = Number(m[2]);
    if (!a || !b) return null;
    var r = a / b;
    if (r >= 1) return [18, Math.max(5, Math.round(18 / r))];
    return [Math.max(5, Math.round(18 * r)), 18];
  }

  function declDefault(decl) {
    if (decl.template !== undefined && decl.template !== null) return decl.template;
    if (decl.default !== undefined && decl.default !== null) return decl.default;
    return '';
  }

  function cpPlaceholder(name, decl) {
    var fb = declDefault(decl);
    /* 种子的模板值动辄 9e15，塞进 placeholder 会把输入框撑满还挤掉「随机」 */
    if (name === 'seed') return '随机';
    if (fb === '' || fb === null || fb === undefined
      || (typeof fb === 'number' && Math.abs(fb) > 1000000)) return '按模板默认';
    return String(fb);
  }

  function numOrNull(v) {
    if (v === undefined || v === null || v === '') return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }

  function cpEnumHtml(name, decl, value) {
    var options = declEnumOptions(decl);
    var parts = options.map(function (o) { return { o: o, p: optParts(o.label) }; });
    var wide = parts.some(function (x) { return x.p.sub.length > 10 || x.p.main.length > 11; });
    /* 选项名本身就是一句话的（"只留二次放大成片（1 路结果）"）塞进格子只能截断，
       干脆整行铺开、允许换行——按钮里读得全，比排成小方块有用。 */
    var prose = parts.some(function (x) { return x.p.main.length > 14; });
    /* 档位多的（清晰度那种 8-10 档）宁可三列：两列会撑成五排，滚动太深；
       档位少的又带副文的才用两列，副文才有地方放。 */
    var cols = prose ? 1 : (parts.length >= 8 ? 3 : (wide ? 2 : (parts.length >= 6 ? 4 : (parts.length >= 4 ? 3 : 2))));
    var cur = (value === null || value === undefined) ? '' : String(value);
    var out = '<div class="cp-grid g' + cols + (prose ? ' is-prose' : '') + '">'
      + '<button type="button" class="cp-opt is-def' + (cur === '' ? ' on' : '')
      + '" data-cp-btn="' + esc(name) + '" data-cp-val="" title="不显式传这个参数，跟模板走">'
      + esc(decl.placeholder || '默认') + '</button>';
    parts.forEach(function (x) {
      var on = cur === String(x.o.value);
      var ic = ratioIcon(x.p.ratio || x.p.main);
      out += '<button type="button" class="cp-opt' + (on ? ' on' : '') + '"'
        + ' data-cp-btn="' + esc(name) + '" data-cp-val="' + esc(String(x.o.value)) + '"'
        + ' title="' + esc(x.o.label) + '">'
        + (ic ? '<i class="cp-ratio" style="width:' + ic[0] + 'px;height:' + ic[1] + 'px"></i>' : '')
        + '<b>' + esc(x.p.main) + '</b>'
        + (x.p.sub ? '<em>' + esc(x.p.sub) + '</em>' : '')
        + '</button>';
    });
    return out + '</div>';
  }

  function cpBoolHtml(name, value) {
    var cur = (value === true || value === 'true') ? 'true'
      : ((value === false || value === 'false') ? 'false' : '');
    return '<div class="cp-grid g3">' + [['', '默认'], ['true', '开'], ['false', '关']]
      .map(function (o) {
        return '<button type="button" class="cp-opt' + (o[0] === cur ? ' on' : '')
          + (o[0] === '' ? ' is-def' : '') + '" data-cp-btn="' + esc(name)
          + '" data-cp-val="' + o[0] + '"><b>' + esc(o[1]) + '</b></button>';
      }).join('') + '</div>';
  }

  function cpNumHtml(name, decl, value) {
    var has = !(value === '' || value === null || value === undefined);
    var fallback = declDefault(decl);
    var min = numOrNull(decl.min);
    var max = numOrNull(decl.max);
    var step = numOrNull(decl.step);
    var attrs = (min !== null ? ' min="' + min + '"' : '') + (max !== null ? ' max="' + max + '"' : '')
      + (step !== null ? ' step="' + step + '"' : '');
    var dice = name === 'seed'
      ? '<button type="button" class="cp-dice" data-cp-rand="1" title="清空 = 每次随机">随机</button>' : '';
    var input = '<input data-cp="' + esc(name) + '" type="number"' + attrs
      + ' value="' + esc(has ? String(value) : '') + '" placeholder="' + esc(cpPlaceholder(name, decl)) + '">';
    /* 有上下界且跨度可控才给滑块：种子那种 -1 ~ 9e15 的滑不动，只留输入框 */
    var sliderable = min !== null && max !== null && max > min && (max - min) <= 5000;
    if (!sliderable) return '<div class="cp-inline">' + input + dice + '</div>';
    var cur = has ? Number(value) : Number(fallback);
    if (!isFinite(cur)) cur = min;
    if (cur < min) cur = min;
    if (cur > max) cur = max;
    var defAt = Number(fallback);
    if (!isFinite(defAt)) defAt = min;
    return '<div class="cp-slide">'
      + '<input type="range" data-cp-range="' + esc(name) + '" data-def="' + defAt + '"' + attrs
      + ' value="' + cur + '" aria-label="' + esc(decl.label || name) + '">'
      + '<span class="cp-numbox">' + input + '</span>'
      + '<button type="button" class="cp-def' + (has ? '' : ' on') + '" data-cp-def="' + esc(name)
      + '" title="回到模板默认（不显式传这个参数）">默认</button>'
      + dice + '</div>';
  }

  function cpTextHtml(name, decl, value) {
    return '<div class="cp-inline"><input data-cp="' + esc(name) + '" type="text" value="'
      + esc(value === null || value === undefined ? '' : String(value))
      + '" placeholder="' + esc(decl.placeholder || cpPlaceholder(name, decl)) + '"></div>';
  }

  function paramFieldHtml(name, decl, node) {
    var type = String(decl.type || 'text').toLowerCase();
    var current = node.customParams && node.customParams[name];
    var value = (current === undefined || current === null) ? '' : current;
    /* 比例与清晰度拆成两组按钮：原来一条 resolution 网格把「16:9」和「1376×768」
       焊在同一个按钮上，同比例换清晰度得翻遍 18 个格子。 */
    if (name === 'resolution' && sizeGroupsOfDecl(decl).length) {
      return sizeFieldHtml(name, decl, node);
    }
    var body;
    if (type === 'select') body = cpEnumHtml(name, decl, value);
    else if (type === 'switch' || type === 'bool') body = cpBoolHtml(name, value);
    else if (type === 'number' || type === 'int' || type === 'float') body = cpNumHtml(name, decl, value);
    else body = cpTextHtml(name, decl, value);
    return '<div class="cp-field" data-field="' + esc(name) + '">'
      + '<label class="cp-label" title="' + esc(decl.hint || '') + '">'
      + esc(decl.label || name) + '</label>' + body + '</div>';
  }

  function declEnumOptions(decl) {
    var raw = decl.options || [];
    return raw.map(function (opt) {
      if (opt && typeof opt === 'object') {
        return { value: opt.value, label: opt.label || opt.value, vars: opt.vars || null };
      }
      return { value: opt, label: String(opt) };
    });
  }

  /* ---------------- 比例 / 清晰度：一条 resolution 拆成两组 ----------------
     后端 `decl.groups` 是权威分组（比例 → 该比例下所有清晰度档）。旧缓存没有
     groups 就按档位自带的 aspect_value 现归一次，两处口径必须一致。 */
  function sizeGroupsOfDecl(decl) {
    if (!decl) return [];
    if (decl.groups && decl.groups.length) return decl.groups;
    var order = [];
    var map = {};
    (decl.options || []).forEach(function (opt) {
      if (!opt || typeof opt !== 'object') return;
      var key = String(opt.aspect_value || '');
      if (!key) return;
      if (!map[key]) {
        map[key] = { value: key, label: String(opt.aspect_label || key), tiers: [] };
        order.push(map[key]);
      }
      map[key].tiers.push({
        value: String(opt.value),
        mp: Number(opt.mp) || 0,
        mp_label: String(opt.mp_label || ''),
        pixels: String(opt.pixels || ''),
        tier: String(opt.tier || ''),
        over_cap: !!opt.over_cap
      });
    });
    return order;
  }

  function sizeGroupOfTier(groups, value) {
    for (var i = 0; i < groups.length; i++) {
      var tiers = groups[i].tiers || [];
      for (var j = 0; j < tiers.length; j++) {
        if (String(tiers[j].value) === String(value)) return groups[i];
      }
    }
    return null;
  }

  function sizeRecommendedTier(group) {
    var tiers = (group && group.tiers) || [];
    for (var i = 0; i < tiers.length; i++) if (tiers[i].standard) return tiers[i];
    return tiers[0] || null;
  }

  /* 清晰度按 1K / 2K / 4K 分组（用户口径），每组一个小标题 + 细分档网格。
     tier 由后端按长边打标；旧缓存没有 tier 时退回原来的单网格，不破坏行为。 */
  var CP_TIER_ORDER = ['1K', '2K', '4K'];
  function sizeTierGridHtml(group, cur) {
    var tiers = (group && group.tiers) || [];
    if (!tiers.length) {
      return '<div class="cp-grid g3"><button type="button" class="cp-opt is-def" disabled>'
        + '<b>先选比例</b></button></div>';
    }
    function btn(tier) {
      /* over_cap：图片档位一律列出，超限的只加角标与说明，不隐藏（2026-11-23 口径）。 */
      var over = tier.over_cap ? ' is-overcap' : '';
      var note = (tier.tier || '') + ' · ' + (tier.mp_label || '') + ' · 实际输出 '
        + (tier.pixels || tier.value)
        + (tier.over_cap ? ' · 超出模型声明档位，更吃显存' : '');
      return '<button type="button" class="cp-opt' + over + (String(tier.value) === String(cur) ? ' on' : '')
        + '" data-cp-btn="resolution" data-cp-val="' + esc(String(tier.value)) + '"'
        + ' title="' + esc(note) + '">'
        + '<b>' + esc(tier.tier || tier.mp_label || tier.value) + '</b>'
        + (tier.pixels ? '<em>' + esc(tier.pixels) + '</em>' : '') + '</button>';
    }
    var labelled = tiers.filter(function (t) { return CP_TIER_ORDER.indexOf(t.tier) >= 0; });
    if (!labelled.length) {
      return '<div class="cp-grid g3">' + tiers.map(btn).join('') + '</div>';
    }
    return '<div class="cp-tier-groups">' + CP_TIER_ORDER.map(function (name) {
      var rows = tiers.filter(function (t) { return t.tier === name; });
      if (!rows.length) return '';
      return '<div class="cp-tier"><span class="cp-tier-name">' + esc(name) + '</span>'
        + '<div class="cp-grid g3">' + rows.map(btn).join('') + '</div></div>';
    }).join('') + '</div>';
  }

  function sizeFieldHtml(name, decl, node) {
    var groups = sizeGroupsOfDecl(decl);
    var cur = String((node.customParams && node.customParams[name]) || '');
    var group = cur ? sizeGroupOfTier(groups, cur) : null;
    var ratioBtns = groups.map(function (item) {
      var ic = ratioIcon(item.value);
      var note = String(item.label || '').replace(item.value, '').trim();
      return '<button type="button" class="cp-opt' + (group && item.value === group.value ? ' on' : '')
        + '" data-cp-aspect="' + esc(item.value) + '" title="' + esc(item.label || item.value) + '">'
        + (ic ? '<i class="cp-ratio" style="width:' + ic[0] + 'px;height:' + ic[1] + 'px"></i>' : '')
        + '<b>' + esc(item.value) + '</b>' + (note ? '<em>' + esc(note) + '</em>' : '')
        + '</button>';
    }).join('');
    return '<div class="cp-field" data-field="' + esc(name) + '">'
      + '<label class="cp-label" title="画面宽高比，决定形状">比例</label>'
      + '<div class="cp-grid g4">'
      + '<button type="button" class="cp-opt is-def' + (group ? '' : ' on')
      + '" data-cp-aspect="" title="不显式传尺寸，跟模板走"><b>跟随模板</b></button>'
      + ratioBtns + '</div></div>'
      + '<div class="cp-field" data-field="' + esc(name) + '-tier">'
      + '<label class="cp-label" title="像素总量，不改变宽高比">清晰度</label>'
      + sizeTierGridHtml(group, cur)
      + '</div>'
      + '<div class="cp-field cp-custom-size" data-field="' + esc(name) + '-custom">'
      + '<label class="cp-label" title="档位之外自己填宽高，原样出图不放大">自定义宽高</label>'
      + '<button type="button" class="cp-custom-toggle' + (/^\d+x\d+$/i.test(cur) ? ' on' : '')
      + '" data-cp-custom-toggle="1">' + '手动输入' + '</button>'
      + '<div class="cp-custom-box"' + (/^\d+x\d+$/i.test(cur) ? '' : ' hidden') + '>'
      + '<input type="number" min="64" max="4096" step="8" data-cp-cw placeholder="宽"'
      + ' value="' + esc(customWOf(cur)) + '">'
      + '<span>×</span>'
      + '<input type="number" min="64" max="4096" step="8" data-cp-ch placeholder="高"'
      + ' value="' + esc(customHOff(cur)) + '">'
      + '<button type="button" class="cp-custom-apply" data-cp-custom-apply>应用</button>'
      + '</div></div>';
  }

  function customWOf(cur) { var m = /^(\d+)x(\d+)$/i.exec(String(cur || '')); return m ? m[1] : ''; }
  function customHOff(cur) { var m = /^(\d+)x(\d+)$/i.exec(String(cur || '')); return m ? m[2] : ''; }

  /* 换比例只重建清晰度那一格，不整块重绘：参数区是可滚动的，整块重建会把
     滚动位置弹回顶部。比例按钮的选中态交给 paintParamsValues。 */
  function refreshTierField(node) {
    var box = document.getElementById('cmmParams');
    if (!box) return;
    var field = box.querySelector('[data-field="resolution-tier"]');
    if (!field) return;
    var cm = customModelOf(node);
    var model = cm ? modelOf(cm.id) : null;
    if (!model) return;
    var groups = sizeGroupsOfDecl(((model.params || {}).resolution) || {});
    var cur = String((node.customParams && node.customParams.resolution) || '');
    field.innerHTML = '<label class="cp-label" title="像素总量，不改变宽高比">清晰度</label>'
      + sizeTierGridHtml(cur ? sizeGroupOfTier(groups, cur) : null, cur);
  }

  /* 选比例 → 落到该比例的推荐档（最接近 1MP）。写入走 applyParam 这条唯一通道，
     清晰度网格随比例变，再单独刷那一格。 */
  function pickAspect(node, aspect) {
    var cm = customModelOf(node);
    var model = cm ? modelOf(cm.id) : null;
    if (!model) return;
    var groups = sizeGroupsOfDecl(((model.params || {}).resolution) || {});
    var value = '';
    if (aspect) {
      var group = null;
      for (var i = 0; i < groups.length; i++) {
        if (String(groups[i].value) === String(aspect)) group = groups[i];
      }
      if (!group) return;
      var pick = sizeRecommendedTier(group);
      if (!pick) return;
      value = String(pick.value);
    }
    applyParam(node, 'resolution', value, false);
    refreshTierField(node);
    paintParamsValues(node);
  }

  /* 面板重绘后把值写回控件（不动焦点中的那个，否则打字会被光标跳走打断） */
  function paintParamsValues(node) {
    var box = document.getElementById('cmmParams');
    if (!box || !node) return;
    var active = document.activeElement;
    var values = node.customParams || {};
    Array.prototype.forEach.call(box.querySelectorAll('[data-cp]'), function (el) {
      if (el === active) return;
      var name = el.dataset.cp;
      var value = values[name];
      var next = (value === undefined || value === null) ? '' : String(value);
      if (el.value !== next) el.value = next;
    });
    /* 滑块：没显式设值就停在模板默认那一格，拖了才写 customParams */
    Array.prototype.forEach.call(box.querySelectorAll('[data-cp-range]'), function (el) {
      if (el === active) return;
      var v = values[el.dataset.cpRange];
      var num = (v === undefined || v === null || v === '') ? Number(el.dataset.def) : Number(v);
      if (isFinite(num) && Number(el.value) !== num) el.value = String(num);
    });
    /* 按钮网格：按值比对选中态；'' 就是「默认」那颗 */
    Array.prototype.forEach.call(box.querySelectorAll('[data-cp-btn]'), function (btn) {
      var v = values[btn.dataset.cpBtn];
      var cur = (v === undefined || v === null) ? '' : String(v);
      btn.classList.toggle('on', String(btn.dataset.cpVal) === cur);
    });
    Array.prototype.forEach.call(box.querySelectorAll('[data-cp-def]'), function (b) {
      var v = values[b.dataset.cpDef];
      b.classList.toggle('on', v === undefined || v === null || v === '');
    });
    /* 比例按钮：按当前 resolution 落在哪个分组点亮（'' = 跟随模板） */
    var cm = customModelOf(node);
    var model = cm ? modelOf(cm.id) : null;
    var groups = sizeGroupsOfDecl(((model && model.params) || {}).resolution || {});
    var group = values.resolution ? sizeGroupOfTier(groups, values.resolution) : null;
    Array.prototype.forEach.call(box.querySelectorAll('[data-cp-aspect]'), function (btn) {
      var key = btn.dataset.cpAspect;
      btn.classList.toggle('on', group ? String(group.value) === String(key) : key === '');
    });
  }

  /* 一条写入通道：网格按钮 / 滑块 / 数字框 / 输入框都走这里，
     免得「点按钮存 number、打字存 string」两种类型混在 customParams 里。 */
  function applyParam(node, name, raw, numeric) {
    if (!name) return;
    node.customParams = node.customParams || {};
    if (raw === '' || raw === null || raw === undefined) {
      delete node.customParams[name];
    } else if (raw === 'true' || raw === 'false') {
      node.customParams[name] = (raw === 'true');
    } else if (numeric) {
      var num = Number(raw);
      if (String(raw).trim() !== '' && isFinite(num)) node.customParams[name] = num;
      else delete node.customParams[name];
    } else {
      node.customParams[name] = raw;
    }
    syncResolution(node, name, raw === undefined || raw === null ? '' : String(raw));
    try {
      if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave();
    } catch (err) { /* 保存失败不影响继续调 */ }
  }

  function onParamInput(ev) {
    var node = currentNode();
    /* 两条通道都收：接入模型走 customModel，选内置/导入模板走 workflow ——
       后者以前在这里被挡掉，参数区看起来能填，值其实一个都没写进去。 */
    if (!node || !modelForNode(node)) return;
    var range = ev.target.closest('[data-cp-range]');
    if (range) {
      applyParam(node, range.dataset.cpRange, range.value, true);
      paintParamsValues(node);   // 旁边的数字框和「默认」标记跟着走
      return;
    }
    var el = ev.target.closest('[data-cp]');
    if (!el) return;
    applyParam(node, el.dataset.cp, el.value, el.type === 'number');
    paintParamsValues(node);
  }

  /* 分辨率 ↔ 画幅 / 清晰度 / 宽高联动：面板里两套控件表示的是同一个尺寸，
     各填各的会互相打架（后端显式参数优先，用户选的那档静默失效）。
     选档位 → 把展开值写进同名字段；手改尺寸 → 分辨率回「按模板默认」。
     DOM 不在这里写：调用方紧接着 paintParamsValues 一次，网格/滑块一起刷。 */
  var SIZE_VARS = ['aspect_ratio', 'megapixels', 'width', 'height'];

  function resolutionVars(model, value) {
    var decl = ((model.params || {}).resolution) || {};
    var opts = (decl.options || []).filter(function (opt) {
      return opt && typeof opt === 'object';
    });
    var hit = opts.filter(function (opt) { return String(opt.value) === String(value); })[0];
    return (hit && hit.vars) || null;
  }

  function syncResolution(node, name, raw) {
    var cm = customModelOf(node);
    var model = cm ? modelOf(cm.id) : null;
    if (!model) return;
    if (name === 'resolution') {
      var vars = raw ? resolutionVars(model, raw) : null;
      if (!vars) return;
      Object.keys(vars).forEach(function (key) {
        var value = vars[key];
        node.customParams[key] = typeof value === 'number' ? value : String(value);
      });
      return;
    }
    if (raw !== '' && SIZE_VARS.indexOf(name) >= 0 && node.customParams.resolution) {
      delete node.customParams.resolution;
    }
  }

  function onParamClick(ev) {
    var node = currentNode();
    if (!node || !modelForNode(node)) return;
    if (ev.target.closest('[data-cp-reset]')) {
      node.customParams = {};
      state.renderedFor = '';
      renderParamsBlock();
      try { if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave(); } catch (err) { }
      return;
    }
    /* 自定义宽高：展开输入框 / 应用写 resolution=WxH，走和档位同一条展开链路 */
    var cToggle = ev.target.closest('[data-cp-custom-toggle]');
    if (cToggle) {
      var cBox = cToggle.closest('.cp-custom-size').querySelector('.cp-custom-box');
      if (cBox) cBox.hidden = !cBox.hidden;
      return;
    }
    if (ev.target.closest('[data-cp-custom-apply]')) {
      var box = ev.target.closest('.cp-custom-box');
      var w = Number(box.querySelector('[data-cp-cw]').value);
      var h = Number(box.querySelector('[data-cp-ch]').value);
      if (!(w >= 64 && w <= 4096 && h >= 64 && h <= 4096)) {
        if (window.__h3 && window.__h3.toast) window.__h3.toast('宽高需在 64–4096 之间');
        return;
      }
      applyParam(node, 'resolution', w + 'x' + h, false);
      state.renderedFor = '';
      renderParamsBlock();
      try { if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave(); } catch (err) { }
      return;
    }
    var def = ev.target.closest('[data-cp-def]');
    if (def) {
      ev.preventDefault();
      applyParam(node, def.dataset.cpDef, '', true);
      paintParamsValues(node);
      return;
    }
    /* 比例按钮：选完要重绘（清晰度网格随比例变），不走 applyParam 的原地刷新 */
    var aspectBtn = ev.target.closest('[data-cp-aspect]');
    if (aspectBtn) {
      ev.preventDefault();
      pickAspect(node, aspectBtn.dataset.cpAspect);
      return;
    }
    var btn = ev.target.closest('[data-cp-btn]');
    if (btn) {
      ev.preventDefault();
      applyParam(node, btn.dataset.cpBtn, btn.dataset.cpVal, false);
      paintParamsValues(node);
      return;
    }
    var dice = ev.target.closest('[data-cp-rand]');
    if (dice) {
      var field = dice.closest('.cp-field');
      var input = field && field.querySelector('[data-cp]');
      if (input) {
        input.value = '';
        applyParam(node, input.dataset.cp, '', true);
        paintParamsValues(node);
      }
    }
  }

  /* ------------------------- 请求改写 ------------------------- */

  function slotBuckets(key) {
    if (key.indexOf('ref_images.ref_image_') === 0) return ['images', 'ref_image_', Number(key.slice(21))];
    if (key.indexOf('ref_videos.ref_video_') === 0) return ['videos', 'ref_video_', Number(key.slice(21))];
    if (key.indexOf('ref_audios.ref_audio_') === 0) return ['audios', 'ref_audio_', Number(key.slice(21))];
    return null;
  }

  function fileNameOf(params, link) {
    var src = params[String(link[0])];
    if (!src || !src.inputs) return null;
    return src.inputs.image || src.inputs.file || src.inputs.audio || null;
  }

  /* 画布某个参数值的来源：只有模型声明了同名参数才会被取走 */
  var SOURCES = {
    seed: function (kind, p) {
      if (kind === 'video') return p['129'] && p['129'].noise_seed;
      if (kind === 'audio') return p['7'] && p['7'].seed;
      var slots = [p['4'], p['13'], p['5'], p['268'], p['202']];
      for (var i = 0; i < slots.length; i++) {
        if (slots[i] && slots[i].seed !== undefined) return slots[i].seed;
      }
      return undefined;
    },
    steps: function (kind, p) {
      if (kind === 'audio') return p['7'] && p['7'].steps;
      var slots = [p['4'], p['13'], p['5'], p['202']];
      for (var i = 0; i < slots.length; i++) {
        if (slots[i] && slots[i].steps !== undefined) return slots[i].steps;
      }
      return undefined;
    },
    guidance_strength: function (kind, p) {
      return kind === 'audio' ? (p['7'] && p['7'].guidance_strength) : undefined;
    },
    duration_seconds: function (kind, p) {
      return kind === 'video' ? (p['132'] && p['132'].value) : undefined;
    },
    aspect_ratio: function (kind, p) {
      return kind === 'video' && p['115'] ? p['115'].aspect_ratio : undefined;
    },
    megapixels: function (kind, p) {
      return kind === 'video' && p['115'] ? p['115'].megapixels : undefined;
    },
    width: function (kind, p) {
      if (kind !== 'image') return undefined;
      return (p['3'] && p['3'].width) || (p['261'] && p['261'].width);
    },
    height: function (kind, p) {
      if (kind !== 'image') return undefined;
      return (p['3'] && p['3'].height) || (p['261'] && p['261'].height);
    },
    batch_size: function (kind, p) {
      return kind === 'image' && p['3'] ? p['3'].batch_size : undefined;
    }
  };

  function promptOfBody(kind, body) {
    var p = body.params || {};
    /* compose 的 filled 是「用户填的值服务端真写进去了」的回执：提示词到底落在
       6.text 还是 500.value，由工具声明决定。只按节点号猜会整批落空——MOSS 的
       提示词在 6.text，不在下面这张名单里，于是「一个时尚美女」带着空 prompt
       提交，模型吃模板默认的老汉长句（2026-11-22 实测）。 */
    var filled = body.filled || {};
    if (typeof filled.prompt === 'string' && filled.prompt) return filled.prompt;
    if (kind === 'video') return String(body.prompt || '');
    if (kind === 'audio') return String((p['6'] && p['6'].prompt) || body.prompt || '');
    return String((p['1'] && p['1'].text) || (p['264'] && p['264'].text) ||
      (p['10'] && p['10'].prompt) || (p['4'] && p['4'].prompt) || body.prompt || '');
  }

  function wantsParam(model, name) {
    return !!(model.params && Object.prototype.hasOwnProperty.call(model.params, name));
  }

  /* 标准变量表达不了的参数在设计器里会落成 c_ 前缀（c_guidance_strength 这种）。
     画布侧的值还是按语义名取，这里把两边对上。 */
  var SOURCE_ALIASES = {
    guidance_strength: ['c_guidance_strength'],
    steps: ['c_steps'],
    seed: ['c_seed'],
    cfg: ['c_cfg'],
    denoise: ['c_denoise'],
    batch_size: ['c_batch_size'],
    duration_seconds: ['c_duration_seconds']
  };

  function declaredNameFor(model, source) {
    if (wantsParam(model, source)) return source;
    var aliases = SOURCE_ALIASES[source] || [];
    for (var i = 0; i < aliases.length; i++) {
      if (wantsParam(model, aliases[i])) return aliases[i];
    }
    return '';
  }

  var SOURCE_LABEL_CN = {
    seed: '种子', steps: '步数', duration_seconds: '时长', aspect_ratio: '画幅',
    megapixels: '清晰度', width: '宽', height: '高', batch_size: '批量',
    guidance_strength: '贴合度'
  };

  /* 参数区顶部的一句话：让用户看到「画布会给什么、这个模型吃不吃」。
     这也解释了为什么换一个工作流，面板里的字段会整体变一遍——参数是按模型
     契约渲染的，不是画布写死的。 */
  function mapSummary(kind, model) {
    var taken = [];
    Object.keys(SOURCES).forEach(function (source) {
      if (declaredNameFor(model, source)) taken.push(SOURCE_LABEL_CN[source] || source);
    });
    if (!taken.length) {
      return '这个模型没有声明画布的常用参数，将完全按模板默认跑';
    }
    return '画布自动带入：' + taken.join('、') + '；模型没声明的参数不会提交';
  }

  /* 标准变量 = 通用参数；其余（c_* 之类）是模型自己开放的自定义参数。
     参数区按这个分两段排，用户先看到熟悉的尺寸/种子，再看模型特有的东西。 */
  var STANDARD_PARAMS = ['resolution', 'aspect_ratio', 'megapixels', 'width', 'height',
    'seed', 'steps', 'cfg', 'duration_seconds', 'total_frames', 'guidance_strength',
    'batch_size', 'negative_prompt', 'fps'];

  function isStandardParam(name) {
    return STANDARD_PARAMS.indexOf(name) >= 0;
  }

  /* 素材槽不在 params 里（params 只装可调参数），要看契约声明的 slots。
     两处都认：契约槽名优先，标准变量形式的素材参数也接受。 */
  function hasSlot(model, name) {
    var inputs = (model && model.inputs) || {};
    var buckets = ['images', 'videos', 'audios'];
    for (var i = 0; i < buckets.length; i++) {
      var slots = (inputs[buckets[i]] || {}).slots || [];
      if (slots.indexOf(name) >= 0) return true;
    }
    return wantsParam(model, name);
  }

  function collectCommon(kind, model, bodyParams, out) {
    Object.keys(SOURCES).forEach(function (source) {
      var name = declaredNameFor(model, source);
      if (!name) return;
      var value = SOURCES[source](kind, bodyParams);
      if (value !== undefined && value !== null && value !== '') out[name] = value;
    });
    /* 图片节点只有宽高，模型若用 resolution 表达尺寸：能在选项里对上才传。
       宽高要从画布请求体里直接取：多数生图模型（img/*）只声明 resolution，
       不声明 width/height，此时 out.width 根本不存在，尺寸会被静默丢掉、只能吃
       模板的 1024×1024——画布上选的 9:16 竖版就跑不出来。 */
    if (kind === 'image' && wantsParam(model, 'resolution') && !out.resolution) {
      var w = out.width, h = out.height;
      if (!w || !h) {
        var latent = bodyParams['3'] || bodyParams['261'] || {};
        w = w || latent.width;
        h = h || latent.height;
      }
      if (w && h) {
        var decl = model.params.resolution || {};
        var hit = declEnumOptions(decl).filter(function (opt) {
          return String(opt.value).toLowerCase() === (w + 'x' + h);
        })[0];
        if (hit) out.resolution = hit.value;
      }
    }
    /* 画布没给宽高却给了 resolution 的情况（H3 之外的视频模型），原样透传 */
    return out;
  }

  /* 顺着补丁链取一个素材节点真正的文件名：
     LoadImage.image / LoadAudio.audio / LoadVideo.file 是字符串；
     参考视频走 GetVideoComponents（video → [LoadVideo, 0]），要递归一层。 */
  function mediaNameAt(params, id, depth) {
    var node = params[String(id)];
    if (!node || !node.inputs || (depth || 0) > 3) return null;
    var ins = node.inputs;
    var direct = ins.image || ins.file || ins.audio;
    if (typeof direct === 'string' && direct) return direct;
    if (ins.video && ins.video.length) return mediaNameAt(params, ins.video[0], (depth || 0) + 1);
    return null;
  }

  /* 窄接口的 refs：h3 / runninghub 这类 provider 的目录**不带 slots**，
     后端只认 `refs`，收到空 refs 就沿用模板自带示例图（历史事故：小猫跳舞跑成
     大圣，就是因为这里只发了 vars）。槽位号 ref_image_N 就是 <Picture N+1> 顺序，
     顺序必须保留，不能排序去重。 */
  function collectRefsPayload(kind, bodyParams) {
    var p = bodyParams || {};
    var slot = p['136'] || {};
    var out = { images: [], videos: [], audios: [] };
    var i, link, name;
    if (kind === 'video') {
      for (i = 0; i < 9; i++) {
        link = slot['ref_images.ref_image_' + i];
        name = link && link.length ? mediaNameAt(p, link[0]) : null;
        if (name) out.images.push(name);
      }
      for (i = 0; i < 3; i++) {
        link = slot['ref_videos.ref_video_' + i];
        name = link && link.length ? mediaNameAt(p, link[0]) : null;
        if (name) out.videos.push(name);
      }
      for (i = 0; i < 3; i++) {
        link = slot['ref_audios.ref_audio_' + i];
        name = link && link.length ? mediaNameAt(p, link[0]) : null;
        if (name) out.audios.push(name);
      }
      if (slot.drive_audio && slot.drive_audio.length) {
        name = mediaNameAt(p, slot.drive_audio[0]);
        if (name) out.drive_audio = name;
      }
      var context = slot['context_video'] || slot.context_video;
      if (context && context.length) {
        name = mediaNameAt(p, context[0]);
        if (name) out.context_video = name;
      }
      return out;
    }
    if (kind === 'audio') {
      var audio = p['1'] && p['1'].audio;
      if (typeof audio === 'string' && audio) out.drive_audio = audio;
      return out;
    }
    /* 图片：krea2-edit 底图在 '1'.image，有些模板在 '261' */
    var image = (p['1'] && p['1'].image) || (p['261'] && p['261'].image);
    if (typeof image === 'string' && image) out.images.push(image);
    return out;
  }

  /* 模型能吃几张图：契约声明了 slots 就按槽位数，只给 max 的退回 max。
     多图编辑（Qwen2.1 Turbo｜多图编辑 = input_image + ref_image_2/3）就是靠这个
     认出「这里该送 3 张」，而不是按单图编辑那样只送底图。 */
  function imageSlotCount(model) {
    var decl = ((model && model.inputs) || {}).images || {};
    var slots = decl.slots;
    if (Object.prototype.toString.call(slots) === '[object Array]' && slots.length) {
      return slots.length;
    }
    var max = Number(decl.max);
    return isFinite(max) && max > 0 ? max : 1;
  }

  /* 上游图片，顺序 = 提示词里的 P1..Pn。
     画布 buildImageBody 只解一张底图（values.source → '1'.image），三张连线也只有
     第一张进 params；这里按上游同一条 upstreamRefList 取全，顺序天然一致，
     所以提示词里的 <image1>/<image2>/<image3> 一定指用户看到的那三张。 */
  function upstreamPictures(node, limit) {
    var h3 = window.__h3;
    if (!node || !h3 || typeof h3.promptRefUrls !== 'function') return [];
    try {
      var urls = h3.promptRefUrls(node, 'picture') || [];
      return urls.filter(Boolean).slice(0, limit || 9);
    } catch (err) {
      return [];
    }
  }

  /* 按模型契约的素材上限检查 refs，超限返回中文描述，否则返回空串。
     只比较契约里显式声明了 max 的桶；没声明的桶不拦（老模板/无契约时不误伤）。
     与后端 gen_api._assign_refs 的口径一致：上限 = 契约槽位数，超出即拒。 */
  var REF_BUCKET_LABEL = { images: '参考图', videos: '参考视频', audios: '参考音频' };
  function refLimitOver(model, refs) {
    var inputs = (model && model.inputs) || {};
    for (var i = 0; i < ['images', 'videos', 'audios'].length; i++) {
      var bucket = ['images', 'videos', 'audios'][i];
      var decl = inputs[bucket];
      var max = decl && Number(decl.max);
      if (!isFinite(max) || max <= 0) continue;
      var list = (refs && refs[bucket]) || [];
      if (list.length > max) {
        return REF_BUCKET_LABEL[bucket] + '最多 ' + max + ' 张，当前 ' + list.length + ' 张';
      }
    }
    return '';
  }

  function collectRefs(kind, model, bodyParams, vars) {
    var p = bodyParams;
    if (kind === 'video') {
      Object.keys(p['136'] || {}).forEach(function (key) {
        var link = p['136'][key];
        if (!link || !link.length) return;
        if (key === 'drive_audio') {
          var name = fileNameOf(p, link);
          if (name && hasSlot(model, 'drive_audio')) vars.drive_audio = name;
          return;
        }
        var bucket = slotBuckets(key);
        if (!bucket) return;
        var varName = bucket[1] + (bucket[2] + 1);
        if (!hasSlot(model, varName)) return;
        var fileName = fileNameOf(p, link);
        if (fileName) vars[varName] = fileName;
      });
      return;
    }
    if (kind === 'audio') {
      var audio = p['1'] && p['1'].audio;
      if (audio && hasSlot(model, 'source_audio')) vars.source_audio = audio;
      if (audio && hasSlot(model, 'drive_audio')) vars.drive_audio = audio;
      return;
    }
    /* 图片编辑：底图在 '1'.image（krea2-edit / qwen21-edit 都是这个位置） */
    var image = (p['1'] && p['1'].image) || (p['261'] && p['261'].image);
    if (!image) return;
    if (hasSlot(model, 'input_image')) vars.input_image = image;
    else if (hasSlot(model, 'source_image')) vars.source_image = image;
  }

  function rewrite(input, init) {
    if (state.off) return null;
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    if (!url || url.indexOf(LEGACY) < 0) return null;
    var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    if (method !== 'POST') return null;
    var raw = init && init.body;
    if (typeof raw !== 'string') return null;
    var body;
    try { body = JSON.parse(raw); } catch (err) { return null; }
    if (!body || typeof body !== 'object') return null;

    var nodeId = ((body.snapshot || {}).node_id) || '';
    var node = nodeId ? nodeById(nodeId) : null;
    var cm = customModelOf(node);
    if (!cm) return null;
    var model = modelOf(cm.id);
    if (!model) return null;
    var kind = kindOf(node);
    if (!kind) return null;
    /* 模型产物类型与节点不符时绝不改写：图片产物写不进视频节点，跑完也是白跑 */
    var outKind = model.output_kind || model.mode || 'image';
    if (cm.kind && cm.kind !== kind) return null;
    if (outKind !== kind) return null;

    var bodyParams = body.params || {};
    /* 接入的模型**就是画布这次用的工具**时，body.params 已经是服务端按工具声明
       组装好的节点补丁（8.width / 6.text / 9.seed …），最忠实的就是原样带上。
       再翻译一遍反而会丢：compose 回执里尺寸是 aspect_ratio + megapixels 两个
       语义名（宽高在服务端已展开落进 8.width/8.height），而 MOSS 的目录条目只
       声明 width/height —— 按名字过滤时两边对不上，16:9 2K 就退回模板默认
       1024×1024（2026-11-22 实测）。 */
    var sameTool = !!(body.type && cm.id && String(body.type) === String(cm.id));
    var params = sameTool ? JSON.parse(JSON.stringify(bodyParams)) : collectCommon(kind, model, bodyParams, {});
    /* 补漏：collectCommon 是按节点号猜的（p['3'].width 这类），换一套模板就猜空。
       compose 回执 filled 里是语义名 → 实际写入值，只补「模型声明了但没猜到」的键，
       已猜到的保持原值，老报文（没有 filled）行为完全不变。 */
    var filled = (body.filled && typeof body.filled === 'object') ? body.filled : {};
    if (!sameTool) {
      Object.keys(filled).forEach(function (name) {
        if (name === 'prompt' || name === 'source') return;
        if (!wantsParam(model, name)) return;
        if (params[name] !== undefined) return;
        var value = filled[name];
        if (value === null || value === undefined || value === '') return;
        params[name] = value;
      });
    }
    var custom = node.customParams || {};
    Object.keys(custom).forEach(function (name) {
      if (name === 'prompt') return;
      if (!wantsParam(model, name)) return;   // 模型没声明过的一律不传，避免 400
      params[name] = custom[name];
    });
    var vars = {};
    collectRefs(kind, model, bodyParams, vars);
    /* refs 与 vars 同时带上：契约有素材槽的（comfy-local）走 vars，槽位不进契约的
       （h3 / runninghub）只能走 refs；后端 _assign_refs 遇到同名 slot 会跳过，
       两条通道并存不会把同一条素材喂两遍。 */
    var refs = collectRefsPayload(kind, bodyParams);
    /* 图片素材：契约声明了哪些槽，就按 `inputs.images.slots` 一条对一条地送。
       不补这一步的话，三张连线只有第一张进 params（画布 buildImageBody 只解
       一张底图），后端只能拿同一张图填 input_image + ref_image_2，第三个槽
       留着模板自带的示例图 —— 用户看到的是「三张图连好了，出来却是陌生人」。

       **必须显式带 slot 名，而且一张也要带**：后端的槽位顺序现在是契约声明顺序
       （input_image 在前），但画布这条 params 通道解出来的 refs 没有槽名，
       只连一张时会被塞进「第一个空槽」而不是主图位。带上槽名，P1..Pn 与
       `<image1>`..`<imageN>` 才是同一套编号。 */
    if (kind === 'image') {
      var ups = upstreamPictures(node, imageSlotCount(model));
      var names = (((model.inputs || {}).images || {}).slots) || [];
      if (ups.length && names.length) {
        refs.images = ups.map(function (url, i) {
          return names[i] ? { slot: String(names[i]), url: url } : url;
        });
      }
    }
    /* 画布已经把「上传后的 ComfyUI 文件名」直接塞进 body.refs（h3-canvas.js 的
       runVideo 只对接了自定义模型的节点这么做）。这比从 params 的 136 槽反推更
       可靠：画布模板的 136 是 AudioConditioning，只有 ref_images / drive_audio，
       没有 ref_audios 槽 —— 光反推只能拿到参考图，驱动音频会整个丢掉，口型就
       对着模板自带示例音频跑了。两份都有时以 body.refs 为准（它就是本次上传结果）。 */
    var bodyRefs = body.refs;
    if (bodyRefs && typeof bodyRefs === 'object') {
      ['images', 'videos', 'audios'].forEach(function (bucket) {
        var list = bodyRefs[bucket];
        if (Object.prototype.toString.call(list) === '[object Array]' && list.length) {
          refs[bucket] = list.slice();
        }
      });
      if (bodyRefs.drive_audio) refs.drive_audio = bodyRefs.drive_audio;
      if (bodyRefs.context_video) refs.context_video = bodyRefs.context_video;
    }
    var refCount = refs.images.length + refs.videos.length + refs.audios.length
      + (refs.drive_audio ? 1 : 0) + (refs.context_video ? 1 : 0);

    var payload = {
      model_id: cm.id,
      prompt: promptOfBody(kind, body),
      params: params,
      snapshot: body.snapshot || {},
      client_id: body.client_id || '',
      /* 节点上选的执行渠道跟着请求走：窄接口本来就认 channel_id（只作用于本次，
         不落盘）。不带就等于把画布上刚选的那台机器丢了，又落回应用默认。 */
      channel_id: body.channel_id || ''
    };
    if (Object.keys(vars).length) payload.vars = vars;
    /* 提交前按「模型契约声明的素材上限」拦截，别让用户挂满素材、跑一次才在后端
       收到「images 最多 3 条，收到 7 条」那种英文/后端报文。原生 H3 节点的
       MAX_REF_IMAGE 校验（h3-canvas.js:overRefLimit）只管内置引擎那条路；自定义
       模型节点走本文件改写的 /api/gen/tasks，之前没有任何前置校验。
       上限以 model.inputs[bucket].max 为准——契约是唯一事实，前端不另存一份。 */
    var over = refLimitOver(model, refs);
    if (over) {
      note('「' + (model.label || cm.id) + '」' + over + '，请减少引用后再生成', true);
      return { blocked: true, message: over };
    }
    if (refCount) {
      if (!refs.images.length) delete refs.images;
      if (!refs.videos.length) delete refs.videos;
      if (!refs.audios.length) delete refs.audios;
      payload.refs = refs;
    }
    state.lastRewrite = { model: cm.id, kind: kind, payload: payload,
                          nodeId: nodeId, channel: channelOf(model).key,
                          label: model.label || cm.id };
    console.info('[canvas-model-menu] ' + nodeId + ' → ' + cm.id + '（' + kind + '：' +
      Object.keys(params).length + ' 参数，' + refCount + ' 素材）');
    return { url: NARROW, body: JSON.stringify(payload) };
  }

  /* ------------------------- 渠道不可用的降级 -------------------------
     本地模板永远在：外部渠道挂了（网络不通 / Key 失效 / 对方 5xx）时，用户要的是
     「这一镜先跑出来」，不是一句英文错误。这里做两件事：
       - 提交阶段就失败 → 问一句，同意就切回本机模板、原样重发（请求还没落地，
         重跑是安全的）；
       - 生成中途失败 → 只把节点切回本机模板并说清楚，重跑由用户点（那条任务
         在对方那边可能已经计费，不该替他再跑一次）。 */

  function isRemoteChannel(key) {
    return key === 'external' || key === 'cloud' || key === 'plugin';
  }

  function switchToBuiltin(nodeId) {
    var node = nodeById(nodeId);
    if (!node) return;
    delete node.customModel;
    delete node.customParams;
    state.renderedFor = '';
    try { renderParamsBlock(); } catch (err) { }
    try { paintPill(); } catch (err) { }
    try {
      if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave();
    } catch (err) { /* 落盘失败不影响已切回来的选择 */ }
  }

  function note(text, isErr) {
    try {
      if (window.__h3 && window.__h3.toast) window.__h3.toast(text, !!isErr);
    } catch (err) { /* 没有画布 toast 时静默：弹窗已经说过一遍 */ }
  }

  function askDialog(opts) {
    var dlg = window.__dlg;
    if (dlg && typeof dlg.confirm === 'function') return dlg.confirm(opts);
    // 极端情况下（画布对话框没加载）退回原生确认，不能因为美化组件缺失就不问了
    return Promise.resolve(window.confirm ? window.confirm(opts.title + '\n\n' + opts.message) : false);
  }

  function rememberTask(res, ctx) {
    if (!res || !res.clone) return;
    try {
      res.clone().json().then(function (body) {
        var id = String((body && (body.task_id || body.id)) || '');
        if (!id) return;
        state.taskOf[id] = { nodeId: ctx.nodeId, modelId: ctx.model, channel: ctx.channel,
                             label: ctx.label };
        var keys = Object.keys(state.taskOf);
        if (keys.length > 40) keys.slice(0, keys.length - 40).forEach(function (key) {
          delete state.taskOf[key];
        });
      }).catch(function () { /* 响应不是 JSON 就不记，降级只是少一条线索 */ });
    } catch (err) { /* 已被消费的响应无法 clone：忽略 */ }
  }

  /* 提交就 4xx/5xx：多半是渠道挂了或 Key/余额有问题，这时切本机重跑是安全的 */
  function downgradeSubmit(ctx, res, self, args) {
    if (!isRemoteChannel(ctx.channel)) return res;
    var detail = 'HTTP ' + res.status;
    var read = (res.clone ? res.clone().json() : Promise.reject(new Error('no-clone')))
      .then(function (body) {
        var text = (body && (body.detail || body.error)) || '';
        if (text) detail = String(text).slice(0, 300);
      })
      .catch(function () { /* 非 JSON 错误体：保留 HTTP 状态码 */ });
    return read.then(function () {
      var msg = '「' + ctx.label + '」这条外部渠道没跑通：\n' + detail + '\n\n' +
        '要不要改用本机模板（画布原本的工作流）重新执行？\n' +
        '本机模板的画面风格与外部模型不同，但一定能跑。';
      return askDialog({ title: '外部渠道不可用', message: msg,
                         okText: '改用本机执行', cancelText: '先不跑' });
    }).then(function (go) {
      if (!go) return res;
      switchToBuiltin(ctx.nodeId);
      note('外部渠道不可用，已切回本机模板重跑', true);
      // 原样重发：模型绑定已清掉，这次不会再被改写成窄接口请求
      return original.apply(self, args);
    });
  }

  /* 轮询期间失败：只提示并切回本机模板，是否重跑交给用户 */
  function offerSwitch(info, detail) {
    var msg = '「' + (info.label || info.modelId) + '」生成失败：\n' +
      (detail || '对方没有返回失败原因') + '\n\n' +
      '已切回本机模板（画布原本的工作流），点「生成」即可在本机重跑。';
    askDialog({ title: '外部渠道生成失败', message: msg,
                okText: '切回本机模板', cancelText: '保留原选择' })
      .then(function (ok) { if (ok) switchToBuiltin(info.nodeId); });
  }

  function watchPoll(url, promise) {
    var tail = String(url).split(LEGACY + '/')[1] || '';
    var taskId = decodeURIComponent(tail.split('?')[0]);
    if (!taskId || !state.taskOf[taskId]) return;
    promise.then(function (res) {
      var info = state.taskOf[taskId];
      if (!info || !res || !res.ok || !res.clone) return;
      try {
        res.clone().json().then(function (body) {
          var status = String((body && body.status) || '');
          if (status === 'succeeded' || status === 'cancelled') {
            delete state.taskOf[taskId];
            return;
          }
          if (status !== 'failed') return;
          delete state.taskOf[taskId];
          if (!isRemoteChannel(info.channel)) return;
          offerSwitch(info, String((body && body.error) || ''));
        }).catch(function () { /* 查询响应解析不了：等下一轮 */ });
      } catch (err) { /* 同上 */ }
    }).catch(function () { /* 网络抖动：轮询本身会重试 */ });
  }

  /* ------------------------- 启动 ------------------------- */

  var COMPOSE = '/api/canvas/resources/compose';

  /* 画布模板的自定义参数：runVideo / buildImageBody 只递提示词、尺寸、种子，
     模板自己开放的 c_lora_strength / steps / upscale_enabled 没有插槽位置。
     这里在组装请求前把它们并进 values —— 只并模板 request 落了点的键，
     服务端还会按同一份声明再过滤一次，A 模板的残留参数进不了 B 模板。 */
  function injectTemplateParams(input, init) {
    if (!init || !init.body) return init;
    var url = typeof input === 'string' ? input : (input && input.url) || '';
    if (String(url).indexOf(COMPOSE) !== 0) return init;
    var body;
    try { body = JSON.parse(String(init.body)); } catch (err) { return init; }
    var node = body && body.node;
    var values = body && body.values;
    if (!node || !values || typeof values !== 'object') return init;
    var extra = node.customParams;
    if (!extra || typeof extra !== 'object') return init;
    var model = modelForNode(node);
    var writes = (model && model.writes) || null;
    var merged = null;
    Object.keys(extra).forEach(function (name) {
      var value = extra[name];
      if (value === '' || value === null || value === undefined) return;
      var key = VAR_TO_VALUE[name] || name;
      /* 目录没加载到时不拦：服务端按 request 过滤，不认识的值本来就不会写进图 */
      if (writes && writes.length && writes.indexOf(key) < 0) return;
      merged = merged || {};
      merged[key] = value;
    });
    if (!merged) return init;
    body.values = Object.assign({}, values, merged);
    return Object.assign({}, init, { body: JSON.stringify(body) });
  }

  var original = window.fetch;
  if (typeof original === 'function') {
    window.fetch = function patchedFetch(input, init) {
      init = injectTemplateParams(input, init);
      var rw = rewrite(input, init);
      if (rw && rw.blocked) {
        /* 提交前校验没过：不发任何后端请求。返回一个 ok:false 的 Response，
           上游 res.json() 拿得到中文原因，且不该触发渠道降级（那是网络故障用的）。 */
        return Promise.resolve(new Response(
          JSON.stringify({ detail: rw.message || '素材数量超过模型上限' }),
          { status: 400, headers: { 'Content-Type': 'application/json' } }));
      }
      if (!rw) {
        var url = typeof input === 'string' ? input : (input && input.url) || '';
        if (String(url).indexOf(LEGACY + '/') === 0) {
          /* 用改过的 init：compose 注入就是走的这条路，回退 arguments 会把它丢掉 */
          var pending = original.call(this, input, init);
          watchPoll(String(url), pending);
          return pending;
        }
        return original.call(this, input, init);
      }
      var ctx = state.lastRewrite || {};
      var self = this;
      var args = arguments;
      return original.call(this, rw.url, Object.assign({}, init, { body: rw.body }))
        .then(function (res) {
          if (res && res.ok) { rememberTask(res, ctx); return res; }
          return downgradeSubmit(ctx, res, self, args);
        });
    };
  }

  function injectCss() {
    if (document.getElementById('cmmCss')) return;
    var link = document.createElement('link');
    link.id = 'cmmCss';
    link.rel = 'stylesheet';
    link.href = '/static/css/canvas-model-menu.css?v=' + (window.__ASSET_V__ || '');
    document.head.appendChild(link);
  }

  /* 右侧 AI 助手栏 380px 挂在 body 上（z-index 111），而 #panel 在 fixed 的
     #h3app 里自成堆叠上下文：面板 z-index 再高也盖不住助手栏。上游 placePanel
     只按 innerWidth 夹 left，靠右的节点（实测图片节点 left=888、宽 640，助手栏
     left=1300）会把右缘 228px 压进助手栏下面，种子「随机」等按钮看得见点不到。
     这里不动上游定位/拖拽，只做水平避让：面板可见时把 left 夹到助手栏左侧。 */
  var panelClampObserver = null;
  function keepPanelClear() {
    var panel = document.getElementById('panel');
    if (!panel || panel.hidden) return;
    var dock = document.getElementById('agentDock');
    if (!dock || dock.hidden || dock.hasAttribute('hidden')) return;
    var dockLeft = dock.getBoundingClientRect().left;
    if (!dockLeft || dockLeft <= 0) return;
    var left = parseFloat(panel.style.left);
    if (!isFinite(left)) return;
    var maxLeft = Math.max(8, dockLeft - panel.getBoundingClientRect().width - 16);
    if (left <= maxLeft) return;
    panel.style.left = maxLeft + 'px';
  }

  function watchPanel() {
    var panel = document.getElementById('panel');
    if (!panel || panelClampObserver || typeof MutationObserver !== 'function') return;
    panelClampObserver = new MutationObserver(function () {
      if (panel.__cmmClampBusy) return;
      panel.__cmmClampBusy = true;
      try { keepPanelClear(); } finally { panel.__cmmClampBusy = false; }
    });
    panelClampObserver.observe(panel, { attributes: true, attributeFilter: ['style', 'hidden'] });
  }

  function tick() {
    ensurePill();
    /* dock 不再单独插「接入模型」「参数」按钮：模型选择与参数都在参数 pill 上
       （内置模板与已接入模型同一个菜单），避免同一件事有两个入口。 */
    hideBuiltinModelPicker();
    paintPill();
    renderParamsBlock();
    watchPanel();
    keepPanelClear();
  }

  /* 完整面板里上游还有一个内置模型/工作流下拉（#modelPill）：它和「模型」胶囊
     并列，会让人以为模型有两处可选。统一菜单已经包含内置模板，把它藏起来。
     上游每次重绘都会重建这个按钮，所以放在 tick 里兜底。 */
  function hideBuiltinModelPicker() {
    var el = document.getElementById('modelPill');
    if (el && !el.hidden) el.hidden = true;
  }

  function boot() {
    injectCss();
    state.fav = loadFav();
    tick();
    /* 目录先预拉一次：打开菜单就不用等；失败也不吵，开菜单时会再试 */
    loadModels().catch(function () { });
    /* 面板由上游重绘：胶囊会一起被摘，参数区也可能换节点，用轻量定时器保证跟手 */
    setInterval(tick, 700);
    /* 目录懒加载：每 5 分钟过期一次 */
    setInterval(function () { state.models = []; }, 5 * 60 * 1000);
    /* 画布那边的 boot 可能比本脚本（defer）先恢复：它拿不到 __cmmLand 时
       会把深链挂到 __pendingLand，这里接手跑一次，谁先就绪都不丢落点 */
    if (window.__pendingLand) {
      var pendingId = window.__pendingLand;
      window.__pendingLand = '';
      try { landGuidance(String(pendingId)); } catch (err) { }
    }
  }

  /* 参数条渲染虚拟尺寸要的全套：当前落在「哪个比例 / 哪档清晰度」+ 可选项。
     值一律从 customParams 读（提交链路只认它），没显式设过就回落到契约默认值，
     所以「没动过」和「动过但等于默认」在参数条上看不出差别 —— 这里只做显示，
     不替用户把默认值写进节点，否则「恢复默认」就没法区分了。 */
  function virtualSizeInfo(node, model) {
    var vs = virtualSizeOf(model);
    if (!vs) return null;
    var params = model.params || {};
    var custom = (node && node.customParams) || {};
    var decl = vs.decl;
    var cur = String(custom.resolution || decl.default || '');
    var group = cur ? sizeGroupOfTier(vs.groups, cur) : null;
    var tier = null;
    if (group) {
      (group.tiers || []).forEach(function (row) {
        if (String(row.value) === cur) tier = row;
      });
    }
    if (!tier) {
      /* 没显式值：契约默认值多半是第一组的推荐档，摆出来让用户知道「现在会出什么」 */
      group = group || vs.groups[0];
      tier = (group && (sizeRecommendedTier(group) || (group.tiers || [])[0])) || null;
    }
    function optionsOf(name) {
      var d = params[name];
      if (!d) return [];
      return (d.options || []).map(function (opt) {
        return (opt && typeof opt === 'object') ? opt.value : opt;
      });
    }
    var qOpts = optionsOf('quality');
    var nOpts = optionsOf('n');
    var qCur = custom.quality !== undefined ? String(custom.quality)
      : (params.quality && params.quality.default !== undefined ? String(params.quality.default) : '');
    var nCur = custom.n !== undefined ? Number(custom.n)
      : Number((params.n && params.n.default) || 1);
    return {
      virtual: true,
      value: tier ? String(tier.value) : cur,
      aspect: group ? String(group.value) : '',
      aspectLabel: group ? String(group.label || group.value) : '',
      tier: tier ? String(tier.tier || tier.mp_label || '') : '',
      pixels: tier ? String(tier.pixels || tier.value) : '',
      groups: vs.groups.map(function (g) {
        return { value: String(g.value), label: String(g.label || g.value),
                 tiers: (g.tiers || []).map(function (t) {
                   return { value: String(t.value), tier: String(t.tier || ''),
                            pixels: String(t.pixels || t.value),
                            mp_label: String(t.mp_label || ''), standard: !!t.standard };
                 }) };
      }),
      quality: qCur,
      qualityOptions: qOpts,
      qualityLabel: String((params.quality || {}).label || '画质'),
      count: isFinite(nCur) ? nCur : 1,
      countOptions: nOpts.length ? nOpts : [1, 2, 3, 4]
    };
  }

  /* 参数条那张卡改虚拟尺寸的唯一入口。比例与清晰度是同一个值的两个切面：
     换比例要尽量保住当前档（1K → 1K），保不住才退推荐档；换档则留在当前比例里。
     以前参数区换比例走 pickAspect，一律重挑推荐档，在 4K 上调比例会静默掉回 1K。 */
  function setVirtualSize(node, patch) {
    var model = modelForNode(node);
    var vs = virtualSizeOf(model);
    if (!vs) return null;
    var custom = node.customParams || {};
    if (patch && patch.reset) {
      /* 「恢复默认」= 删掉显式值，不是把默认值写进去：写进去之后所有档位都变成
         「用户选过」，面板再也分不出哪些是原始状态，换模型也带不过去。 */
      node.customParams = custom;
      delete custom.resolution;
      delete custom.quality;
      delete custom.n;
      try {
        if (window.__h3 && window.__h3.scheduleSave) window.__h3.scheduleSave();
      } catch (err) { /* 落盘失败不打断调参 */ }
      return virtualSizeInfo(node, model);
    }
    var cur = String(custom.resolution || vs.decl.default || '');
    var curGroup = sizeGroupOfTier(vs.groups, cur) || vs.groups[0];
    var curTier = '';
    if (curGroup) {
      (curGroup.tiers || []).forEach(function (t) {
        if (String(t.value) === cur) curTier = String(t.tier || '');
      });
    }
    var next = '';
    if (patch && patch.value) {
      next = String(patch.value);
    } else if (patch && (patch.aspect || patch.tier)) {
      var group = curGroup;
      if (patch.aspect) {
        vs.groups.forEach(function (g) {
          if (String(g.value) === String(patch.aspect)) group = g;
        });
      }
      var want = patch.tier ? String(patch.tier) : curTier;
      var pick = null;
      (group.tiers || []).forEach(function (t) {
        if (!pick && want && String(t.tier) === want) pick = t;
      });
      if (!pick) pick = sizeRecommendedTier(group) || (group.tiers || [])[0];
      next = pick ? String(pick.value) : '';
    }
    /* 三格都走 applyParam 这一条通道（类型归一、清空即删、分辨率联动、落盘都在里面）。
       参数条那张卡只是把「比例/清晰度合成的值 + 画质 + 张数」一次提交，不开新路。 */
    var writes = [];
    if (next) writes.push(['resolution', next, false]);
    if (patch && patch.quality !== undefined) writes.push(['quality', String(patch.quality), false]);
    if (patch && patch.n !== undefined) writes.push(['n', Number(patch.n), true]);
    writes.forEach(function (row) { applyParam(node, row[0], row[1], row[2]); });
    return virtualSizeInfo(node, model);
  }

  /* 给 dock 用的统一入口：模型菜单只有一个（内置模板 + 已接入模型同一列表），
     dock 的模型 pill 直接开它，不再自己维护一份只列内置几项的下拉。 */
  function modelInfo(node) {
    var cm = customModelOf(node);
    var model = modelForNode(node);
    if (!model) return null;
    var kind = kindOf(node);
    var rows = panelDecls(node, model);
    return {
      id: model.id || '',
      label: model.label || model.id || '',
      kind: model.kind || '',
      bound: !!cm,
      params: rows.length,
      /* 参数条按这个过滤：没落的键不摆控件，摆了就是假旋钮 */
      writes: (model.writes || []).slice(),
      /* 参数条摆哪几颗：图片「比例 / 清晰度 / 数量」、视频「比例 / 清晰度 / 时长」，
         但不是每颗都摆 —— 模板把画幅/时长焊死时就该空着（dock 只读这个，不再自己判） */
      pills: pillVisible(model, kind),
      /* 虚拟尺寸（外部 API 的 resolution + quality + n）：非空时参数条自己摆
         比例/清晰度/画质/张数，参数区不再重复这三项 */
      size: virtualSizeInfo(node, model),
      extraNames: rows.map(function (row) { return row.name; }),
      loaded: true
    };
  }

  /* 按 id 或 workflow 查目录条目：dock 只有 workflow 字符串，菜单里只有 id。 */
  function specOf(key) {
    var s = String(key || '');
    if (!s) return null;
    var byId = modelOf(s);
    if (byId) return byId;
    for (var i = 0; i < state.models.length; i++) {
      if (state.models[i] && String(state.models[i].workflow || '') === s) return state.models[i];
    }
    return null;
  }

  window.__cmm = {
    open: function (anchor) { openMenu(anchor); },
    /* 换模型只有这一个写入口。渠道弹层选了某家厂商的某个模型时也从这儿走，
       免得两处各写一套 customModel / workflow / params 的连带规则。 */
    pick: pickModel,
    /* 系列卡的判定（同名前缀收口）：应用页/测试要能验证「五条 Qwen 玩法是一张卡」 */
    seriesOf: seriesOf,
    /* 输入适配判定：测试直接喂目录条目，验证「没连素材时只推能空手跑的模型」 */
    fitScore: fitScore,
    /* 产物兼容判定：测试直接喂模型/节点类型，验证视频与图片互不串台 */
    fits: fitsKind,
    needsRef: needsRefOf,
    accepts: acceptsOf,
    /* 单测用：喂假的 node/目录，直接看没连素材时菜单真渲染出什么分组 */
    paint: paintMenuBody,
    info: modelInfo,
    /* 参数条上「比例 / 清晰度 / 画质 / 张数」那张卡：读当前值、按一次写一格。
       写入口只有这一个 —— dock 不直接碰 customParams，免得两处拼值拼出两种格式。 */
    size: function (node) {
      var model = modelForNode(node);
      return model ? virtualSizeInfo(node, model) : null;
    },
    setSize: setVirtualSize,
    spec: specOf,
    /* 模板真正能写的画布值名（没有落点的不出现） */
    writes: function (key) {
      var row = specOf(key);
      return row ? (row.writes || []).slice() : null;
    },
    /* 参数条「参数 (N)」要的几个字段名 */
    extras: function (node) {
      var model = modelForNode(node);
      return model ? extrasOf(model, kindOf(node)).map(function (row) { return row.name; }) : [];
    },
    openParams: openParamsPanel,
    /* 排查「素材没送到」用：喂旧格式 params，看会往外发什么 refs */
    collectRefs: collectRefsPayload,
    /* 换模型时哪些参数会被带过去：排障 / 单测直接调，不用读代码猜 */
    pickParams: carryParams,
    lastRewrite: function () { return state.lastRewrite || null; }
  };

  /* --------------------- 应用页「去画布使用」落点引导 ---------------------
     /h3/<id>?model=<model_id>：画布上没有同类生成节点就新建一台并绑上模型；
     有就选中最近的一台、把面板带出来。模型目录走本文件已有的缓存（boot 时
     预拉过），不再发第二个请求——上游 boot 尾部同步调用，不怕页面收尾。 */
  function landGuidance(modelId) {
    var h3 = window.__h3;
    var trace = window.__landTrace = window.__landTrace || [];
    trace.push('guidance:' + modelId + ' h3=' + !!h3 + ' nodes=' + (h3 && h3.state ? h3.state.nodes.length : -1));
    if (!h3 || !h3.state) return;
    /* 本文件是独立 IIFE，toast 在画布那边（__h3.toast）；直接裸调会抛
       「toast is not a function」，整段引导被 promise 的 catch 判成失败再跑一遍 */
    function toast(msg, isErr) {
      try { if (h3.toast) h3.toast(msg, isErr); } catch (err) { }
    }
    function bindAndOpen(node, model) {
      node.customModel = { id: model.id, label: model.label || model.id,
        kind: String(model.output_kind || model.mode || 'image') };
      node.customParams = {};
      // add*NodeAt 内部已经 render 过一次（那时还没绑定），这里补一次让徽标即时可见
      try { h3.render(); } catch (err) { }
      try { h3.scheduleSave(); } catch (err) { }
      try {
        if (window.__nd && window.__nd.openFullPanel) window.__nd.openFullPanel(node);
        else if (h3.focusNode) { h3.focusNode(node.id); }
      } catch (err) { }
      toast('已新建节点并绑定「' + (model.label || model.id) + '」，写提示词就能生成');
    }
    function apply(models) {
      var s = h3.state;
      var model = null;
      (models || []).forEach(function (m) { if (m && m.id === modelId) model = m; });
      trace.push('apply: models=' + ((models || []).length) + ' found=' + !!model);
      if (!model) { toast('画布里没找到模型 ' + modelId, true); return; }
      var kind = String(model.output_kind || model.mode || 'image');
      function sameKind(n) {
        if (kind === 'video') return n.type === 'minimax';
        if (kind === 'audio') return n.type === 'voice';
        return n.type === 'image' && h3.nodeKindOf(n) === 'gen' && !h3.isAssetNode(n);
      }
      var picks = (s.nodes || []).filter(sameKind);
      if (picks.length) {
        var pick = picks[picks.length - 1];
        s.selId = pick.id;
        try {
          if (h3.focusNode) h3.focusNode(pick.id);
          if (window.__nd && window.__nd.openFullPanel) window.__nd.openFullPanel(pick);
        } catch (err) { }
        toast('画布上已有同类节点，已帮你选中：在「模型」胶囊里选「' +
          (model.label || model.id) + '」即可使用');
        return;
      }
      var c = (h3.boardCenter && h3.boardCenter()) || { x: 200, y: 160 };
      var node = null;
      if (kind === 'video' && h3.addVideoNodeAt) node = h3.addVideoNodeAt(c.x, c.y);
      else if (kind === 'audio' && h3.addVoiceNodeAt) node = h3.addVoiceNodeAt(c.x, c.y);
      else if (h3.addImageGenNodeAt) node = h3.addImageGenNodeAt(c.x, c.y,
        (h3.defaultImageModel && (h3.defaultImageModel() || {}).key) || '');
      if (!node) { toast('这台模型暂不支持画布落点，请在节点面板的「模型」胶囊里手动选择', true); return; }
      bindAndOpen(node, model);
    }
    loadModels().then(apply).catch(function (err) {
      trace.push('loadModels-failed:' + (err && err.message || err));
      /* 缓存拉不到再直取一次；再失败就明说，别静默 */
      fetch('/api/gen/models', { headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (d) { apply(d && d.models); })
        .catch(function () { toast('模型信息读取失败，请从应用页重试', true); });
    });
  }
  window.__cmmLand = landGuidance;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
