/* canvas-layout-tidy.js —— 排版模板面板追加「整理派生排列」+ 模板后自动整理
 *
 * 2026-11-12 用户口径「整理派生默认放到排版模板里面 和之前的一起的，自动整理这种，
 * 不放到图片里面」「派生排列默认在排版模板里面的其他都默认支持下，让排版好看点，
 * 避免一换模板，就又乱了」：
 *   · 面板里与分类总览 / 分镜网格 / 逐镜检查并列一个「整理派生排列」，
 *     一键把全画布各派生链排齐；
 *   · 其余模板**默认支持**：应用任何模板（现在与将来新增的都算）之后自动跑一次
 *     派生整理，基线排版器先把节点摆到位，派生链再收拢成整齐一列，不会一换模板
 *     又乱掉。
 *
 * R3：基线 openLayoutMenu / LAYOUT_PRESETS / applyLayout 一行不动——这里观察基线
 * 上下文菜单（.h3-ctx）打开内容，识别出排版模板面板后：包装既有模板项的 onClick
 * （原排版先跑，派生整理随后），再往 _items 里追加整理项；点击分发、关闭菜单都
 * 复用基线自己的委托机制。执行体在 canvas-media-tools.js 的 tidyAllDerived()。
 *
 * 2026-11-12 追加（用户口径「分类排列离的也太远了」）：基线 layoutCategory 的
 * 组间空隙摆得很大——道具兜底 IMG.w+400、场景→道具 +200、音频→道具 +120、
 * 素材→分镜 +80，中等的画布点完「分类总览」就一大片空白。仍在 R3 内解决：
 * 菜单点击先走基线把大架摆完，compactCategory() 随后按紧凑间距把同一批节点
 * 重新摆一遍覆盖坐标（分组口径与基线一致，空隙收到 +120/+48，列距 30→18）。
 *
 * 2026-11-12 追加（用户口径「整理按钮增加一个还原，万一不满意可以还原回去」）：
 * 点面板任何整理项（三个模板 / 整理派生排列）之前，自动给全画布节点的坐标留
 * 一份快照——内存一份供本页立即还原，画布 settings 里再放一份随存盘落盘，
 * 刷新之后照样能还原；面板并列一个「还原排版」，一键摆回最近一次整理前，
 * 可以反复用，下一次整理会覆盖旧快照。
 *
 * 2026-11-12 追加（用户口径「libtv整理完，让选是保留还是还原…它这个整理的网络
 * 挺好看的，我们也支持下」）：
 *   · 面板再并列一个「网络排版」：按连线关系分列——素材/源在左，派生与中间
 *     节点按深度居中，成片在右，孤立节点收尾；列内按名称聚拢（同名素材挨着），
 *     只动 x/y 不动卡片尺寸，排完自动适配视图。
 *   · 任何整理（三个模板 / 网络排版 / 整理派生排列）跑完，工具栏正下方非模态弹
 *     「是否保留此次整理结果？」——「还原」走既有快照恢复，「保留」只是收条；
 *     下一次整理会顶掉上一条还没答的。
 *
 * 2026-11-12 追加（用户口径「排版模版里面的 整理派生排列和还原排版的选项可以
 * 不要了，已经有了」「空节点排在最左侧，不要混进里面」「还原和保存应该在上面
 * 显示，现在在下面不是很能体现」）：
 *   · 菜单只追加「网络排版」——派生整理已在每个模板后自动跑，还原由弹条承担；
 *   · 询问条从左下角挪到工具栏正下方居中；
 *   · 网络排版里无连线的孤立/空节点列改排最左，不再混在成片右边。
 *
 * 2026-11-15 追加（用户口径「裁剪的没有按照之前排版的模板来，搞到最底下了，
 * 需要遵循一样的规范」）：模板应用抽出唯一实现 runPreset()，菜单点击与
 * 「新派生节点归位」共用同一段动作（基线模板 → 分类收紧 → 派生整理），
 * 由 __mt.derive() 在生成后调用 __ltidy.placeDerived()：
 *   · 记着模板的画布（category/grid/review/zones/network）→ 按当前模板重排一次；
 *   · 没记模板的自由画布 → 至少把本条派生链收拢成整齐一列；
 *   · 归位动作不弹「保留/还原」询问条、不覆盖快照（那是整理动作才有的）。
 * 网络排版此前只改坐标不记 settings，本轮补记 layout='network'，刷新后仍认得。
 */
