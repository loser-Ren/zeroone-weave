/* canvas-export-menu.js —— 画布页「更多」里补一条「导出画布包（.zip）」
 *
 * 2026-11-14（用户口径）：导入导出统一走 zip —— 画布列表页的默认导出已经是
 * 「画布 + 引用素材」的 .zip，但画布页的「更多」只有裸 JSON，两边口径不一致。
 * 这里把 .zip 放到 JSON 之上（JSON 留在下面并标明「不含素材」），
 * 全部以补丁层追加，不改基线 h3-canvas.js（R3）。
 */
(function () {
  'use strict';

  function canvasId() {
    var m = location.pathname.match(/\/h3\/([^/?#]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function inject() {
    var menu = document.getElementById('moreMenu');
    if (!menu || menu.querySelector('[data-pt-export]')) return;
    var jsonBtn = menu.querySelector('[data-act="export-canvas"]');
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.setAttribute('data-pt-export', '1');
    btn.innerHTML = '<span>导出画布包</span><em>.zip</em>';
    btn.title = '导出这台画布 + 它引用的全部素材（.zip）';
    btn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      var id = canvasId();
      if (!id) return;
      location.href = '/api/export/all?kind=h3&canvas_ids=' + encodeURIComponent(id);
    });
    if (jsonBtn && jsonBtn.parentNode === menu) {
      menu.insertBefore(btn, jsonBtn);
      // 裸 JSON 不带上素材，标题里说清楚，免得用户导完发现图全缺
      jsonBtn.innerHTML = '<span>导出画布 JSON</span><em>不含素材</em>';
    } else {
      menu.appendChild(btn);
    }
  }

  inject();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', inject);
  }
  window.addEventListener('load', inject);
})();
