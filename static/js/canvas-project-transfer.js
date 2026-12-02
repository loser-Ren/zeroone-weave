/* 项目级 + 单画布「画布 JSON + 资源」导入导出（独立组件，DOM 只追加）
 *
 * 上游 canvas-list.js 只暴露 window.__canvasList 钩子并派发 canvaslist:render 事件，
 * 本组件不碰它的内部状态/导入任务逻辑：
 *   - 导出：GET /api/export/all?kind=h3&project=<name>（项目包）
 *           GET /api/export/all?kind=h3&canvas_ids=<id>（单画布包，卡片左下角常驻按钮）
 *           zip = 完整画布 JSON + 画布引用到的素材，manifest 记录范围
 *   - 导入：POST /api/imports 附 project / project_mode，
 *           复用服务端任务、进度浮窗与导入记录（刷新不丢）
 *
 * 项目归属三种模式：
 *   keep   保持 JSON / 包内 manifest 的分组（项目包换机恢复默认走这条）
 *   target 强制挂到左侧当前选中的项目
 *   clear  全部不分组
 *
 * 能力探测：本版 /api/status、完整版 /api/health 的 features 没有 project-transfer
 * （旧进程）时停用项目级操作，否则旧接口忽略 project 参数会把「导出本项目」
 * 悄悄变成全量导出。两个端点依次尝试，一份组件可同时服务两个仓库。
 */
