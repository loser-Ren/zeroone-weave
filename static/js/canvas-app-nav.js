/* 画布页左侧菜单重排（独立组件，只在 h3.html 末尾追加一行 script 引入）
 *
 * 红线：不改 h3.html 结构、不改 h3-canvas.js / css 基线（R3）。
 * 做法：运行时读 #side .h3-side-scroll 里现有的 .h3-nav 按钮（保留全部 data-act，
 * 事件委托不变），按「工作台 / 资产」两组重新排序，并补上自建页的导航链接（AI 应用）。
 * 只搬 DOM 节点，不克隆、不重建按钮，所有绑定与折叠逻辑原样有效。
 *
 * 2026-11-14（用户截图「这些有重复就不要显示了」）：侧栏改成纯导航。
 * 生成类入口（图片生成 / 图片编辑 / 音频生成）与「AI 应用」是同一批模型，
 * 新建节点入口（图片 / 音频 / 视频片段 / 提示词）与右下「+」菜单完全重合，
 * 一律从侧栏摘掉；顺手把「+」菜单按素材 / 画布 / 生成分三段，一眼看清。
 */
(function () {
  'use strict';

  function injectStyle() {
    if (document.getElementById('canvasAppNavStyle')) return;
    var s = document.createElement('style');
    s.id = 'canvasAppNavStyle';
    // 组件新增的 <a class="h3-nav"> 与原生 button 视觉对齐（基线样式只认 .h3-nav）
    s.textContent = 'a.h3-nav{text-decoration:none;box-sizing:border-box}' +
      'a.h3-nav[data-appnav-link]{color:inherit}' +
      '.h3-fab-sec{padding:6px 10px 2px;font-size:10.5px;letter-spacing:.08em;' +
      'color:var(--h3-text-3,rgba(255,255,255,.42));pointer-events:none}' +
      '.h3-fab-sec:first-child{padding-top:3px}';
    document.head.appendChild(s);
  }

  /* 「+」菜单是画布内唯一的新建入口：7 项平铺太长，分三段标一下。
     只插只读的标题行，按钮与 data-act 原样不动（事件委托照旧）。 */
  function groupFab() {
    var menu = document.getElementById('fabMenu');
    if (!menu || menu.getAttribute('data-grouped')) return;
    var head = { 'add-image': '素材', 'add-video': '画布', 'add-imagegen': '生成' };
    Object.keys(head).forEach(function (act) {
      var btn = menu.querySelector('[data-act="' + act + '"]');
      if (!btn) return;
      var label = document.createElement('div');
      label.className = 'h3-fab-sec';
      label.textContent = head[act];
      menu.insertBefore(label, btn);
    });
    menu.setAttribute('data-grouped', '1');
  }

  function boot() {
    var scroll = document.querySelector('#side .h3-side-scroll');
    if (!scroll || scroll.getAttribute('data-appnav-done')) return;
    injectStyle();

    // 收集现有按钮（按 data-act / id 索引），保留节点本身。
    // edition-simple.js 用 MutationObserver 持续兜底一个 #assetNav「资产管理」，
    // 与基线的 nav-assets 重复。保留 #assetNav（observer 见它还在就不会重插），
    // 去掉 nav-assets，避免两个同名入口。
    var btns = {};
    scroll.querySelectorAll('.h3-nav').forEach(function (b) {
      btns[b.getAttribute('data-act') || ('#' + b.id)] = b;
    });
    if (btns['#assetNav'] && btns['nav-assets'] && btns['#assetNav'] !== btns['nav-assets']) {
      btns['nav-assets'].remove();
      btns['asset-entry'] = btns['#assetNav'];
    } else {
      btns['asset-entry'] = btns['nav-assets'];
    }
    delete btns['#assetNav'];
    // 原有分组标题先摘掉，由组件统一生成
    scroll.querySelectorAll('.h3-side-group').forEach(function (g) { g.remove(); });

    var ICON = function (body) {
      return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">' + body + '</svg>';
    };
    function link(label, href, icon, title, attrs) {
      var a = document.createElement('a');
      a.className = 'h3-nav';
      a.href = href;
      a.title = title || label;
      a.setAttribute('data-appnav-link', '1');
      if (attrs) {
        Object.keys(attrs).forEach(function (k) { a.setAttribute(k, attrs[k]); });
      }
      a.innerHTML = ICON(icon) + '<span>' + label + '</span>';
      return a;
    }
    function group(name) {
      var d = document.createElement('div');
      d.className = 'h3-side-group';
      d.textContent = name;
      return d;
    }

    // 四组信息架构（与自建页 app-nav.js 一致）
    var sections = [
      { name: '工作台', nodes: [
        btns['nav-here'], btns['nav-list'],
        link('AI 应用', '/apps',
          '<rect x="3" y="3" width="7" height="7" rx="1.6"/><rect x="14" y="3" width="7" height="7" rx="1.6"/><rect x="3" y="14" width="7" height="7" rx="1.6"/><rect x="14" y="14" width="7" height="7" rx="1.6"/>',
          'AI 应用：导入的工作流按分类成应用'),
        /* 设置不再占侧栏（2026-11-15 用户口径「左侧的设置就不要了」）：
           画布页顶栏右列的齿轮「设置」由 canvas-topbar-tools.js 挂，
           点它直接开全局弹窗；Ctrl+, 同样可用。侧栏只负责「去哪里」。 */
      ]},
      { name: '资产', nodes: [
        btns['asset-entry'], btns['nav-prompts'],
      ]},
    ];

    /* 侧栏只放「去哪里」，不再放「建什么」——下面这些入口与别处完全重复：
       - 图片生成 / 图片编辑 / 音频生成：就是「AI 应用」按产物筛过的同一批模型；
       - 图片 / 音频 / 视频片段 / 提示词：右下「+」菜单里一字不差都有。
       两套入口并排时用户要在同义词之间做选择（截图反馈：「这些有重复就不要显示了」），
       而且四项把侧栏撑到要滚动，画布内新建那一组直接被挤出可视区。 */
    ['nav-image', 'nav-edit', 'nav-voice',
      'add-image', 'add-audio', 'add-video', 'add-prompt'].forEach(function (act) {
      if (btns[act]) btns[act].remove();
      delete btns[act];
    });
    // 内置工作流配置已并入应用库：创作组的「AI 应用」就是统一管控入口，
    // 底栏不再追加「配置与偏好」链接，避免同一件事两个入口。

    // 运行时其它脚本（director-link / canvas-v2-link / edition 等）可能也往侧栏
    // 塞 .h3-nav 入口。把它们按「未归类」保底追加，绝不让任何既有入口消失。
    var placed = {};
    sections.forEach(function (sec) {
      sec.nodes.forEach(function (n) { if (n) placed[n] = 1; });
    });
    var extra = [];
    scroll.querySelectorAll('.h3-nav').forEach(function (b) {
      if (!placed[b]) extra.push(b);
    });

    // 清空后按新顺序回填（节点被移动，事件绑定不丢）
    scroll.textContent = '';
    sections.forEach(function (sec) {
      scroll.appendChild(group(sec.name));
      sec.nodes.forEach(function (n) { if (n) scroll.appendChild(n); });
    });
    if (extra.length) {
      scroll.appendChild(group('更多'));
      extra.forEach(function (n) { scroll.appendChild(n); });
    }
    scroll.setAttribute('data-appnav-done', '1');
  }

  // h3 的其它脚本可能也是运行时注入菜单（edition-simple.js 会往 scroll 里塞按钮），
  // 所以晚一点执行，且做幂等；MutationObserver 兜底等侧栏就绪。
  function start() {
    groupFab();
    if (document.querySelector('#side .h3-side-scroll')) boot();
    else {
      var mo = new MutationObserver(function () {
        if (document.querySelector('#side .h3-side-scroll')) { boot(); mo.disconnect(); }
      });
      mo.observe(document.documentElement, { childList: true, subtree: true });
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { setTimeout(start, 0); });
  } else {
    setTimeout(start, 0);
  }
})();