(function () {
  'use strict';

  var LABEL = '整理派生排列';
  var TITLE = '自动整理：把每张图派生出的节点排成它右侧的整齐一列（源图与无关节点不动）';
  var LABEL_RESTORE = '还原排版';
  var RESTORE_TITLE = '把画布还原到最近一次整理（排版模板 / 整理派生排列）之前的位置';
  /* 用户 2026-11-12「libtv整理完，让选是保留还是还原…它这个整理的网络挺好看的，
     我们也支持下」：并列一个「网络排版」——按连线关系分列（素材/源在左，派生与
     中间节点居中，成片在右，孤立的排最后），同名列内按名称聚拢；整理完左下角弹
     「是否保留此次整理结果？」（还原 / 保留），还原走既有的快照恢复。 */
  var LABEL_NET = '网络排版';
  var NET_TITLE = '按连线关系分列：素材在左、派生居中、成片在右，同名的素材聚在一起';
  /* 用户 2026-11-14「每种排列算法可以自定义排列区域，例如人物、场景、道具、视频等，
     用户可自定义画布区域方位，然后可以按照用户设置的习惯重排」 */
  var LABEL_ZONE = '区域排版…';
  var ZONE_TITLE = '自定义九宫格分区：人物 / 场景 / 道具 / 音频 / 视频 / 其他各占一格，按你的习惯重排';

  function isLayoutMenu(el) {
    var items = el && el._items;
    return !!(items && items.length && items[0] && items[0].label === '分类总览');
  }

  /* —— 分类总览收紧 —— 基线整体包在 IIFE 里，闭包函数不外露：state / 渲染 /
     存盘走 window.__h3 / __ab 桥；分组要用的小工具（图片列表 / 类型猜测 /
     镜头序 / 分集标题）在本文件内按基线口径复刻，不碰基线。 */
  function h3s() { var h = window.__h3; return (h && h.state) || null; }

  function kindGuess(url) {
    var u = String(url || '').split('?')[0].toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
    if (/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(u)) return 'audio';
    return 'image';
  }

  function nodeImagesOf(n) {
    if (!n) return [];
    var out = [];
    (Array.isArray(n.images) ? n.images : []).forEach(function (i) {
      var u = typeof i === 'string' ? i : (i && (i.url || i.path || i.src)) || '';
      if (u) out.push({ url: u, kind: (i && i.kind) || kindGuess(u), name: (i && i.name) || '' });
    });
    if (n.url && !out.length) out.push({ url: n.url, kind: kindGuess(n.url), name: n.name || '' });
    return out;
  }

  /* 镜头序与基线 clipIndexOf 同口径：复刻/导入画布的 id 是随机 v-xxxx，
     镜号写在标题「#N」里；id 里的 H3-12 / C3 只在整段边界命中时才认，
     否则随机 id 里碰巧的 "C8" 会被当成第 8 镜，排到整集最前面。 */
  var NO_EPISODE = 1e6;
  function episodeRank(n) {
    var v = Number(n && n.episode);
    return isFinite(v) && v > 0 ? v : NO_EPISODE;
  }
  function clipIdx(n) {
    if (!n) return 999;
    var label = String(n.title || n.name || '');
    var hash = label.match(/#\s*(\d{1,3})(?!\d)/);
    if (hash) return Number(hash[1]);
    var explicit = Number(n.clipIndex != null ? n.clipIndex : n.shotIndex);
    if (isFinite(explicit) && explicit > 0) return explicit;
    var id = String(n.id || '');
    var m = id.match(/(?:^|[-_])H3[-_]?(\d{1,3})(?=$|[-_])/i);
    if (!m) m = id.match(/(?:^|[-_])C(\d{1,2})(?=$|[-_])/i);
    if (m) return Number(m[1]);
    var seg = (Array.isArray(n.segments) ? n.segments : [])[0];
    var start = Number(seg && seg.start);
    return isFinite(start) && start > 0 ? start : 999;
  }

  /* 分镜按集分组（基线 groupedShots 口径）：无集节点沉到最后，集内按镜头序 */
  function shotGroups(s) {
    var map = new Map();
    s.nodes.forEach(function (n) {
      if (!n || n.type !== 'minimax') return;
      var ep = episodeRank(n);
      if (!map.has(ep)) map.set(ep, []);
      map.get(ep).push(n);
    });
    return Array.from(map.entries()).sort(function (a, b) { return a[0] - b[0]; })
      .map(function (pair) {
        pair[1].sort(function (a, b) { return clipIdx(a) - clipIdx(b); });
        return pair;
      });
  }

  function episodeTitleOf(s, ep) {
    if (!(ep > 0) || ep === NO_EPISODE) return null;
    var re = new RegExp('第\\s*' + ep + '\\s*集');
    return s.nodes.find(function (n) {
      if (!n || n.type !== 'prompt' ||
        !/第\s*\d+\s*集/.test(String(n.name || '') + ' ' + String(n.text || ''))) return false;
      return re.test(String(n.name || '') + ' ' + String(n.text || ''));
    }) || null;
  }

  /* 重绘 + 落盘：逐节点局部重绘（__ab），再重画连线并调度存盘（__h3） */
  function paintAll(touched) {
    var ab = window.__ab, h = window.__h3;
    (touched || []).forEach(function (n) {
      try { ab && ab.renderNodeLocal && ab.renderNodeLocal(n.id); } catch (e) { }
    });
    try { h && h.renderWires && h.renderWires(); } catch (e) { }
    try { h && h.scheduleSave && h.scheduleSave(); } catch (e) { }
  }

  /* 归位动作复用排版函数时屏蔽它们的完成提示，别让一次裁剪弹三条 toast */
  var quiet = false;
  function toastOf(msg, err) {
    if (quiet) return;
    var mt = window.__mt;
    if (mt && mt.toast) mt.toast(msg, err);
  }

  /* 分组口径与基线 layoutCategory 完全一致：
     场景顶排 / 人物左列 / 未标注随后 / 音频再后 / 道具右侧 / 分镜按集网格。 */
  function catGroups(s) {
    var kindOf = function (n) { var m = nodeImagesOf(n)[0]; return m ? (m.kind || kindGuess(m.url)) : 'image'; };
    var nameOf = function (n) { return String(n.name || (nodeImagesOf(n)[0] || {}).name || ''); };
    var autoName = function (n) {
      return /场景|环境|外景/.test(nameOf(n)) ? 'scene'
        : /四视图|人物|角色|主角/.test(nameOf(n)) ? 'character' : '';
    };
    var catOf = function (n) { return n.category || autoName(n); };
    var assets = s.nodes.filter(function (n) {
      return !!n && n.type !== 'minimax' && n.type !== 'prompt' && nodeImagesOf(n).length;
    });
    var imgs = assets.filter(function (n) { return kindOf(n) !== 'audio'; });
    var scenes = imgs.filter(function (n) { return catOf(n) === 'scene'; });
    var chars = imgs.filter(function (n) { return catOf(n) === 'character'; });
    var rest = imgs.filter(function (n) { return scenes.indexOf(n) < 0 && chars.indexOf(n) < 0; });
    var hasRoles = scenes.length > 0 || chars.length > 0;
    return {
      scenes: scenes,
      chars: chars,
      audio: assets.filter(function (n) { return kindOf(n) === 'audio'; }),
      props: hasRoles ? rest.filter(function (n) { return catOf(n) !== 'other'; }) : [],
      loose: hasRoles ? rest.filter(function (n) { return catOf(n) === 'other'; }) : rest
    };
  }

  /* 基线摆完大架后按紧凑间距重摆一遍：组间 +400/+200/+120/+80 → +120/+48，
     组内列距 30 → 18，分镜集间 100 → 56；坐标直接覆盖，随后重绘并落盘。 */
  function compactCategory() {
    var s = h3s();
    if (!s) { toastOf('画布还没准备好，稍后再试', true); return; }
    /* 用户配过区域方位：分类总览直接按他的习惯落位（同一套 3×3 分区），
       没配过才走下面这套固定紧凑版式。 */
    if (s.canvas && s.canvas.settings && s.canvas.settings.layoutZones) {
      zoneLayout();
      return;
    }
    var g = catGroups(s);
    var G = 18, IMG = { w: 332, h: 220 }, AUD = { w: 332, h: 168 };
    var touched = [];
    var per = function (list, x0, y0, w, h, p) {
      list.forEach(function (n, i) {
        n.x = x0 + Math.floor(i / p) * (w + G);
        n.y = y0 + (i % p) * (h + G);
        n.w = w; n.h = h;
        touched.push(n);
      });
      return list.length ? Math.ceil(list.length / p) * (w + G) - G : 0;
    };
    g.scenes.forEach(function (n, i) {
      n.x = i * (IMG.w + G); n.y = 0; n.w = IMG.w; n.h = IMG.h;
      touched.push(n);
    });
    var sceneW = g.scenes.length ? g.scenes.length * (IMG.w + G) - G : 0;
    var leftY = g.scenes.length ? IMG.h + 40 : 0;
    var charsW = per(g.chars, 0, leftY, IMG.w, IMG.h, 6);
    var looseW = per(g.loose, g.chars.length ? charsW + G : 0, leftY, IMG.w, IMG.h, 6);
    var audioX = (g.chars.length ? charsW + G : 0) + (g.loose.length ? looseW + G : 0);
    var audioW = per(g.audio, audioX, leftY, AUD.w, AUD.h, 8);
    var propX = Math.max(sceneW ? sceneW + 48 : 0,
      audioX + (g.audio.length ? audioW + 48 : 0), IMG.w + 120);
    var propsW = per(g.props, propX, 0, IMG.w, IMG.h, 6);
    var shotX = Math.max(sceneW, audioX + audioW, propX + propsW, IMG.w) + 48;
    var usedTitles = {}, cursorY = g.scenes.length ? IMG.h + 20 : 0;
    shotGroups(s).forEach(function (pair) {
      var list = pair[1], title = episodeTitleOf(s, pair[0]);
      if (title) {
        title.x = shotX; title.y = cursorY; title.w = 300; title.h = 110;
        usedTitles[title.id] = 1;
        touched.push(title);
        cursorY += 110 + 18;
      }
      list.forEach(function (n, i) {
        n.x = shotX + (i % 5) * (430 + G);
        n.y = cursorY + Math.floor(i / 5) * (266 + G);
        n.w = 430; n.h = 266;
        touched.push(n);
      });
      cursorY += Math.ceil(list.length / 5) * (266 + G) + 56;
    });
    var pxv = 0;
    s.nodes.filter(function (n) { return n.type === 'prompt' && !usedTitles[n.id]; })
      .forEach(function (n) {
        n.x = pxv; n.y = cursorY; n.w = 300; n.h = 110;
        pxv += 300 + G;
        touched.push(n);
      });
    paintAll(touched);
  }

  /* —— 还原排版 —— 整理会改节点 x/y/w/h 与派生卡的布局尺寸（cardW/cardH），全记进快照。 */
  function snapshotLayout() {
    var s = h3s();
    if (!s) return;
    var snap = (s.nodes || []).map(function (n) {
      return { id: n.id, x: n.x, y: n.y, w: n.w, h: n.h, cardW: n.cardW, cardH: n.cardH };
    });
    window.__ltidyBackup = snap;
    try {
      s.canvas.settings = s.canvas.settings || {};
      s.canvas.settings.layoutBackup = snap;
    } catch (e) { }
  }

  function backupOf() {
    var s = h3s();
    return window.__ltidyBackup
      || (s && s.canvas && s.canvas.settings && s.canvas.settings.layoutBackup) || null;
  }

  /* 按 id 摆回快照坐标；快照之后新加的节点不动，被删掉的节点自然跳过。
     还原不删快照——不满意还能再整理，整理会覆盖旧快照。 */
  function restoreLayout() {
    var s = h3s();
    if (!s) { toastOf('画布还没准备好，稍后再试', true); return; }
    var snap = backupOf();
    if (!snap || !snap.length) { toastOf('没有可还原的整理记录', true); return; }
    var byId = {};
    snap.forEach(function (r) { byId[r.id] = r; });
    var touched = [];
    (s.nodes || []).forEach(function (n) {
      var r = byId[n.id];
      if (!r) return;
      n.x = r.x; n.y = r.y; n.w = r.w; n.h = r.h;
      if ('cardW' in r) n.cardW = r.cardW;
      if ('cardH' in r) n.cardH = r.cardH;
      touched.push(n);
    });
    paintAll(touched);
    toastOf('已还原到最近一次整理前');
  }

  /* —— 网络排版 —— 按连线关系分列（学 libtv 的整理网络）：
     列号 = 从素材（无入线）出发的最长路径深度，用松弛法算（有环也收敛，轮数封顶）；
     完全孤立的节点单独排最后一列，不混进素材列。列内按名称聚拢（同名素材挨着），
     再按镜头序。只动 x/y，不动 w/h/cardW/cardH（自动适配的尺寸原样保留）。 */
  function nameOf(n) {
    return String((n && (n.name || n.title)) || (nodeImagesOf(n)[0] || {}).name || '');
  }

  /* —— 交叉最小化（用户 2026-11-14「重排的效果继续优化，尽量减少连线交叉」）——
     列由最长路径定死之后，列内顺序才是交叉数的来源：原先只按名称排序，父子在
     相邻列里的上下次序互不相干，线就只能交叉。这里按 Sugiyama 的中位数法做几轮
     上下扫：每个节点看相邻列里自己邻居的中位位置，按它重排；每轮都数一遍真实
     交叉数（相邻列边序列的逆序对），只保留最好的那一版。名字只作为初值/并列项，
     所以「同名素材挨着」在同样好的方案里仍然成立。 */
  function medOfIndices(list) {
    if (!list.length) return null;
    var v = list.slice().sort(function (a, b) { return a - b; });
    var m = Math.floor(v.length / 2);
    return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
  }

  /* 相邻两列之间的交叉数：边按上列位置排序，数下列位置的逆序对 */
  function crossingsBetween(upper, lower, pairs) {
    var posU = {}, posL = {};
    upper.forEach(function (n, i) { posU[n.id] = i; });
    lower.forEach(function (n, i) { posL[n.id] = i; });
    var seq = [];
    pairs.forEach(function (p) {
      if (posU[p[0]] == null || posL[p[1]] == null) return;
      seq.push({ u: posU[p[0]], l: posL[p[1]] });
    });
    seq.sort(function (a, b) { return a.u - b.u || a.l - b.l; });
    var cnt = 0;
    for (var i = 0; i < seq.length; i++) {
      for (var j = i + 1; j < seq.length; j++) if (seq[j].l < seq[i].l) cnt++;
    }
    return cnt;
  }

  function totalCrossings(layers, pairs) {
    var sum = 0;
    for (var i = 0; i + 1 < layers.length; i++) {
      sum += crossingsBetween(layers[i], layers[i + 1], pairs);
    }
    return sum;
  }

  /* 按「邻居在参考列里的中位位置」重排一列；没有邻居的保持原位（沉到该列末尾，
     否则它们会被塞进别人的父子之间，白白多出交叉） */
  function reorderByMedian(list, neighborsOf, refPos) {
    var slots = list.map(function (n, i) {
      var idx = (neighborsOf[n.id] || []).map(function (id) { return refPos[id]; })
        .filter(function (v) { return v != null; });
      return { n: n, i: i, m: medOfIndices(idx) };
    });
    slots.sort(function (a, b) {
      if (a.m == null && b.m == null) return a.i - b.i;
      if (a.m == null) return 1;
      if (b.m == null) return -1;
      return a.m - b.m || a.i - b.i;
    });
    return slots.map(function (s) { return s.n; });
  }

  function orderLayers(layers, pairs) {
    if (layers.length < 2) return layers;
    var down = {}, up = {};
    pairs.forEach(function (p) {
      (down[p[0]] = down[p[0]] || []).push(p[1]);   // 我的下游
      (up[p[1]] = up[p[1]] || []).push(p[0]);       // 我的上游
    });
    var cur = layers.map(function (l) { return l.slice(); });
    var best = cur.map(function (l) { return l.slice(); });
    var bestScore = totalCrossings(cur, pairs);
    for (var round = 0; round < 6 && bestScore > 0; round++) {
      for (var i = 1; i < cur.length; i++) {
        var posUp = {};
        cur[i - 1].forEach(function (n, k) { posUp[n.id] = k; });
        cur[i] = reorderByMedian(cur[i], up, posUp);
      }
      for (var j = cur.length - 2; j >= 0; j--) {
        var posDn = {};
        cur[j + 1].forEach(function (n, k) { posDn[n.id] = k; });
        cur[j] = reorderByMedian(cur[j], down, posDn);
      }
      var score = totalCrossings(cur, pairs);
      if (score < bestScore) {
        bestScore = score;
        best = cur.map(function (l) { return l.slice(); });
      }
    }
    return best;
  }

  function netColumns(s) {
    var col = {}, degIn = {}, degAll = {};
    (s.connections || []).forEach(function (c) {
      degIn[c.to] = (degIn[c.to] || 0) + 1;
      degAll[c.from] = (degAll[c.from] || 0) + 1;
      degAll[c.to] = (degAll[c.to] || 0) + 1;
    });
    (s.nodes || []).forEach(function (n) {
      col[n.id] = degIn[n.id] ? 1 : 0;
    });
    var changed = true, rounds = 0;
    while (changed && rounds < 200) {
      changed = false; rounds++;
      (s.connections || []).forEach(function (c) {
        if (col[c.to] < col[c.from] + 1) { col[c.to] = col[c.from] + 1; changed = true; }
      });
    }
    var groups = {};
    (s.nodes || []).forEach(function (n) {
      var k = degAll[n.id] ? String(col[n.id] || 0) : 'iso';
      (groups[k] = groups[k] || []).push(n);
    });
    var byName = function (a, b) {
      var na = nameOf(a), nb = nameOf(b);
      if (na !== nb) return na < nb ? -1 : 1;
      return clipIdx(a) - clipIdx(b);
    };
    var keys = Object.keys(groups).filter(function (k) {
      return k !== 'iso' && groups[k].length;
    }).sort(function (a, b) { return Number(a) - Number(b); });
    var layers = keys.map(function (k) { return groups[k].sort(byName); });
    var out = orderLayers(layers, (s.connections || []).map(function (c) {
      return [c.from, c.to];
    }));
    /* 用户 2026-11-12「空节点排在最左侧，不要混进里面」：无连线的孤立列排最前。
       它们没有边，不参与交叉计算，放哪都不影响线。 */
    if (groups.iso && groups.iso.length) out.unshift(groups.iso.sort(byName));
    return out;
  }

  function fitAllLike(s) {
    var h = window.__h3;
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, n = 0;
    (s.nodes || []).forEach(function (o) {
      if (typeof o.x !== 'number' || typeof o.y !== 'number') return;
      x0 = Math.min(x0, o.x); y0 = Math.min(y0, o.y);
      x1 = Math.max(x1, o.x + Number(o.w || 332));
      y1 = Math.max(y1, o.y + Number(o.h || 220));
      n++;
    });
    if (!n || !h || !h.applyView) return;
    var vw = Math.max(innerWidth, 640), vh = Math.max(innerHeight - 120, 360);
    var sc = Math.min(vw / (x1 - x0 + 160), vh / (y1 - y0 + 160), 1);
    sc = Math.max(sc, 0.1);
    h.state.view = {
      x: (vw - (x1 - x0) * sc) / 2 - x0 * sc,
      y: 60 + (vh - (y1 - y0) * sc) / 2 - y0 * sc,
      s: sc
    };
    try { h.applyView(); } catch (e) { }
  }

  function heightOf(n) { return Number(n.h || 220) || 220; }

  function networkLayout() {
    var s = h3s();
    if (!s) { toastOf('画布还没准备好，稍后再试', true); return; }
    var cols = netColumns(s);
    if (!cols.length) return;
    /* 2026-11-15：网络排版以前只改坐标不记规范，刷新后新派生节点无从遵循。
       与区域排版一样把当前规范落进画布 settings，随画布存盘。 */
    s.canvas.settings = Object.assign({}, s.canvas.settings || {}, { layout: 'network' });
    var GX = 96, GY = 30, touched = [];
    /* 先量：每列宽 = 列内最宽卡，列高 = 列内累计高 */
    var met = cols.map(function (list) {
      var w = 0, hh = 0;
      list.forEach(function (n) {
        w = Math.max(w, Number(n.w || 332) || 332);
        hh += heightOf(n) + GY;
      });
      return { w: w, h: hh - GY };
    });
    var xs = [], x = 0;
    met.forEach(function (m) { xs.push(x); x += m.w + GX; });
    var centers = {};
    /* 列内先按顺序贴紧排（高度不变、不重叠），再整列平移到「上游邻居中心的中位数」——
       交叉数由列内顺序决定（上一步已按中位数法压到最低），这一步只缩短连线长度，
       同时保留原来「一列一条”的紧凑观感，不会把卡片拉得七零八落。 */
    cols.forEach(function (list, ci) {
      var y = 0;
      list.forEach(function (n) {
        n.x = xs[ci];
        n.y = y;
        y += heightOf(n) + GY;
      });
      if (ci > 0) {
        var deltas = [];
        list.forEach(function (n) {
          var ps = (s.connections || []).filter(function (c) {
            return c.to === n.id && centers[c.from] != null;
          }).map(function (c) { return centers[c.from]; });
          if (!ps.length) return;
          deltas.push(medOfIndices(ps) - (n.y + heightOf(n) / 2));
        });
        if (deltas.length) {
          var minY = Math.min.apply(null, list.map(function (n) { return n.y; }));
          var dy = Math.max(medOfIndices(deltas), -minY);
          list.forEach(function (n) { n.y = Math.round(n.y + dy); });
        }
      }
      list.forEach(function (n) {
        centers[n.id] = n.y + heightOf(n) / 2;
        touched.push(n);
      });
    });
    paintAll(touched);
    fitAllLike(s);
    toastOf('已按连线关系排成网络');
  }

  /* —— 区域排版（用户 2026-11-14「每种排列算法可以自定义排列区域，例如人物、场景、
     道具、视频等，用户可自定义画布区域方位，然后可以按照用户设置的习惯重排」）——
     把画布切成 3×3 九宫格，六类节点（场景 / 人物 / 道具 / 音频 / 视频 / 其他）各占
     一个格子，格子方位由用户点选。落位规则：
       · 每个格子内部按「每列 5 张」竖排，列宽/行高取该格内最大的卡片，整格尺寸自算；
       · 三列宽、三行高分别取该列/行里最宽最高的格子——内容多只会把整行撑高，
         不会压到隔壁格子；
       · 配置存在画布 settings.layoutZones 里，随画布走；没配过就用默认方位
         （场景上、人物左、道具右、音频左下、其他下、视频右下）。
     「分类总览」在用户配过分区后也走这一套（见 compactCategory 开头）。 */
  /* 分类清单与默认方位都来自 workflows/_spec/canvas_ui.json 的 layout_zones
     （数据类清单不进前端代码：加一类、换默认格只改 JSON，代码不用动）。 */
  var ZONE_CACHE = null;
  function zoneSpec() {
    if (ZONE_CACHE) return ZONE_CACHE;
    var spec = (window.__h3 && window.__h3.uiSpec && window.__h3.uiSpec()) || {};
    var rows = Array.isArray(spec.layout_zones) ? spec.layout_zones : [];
    ZONE_CACHE = rows.map(function (r, i) {
      return {
        id: String((r && (r.key || r.id)) || ('z' + i)),
        label: String((r && (r.label || r.key)) || ''),
        cell: Number(r && r.cell)
      };
    }).filter(function (c) { return c.id && c.label; });
    return ZONE_CACHE;
  }

  function zoneDefaults() {
    var out = {};
    zoneSpec().forEach(function (c) {
      out[c.id] = (c.cell >= 0 && c.cell <= 8) ? c.cell : 7;
    });
    return out;
  }
  function zoneCfg(s) {
    var saved = (s && s.canvas && s.canvas.settings && s.canvas.settings.layoutZones) || {};
    var out = zoneDefaults();
    Object.keys(out).forEach(function (k) {
      var v = Number(saved[k]);
      if (v >= 0 && v <= 8) out[k] = v;
    });
    return out;
  }

  /* 六类分桶：与「分类总览」同一口径（场景/人物/道具/音频），视频单列，
     剩下没归类的（提示词、分集标题、空节点）进「其他」 */
  function zoneGroups(s) {
    var g = catGroups(s);
    var map = {
      scene: (g.scenes || []).slice(),
      character: (g.chars || []).slice(),
      prop: (g.props || []).slice(),
      audio: (g.audio || []).slice(),
      shot: (s.nodes || []).filter(function (n) { return n && n.type === 'minimax'; }),
      loose: (g.loose || []).slice()
    };
    var used = {};
    Object.keys(map).forEach(function (k) {
      map[k].forEach(function (n) { used[n.id] = 1; });
    });
    (s.nodes || []).forEach(function (n) {
      if (!n || used[n.id] || n.type === 'minimax') return;
      map.loose.push(n);
      used[n.id] = 1;
    });
    return map;
  }

  var ZONE_PER_COL = 5;
  function zoneCellMetrics(list, G) {
    var cw = 0, ch = 0;
    list.forEach(function (n) {
      cw = Math.max(cw, Number(n.w || 332) || 332);
      ch = Math.max(ch, Number(n.h || 244) || 244);
    });
    var cols = Math.max(1, Math.ceil(list.length / ZONE_PER_COL));
    var rows = Math.min(list.length, ZONE_PER_COL);
    return { cw: cw, ch: ch, cols: cols, w: cols * (cw + G) - G, h: rows * (ch + G) - G };
  }

  function zoneLayout() {
    var s = h3s();
    if (!s) { toastOf('画布还没准备好，稍后再试', true); return; }
    if (!zoneSpec().length) { toastOf('分区目录还没加载好，刷一下页面再试', true); return; }
    var cfg = zoneCfg(s);
    var groups = zoneGroups(s);
    var cells = [];
    for (var i = 0; i < 9; i++) cells.push(null);
    Object.keys(groups).forEach(function (cat) {
      var list = groups[cat];
      if (!list || !list.length) return;
      var ci = cfg[cat];
      if (!cells[ci]) cells[ci] = { nodes: [], cats: [] };
      cells[ci].nodes = cells[ci].nodes.concat(list);
      cells[ci].cats.push(cat);
    });
    var G = 22;
    var met = cells.map(function (cell, idx) {
      return cell ? zoneCellMetrics(cell.nodes, G) : { w: 0, h: 0 };
    });
    var colW = [0, 0, 0], rowH = [0, 0, 0];
    met.forEach(function (m, idx) {
      if (!m.w) return;
      var r = Math.floor(idx / 3), c = idx % 3;
      colW[c] = Math.max(colW[c], m.w);
      rowH[r] = Math.max(rowH[r], m.h);
    });
    var GAP = 56, xs = [0, 0, 0], ys = [0, 0, 0];
    for (var c = 1; c < 3; c++) {
      xs[c] = xs[c - 1] + (colW[c - 1] ? colW[c - 1] + GAP : 0);
    }
    for (var r = 1; r < 3; r++) {
      ys[r] = ys[r - 1] + (rowH[r - 1] ? rowH[r - 1] + GAP : 0);
    }
    var touched = [];
    cells.forEach(function (cell, idx) {
      if (!cell) return;
      var m = met[idx];
      var x0 = xs[idx % 3], y0 = ys[Math.floor(idx / 3)];
      cell.nodes.forEach(function (n, k) {
        n.x = x0 + Math.floor(k / ZONE_PER_COL) * (m.cw + G);
        n.y = y0 + (k % ZONE_PER_COL) * (m.ch + G);
        n.w = m.cw;
        n.h = m.ch;
        touched.push(n);
      });
    });
    if (!touched.length) { toastOf('画布上还没有可排的节点', true); return; }
    s.canvas.settings = Object.assign({}, s.canvas.settings || {}, { layout: 'zones' });
    paintAll(touched);
    fitAllLike(s);
    toastOf('已按你的分区习惯重排');
  }

  /* 区域编辑器：点一个分类，再点九宫格里的一格；目标格已有别的分类就互换。
     只改草稿，点「应用并重排」才落盘 + 重排，关掉不影响当前画布。 */
  var zoneEl = null, zoneDraft = null, zoneSel = 'scene';

  function ensureZoneStyle() {
    if (document.getElementById('ltidyZoneStyle')) return;
    var st = document.createElement('style');
    st.id = 'ltidyZoneStyle';
    st.textContent =
      '.ltz-mask{position:fixed;inset:0;z-index:2147483100;background:rgba(8,8,10,.6);' +
      'display:flex;align-items:center;justify-content:center;backdrop-filter:blur(4px)}' +
      '.ltz-mask[hidden]{display:none}' +
      '.ltz-card{width:min(560px,94vw);background:#17181d;border:1px solid rgba(120,120,130,.35);' +
      'border-radius:14px;padding:18px 18px 14px;color:#e6e6ea;font:13px/1.5 system-ui,sans-serif;' +
      'box-shadow:0 24px 60px rgba(0,0,0,.6)}' +
      '.ltz-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:4px}' +
      '.ltz-head b{font-size:14px;font-weight:600}' +
      '.ltz-head button{background:none;border:0;color:#9aa0ae;font-size:18px;cursor:pointer;line-height:1}' +
      '.ltz-tip{color:#8f94a3;font-size:12px;margin-bottom:12px}' +
      '.ltz-cats{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}' +
      '.ltz-cat{padding:4px 10px;border-radius:999px;border:1px solid rgba(255,255,255,.18);' +
      'background:transparent;color:#cfd3db;font:12px/1.4 system-ui,sans-serif;cursor:pointer}' +
      '.ltz-cat.on{background:#5b8cff;border-color:#5b8cff;color:#fff}' +
      '.ltz-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:6px}' +
      '.ltz-cell{min-height:74px;border:1px dashed rgba(255,255,255,.18);border-radius:10px;' +
      'background:rgba(255,255,255,.03);padding:6px;display:flex;flex-wrap:wrap;gap:4px;' +
      'align-content:flex-start;cursor:pointer}' +
      '.ltz-cell:hover{border-color:rgba(91,140,255,.7);background:rgba(91,140,255,.08)}' +
      '.ltz-cell em{font-style:normal;font-size:11.5px;padding:2px 8px;border-radius:999px;' +
      'background:rgba(91,140,255,.2);border:1px solid rgba(91,140,255,.45);color:#cfe0ff}' +
      '.ltz-foot{display:flex;justify-content:space-between;gap:10px;margin-top:12px}' +
      '.ltz-foot .right{display:flex;gap:8px}' +
      '.ltz-btn{padding:7px 16px;border-radius:8px;border:1px solid rgba(255,255,255,.24);' +
      'background:transparent;color:#e8e8ea;font:12.5px/1 system-ui,sans-serif;cursor:pointer}' +
      '.ltz-btn:hover{background:rgba(255,255,255,.08)}' +
      '.ltz-btn.primary{background:#5b8cff;border-color:#5b8cff;color:#fff}' +
      '.ltz-btn.primary:hover{background:#6e99ff}';
    document.head.appendChild(st);
  }

  function renderZoneEditor() {
    if (!zoneEl) return;
    var cats = zoneSpec();
    var byCell = {};
    cats.forEach(function (c) {
      var cell = zoneDraft[c.id];
      (byCell[cell] = byCell[cell] || []).push(c);
    });
    var chips = cats.map(function (c) {
      return '<button type="button" class="ltz-cat' + (zoneSel === c.id ? ' on' : '') +
        '" data-zone-cat="' + c.id + '">' + c.label + '</button>';
    }).join('');
    var cellsHtml = '';
    for (var i = 0; i < 9; i++) {
      var list = byCell[i] || [];
      cellsHtml += '<div class="ltz-cell" data-zone-cell="' + i + '">' +
        list.map(function (c) { return '<em>' + c.label + '</em>'; }).join('') + '</div>';
    }
    zoneEl.querySelector('.ltz-cats').innerHTML = chips;
    zoneEl.querySelector('.ltz-grid').innerHTML = cellsHtml;
  }

  function moveZone(cat, cell) {
    var from = zoneDraft[cat];
    if (from === cell) return;
    var other = Object.keys(zoneDraft).find(function (k) {
      return k !== cat && zoneDraft[k] === cell;
    });
    if (other) zoneDraft[other] = from;
    zoneDraft[cat] = cell;
    renderZoneEditor();
  }

  function openZoneEditor() {
    ensureZoneStyle();
    var s = h3s();
    if (!s) { toastOf('画布还没准备好，稍后再试', true); return; }
    if (!zoneSpec().length) { toastOf('分区目录还没加载好，刷一下页面再试', true); return; }
    if (!zoneEl) {
      zoneEl = document.createElement('div');
      zoneEl.className = 'ltz-mask';
      zoneEl.innerHTML =
        '<div class="ltz-card" role="dialog" aria-modal="true">' +
          '<div class="ltz-head"><b>区域排版</b><button type="button" data-zone-close="1" aria-label="关闭">×</button></div>' +
          '<div class="ltz-tip">点一个分类，再点九宫格里的一格；目标格已有别的分类会自动互换。' +
          '设置只对这块画布生效，跟着画布走。</div>' +
          '<div class="ltz-cats"></div>' +
          '<div class="ltz-grid"></div>' +
          '<div class="ltz-foot"><button type="button" class="ltz-btn" data-zone-act="default">恢复默认方位</button>' +
            '<span class="right"><button type="button" class="ltz-btn" data-zone-act="cancel">取消</button>' +
            '<button type="button" class="ltz-btn primary" data-zone-act="apply">应用并重排</button></span></div>' +
        '</div>';
      zoneEl.addEventListener('click', function (e) {
        if (e.target === zoneEl) { zoneEl.hidden = true; return; }
        var cat = e.target.closest('[data-zone-cat]');
        if (cat) { zoneSel = cat.getAttribute('data-zone-cat'); renderZoneEditor(); return; }
        var cell = e.target.closest('[data-zone-cell]');
        if (cell) { moveZone(zoneSel, Number(cell.getAttribute('data-zone-cell'))); return; }
        if (e.target.closest('[data-zone-close]')) { zoneEl.hidden = true; return; }
        var act = e.target.closest('[data-zone-act]');
        if (!act) return;
        var kind = act.getAttribute('data-zone-act');
        if (kind === 'cancel') { zoneEl.hidden = true; return; }
        if (kind === 'default') { zoneDraft = zoneDefaults(); renderZoneEditor(); return; }
        if (kind === 'apply') {
          var st = h3s();
          if (!st) return;
          try { snapshotLayout(); } catch (e2) { }
          st.canvas.settings = Object.assign({}, st.canvas.settings || {}, {
            layoutZones: Object.assign({}, zoneDraft),
            layout: 'zones'
          });
          zoneEl.hidden = true;
          zoneLayout();
          offerKeepOrRevert();
        }
      });
      document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && zoneEl && !zoneEl.hidden) zoneEl.hidden = true;
      });
      document.body.appendChild(zoneEl);
    }
    zoneDraft = zoneCfg(s);
    zoneSel = 'scene';
    renderZoneEditor();
    zoneEl.hidden = false;
  }

  /* —— 保留 / 还原询问条 —— 学 libtv：整理完非模态地问一句（用户 2026-11-12
     要求放在顶部显眼处：工具栏正下方居中），看着结果选「保留」或「还原」；
     下一次整理会顶掉上一条还没答的。 */
  var askEl = null;
  function offerKeepOrRevert() {
    if (!document.getElementById('ltidyAskStyle')) {
      var st = document.createElement('style');
      st.id = 'ltidyAskStyle';
      st.textContent =
        '.ltidy-ask{position:fixed;top:64px;left:50%;transform:translateX(-50%);' +
        'z-index:2147483000;display:flex;align-items:center;gap:12px;padding:10px 14px;' +
        'background:rgba(26,26,30,.94);border:1px solid rgba(120,120,130,.35);' +
        'border-radius:10px;color:#d8d8dc;font:12.5px/1 system-ui,sans-serif;' +
        'box-shadow:0 8px 24px rgba(0,0,0,.45)}' +
        '.ltidy-ask button{padding:6px 16px;border-radius:7px;cursor:pointer;' +
        'font:12.5px/1 system-ui,sans-serif;border:1px solid rgba(255,255,255,.28);' +
        'background:transparent;color:#e8e8ea}' +
        '.ltidy-ask button:hover{background:rgba(255,255,255,.08)}' +
        '.ltidy-ask button[data-act="keep"]{background:#5b8cff;border-color:#5b8cff;color:#fff}' +
        '.ltidy-ask button[data-act="keep"]:hover{background:#6e99ff}' +
        '.ltidy-ask[hidden]{display:none}';
      document.head.appendChild(st);
    }
    if (!askEl) {
      askEl = document.createElement('div');
      askEl.className = 'ltidy-ask';
      askEl.innerHTML = '<span>是否保留此次整理结果？</span>'
        + '<button type="button" data-act="revert">还原</button>'
        + '<button type="button" data-act="keep">保留</button>';
      askEl.addEventListener('click', function (e) {
        var b = e.target.closest('button');
        if (!b) return;
        if (b.getAttribute('data-act') === 'revert') {
          try { restoreLayout(); } catch (e2) { }
        }
        askEl.hidden = true;
      });
      document.body.appendChild(askEl);
    }
    askEl.hidden = false;
  }

  /* 其余模板默认支持：排版先跑完，随后自动整理派生链（基线新增模板自动覆盖），
     完了左下角问保留还是还原。「还原排版」是追加项不是模板：包装它会把「当前
     坐标」覆盖成新快照再还原，还原就永远还原不回去——必须跳过，也不弹询问。

     2026-11-15：动作体抽成 runPreset，只此一份。菜单点击 ask=true（留快照 + 弹
     询问条）；新派生节点归位 ask=false（不弹、不覆盖快照，静默整理）。两者跑的
     是同一套规范，不会「点模板是齐的、一裁剪又掉到底下」。 */
  /* 2026-11-15 用户口径「右侧的线的节点要在右侧，左侧的节点在左侧」：
     逐镜检查等模板只把分镜（minimax）排到最右一列，成片 / 截帧这些下游还留在
     左边素材区，连线就从画布右上斜拉到左下、绕一大圈。模板动作（含派生整理）
     跑完后统一校正：连线两端必须落在画布同一侧，只搬下游，不搬上游源节点；
     「素材 → 分镜」是模板刻意分列的关系，下游是分镜时不动。网络排版按连线
     故意从最左铺到最右，不走这道校正。 */
  var LINK_GAP = 32;

  function isShotNode(n) { return !!n && n.type === 'minimax'; }

  function linkSide(n, mid) {
    return (Number(n.x || 0) + Number(n.w || 332) / 2) < mid ? -1 : 1;
  }

  function keepLinksOnSameSide() {
    var s = h3s();
    var nodes = s && s.nodes;
    if (!nodes || nodes.length < 2) return [];
    var minX = Infinity, maxX = -Infinity;
    nodes.forEach(function (n) {
      var x = Number(n.x || 0), w = Number(n.w || 332);
      minX = Math.min(minX, x);
      maxX = Math.max(maxX, x + w);
    });
    var mid = (minX + maxX) / 2, byId = {};
    nodes.forEach(function (n) { byId[n.id] = n; });
    var links = (s.connections || []).filter(function (c) {
      return byId[c.from] && byId[c.to];
    });
    var touched = [];
    /* 链式派生要等上游先落位，最多收敛三轮 */
    for (var pass = 0; pass < 3; pass++) {
      var changed = false;
      links.forEach(function (c) {
        var a = byId[c.from], b = byId[c.to];
        if (isShotNode(b) || linkSide(a, mid) === linkSide(b, mid)) return;
        var w = Number(b.w || 332), h = Number(b.h || 244);
        var x0 = Math.round(Number(a.x || 0) + Number(a.w || 332) + LINK_GAP);
        var y0 = Math.round(Number(a.y || 0));
        for (var col = 0; col < 6; col++) {
          var x = x0 + col * (w + LINK_GAP);
          /* 越过中线就不是「同侧」了，往右换列只会更远，直接收手 */
          if (linkSide({ x: x, w: w }, mid) !== linkSide(a, mid)) break;
          var y = y0, ok = false;
          for (var row = 0; row < 12; row++) {
            var hit = nodes.some(function (o) {
              if (o.id === b.id) return false;
              var ox = Number(o.x || 0), oy = Number(o.y || 0);
              var ow = Number(o.w || 332), oh = Number(o.h || 244);
              return x < ox + ow + 16 && ox < x + w + 16 &&
                y < oy + oh + 16 && oy < y + h + 16;
            });
            if (!hit) { ok = true; break; }
            y += h + 18;
          }
          if (ok) {
            b.x = x; b.y = y;
            if (touched.indexOf(b) < 0) touched.push(b);
            changed = true;
            break;
          }
        }
      });
      if (!changed) break;
    }
    if (touched.length) paintAll(touched);
    return touched;
  }

  function runPreset(it, opts) {
    var orig = it && (it._ltidyOrig || it.onClick);
    if (!orig) return false;
    var ask = !opts || opts.ask !== false;
    if (ask) { try { snapshotLayout(); } catch (e) { } }
    orig();
    if (it.label === '分类总览') { try { compactCategory(); } catch (e) { } }
    var mt = window.__mt;
    if (mt && mt.tidyAllDerived) {
      try { mt.tidyAllDerived({ silent: !ask }); } catch (e) { }
    }
    /* 模板只管分镜落位；收尾把跨画布的连线两端收回同一侧 */
    try { keepLinksOnSameSide(); } catch (e) { }
    if (ask) offerKeepOrRevert();
    return true;
  }

  /* 找菜单里某个模板项（带基线原始 onClick）。菜单没打开过时，主动点一次工具栏
     「排版模板」按钮让 .h3-ctx 建出来并同步包装，用完立刻收起，不改基线。 */
  function presetItem(label) {
    var el = document.querySelector('.h3-ctx');
    if (!el || !el._items || !el._items.length) {
      var btn = document.querySelector('[data-act="tidy"]');
      if (btn) btn.click();
      el = document.querySelector('.h3-ctx');
    }
    if (!el || !el._items) return null;
    if (!el._ltidyHooked) wrapPresets(el);
    var hit = el._items.find(function (it) { return it && it.label === label; }) || null;
    if (el.hidden === false) el.hidden = true;
    return hit;
  }

  /* 画布当前生效的排版规范：区域排版记 'zones'，三个基线模板记 key，
     网络排版本轮补记 'network'；没记过就是自由画布。 */
  function currentLayoutKey(s) {
    var set = (s && s.canvas && s.canvas.settings) || {};
    var key = String(set.layout || '');
    if (key) return key;
    return set.layoutZones ? 'zones' : '';
  }

  var PRESET_LABELS = {
    category: '分类总览', grid: '分镜网格', review: '逐镜检查'
  };

  /* 新派生节点归位：按当前排版模板的同一套动作重排一次。模板重排会顺带把新
     节点放进它的列 / 分区，tidyAllDerived 再把派生链收拢整齐；自由画布没有模板
     可循，只整理本条链（layoutDerivedColumn 会横向找空地，不会向下堆到底）。 */
  function placeDerived(ref) {
    var s = h3s();
    if (!s) return false;
    var key = currentLayoutKey(s);
    var done = false;
    if (PRESET_LABELS[key]) {
      var it = presetItem(PRESET_LABELS[key]);
      if (it) done = runPreset(it, { ask: false });
    }
    quiet = true;
    try {
      if (!done && key === 'zones') { zoneLayout(); done = true; }
      if (!done && key === 'network') { networkLayout(); done = true; }
    } catch (e) { }
    quiet = false;
    if (!done) {
      var mt = window.__mt;
      if (mt && mt.tidyDerived) { try { mt.tidyDerived(ref, { silent: true }); } catch (e) { } }
    }
    /* 网络排版刻意把连线从最左铺到最右，只有它不走同侧校正 */
    if (key !== 'network') { try { keepLinksOnSameSide(); } catch (e) { } }
    try { window.__h3 && window.__h3.scheduleSave && window.__h3.scheduleSave(); } catch (e) { }
    return done;
  }

  function wrapPresets(el) {
    el._items.forEach(function (it) {
      if (!it || it.label === LABEL || it.label === LABEL_RESTORE
        || it.label === LABEL_NET || it.label === LABEL_ZONE || it._ltidyWrapped) return;
      it._ltidyWrapped = '1';
      it._ltidyOrig = it.onClick;
      it.onClick = function () { runPreset(it, { ask: true }); };
    });
  }

  /* 用户 2026-11-12「排版模版里面的 整理派生排列和还原排版的选项可以不要了，已经有了」：
     派生整理已在每个模板后自动跑，还原由整理后的「保留 / 还原」弹条承担——
     菜单只追加「网络排版」一项。 */
  function appendItem(el) {
    if (el._items.some(function (it) {
      return it && (it.label === LABEL || it.label === LABEL_RESTORE ||
        it.label === LABEL_NET || it.label === LABEL_ZONE);
    })) return;
    el._items.push({
      label: LABEL_NET,
      title: NET_TITLE,
      onClick: function () {
        try { snapshotLayout(); } catch (e) { }
        networkLayout();
        offerKeepOrRevert();
      }
    });
    el._items.push({
      label: LABEL_ZONE,
      title: ZONE_TITLE,
      onClick: function () { openZoneEditor(); }
    });
    var sep = document.createElement('div');
    sep.className = 'h3-ctx-sep';
    el.appendChild(sep);
    [LABEL_NET, LABEL_ZONE].forEach(function (label, k) {
      var idx = el._items.length - 2 + k;
      var btn = document.createElement('button');
      btn.className = 'h3-ctx-item';
      btn.setAttribute('data-ctx-i', String(idx));
      btn.title = label === LABEL_NET ? NET_TITLE : ZONE_TITLE;
      btn.innerHTML = '<span>' + label + '</span>';
      el.appendChild(btn);
    });
  }

  function watch(el) {
    if (el._ltidyHooked) return;
    el._ltidyHooked = '1';
    new MutationObserver(function () {
      if (el.hidden || !isLayoutMenu(el)) return;
      wrapPresets(el);
      appendItem(el);
    }).observe(el, { childList: true });
    /* 挂接时菜单可能已经渲染完（第一次打开就是这种顺序），立即补一次 */
    if (!el.hidden && isLayoutMenu(el)) {
      wrapPresets(el);
      appendItem(el);
    }
  }

  function boot() {
    if (window.__ltidy) return;
    /* 分区清单在 UI spec 里（/api/canvas/resources/ui）；先催一次加载，
       用户点开面板时就能直接读到。 */
    try { window.__h3 && window.__h3.loadUiSpec && window.__h3.loadUiSpec(); } catch (e) { }
    var el = document.querySelector('.h3-ctx');
    if (el) {
      watch(el);
    } else {
      var obs = new MutationObserver(function () {
        var found = document.querySelector('.h3-ctx');
        if (found) {
          obs.disconnect();
          watch(found);
        }
      });
      obs.observe(document.body, { childList: true });
    }
    window.__ltidy = {
      version: '13',
      keepLinksOnSameSide: keepLinksOnSameSide,
      compactCategory: compactCategory,
      snapshotLayout: snapshotLayout,
      restoreLayout: restoreLayout,
      networkLayout: networkLayout,
      zoneLayout: zoneLayout,
      openZoneEditor: openZoneEditor,
      offerKeepOrRevert: offerKeepOrRevert,
      currentLayoutKey: currentLayoutKey,
      runPreset: runPreset,
      presetItem: presetItem,
      placeDerived: placeDerived
    };
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
