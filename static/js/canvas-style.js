/* canvas-style.js —— 画面风格 / 角色版式：已废弃（2026-11-24 用户口径）
 *
 * 为什么整层作废
 * --------------
 * 用户口径：「这个风格和排布之前是给 AI 用的，放画布这里没用到，直接废弃。」
 * 原实现有两级作用域（项目级 projectStyleId / 节点级 styleId）、风格词表与角色
 * 版式，生成前由 withStyle() 注入一行 `【画面风格】…`。实际没人选过风格，
 * 注入恒等于空；界面却仍在节点停靠栏、完整面板工具条、快捷键三处露出入口，
 * 造成「看得见、用不上」的误导。故整体废弃。
 *
 * 为什么不直接删文件 / 摘掉 <script>
 * ----------------------------------
 * R3 基线 h3-canvas.js 有三处硬调用，删了会出问题：
 *   - withStyle()：`__styleKit` 不在就原样返回，但完整面板 style 分支会 fallback
 *     往提示词里插一段固定质感词——比没反应更糟，必须让 openNode 存在且为空；
 *   - renderPanel() 末尾的 syncPanel()：留空壳才能在这里摘掉基线的「风格」按钮；
 *   - panelTools 的 'style' 分支：openNode 空实现即可吞掉，不弹窗。
 * 所以本文件保留为**空壳**：所有导出签名都在，行为一律 no-op / 返回原值。
 * canvas-style.css 也不再注入（弹窗与 pill 都没了）。
 *
 * 数据不删（R2）：老画布里已有的 projectStyleId / node.styleId 字段原样留着，
 * 只是不再被读取、不再注入提示词；用户自己清画布时照常随节点删掉。
 * 后端 /api/styles、/api/styles/layout-prompt 亦保留（可能有别的调用方），
 * 只是画布侧不再有人请求。
 */
(function () {
  'use strict';

  /* 把基线 renderPanel 生成的「风格」工具按钮摘掉（基线 R3 不动，只能在这里收）。
     syncPanel 每次 renderPanel 都会喊一声，正好覆盖节点切换与重绘。 */
  function dropLegacyTool() {
    var tools = document.getElementById('panelTools');
    if (!tools) return;
    var btn = tools.querySelector('[data-tool="style"]');
    if (btn) btn.remove();
    var row = document.getElementById('h3StyleRow');
    if (row) row.remove();
  }

  window.__styleKit = {
    /* withStyle() 的入参原样吐回：不再往任何提示词注入风格词 */
    wrap: function (n, text) { return text == null ? '' : text; },
    effective: function () { return null; },
    chipOf: function () { return ''; },

    /* dock 不再渲染风格 pill（pillHtml 返回空 → canvas-node-dock.js 不加这颗） */
    pillHtml: function () { return ''; },
    pillSig: function () { return ''; },

    /* 三个入口全部吞掉：不弹窗、不拉词表、不写任何字段 */
    openProject: function () { },
    openNode: function () { },
    openLayout: function () { },

    /* 基线 renderPanel 调用：只负责清理旧按钮/旧行，不再插入任何东西 */
    syncPanel: function () { dropLegacyTool(); },

    projectStyleId: function () { return ''; },
    setProjectStyleId: function () { },
    styles: function () { return []; },
    layouts: function () { return []; }
  };

  /* 已经渲染出来的浮层/行也要收掉（从旧版本热更新的页面可能还留着） */
  function sweep() {
    dropLegacyTool();
    var modal = document.querySelector('.h3-style-modal');
    if (modal) modal.remove();
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', sweep);
  } else {
    sweep();
  }
})();