(() => {
'use strict';

const $ = s => document.querySelector(s);
const MODE_KEY = 'storyboard.importProjectMode';
const MODES = ['keep', 'target', 'clear'];
/* 向上箭头 = 导出（跟右上角「导出」主按钮同一枚图标）。
   原先用向下箭头，视觉上跟「导入」混，已纠正。 */
const EXPORT_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M12 20V9M8 13l4-4 4 4M4 5h16"/></svg>';
const INPUTS = {};
let mode = 'keep';
/* 旧后端会忽略 project 参数：探测到没升级就拦住项目级操作，避免「导出本项目」变成全量导出 */
let backendReady = false;
/* 单画布包需要 canvas-transfer：旧后端会忽略 canvas_ids，静默变成全量导出 */
let canvasReady = false;

try {
  const saved = localStorage.getItem(MODE_KEY);
  if (MODES.includes(saved)) mode = saved;
} catch (e) { }

const hook = () => window.__canvasList;
function activeProject() {
  const h = hook();
  return h ? String(h.activeProject || '') : '';
}
function label(name) {
  const h = hook();
  return h ? h.projectLabel(name) : name;
}
function toast(msg, isErr) {
  const h = hook();
  if (h) h.toast(msg, isErr);
}
function countOf(name) {
  const h = hook();
  return h ? h.canvases.filter(c => String(c.project || '') === name).length : 0;
}
/* 没选中项目时 target 自动退化为 keep，避免把画布导进一个不存在的项目 */
function effectiveMode() {
  return mode === 'target' && !activeProject() ? 'keep' : mode;
}

/* --------------------------- 后端能力探测 --------------------------- */
async function checkBackend() {
  let probed = false;
  for (const url of ['/api/status', '/api/health']) {
    try {
      const res = await fetch(url);
      if (!res.ok) continue;
      const data = await res.json();
      probed = true;
      const features = Array.isArray(data.features) ? data.features : [];
      backendReady = features.includes('project-transfer');
      canvasReady = features.includes('canvas-transfer');
      break;
    } catch (e) { }
  }
  // 两个端点都探不到时不把功能锁死：真出错时接口会自己报错
  if (!probed) { backendReady = true; canvasReady = true; }
  if (!backendReady || !canvasReady) {
    toast('画布服务还是旧进程，项目包 / 单画布包导入导出需重启服务后生效', true);
  }
  refresh();
}

/* ------------------------------- 导出 ------------------------------- */
function exportProject(name) {
  if (!backendReady) { toast('请先重启画布服务，项目包导出需要新版后端', true); return; }
  if (!name) { toast('先在左侧选中一个项目', true); return; }
  const count = countOf(name);
  if (!count) { toast(`项目「${label(name)}」还没有画布，先新建或导入画布`, true); return; }
  toast(`正在打包项目「${label(name)}」的 ${count} 台画布与引用素材…`);
  location.href = `/api/export/all?kind=h3&project=${encodeURIComponent(name)}`;
}

/* 单画布包：完整画布 JSON（节点 / 连线 / 参数 / 日志）+ 它引用的全部素材。
   不含历史版本、快照、备份、任务记录；导入走同一个「导入 zip」入口即可恢复。 */
function exportCanvas(id, title) {
  if (!canvasReady) { toast('请先重启画布服务，单画布包导出需要新版后端', true); return; }
  if (!id) return;
  toast(`正在打包「${title || '画布'}」的完整内容与引用素材…`);
  location.href = `/api/export/all?kind=h3&canvas_ids=${encodeURIComponent(id)}`;
}

/* 从导出菜单里选一台画布：不再强迫用户去 hover 卡片找按钮。
   复用全站站内选择器（canvas-dialog.js），没有该脚本时退回原生 prompt。
   项目选中时把范围收在当前项目；「全部画布」下列出所有画布并标出所属项目。 */
function pickCanvas() {
  if (!canvasReady) { toast('请先重启画布服务，单画布包导出需要新版后端', true); return; }
  const h = hook();
  const all = h && Array.isArray(h.canvases) ? h.canvases : [];
  const proj = activeProject();
  const list = proj ? all.filter(c => String(c.project || '') === proj) : all;
  if (!list.length) {
    toast(proj ? `项目「${label(proj)}」还没有画布` : '还没有画布可导出', true);
    return;
  }
  const items = list.map(c => {
    const owner = String(c.project || '');
    const meta = [];
    if (proj) meta.push(`${(c.node_count || 0)} 节点`);
    else meta.push(owner ? label(owner) : '未分组');
    meta.push(`${c.id.slice(0, 8)}…`);
    return { label: c.title || '未命名画布', meta: meta.join(' · ') };
  });
  const choose = typeof window.siteChoose === 'function'
    ? window.siteChoose({
      title: '导出单台画布',
      message: proj ? `项目「${label(proj)}」里选一台（画布 + 引用素材）`
        : '选一台画布导出（画布 + 引用素材）',
      items,
    })
    : Promise.resolve((() => {
      const answer = prompt(items.map((it, i) => `${i + 1}. ${it.label}（${it.meta}）`).join('\n'));
      const idx = Number(answer) - 1;
      return Number.isInteger(idx) && idx >= 0 && idx < items.length ? idx : null;
    })());
  choose.then(idx => {
    if (idx == null || !list[idx]) return;
    exportCanvas(list[idx].id, list[idx].title);
  });
}

/* 单画布导出入口：封面右下角，默认隐藏、鼠标移到卡片上才浮出。
   hover 操作区那一排已经有 6 颗按钮，再塞一颗会把卡片顶栏撑爆；用户
   2026-11-18 明确「导出按钮在左边都看不到了，还是放到右下吧」——
   放封面右下，跟左上角「段数/节点」徽标对角，深浅主题都用固定亮色。
   DOM 由本组件追加，不改上游 canvas-list.js。 */
function injectCardButtons() {
  document.querySelectorAll('#grid .card[data-id]').forEach(card => {
    const cover = card.querySelector('.card-cover');
    if (!cover || cover.querySelector('.ct-export')) return;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ct-export';
    btn.dataset.ctExport = card.dataset.id;
    btn.innerHTML = EXPORT_ICON + '导出';
    btn.title = '导出这台画布 + 它引用的全部素材（.zip）';
    btn.disabled = !canvasReady;
    btn.addEventListener('click', e => {
      e.preventDefault();
      e.stopPropagation();   // 别触发封面的「打开画布」
      const el = card.querySelector('.card-title');
      exportCanvas(card.dataset.id, el ? el.textContent.trim() : '');
    });
    cover.appendChild(btn);
  });
}

/* ------------------------------- 导入 ------------------------------- */
function mountMenu() {
  const menu = $('#importMenu');
  if (!menu || $('#ptTarget')) return;
  const block = document.createElement('div');
  block.className = 'pt-block';
  block.id = 'ptTarget';
  block.innerHTML = [
    '<small>导入到</small>',
    '<label data-mode="keep"><input type="radio" name="pt-mode" value="keep">保持文件 / 包内分组</label>',
    '<label data-mode="target"><input type="radio" name="pt-mode" value="target">当前项目 <b id="ptCurrentName"></b></label>',
    '<label data-mode="clear"><input type="radio" name="pt-mode" value="clear">不分组</label>',
    '<div class="pt-hint">项目包 / 单画布包 = 完整画布 JSON + 引用素材（.zip）；导入后生成新画布，不含历史记录</div>',
  ].join('');
  const sep = menu.querySelector('.menu-sep');
  if (sep) menu.insertBefore(block, sep); else menu.appendChild(block);
  block.querySelectorAll('input[name="pt-mode"]').forEach(radio => {
    radio.onchange = () => {
      mode = radio.value;
      try { localStorage.setItem(MODE_KEY, mode); } catch (e) { }
      refresh();
    };
  });
}

function mountInputs() {
  [['json', '.json,application/json', true], ['zip', '.zip,application/zip', false]].forEach(
    ([kind, accept, multiple]) => {
      const el = document.createElement('input');
      el.type = 'file';
      el.accept = accept;
      el.multiple = multiple;
      el.hidden = true;
      el.id = `ptFile-${kind}`;
      document.body.appendChild(el);
      el.onchange = e => {
        const files = [...(e.target.files || [])];
        e.target.value = '';
        if (files.length) submitImport(files);
      };
      INPUTS[kind] = el;
    });
}

/* 覆盖原有两项的点击，走带 project 参数的提交；「导入记录」仍由上游处理 */
function overrideActions() {
  const json = document.querySelector('[data-import="json"]');
  const zip = document.querySelector('[data-import="zip"]');
  if (json) json.onclick = () => { $('#importMenu').hidden = true; INPUTS.json.click(); };
  if (zip) zip.onclick = () => { $('#importMenu').hidden = true; INPUTS.zip.click(); };
}

async function submitImport(files) {
  if (!backendReady) {
    toast('画布服务还是旧进程，本次按「保持文件 / 包内分组」导入；重启后可指定目标项目', true);
  }
  const useMode = backendReady ? effectiveMode() : 'keep';
  const project = useMode === 'target' ? activeProject() : '';
  const form = new FormData();
  files.forEach(file => form.append('files', file, file.name));
  form.append('project', project);
  form.append('project_mode', useMode);
  try {
    const res = await fetch('/api/imports', { method: 'POST', body: form });
    let data = null;
    try { data = await res.json(); } catch (e) { }
    if (!res.ok) {
      const detail = data && data.detail;
      const msg = typeof detail === 'string' ? detail
        : (detail && detail.message) || `请求失败（${res.status}）`;
      throw new Error(msg);
    }
    if (data && data.job && hook()) hook().watchImport(data.job);
    toast(`已提交导入：${files.length} 个文件`
      + (project ? ` → 项目「${label(project)}」` : '') + '，后台执行中');
  } catch (err) {
    toast('导入提交失败：' + err.message, true);
  }
}

/* 2026-11-17：侧栏项目行的快捷导出图标已移除——导出统一收口到右上角菜单
   （选中项目后「导出 / 当前项目」即可），不再到处散布导出入口。 */

function refresh() {
  const name = activeProject();
  // 右上角统一导出菜单：主按钮按当前范围，菜单里的「当前项目」项随选中状态启用
  const exBtn = $('#exportBtn');
  if (exBtn) {
    exBtn.title = !backendReady
      ? '重启画布服务后可用：项目包导出需要新版后端'
      : name
        ? `导出项目「${label(name)}」的 ${countOf(name)} 台画布与引用素材（.zip）`
        : '导出全部画布与引用素材（.zip）';
  }
  const exItem = $('#exportProjectItem');
  if (exItem) {
    exItem.disabled = !name || !backendReady || !countOf(name);
    const desc = $('#exportProjectDesc');
    if (desc) {
      desc.textContent = !name ? '先在左侧选中一个项目'
        : !countOf(name) ? `项目「${label(name)}」还没有画布`
        : `导出「${label(name)}」的 ${countOf(name)} 台画布与素材`;
    }
  }
  const exCanvasItem = $('#exportCanvasItem');
  if (exCanvasItem) {
    const h = hook();
    const all = h && Array.isArray(h.canvases) ? h.canvases : [];
    const available = name ? all.filter(c => String(c.project || '') === name) : all;
    exCanvasItem.disabled = !canvasReady || !available.length;
    const desc = $('#exportCanvasDesc');
    if (desc) {
      desc.textContent = !canvasReady ? '旧后端需重启服务'
        : !available.length ? (name ? `项目「${label(name)}」还没有画布` : '还没有画布可导出')
          : name ? `从「${label(name)}」的 ${available.length} 台画布里选`
            : `从 ${available.length} 台画布里选一台`;
    }
  }
  const current = $('#ptCurrentName');
  if (current) current.textContent = name ? label(name) : '（先在左侧选中项目）';
  const targetLabel = document.querySelector('#ptTarget label[data-mode="target"]');
  if (targetLabel) targetLabel.classList.toggle('off', !name || !backendReady);
  const clearLabel = document.querySelector('#ptTarget label[data-mode="clear"]');
  if (clearLabel) clearLabel.classList.toggle('off', !backendReady);
  document.querySelectorAll('#ptTarget input[name="pt-mode"]').forEach(radio => {
    radio.checked = radio.value === effectiveMode();
    radio.disabled = (radio.value === 'target' && !name)
      || (!backendReady && radio.value !== 'keep');
  });
  injectCardButtons();
  document.querySelectorAll('#grid .ct-export').forEach(btn => {
    btn.disabled = !canvasReady;
    btn.title = canvasReady
      ? '导出这台画布的完整 JSON + 它引用的全部素材（.zip）'
      : '重启画布服务后可用：单画布包导出需要新版后端';
  });
}

function init() {
  if (!hook()) return;
  /* 把导出动作暴露给上游画布管理页：它负责右上角统一导出菜单的交互，
     本组件掌握能力探测与项目 / 单画布包口径。exportAll 回落到上游（它知道 KIND）。 */
  window.__canvasTransfer = {
    exportAll() { const h = hook(); if (h && h.exportAll) h.exportAll(); },
    exportProject,
    exportCanvas,
    pickCanvas,
  };
  mountMenu();
  mountInputs();
  overrideActions();
  document.addEventListener('canvaslist:render', refresh);
  refresh();
  checkBackend();
  /* 兜底：卡片是异步渲染的，某些时序下 canvaslist:render 早于本组件注册（或首帧渲染
     在脚本执行前就完成），卡片导出按钮会一直不出现——用户看到的就是「按钮没了」。
     load 后再补一次，并盯着 #grid 的子节点变化（分页 / 搜索 / 切项目都会重排）。 */
  window.addEventListener('load', refresh);
  const grid = document.getElementById('grid');
  if (grid && window.MutationObserver) {
    new MutationObserver(() => injectCardButtons()).observe(grid, { childList: true });
  }
}

init();
})();
