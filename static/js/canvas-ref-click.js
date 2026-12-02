/* 完整面板参考缩略图：统一「点击放大 / Shift+点击加进框里」（补丁层 追加）
 *
 * 上游 h3-canvas.js:3783 的 #panelRefs click 是反的：默认点 = 插 <Picture N>，
 * Shift+点 = 预览大图。用户 2026-11-08 定的是默认放大、Shift 才加进提示词框，
 * 且「简化框和大的框交互都一样」（dock 的 .nd-ref 已是这套语义）。
 *
 * 不改基线一行：document capture 截下原始 click——
 *   默认点  → 调 dock 的 previewRef 开同一个大图浮层（两版视觉/交互完全一致）；
 *             dock 未加载时降级为重派 shift+click → 上游 openLightbox
 *   Shift+点→ 重派一个不带 shift 的 click → 上游 insertRefTag（把 <Picture N>
 *             插进提示词框，即"加到框里"），逻辑仍由上游自己维护；
 *             降级时默认点则重派带 shift 的 click 走上游 openLightbox
 * 删除角标 / 添加按钮 / 拖动换顺序（dragstart/drop，不是 click）一律放行。
 * 重派发的事件打 __ndRefSwapped 标记，避免 capture 里二次截获成死循环。
 */
(() => {
  'use strict';

  function codeOf(chip) {
    const k = chip && chip.dataset ? String(chip.dataset.kind || '') : '';
    const idx = chip && chip.dataset ? Number(chip.dataset.refIndex) || 0 : 0;
    return (k === 'video' ? 'V' : k === 'audio' ? 'A' : 'P') + idx;
  }

  /* 上游 title 写的是旧语义（点击插入 / Shift+点击预览），会误导人。
     只改 title，不动 DOM 结构；值比对避免喂给画布上的 MutationObserver。 */
  function rewriteTitles() {
    const strip = document.getElementById('panelRefs');
    if (!strip || !strip.querySelectorAll) return 0;
    let changed = 0;
    strip.querySelectorAll('.h3-ref[data-ref]').forEach(chip => {
      const old = chip.title || '';
      const prefix = `点击放大预览 · Shift+点击加进提示词框（${codeOf(chip)}）`;
      /* 已经是新口径就原样跳过：既不重复写 title（会喂给其它组件的 observer），
         也保住第一次带上的素材名 */
      if (old.indexOf(prefix) === 0) return;
      /* 上游格式：拖动能换顺序 · 点击插入 <Picture 1> · Shift+点击预览 · <名称> */
      const name = (old.split(' · ').pop() || '').trim();
      const next = prefix + ' · 拖动能换顺序' + (name ? ' · ' + name : '');
      if (chip.title !== next) { chip.title = next; changed++; }
    });
    return changed;
  }

  /* h3.html 帮助弹层里还写着旧语义「点缩略图插入 / Shift+点击是预览」。
     上游文件不许改，这里一次性把那条 <li> 改成新口径（值比对，只跑一次）。 */
  function rewriteHelp() {
    const lis = document.querySelectorAll ? document.querySelectorAll('li') : [];
    let changed = 0;
    (lis || []).forEach(li => {
      const old = li.innerHTML || '';
      if (old.indexOf('Shift+点击是预览') === -1) return;
      const next = '<b>参考图</b>：点参考缩略图放大预览；Shift+点击把 '
        + '<code>&lt;Picture N&gt;</code> 插到提示词框（简化框与完整面板一致）。';
      if (old !== next) { li.innerHTML = next; changed++; }
    });
    return changed;
  }

  function onClick(e) {
    if (e && e.__ndRefSwapped) return false;          // 自己重派发的，放行
    const t = e && e.target;
    if (!t || !t.closest) return false;
    const chip = t.closest('#panelRefs .h3-ref[data-ref]');
    if (!chip) return false;
    if (t.closest('[data-ref-del]')) return false;     // 删除角标按上游原样
    if (e.preventDefault) e.preventDefault();
    if (e.stopPropagation) e.stopPropagation();        // 别让上游冒泡监听吃到原始语义
    /* 默认点：优先用 dock 自建的预览浮层，大小两版看到的放大效果完全一致；
       且不会开上游 #lightbox（它一开 hostOf() 就把 dock 藏掉，框会突然消失）。
       dock 组件没加载时退回「重派 shift+click → 上游 openLightbox」。 */
    if (!e.shiftKey && window.__nd && window.__nd.previewRef) {
      window.__nd.previewRef(chip.dataset.ref, chip.dataset.kind || 'image');
      return true;
    }
    /* Shift+点：重派一个不带 shift 的 click，让上游 insertRefTag 把
       <Picture N> 插进它自己的提示词框（"加到框里"） */
    const swapped = new MouseEvent('click', {
      bubbles: true, cancelable: true,
      /* 降级时的默认点要 shift:true 才走上游 openLightbox；
         Shift+点要 shift:false 才走上游 insertRefTag —— 两者都是取反 */
      shiftKey: !e.shiftKey,
      ctrlKey: false, altKey: false, metaKey: false,
      button: 0, detail: 1
    });
    swapped.__ndRefSwapped = true;
    chip.dispatchEvent(swapped);
    return true;
  }

  function boot() {
    if (!document.querySelector('link[data-nd-ref-css]')) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = '/static/css/canvas-ref-click.css?v=' + (window.__ASSET_V__ || '');
      link.dataset.ndRefCss = '1';
      document.head.appendChild(link);
    }
    document.addEventListener('click', onClick, true);
    rewriteTitles();
    rewriteHelp();
    /* renderRefStrip 只在素材签名变化时整块重建，childList 观察成本极低；
       不监听 attributes（我们自己改 title 不能把自己叫醒） */
    if (typeof MutationObserver !== 'undefined') {
      const strip = document.getElementById('panelRefs');
      if (strip) {
        new MutationObserver(() => rewriteTitles())
          .observe(strip, { childList: true, subtree: false });
      }
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();

  /* 测试钩子 */
  window.__ndRefClick = { boot, onClick, rewriteTitles, rewriteHelp, codeOf };
})();
