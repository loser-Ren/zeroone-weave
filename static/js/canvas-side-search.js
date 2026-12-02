/* canvas-side-search.js —— 画布左侧「节点」列表的搜索框（不改基线）
 *
 * 背景（2026-11-16）：左侧节点列表在节点多时（截图里 149 个）只能靠「全部 / 视频 /
 * 图片 / 音频 / 文本」五个标签粗筛，想找一个叫「四大天王…」的镜头只能拖滚动条。
 * 这里补一个搜索框，输入即过滤，和标签筛选叠加。
 *
 * 做法（关键）：基线 renderSide() 自己把节点拼成 HTML 写进 #sideClips，且有 sideHTML
 * 缓存；**不能改 h3-canvas.js 去塞过滤逻辑**。本脚本只在 DOM 落地后做后处理：
 * MutationObserver 盯 #sideClips 的 childList，基线重绘一次就重新过滤一次；
 * 输入时不碰数据、不触发基线重绘，只改条目的 display，所以不会和 sideHTML 缓存打架。
 *
 * 行为：
 *   · 搜名称（含显示在列表里的标题）、提示词文本、id、时长；中文 / 英文大小写不敏感；
 *   · 与现有分类标签叠加：先按标签筛，再按关键词筛；
 *   · 空分组标题自动收起；全无匹配显示空态；#sideCount 同步成可见条数；
 *   · Esc 或点 × 清空；清空后完全恢复基线列表（不改任何节点数据）。
 *
 * 约束（AGENTS.md R3 / R10）：h3-canvas.js / h3-canvas.css 一行不改；原生 ES，
 * 无构建链、无 CDN。样式在 canvas-side-search.css，脚本运行时注入 <link>。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.16.1';
  var HOST_SEL = '.h3-side-nodes';
  var CLIPS_SEL = '#sideClips';
  var FIELDS = ['title', 'name', 'text', 'prompt', 'videoPrompt', 'negativePrompt',
    'desc', 'description', 'label', 'category', 'shot', 'episode'];

  var box = null, input = null, wrap = null, clearBtn = null, emptyEl = null, obs = null;
  var query = '';

  /* ------------------------------- 基础工具 ------------------------------- */
  function st() {
    var h = window.__h3;
    if (!h) return null;
    return typeof h.state === 'function' ? h.state() : h.state;
  }
  function nodeById(id) {
    var s = st();
    if (!s) return null;
    var list = s.nodes || [];
    for (var i = 0; i < list.length; i += 1) if (list[i] && list[i].id === id) return list[i];
    return null;
  }

  function injectCss() {
    if (document.querySelector('link[data-side-search-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.setAttribute('data-side-search-css', '1');
    link.href = '/static/css/canvas-side-search.css?v=' + (window.__ASSET_V__ || VERSION);
    (document.head || document.body).appendChild(link);
  }

  function ensureUI() {
    var host = document.querySelector(HOST_SEL);
    if (!host) return false;
    box = document.getElementById('sideClips');
    if (!box) return false;

    if (!wrap || !wrap.isConnected) {
      wrap = document.createElement('div');
      wrap.className = 'ss-search';
      wrap.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"'
        + ' aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/></svg>'
        + '<input type="text" class="ss-input" autocomplete="off" spellcheck="false"'
        + ' aria-label="搜索左侧节点" placeholder="搜索节点 / 提示词">'
        + '<button type="button" class="ss-clear" title="清空搜索（Esc）" aria-label="清空搜索">×</button>';
      /* 放在「节点 N」标题与分类标签之间：计数仍在最上面，搜索框紧随其后 */
      var filter = document.getElementById('sideFilter');
      host.insertBefore(wrap, filter || null);
      input = wrap.querySelector('.ss-input');
      clearBtn = wrap.querySelector('.ss-clear');

      input.addEventListener('input', function () {
        query = String(input.value || '').trim().toLowerCase();
        wrap.classList.toggle('has-q', !!query);
        apply();
      });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          clear();
        } else if (e.key === 'Enter') {
          /* 回车打开第一条可见结果。基线点 clip 只设 selId、未必开面板，
             这里直接走 __h3.openPanel，搜到就能立刻编辑。 */
          e.preventDefault();
          var first = box && box.querySelector('[data-clip]:not(.ss-filtered)');
          if (!first) return;
          if (window.__h3 && typeof window.__h3.openPanel === 'function') {
            window.__h3.openPanel(first.dataset.clip);
          } else if (typeof first.click === 'function') {
            first.click();
          }
        }
      });
      clearBtn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        clear();
        input.focus();
      });
    }
    return true;
  }

  function clear() {
    if (input) input.value = '';
    query = '';
    if (wrap) wrap.classList.remove('has-q');
    apply();
  }

  /* 命中文本：列表里看到的文字 + title 属性 + 节点上的常见文本字段。
     prompt 在基线里可能是 n.prompt / n.text / n.params.prompt，几个都收进来，
     免得「搜提示词搜不到」又要回来补一遍。 */
  function haystack(el, id) {
    var parts = [el.textContent || '', el.getAttribute('title') || '', id || ''];
    var n = nodeById(id);
    if (n) {
      FIELDS.forEach(function (k) {
        var v = n[k];
        if (typeof v === 'string' || typeof v === 'number') parts.push(String(v));
      });
      if (n.params && typeof n.params === 'object') {
        FIELDS.forEach(function (k) {
          var v = n.params[k];
          if (typeof v === 'string' || typeof v === 'number') parts.push(String(v));
        });
      }
      if (Array.isArray(n.segments)) {
        n.segments.forEach(function (seg) {
          if (seg && typeof seg.prompt === 'string') parts.push(seg.prompt);
        });
      }
    }
    return parts.join(' ').toLowerCase();
  }

  function ensureEmpty(show) {
    if (!box) return;
    if (show && !emptyEl) {
      /* 基线自己的空态（没有 data-clip 的 .h3-clip）在时不再叠一层「没有匹配」 */
      if (box.querySelector('.h3-clip:not([data-clip])')) return;
      emptyEl = document.createElement('div');
      emptyEl.className = 'ss-empty';
      emptyEl.textContent = '没有匹配的节点 · 换个关键词试试';
      box.appendChild(emptyEl);
    } else if (!show && emptyEl && emptyEl.isConnected) {
      emptyEl.remove();
    }
  }

  function apply() {
    if (!box) return;
    var kids = Array.prototype.slice.call(box.children);
    var shown = 0, total = 0;
    var groups = [], cur = null;

    kids.forEach(function (el) {
      if (el === emptyEl) return;
      if (el.classList && el.classList.contains('h3-clip-group')) {
        cur = { el: el, has: false };
        groups.push(cur);
        return;
      }
      if (!el.dataset || !el.dataset.clip) return;   /* 基线的空态提示不参与过滤 */
      total += 1;
      var hit = !query || haystack(el, el.dataset.clip).indexOf(query) >= 0;
      el.style.display = hit ? '' : 'none';
      el.classList.toggle('ss-filtered', !hit);
      if (hit) { shown += 1; if (cur) cur.has = true; }
    });

    /* 一个成员都没露出来的分组标题跟着收起，别留一排空标题 */
    groups.forEach(function (g) { g.el.style.display = g.has ? '' : 'none'; });

    ensureEmpty(!!query && total > 0 && shown === 0);

    var count = document.getElementById('sideCount');
    if (count) {
      var text = query ? String(shown) : (total ? String(total) : '');
      if (count.textContent !== text) count.textContent = text;
    }
    return { shown: shown, total: total };
  }

  /* 基线每次 renderSide 重写 innerHTML 后，这里跟着重算一次；
     我们只改 style.display，不会反过来触发 childList 变化 */
  function startObserver() {
    if (obs || !box || typeof MutationObserver === 'undefined') return;
    obs = new MutationObserver(function () { apply(); });
    obs.observe(box, { childList: true });
  }

  function boot() {
    if (window.__sideSearch) return;
    injectCss();
    if (ensureUI()) {
      startObserver();
    } else {
      var n = 0;
      var t = setInterval(function () {
        n += 1;
        if (ensureUI()) { startObserver(); clearInterval(t); }
        else if (n > 60) clearInterval(t);
      }, 100);
    }
    apply();

    window.__sideSearch = {
      version: VERSION,
      search: function (q) {
        if (!ensureUI()) return null;
        startObserver();
        input.value = q == null ? '' : String(q);
        query = String(input.value || '').trim().toLowerCase();
        if (wrap) wrap.classList.toggle('has-q', !!query);
        return apply();
      },
      clear: clear,
      state: function () { return { query: query, result: apply() }; }
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
