/* 画布补丁：把「视频合成台」节点做成剪映式自动串播卡片。
 *
 * 交互（用户 2026-11-17 定的效果）：
 *   1. 视频片段连进来 → 时间线缩略图条自动列出，按连线顺序拼接
 *   2. 成片预览区 = 浏览器端串播器：按片段顺序一段接一段自动播放，
 *      点时间线某段 → 从该段开始播；拖动排序/删除 → 预览顺序实时跟随
 *   3. 连线/排序/参数变化 → 防抖后自动调本机 ffmpeg 出片，写回节点供下载/下游
 *      （出片与预览解耦：预览永远跟随当前片段顺序，不显示旧成片）
 *   4. 没有「一键合成」按钮——全程自动
 *
 * 约束：不改基线一行（R3）。只认 runtime.driver=http 且 endpoint 含 /compose
 * 的自定义节点，其它节点完全不动。
 *
 * 关掉：window.__composeCard.off = true。
 */
(function () {
  'use strict';

  var cc = { off: false, ready: false };
  window.__composeCard = cc;
  /* 控制台兜底：__composeCard.retry('节点id') 手动重排一次 */
  cc.retry = function (id) {
    var n = nodeById(id);
    if (n) { retryCompose(n); decorateCard(n); }
  };

  var composeTimers = {};   /* nodeId -> 防抖 timer */
  /* 在途合成请求：nodeId -> {seq, ctl}。新请求先 abort 旧的并递增序号；
     旧请求即使已到后端、即使返回，序号过期就一律不写回，避免旧顺序成片覆盖新结果。 */
  var composeFlights = {};
  function flightOf(id) {
    if (!composeFlights[id]) composeFlights[id] = { seq: 0, ctl: null };
    return composeFlights[id];
  }

  function injectCss() {
    if (document.querySelector('link[data-cc-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/css/canvas-compose-card.css?v=' + (window.__ASSET_V__ || '');
    link.setAttribute('data-cc-css', '1');
    document.head.appendChild(link);
  }

  function H() { return window.__h3 || null; }
  function cn() { return window.__customNode || null; }
  function state() { var h = H(); return h && h.state ? h.state : null; }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function nodeById(id) {
    var st = state(); if (!st || !Array.isArray(st.nodes)) return null;
    for (var i = 0; i < st.nodes.length; i++) {
      if (String(st.nodes[i].id) === String(id)) return st.nodes[i];
    }
    return null;
  }
  function toast(msg, bad) {
    var h = H(); if (h && h.toast) h.toast(msg, bad); else console.warn('[compose-card] ' + msg);
  }
  function isVideoUrl(u, n) {
    var r = n ? recipeOf(n) : null;
    var exts = (r && Array.isArray(r.videoExts) ? r.videoExts : ['mp4', 'webm', 'mov', 'm4v'])
      .map(function (e) { return String(e).replace(/^\./, ''); }).join('|');
    return new RegExp('\\.(' + exts + ')(\\?|$)', 'i').test(String(u || ''));
  }
  function thumb(url) {
    if (!url) return '';
    if (/^\/assets\//.test(url) || /^\/api\/view(\b|\?|$)/.test(url)) {
      return '/api/media-preview?url=' + encodeURIComponent(url) + '&w=200';
    }
    return url;
  }
  function save() { var h = H(); return h && h.scheduleSave ? h.scheduleSave() : null; }

  /* 节点自带配方（对齐旧版 workflowInline 的 n.workflowInline）：
     配方随工具包 manifest 的 node["x-compose"] 走，经 node_spec 的 x- 透传到
     cn.types[n.type]。通用卡片只读这段声明识别与驱动，不写死工具 id / endpoint /
     文案 / steps —— 换一个合成工具包，本脚本一行都不用改。
     没有 x-compose 的老节点退回按 endpoint 含 /compose 判断，保持兼容。 */
  function recipeOf(n) {
    var c = cn(); if (!c || !c.describe || !n) return null;
    var decl = c.describe(n.type || ''); if (!decl) return null;
    return decl['x-compose'] || null;
  }

  /* 这个节点是不是「配方合成节点」 */
  function isComposeNode(n) {
    if (!n) return false;
    var c = cn(); if (!c || !c.describe) return false;
    var decl = c.describe(n.type || '');
    if (!decl || !decl.runtime) return false;
    var rt = decl.runtime;
    var recipe = decl['x-compose'];
    if (recipe && recipe.capability === 'timeline-compose') return true;
    /* 兼容老包：没有 capability 声明时仍按 endpoint 判断 */
    return rt.driver === 'http' && String(rt.endpoint || '').indexOf('/compose') >= 0;
  }

  function endpointOf(n) {
    var c = cn();
    var decl = (c && c.describe) ? c.describe(n.type || '') : null;
    return (decl && decl.runtime && decl.runtime.endpoint) || '/api/canvas/tools/compose';
  }

  /* 工具 id 优先从配方的 toolId 读（工具包 id 可与节点 type 不同），
     没有声明时退回节点 type —— 兼容旧包与 id 相同的常见情形。 */
  function toolOf(n) {
    var r = recipeOf(n);
    return String((r && r.toolId) || (n && n.type) || '');
  }

  function cardText(n, key, fallback) {
    var r = recipeOf(n);
    var t = r && r.card ? r.card[key] : '';
    return (t === undefined || t === null || t === '') ? fallback : String(t);
  }

  /* 从一条上游连线源节点里稳健抽出所有视频产物 url
     覆盖：segments[].result(s)、n.url、n.images[].url */
  function videosOfNode(src, n) {
    var out = [], seen = {};
    function push(u, name) {
      u = String(u || '');
      if (!u || seen[u] || !isVideoUrl(u, n)) return;
      seen[u] = 1; out.push({ url: u, name: name || src.name || src.label || '' });
    }
    if (Array.isArray(src.segments)) {
      src.segments.forEach(function (s) {
        push(s.result, s.name);
        if (Array.isArray(s.results)) s.results.forEach(function (r) { push(r && (r.url || r), r && r.name); });
      });
    }
    push(src.url, src.name);
    if (Array.isArray(src.images)) src.images.forEach(function (m) { push(m && (m.url || m.path || m.src), m && m.name); });
    if (Array.isArray(src.history)) src.history.forEach(function (m) { push(m && (m.url || m.path || m.src), m && m.name); });
    return out;
  }

  /* 当前连线进来的片段（按连线创建顺序） */
  function wiredClips(n) {
    var st = state(); if (!st) return [];
    var edges = (Array.isArray(st.connections) ? st.connections : []).filter(function (c) {
      return String(c.to) === String(n.id) || String(c.toId) === String(n.id);
    });
    var out = [], seen = {};
    edges.forEach(function (c) {
      var from = c.from != null ? c.from : c.fromId;
      var src = nodeById(from); if (!src) return;
      videosOfNode(src, n).forEach(function (v) {
        if (!seen[v.url]) { seen[v.url] = 1; out.push(v); }
      });
    });
    return out;
  }

  /* 节点上稳定的片段顺序：n.composeClips = [{url,name}]。
     连线变化时同步，用户拖动排序后写回；移除的片段自动剔除。
     n.composeHidden = [url]：用户点 × 从合成里剔除的片段。连线还在，所以单靠
     「剔除不在连线里的」会把它又加回来 —— 剔除过的一律不参与，直到这条连线
     断开重连（隐藏表里已不在连线上的条目顺手清掉，重连即恢复）。
     返回 kept = 相对上次是否有增删（用于触发自动合成）。 */
  function syncClips(n) {
    var wired = wiredClips(n);
    var wiredUrls = {}; wired.forEach(function (v) { wiredUrls[v.url] = 1; });
    var hidden = {};
    (Array.isArray(n.composeHidden) ? n.composeHidden : []).forEach(function (u) {
      if (wiredUrls[u]) hidden[u] = 1;      /* 只保留「连线还在」的隐藏项 */
    });
    n.composeHidden = Object.keys(hidden);
    var kept = [];
    (Array.isArray(n.composeClips) ? n.composeClips : []).forEach(function (c) {
      if (c && wiredUrls[c.url] && !hidden[c.url]
          && !kept.some(function (k) { return k.url === c.url; })) kept.push(c);
    });
    wired.forEach(function (v) {
      if (hidden[v.url]) return;
      if (!kept.some(function (k) { return k.url === v.url; })) kept.push(v);
    });
    n.composeClips = kept;
    if (kept.length && n.runError && String(n.runError).indexOf('refs.videos') >= 0) n.runError = '';
    return kept;
  }

  /* 从一条上游连线源节点里抽出音频（母带/驱动音这类素材卡，或语音生成节点）。
     音频不进时间线：它只当「整片音轨」，所以单独一条通道，不混进 clips。 */
  function isAudioUrl(u) {
    return /\.(wav|mp3|m4a|aac|ogg|flac|opus)(\?|$)/i.test(String(u || ''));
  }

  function audiosOfNode(src) {
    var out = [], seen = {};
    function push(u, name) {
      u = String(u || '');
      if (!u || seen[u]) return;
      seen[u] = 1; out.push({ url: u, name: name || src.name || src.label || '' });
    }
    if (Array.isArray(src.images)) src.images.forEach(function (m) {
      if (!m) return;
      if (m.kind === 'audio' || isAudioUrl(m.url)) push(m.url, m.name);
    });
    if (Array.isArray(src.audios)) src.audios.forEach(function (m) { push(m && (m.url || m), m && m.name); });
    if (isAudioUrl(src.url)) push(src.url, src.name);
    return out;
  }

  /* 整片音轨：字段显式填的优先，其次取第一条连进来的音频卡 */
  function wiredAudio(n) {
    var fixed = String(param(n, 'audio', '') || '').trim();
    if (fixed) return fixed;
    var st = state(); if (!st) return '';
    var edges = (Array.isArray(st.connections) ? st.connections : []).filter(function (c) {
      return String(c.to) === String(n.id) || String(c.toId) === String(n.id);
    });
    for (var i = 0; i < edges.length; i++) {
      var from = edges[i].from != null ? edges[i].from : edges[i].fromId;
      var src = nodeById(from); if (!src) continue;
      var list = audiosOfNode(src);
      if (list.length) return list[0].url;
    }
    return '';
  }

  function param(n, key, dflt) {
    var bag = n.params || {};
    var v = bag[key];
    if (v === undefined || v === null || v === '') v = n[key];
    return (v === undefined || v === null || v === '') ? dflt : v;
  }

  /* 合成内容签名：片段顺序 + 会影响成片的参数。不含 n.url ——
     出片写回 n.url 不能再次触发合成。clips 传全部，内部按上限截断以保持一致。 */
  function composeSig(n, clips) {
    var eff = (clips || []).slice(0, clipLimitOf(n));
    return eff.map(function (c) { return c.url; }).join('|')
      + '::' + String(param(n, 'subtitle', ''))
      + '::' + String(param(n, 'transition', 'none'))
      + '::' + String(param(n, 'resolution', 'keep'))
      + '::' + String(param(n, 'fps', 24))
      + '::' + String(param(n, 'cover', true))
      + '::' + wiredAudio(n)
      + '::' + String(param(n, 'audio_from', 0))
      + '::' + String(param(n, 'audio_mode', 'replace'))
      + '::' + String(param(n, 'audio_fit', 'tail'));
  }

  /* 从配方读片段上限（默认 24，与后端 MAX_CLIPS 对齐）；配方可覆盖。 */
  function clipLimitOf(n) {
    var r = recipeOf(n);
    var v = r && Number(r.maxClips);
    return (v >= 1 && v <= 500) ? Math.floor(v) : 24;
  }

  /* 收集该节点上一次自动合成留下的产物 URL（成片 + 封面），
     随请求回传，让后端在出片成功后删除磁盘上的旧文件。 */
  function prevOutputsOf(n) {
    var out = [];
    (Array.isArray(n.images) ? n.images : []).forEach(function (m) {
      if (m && m.origin === 'cc-auto' && m.url) out.push(m.url);
    });
    if (n.url && String(n.url).indexOf('/assets/output/compose_') >= 0) out.push(n.url);
    return out;
  }

  /* 该不该为这个签名发起合成。三条都要挡：
       1. 这份内容已经出过片（_ccComposedSig 落定）
       2. 同一份内容已经在途 —— 以前这里没挡，每次扫描都重提并 abort 上一次，
          上一次永远回不来、签名永远落不定，4 轮/10 秒把自己推进死循环
       3. 同一份内容刚失败 —— 换参数（签名变）或点错误条重试才放行 */
  function needsCompose(n, sig) {
    if (n._ccComposedSig === sig) return false;
    var f = composeFlights[String(n.id)];
    if (f && f.ctl && f.sig === sig) return false;
    if (n._ccFail && n._ccFail.sig === sig) return false;
    return true;
  }

  /* 手动重试：清掉失败/熔断印记，重新排一次 */
  function retryCompose(n) {
    if (!n) return;
    n._ccFail = null;
    n._ccGuard = null;
    n._ccComposedSig = '';
    n.runError = '';
    n._ccAutoState = '';
    scheduleCompose(n);
  }

  /* 自动合成：防抖后打本地 ffmpeg 端点，出片写回节点。 */
  async function runCompose(n) {
    var allClips = syncClips(n);
    if (!allClips.length) return;
    var limit = clipLimitOf(n);
    var clips = allClips.slice(0, limit);          /* 超限段不参与合成（后端也有 MAX_CLIPS 兜底） */
    n._ccShown = clips.length;
    n._ccDropped = allClips.length - clips.length; /* 时间线提示被拦截的段数 */
    var sig = composeSig(n, clips);
    if (!needsCompose(n, sig)) return;              /* 已出片 / 同内容在途 / 刚失败 */
    var h = H();
    var id = String(n.id);

    /* 熔断：同一份内容在 10 秒内反复提交，说明签名没收敛（改了参数又算回原值、
       或上游结果在两次扫描之间抖动）。不受限地重拼会刷满磁盘 —— 实测一次就能在
       15 秒里产出 15 个 8MB 成片。needsCompose 挡住常规重提后，这里只剩
       真正的抖动兜底；触发即记为失败，不再每 10 秒自动重来一遍。 */
    var ts = Date.now();
    var guard = n._ccGuard || (n._ccGuard = { sig: '', since: 0, count: 0 });
    if (guard.sig === sig && ts - guard.since < 10000) {
      guard.count += 1;
      if (guard.count > 3) {
        n._ccGuard = { sig: sig, since: ts, count: 1 };
        n._ccFail = { sig: sig, count: guard.count };
        n._ccAutoState = '';
        n.runError = '同一份素材在 10 秒内重复合成 ' + guard.count
          + ' 次（内容签名没收敛），已暂停自动合成。改一个参数，或点这条提示重试。';
        if (window.console && console.warn) console.warn('[compose] guard tripped', id, sig);
        if (h && h.scheduleSave) h.scheduleSave();
        return;
      }
    } else {
      n._ccGuard = { sig: sig, since: ts, count: 1 };
    }

    /* ---- 并发控制 ---- */
    var f = flightOf(id);
    if (f.ctl) { try { f.ctl.abort(); } catch (_) {} }  /* 内容真的变了才 abort 上一单 */
    var seq = ++f.seq;
    var ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    f.ctl = ctl;
    f.sig = sig;
    f.at = ts;
    function stale() { return !composeFlights[id] || composeFlights[id].seq !== seq; }

    n.runError = '';
    n._ccAutoState = '合成中…';
    var recipe = recipeOf(n);
    var steps = (recipe && Array.isArray(recipe.steps) && recipe.steps.length)
      ? recipe.steps : null;
    var body = {
      clips: clips.map(function (c) { return c.url; }),
      subtitle: String(param(n, 'subtitle', '') || ''),
      transition: String(param(n, 'transition', 'none') || 'none'),
      resolution: String(param(n, 'resolution', 'keep') || 'keep'),
      fps: parseInt(param(n, 'fps', 24), 10) || 24,
      cover: param(n, 'cover', true) !== false && String(param(n, 'cover', true)) !== 'false',
      audio: wiredAudio(n),
      audio_from: (function () { var v = parseFloat(param(n, 'audio_from', 0)); return isFinite(v) && v > 0 ? v : 0; })(),
      audio_mode: String(param(n, 'audio_mode', 'replace') || 'replace'),
      audio_fit: String(param(n, 'audio_fit', 'tail') || 'tail'),
      tool: toolOf(n),
      node_id: id,
      prev_outputs: prevOutputsOf(n)   /* 旧成片 URL → 后端出片成功后安全删磁盘 */
    };
    /* 配方 steps 随节点走：有声明就注入请求体，后端通用解释器按序执行。
       没有声明时后端会退回 tool 的 manifest.recipe.steps 或默认流程。 */
    if (steps) body.steps = steps;
    var endpoint = endpointOf(n);
    try {
      var opts = {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
      };
      if (ctl) opts.signal = ctl.signal;
      var res = await fetch(endpoint, opts);
      var data = await res.json().catch(function () { return {}; });
      if (stale()) return;                         /* 过期响应：直接丢弃，不碰节点 */
      if (!res.ok || !data.videos || !data.videos.length) {
        var d = data.detail; var msg = (d && d.message) || d || ('HTTP ' + res.status);
        throw new Error(String(msg));
      }
      var url = data.videos[0];
      n.url = url;
      n.finalUrl = url;
      if (!Array.isArray(n.images)) n.images = [];
      /* 清掉上一次自动合成留下的成片/封面引用，避免版本无限堆积 */
      n.images = n.images.filter(function (m) { return !(m && m.origin === 'cc-auto'); });
      n.images.push({ url: url, kind: 'video', name: '自动合成·成片', origin: 'cc-auto', ts: Date.now() });
      if (data.images && data.images.length) {
        data.images.forEach(function (img) {
          n.images.push({ url: img, kind: 'image', name: '自动合成·封面', origin: 'cc-auto', ts: Date.now() });
        });
      }
      n._ccComposedSig = sig;
      n.composeOutSig = sig;            /* 落盘：刷新后不再为同一份重拼一遍 */
      n._ccMode = 'out';                /* 成片和当前时间线一致 → 直接播成片（无缝） */
      n._ccFail = null;
      n._ccGuard = null;
      n._ccAutoState = '';
      if (h && h.scheduleSave) h.scheduleSave();
    } catch (err) {
      if (stale()) return;                         /* 过期/被 abort 的请求：不算失败 */
      if (err && err.name === 'AbortError') return;
      n.runError = err && err.message ? err.message : String(err);
      n._ccAutoState = '合成失败';
      /* 同一份内容失败后不再自动重试：改参数（签名变）或点错误条才重来。
         以前这里不留痕，扫描一次排一次，一个必失败的合成会把 ffmpeg 一直打着火。 */
      n._ccFail = { sig: sig, count: ((n._ccFail && n._ccFail.sig === sig) ? n._ccFail.count : 0) + 1 };
      toast('自动合成失败：' + n.runError, true);
      if (h && h.scheduleSave) h.scheduleSave();
    } finally {
      if (composeFlights[id] && composeFlights[id].seq === seq) composeFlights[id].ctl = null;
    }
    var el = document.getElementById('n_' + n.id);
    if (el) {
      updateAutoBadge(n, el);
      if (n._ccMode === 'out') decoratePreview(n, el);   /* 换到成片源继续播 */
    }
  }

  function scheduleCompose(n) {
    var id = String(n.id);
    if (composeTimers[id]) clearTimeout(composeTimers[id]);
    n._ccAutoState = '待合成…';
    var el = document.getElementById('n_' + n.id);
    if (el) updateAutoBadge(n, el);
    var recipe = recipeOf(n);
    var delay = (recipe && recipe.card && Number(recipe.card.debounceMs)) || 1500;
    composeTimers[id] = setTimeout(function () {
      composeTimers[id] = 0;
      var fresh = nodeById(id);
      if (fresh && isComposeNode(fresh)) runCompose(fresh);
    }, delay);
  }

  function updateAutoBadge(n, el) {
    var b = el.querySelector('.cc-auto');
    if (!b) return;
    var s = n._ccAutoState || '';
    var done = cardText(n, 'autoBadge', '✓ 已自动合成');
    var busyTpl = cardText(n, 'autoBusy', '⟳ {state}');
    b.textContent = s ? busyTpl.replace('{state}', s) : done;
    b.classList.toggle('busy', !!s);
  }

  /* ---------- 浏览器端串播器（双缓冲，切段不黑屏） ----------
     一块 <video> 换 src 的代价是：先清画面 → 重新拉流 → 重新解首帧。实测在这个
     卡片里能黑一帧到几百毫秒，两段之间就是明显的「顿一下」。
     改成两块叠放的 <video> 轮转：前台在播时就把下一段 preload 进后台并 seek 到 0，
     首帧先解出来；前台播到只剩 HANDOFF 秒时暂停（停在最后一帧）、后台 play()，
     play() 落地后再交换前后景 —— 任何一帧都有画面，接缝不黑不顿。
     后台绝不提前 play：提前播等于偷偷剪掉开头那几百毫秒。 */

  var HANDOFF = 0.04;   /* 接缝提前量：留一帧给 play()，再短就会切在画面上 */

  /* 预览要播什么：
       out —— 成片已经和当前时间线一致（内容签名对得上），直接播成片。那是一条
              连续文件，片段之间根本没有接缝 —— 这是唯一真正「无缝」的播法。
       seq —— 还在编辑（改了顺序/参数、成片过期），退化成浏览器串播：双缓冲
              按顺序一段段顶上去，切段不黑屏。
     点时间线某段时强制 seq（用户要的就是「从这段开始看」）。 */
  function previewList(n) {
    var clips = n.composeClips || [];
    if (n._ccMode !== 'seq' && n.url && n._ccComposedSig
        && n._ccComposedSig === composeSig(n, clips.slice(0, clipLimitOf(n)))) {
      return { list: [{ url: n.url, name: '成片' }], out: true };
    }
    return { list: clips, out: false };
  }
  function listOf(n) { return previewList(n).list; }

  function markCell(n, idx, total, out) {
    var el = document.getElementById('n_' + n.id); if (!el) return;
    var cells = el.querySelectorAll('.cc-cell');
    cells.forEach(function (c, i) { c.classList.toggle('on', !out && i === idx); });
    var lab = el.querySelector('.cc-pv-idx');
    if (lab) lab.textContent = out ? '成片' : (total ? ((idx + 1) + ' / ' + total) : '0 / 0');
  }

  function deckOf(n, el) {
    var pv = el.querySelector('.cc-preview');
    return pv ? (pv.__deck || null) : null;
  }
  function frontOf(d) { return d.v[d.i]; }
  function backOf(d) { return d.v[1 - d.i]; }

  function syncPlayIcon(n, el) {
    var b = el.querySelector('[data-cc-toggle]');
    if (b) b.textContent = n._ccPlaying === false ? '▶' : '❚❚';
  }

  function stopTick(d) {
    if (d && d.raf) { cancelAnimationFrame(d.raf); d.raf = 0; }
  }

  /* 帧循环：前台播到只剩 HANDOFF 就把后台顶上来。后台标签页里 rAF 会被节流，
     靠两块 video 上的 'ended' 兜底（谁结束都能接上）。 */
  function startTick(n, el) {
    var d = deckOf(n, el); if (!d) return;
    stopTick(d);
    function step() {
      var dd = deckOf(n, el);
      if (!dd || !dd.playing) return;
      var f = frontOf(dd), dur = f.duration;
      if (isFinite(dur) && dur > 0) {
        if (dur - f.currentTime <= HANDOFF) {
          handoff(n, el);
        } else if (Date.now() - dd.savedAt > 400) {
          /* 记住播到哪了：节点 DOM 被基线重绘时能从原位置接着播，不从 0 重来 */
          dd.savedAt = Date.now();
          n._ccAt = f.currentTime;
          n._ccAtUrl = (listOf(n)[dd.idx] || {}).url || '';
        }
      }
      dd.raf = requestAnimationFrame(step);
    }
    d.raf = requestAnimationFrame(step);
  }

  function buildDeck(n, el) {
    var media = el.querySelector('.h3-media');
    if (!media) return null;
    var pv = media.querySelector('.cc-preview');
    if (pv) return pv.__deck || null;
    pv = document.createElement('div');
    pv.className = 'cc-preview';
    /* 两块 video 叠着：前台 .on 盖住后台。后台不设 opacity:0 —— Chrome 会
       把全透明的图层当遮挡物跳过合成，切过去反而要重新起管线（实测多等
       200ms 才出首帧）；只换 z-index 的话后台一直在合成，切过去只差一帧。 */
    pv.innerHTML = '<video class="cc-pv on" muted playsinline preload="auto"></video>'
      + '<video class="cc-pv" muted playsinline preload="auto"></video>'
      + '<div class="cc-pv-bar">'
      + '<button type="button" data-cc-toggle title="播放/暂停">❚❚</button>'
      + '<span class="cc-pv-idx">0 / 0</span>'
      + '<button type="button" data-cc-mute title="静音/有声">🔇</button>'
      + '</div>';
    media.appendChild(pv);

    var vids = pv.querySelectorAll('.cc-pv');
    var d = {
      pv: pv, v: [vids[0], vids[1]], i: 0, idx: -1, out: false, starting: '',
      playing: false, swapping: false, waiting: false, raf: 0, savedAt: 0
    };
    pv.__deck = d;

    d.v.forEach(function (v) {
      /* 后台标签页 / 掉帧时 rAF 可能错过接缝，ended 兜底 */
      v.addEventListener('ended', function () {
        var fresh = nodeById(n.id);
        if (!fresh || !d.playing) return;
        handoff(fresh, document.getElementById('n_' + fresh.id));
      });
      /* 拉流失败也要把等待标记清掉，否则接缝会永远卡在「等 canplay」 */
      v.addEventListener('error', function () { d.waiting = false; d.swapping = false; });
    });

    pv.querySelector('[data-cc-toggle]').addEventListener('click', function (e) {
      e.stopPropagation();
      var fresh = nodeById(n.id); if (!fresh) return;
      var dd = deckOf(fresh, el); if (!dd) return;
      var f = frontOf(dd);
      if (f.paused) {
        var p = f.play(); if (p && p.catch) p.catch(function () {});
        dd.playing = true; fresh._ccPlaying = true;
        if (dd.idx < 0) startClip(fresh, el, 0, true);
        else startTick(fresh, el);
      } else {
        f.pause(); dd.playing = false; fresh._ccPlaying = false;
        stopTick(dd);
      }
      syncPlayIcon(fresh, el);
    });
    pv.querySelector('[data-cc-mute]').addEventListener('click', function (e) {
      e.stopPropagation();
      var dd = deckOf(n, el); if (!dd) return;
      var on = !dd.v[0].muted;
      dd.v.forEach(function (v) { v.muted = on; });
      e.target.textContent = on ? '🔇' : '🔊';
    });
    return d;
  }

  /* 直接切到某一段：用于点击时间线、首帧、以及预加载没赶上时的兜底。
     at > 0 时从该位置续播（节点重绘后恢复播放位置）。 */
  function startClip(n, el, idx, autoplay, at) {
    var d = deckOf(n, el); if (!d) return;
    var list = listOf(n); if (!list.length) return;
    idx = ((idx % list.length) + list.length) % list.length;
    var url = list[idx].url;
    if (d.starting === url) return;      /* 同一段正在起播：扫描重入不能打断 */
    d.starting = url;
    var to = backOf(d), from = frontOf(d);
    var primed = to.getAttribute('src') === url && to.readyState >= 2;
    if (!primed) {
      to.setAttribute('src', url);
      try { to.load(); } catch (_) {}
    }
    to.muted = from.muted;
    var seek = Number(at) || 0;
    if (seek > 0) {
      var apply = function () {
        to.removeEventListener('loadedmetadata', apply);
        try { to.currentTime = seek; } catch (_) {}
      };
      if (to.readyState >= 1) { try { to.currentTime = seek; } catch (_) {} }
      else to.addEventListener('loadedmetadata', apply);
    } else if (to.currentTime > 0.005) {
      try { to.currentTime = 0; } catch (_) {}
    }

    d.idx = idx;
    if (!d.out) n._ccIdx = idx;
    n._ccAt = seek;
    n._ccAtUrl = url;
    markCell(n, idx, list.length, d.out);

    var swap = function () {
      d.starting = '';
      to.classList.add('on'); from.classList.remove('on');
      d.i = 1 - d.i;
      d.playing = autoplay !== false;
      n._ccPlaying = d.playing;
      syncPlayIcon(n, el);
      if (d.playing) startTick(n, el); else stopTick(d);
      primeNext(n, el);
    };
    if (autoplay === false) { try { from.pause(); } catch (_) {} swap(); return; }
    try { from.pause(); } catch (_) {}
    var p = to.play();
    if (p && p.then) p.then(swap).catch(function () {
      d.starting = '';
      d.playing = false; n._ccPlaying = false; syncPlayIcon(n, el);
    });
    else swap();
  }

  /* 控制台/外部兜底：从第 idx 段开始播（会切到串播模式） */
  function playFrom(n, idx, autoplay) {
    var el = document.getElementById('n_' + n.id); if (!el) return;
    n._ccMode = 'seq';
    n._ccIdx = idx;
    decoratePreview(n, el);
  }

  /* 把下一段塞进后台并预解首帧：这是接缝不顿的关键，必须在当前段开播时就做 */
  function primeNext(n, el) {
    var d = deckOf(n, el); if (!d) return;
    var list = listOf(n); if (list.length < 2) return;
    var url = list[(d.idx + 1) % list.length].url;
    var b = backOf(d);
    b.muted = frontOf(d).muted;
    /* 一律重挂一遍：同一段回环时（后台那块刚播过这段）只 seek 到 0 会留下
       没走完的 seek 状态，实测切过去要多等 250ms 才出第一帧；重 load 只要 60ms。 */
    if (b.getAttribute('src') !== url) b.setAttribute('src', url);
    try { b.load(); } catch (_) {}
    var seek0 = function () {
      b.removeEventListener('loadedmetadata', seek0);
      try { b.currentTime = 0; } catch (_) {}
    };
    b.addEventListener('loadedmetadata', seek0);
  }

  /* 接缝：前台停在最后一帧，后台顶上，play() 落地后才交换前后景 */
  function handoff(n, el) {
    var d = deckOf(n, el); if (!d || d.swapping || d.waiting) return;
    var list = listOf(n); if (!list.length) return;
    var f = frontOf(d);
    if (list.length === 1) {                 /* 只有一段（或成片）：原地重播 */
      try { f.currentTime = 0; f.play(); } catch (_) {}
      n._ccAt = 0;
      return;
    }
    var next = (d.idx + 1) % list.length;
    var url = list[next].url;
    var to = backOf(d);
    if (to.getAttribute('src') !== url) {
      /* 预加载没赶上（刚拖动排序完就播到尾）：现在补，等能播再切 */
      d.waiting = true;
      to.setAttribute('src', url);
      try { to.load(); } catch (_) {}
      var once = function () {
        to.removeEventListener('canplay', once);
        d.waiting = false;
        handoff(n, el);
      };
      to.addEventListener('canplay', once);
      return;
    }
    if (to.readyState < 3) {                   /* 解码器没热：等 canplay，别急着黑场 */
      d.waiting = true;
      var once2 = function () {
        to.removeEventListener('canplay', once2);
        d.waiting = false;
        handoff(n, el);
      };
      to.addEventListener('canplay', once2);
      return;
    }
    d.swapping = true;
    try { f.pause(); } catch (_) {}
    if (to.currentTime > 0.005) { try { to.currentTime = 0; } catch (_) {} }
    var swap = function () {
      to.classList.add('on'); f.classList.remove('on');
      d.i = 1 - d.i; d.idx = next;
      if (!d.out) n._ccIdx = next;
      n._ccAt = 0; n._ccAtUrl = url;
      d.swapping = false;
      markCell(n, next, list.length, d.out);
      primeNext(n, el);
      if (d.playing && !d.raf) startTick(n, el);
    };
    var p = to.play();
    if (p && p.then) p.then(swap).catch(function () { d.swapping = false; });
    else swap();
  }

  /* 在 .h3-media 内插入/更新串播层；基线 innerHTML 覆盖后由 MutationObserver 触发重建 */
  function decoratePreview(n, el) {
    var d = buildDeck(n, el);
    if (!d) return;
    var pv = previewList(n);
    var list = pv.list;
    if (!list.length) {
      d.playing = false; stopTick(d);
      try { frontOf(d).pause(); } catch (_) {}
      markCell(n, 0, 0, false);
      return;
    }
    if (d.out !== pv.out) {          /* 成片/串播切换：当前这块的内容已经不对了 */
      d.out = pv.out;
      d.idx = -1;
      d.starting = '';
    }
    var idx = d.out ? 0 : Math.min(Math.max(0, n._ccIdx || 0), list.length - 1);
    var url = list[idx].url;
    var live = frontOf(d).getAttribute('src') || '';
    if (live !== url) {
      /* 刚建好（节点被重绘）时，如果还是同一段就接着播，别从 0 重来 */
      var resume = (live === '' && n._ccAtUrl === url) ? (Number(n._ccAt) || 0) : 0;
      startClip(n, el, idx, n._ccPlaying !== false, resume);
    } else {
      markCell(n, idx, list.length, d.out);
      syncPlayIcon(n, el);
      primeNext(n, el);
      if (n._ccPlaying !== false && !d.raf) startTick(n, el);
    }
  }

  /* ---------- 时间线条 ---------- */

  function decorateStrip(n, el, clips) {
    var card = el.querySelector('.h3-card');
    if (!card) return;

    var wrap = el.querySelector('.cc-strip');
    var outMode = previewList(n).out;      /* 播成片时时间线不再高亮某一段 */
    var sig = clips.map(function (c) { return c.url; }).join('|')
      + '::' + (n.runError || '') + '::' + (n._ccDropped || 0) + '::' + (outMode ? 'out' : 'seq');
    if (wrap && wrap.dataset.sig === sig) return;   /* 没变化，别重建（避免打断播放） */
    if (wrap) wrap.remove();

    var strip = document.createElement('div');
    strip.className = 'cc-strip';
    strip.dataset.sig = sig;
    var limit = clipLimitOf(n);
    var cells = clips.map(function (c, i) {
      var t = thumb(c.url);
      var over = i >= limit;   /* 超过上限的段不参与合成，视觉上标灰 */
      return '<div class="cc-cell' + ((!outMode && i === (n._ccIdx || 0)) ? ' on' : '') + (over ? ' over' : '')
        + '" draggable="true" data-i="' + i + '" data-url="' + esc(c.url) + '" title="'
        + esc(c.name) + (over ? ' · 超出上限，不参与合成' : ' · 点击从这段播放') + '">'
        + '<img src="' + esc(t) + '" alt="" loading="lazy" onerror="this.style.display=\'none\'">'
        + '<span class="cc-no">' + (i + 1) + '</span>'
        + (over ? '<span class="cc-over-tag">不参与</span>' : '')
        + '<button class="cc-del" data-cc-del="' + i + '" title="从合成里移除">×</button>'
        + '</div>';
    }).join('');
    var titleTpl = cardText(n, 'stripTitle', '时间线 · {n} 段');
    var hint = cardText(n, 'stripHint', '点击片段即播 · 拖动排序 · ×移除');
    var emptyHint = cardText(n, 'emptyHint', '把视频片段连到这个节点，会自动按序拼接并预览');
    /* 超限段显式提示：总段数 > 合成上限时，说明只取前 N 段，其余标灰不参与 */
    var limitNote = (clips.length > limit)
      ? '<div class="cc-limit-note">⚠ 共 ' + clips.length + ' 段，仅前 ' + limit
        + ' 段参与合成（上限 ' + limit + ' 段），其余 ' + (clips.length - limit) + ' 段不会合成</div>'
      : '';
    strip.innerHTML = '<div class="cc-strip-head"><span>' + esc(titleTpl.replace('{n}', clips.length))
      + '<em>' + esc(hint) + '</em></span>'
      + '<span class="cc-auto"></span></div>'
      + limitNote
      + (clips.length ? '<div class="cc-cells">' + cells + '</div>'
        : '<div class="cc-empty">' + esc(emptyHint) + '</div>')
      + (n.runError ? '<div class="cc-err" data-cc-retry="1" title="点这里重试合成">'
        + esc(n.runError) + '</div>' : '');

    card.appendChild(strip);
    updateAutoBadge(n, el);

    /* 点片段：从这段开始播；点错误条：重试 */
    strip.addEventListener('click', function (e) {
      var retry = e.target.closest('[data-cc-retry]');
      if (retry) {
        e.stopPropagation();
        var rf = nodeById(n.id); if (!rf) return;
        retryCompose(rf);
        decorateCard(rf);
        return;
      }
      var del = e.target.closest('[data-cc-del]');
      if (del) {
        e.stopPropagation();
        var di = +del.getAttribute('data-cc-del');
        var fresh = nodeById(n.id); if (!fresh) return;
        var gone = fresh.composeClips.splice(di, 1)[0];
        /* 记住「这段是用户剔掉的」：连线还在，不记就会被 syncClips 立刻加回来，
           于是每剔一次都触发一轮重拼（用户看到的正是这个循环）。 */
        if (gone && gone.url) {
          if (!Array.isArray(fresh.composeHidden)) fresh.composeHidden = [];
          if (fresh.composeHidden.indexOf(gone.url) < 0) fresh.composeHidden.push(gone.url);
        }
        if (fresh._ccIdx >= fresh.composeClips.length) fresh._ccIdx = 0;
        scheduleCompose(fresh); save(); decorateCard(fresh);
        return;
      }
      var cell = e.target.closest('.cc-cell');
      if (cell) {
        e.stopPropagation();
        var fresh2 = nodeById(n.id); if (!fresh2) return;
        /* 「从这段开始看」就是串播，不播成片。改完模式让 decoratePreview
           统一去起播（同一条路径，避免双重 startClip 互相打断）。 */
        fresh2._ccMode = 'seq';
        fresh2._ccIdx = +cell.dataset.i;
        decoratePreview(fresh2, el);
      }
    });
    /* 拖动排序 */
    var dragI = -1;
    strip.addEventListener('dragstart', function (e) {
      var cell = e.target.closest('.cc-cell'); if (!cell) return;
      dragI = +cell.dataset.i; e.dataTransfer.effectAllowed = 'move';
    });
    strip.addEventListener('dragover', function (e) {
      if (e.target.closest('.cc-cell')) e.preventDefault();
    });
    strip.addEventListener('drop', function (e) {
      var cell = e.target.closest('.cc-cell'); if (!cell || dragI < 0) return;
      e.preventDefault();
      var to = +cell.dataset.i; if (to === dragI) return;
      var fresh = nodeById(n.id); if (!fresh) return;
      var moved = fresh.composeClips.splice(dragI, 1)[0];
      fresh.composeClips.splice(to, 0, moved);
      fresh._ccIdx = to;   /* 预览跟着被拖动的片段走 */
      scheduleCompose(fresh); save(); decorateCard(fresh);
    });
  }

  function decorateCard(n) {
    var el = document.getElementById('n_' + n.id);
    if (!el || !isComposeNode(n)) return;
    var clips = syncClips(n);
    /* 超限提示在渲染层就算好（不等异步合成），首帧即可显示 */
    n._ccDropped = Math.max(0, clips.length - clipLimitOf(n));
    decoratePreview(n, el);
    decorateStrip(n, el, clips);
    /* 刷新后沿用落盘签名：同一份素材不必再拼一遍 */
    if (!n._ccComposedSig && n.composeOutSig && n.url) n._ccComposedSig = String(n.composeOutSig);
    /* 内容签名变了 → 自动合成（去掉按钮后的核心行为） */
    var sig = composeSig(n, clips);
    if (clips.length && !composeTimers[String(n.id)] && needsCompose(n, sig)) scheduleCompose(n);
  }

  /* 扫描所有可见合成节点卡片 */
  function scan() {
    if (cc.off) return;
    var st = state(); if (!st || !Array.isArray(st.nodes)) return;
    st.nodes.forEach(function (n) {
      var el = document.getElementById('n_' + n.id);
      if (!el || !isComposeNode(n)) return;
      decorateCard(n);
    });
  }

  var pending = 0;
  function schedule() {
    if (pending) return;
    pending = setTimeout(function () { pending = 0; scan(); }, 60);
  }

  /* nodeLayer 内容重建时补一次：基线 renderNodes 用 innerHTML 覆盖，靠 DOM 变更捕获 */
  function boot() {
    injectCss();
    var layer = document.getElementById('nodeLayer') || document.querySelector('.h3-nodes');
    if (layer && window.MutationObserver) {
      var ob = new MutationObserver(schedule);
      ob.observe(layer, { childList: true, subtree: true });
    }
    document.addEventListener('click', schedule, true);
    /* 参数（字幕/帧率/尺寸/转场/封面）也决定成片内容，但改参数不会重建节点
       DOM，光靠 nodeLayer 的 MutationObserver 收不到 —— 结果是「改了参数得手动
       再点一次生成」。参数区写值时发这个信号，扫一遍让签名比对发现变化。 */
    document.addEventListener('canvas:node-params', schedule);
    cc.ready = true;
    scan();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
