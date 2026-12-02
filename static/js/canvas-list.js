/* 画布管理（分镜台专用） */
(() => {
'use strict';

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const KIND = 'h3';

const state = {
  canvases: [],
  activeProject: '',
  search: '',
  trash: [],
  customProjects: [],
};

function toast(msg, isErr) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('err', !!isErr);
  el.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 4200 : 2000);
}

async function api(url, opt = {}) {
  const res = await fetch(url, opt);
  let data = null;
  try { data = await res.json(); } catch (e) { }
  if (!res.ok) {
    const detail = data && data.detail;
    const msg = typeof detail === 'string' ? detail : (detail && detail.message) || `请求失败（${res.status}）`;
    throw new Error(msg);
  }
  return data || {};
}

function timeAgo(ms) {
  const diff = Date.now() - Number(ms || 0);
  if (!ms) return '—';
  if (diff < 60e3) return '刚刚';
  if (diff < 3600e3) return Math.floor(diff / 60e3) + ' 分钟前';
  if (diff < 86400e3) return Math.floor(diff / 3600e3) + ' 小时前';
  if (diff < 30 * 86400e3) return Math.floor(diff / 86400e3) + ' 天前';
  return new Date(Number(ms)).toLocaleDateString('zh-CN');
}

function thumb(url, w = 480) {
  if (!url) return '';
  if (/^\/assets\//.test(url)) return `/api/media-preview?url=${encodeURIComponent(url)}&w=${w}`;
  return url;
}

function loadCustomProjects() {
  try { state.customProjects = JSON.parse(localStorage.getItem('storyboard.projects') || '[]'); }
  catch (e) { state.customProjects = []; }
}

function saveCustomProjects() {
  try { localStorage.setItem('storyboard.projects', JSON.stringify(state.customProjects)); } catch (e) { }
}

/* 项目改名：localStorage 里的项目名 + 该项目每台画布的 project 字段一起改。
   项目没有独立存储，名字就活在这两处，只改一处会「侧栏改名了、卡片还是旧名」。 */
async function renameProject(oldName) {
  const cleanOld = String(oldName || '').trim();
  if (!cleanOld) return;
  const newName = window.sitePrompt
    ? await window.sitePrompt({
      title: '重命名项目', label: '新项目名称', value: projectLabel(cleanOld),
      note: '该项目下的画布会一起改到新名字。', okText: '保存'
    })
    : prompt('新项目名称', cleanOld);
  if (newName === null || !String(newName || '').trim()) return;
  const cleanNew = String(newName).trim();
  if (cleanNew === cleanOld) return;
  if (state.customProjects.includes(cleanNew)) {
    toast('已存在同名项目，换个名字', true); return;
  }
  const targets = state.canvases.filter(c => (c.project || '') === cleanOld);
  try {
    for (const c of targets) {
      await api(`/api/canvases/${encodeURIComponent(c.id)}/meta`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project: cleanNew }),
      });
    }
    const idx = state.customProjects.indexOf(cleanOld);
    if (idx >= 0) state.customProjects[idx] = cleanNew;
    else if (!state.customProjects.includes(cleanNew)) state.customProjects.push(cleanNew);
    saveCustomProjects();
    if (state.activeProject === cleanOld) state.activeProject = cleanNew;
    toast(`已重命名「${projectLabel(cleanOld)}」→「${projectLabel(cleanNew)}」，${targets.length} 台画布已更新`);
    await load();
  } catch (err) { toast('重命名失败：' + err.message, true); }
}

/* 删除项目：不删画布——把它们移回「未分组」，localStorage 里移除该项目名。 */
async function deleteProject(name) {
  const clean = String(name || '').trim();
  if (!clean) return;
  const targets = state.canvases.filter(c => (c.project || '') === clean);
  const ok = window.siteConfirm
    ? await window.siteConfirm({
      title: '删除项目',
      message: `删除项目「${projectLabel(clean)}」？`,
      note: `项目里 ${targets.length} 台画布不会被删除，只会移回「未分组」。`,
      okText: '删除项目', danger: true
    })
    : confirm(`删除项目「${clean}」？画布会移回未分组，不会被删除。`);
  if (!ok) return;
  try {
    for (const c of targets) {
      await api(`/api/canvases/${encodeURIComponent(c.id)}/meta`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project: '' }),
      });
    }
    state.customProjects = state.customProjects.filter(p => p !== clean);
    saveCustomProjects();
    if (state.activeProject === clean) state.activeProject = '';
    toast(`已删除项目「${projectLabel(clean)}」，${targets.length} 台画布移回未分组`);
    await load();
  } catch (err) { toast('删除失败：' + err.message, true); }
}

/* 把单台画布改到另一个项目（或「未分组」）：siteChoose 列出现有项目，
   末尾补一条「未分组」和一条「＋ 新建项目」。 */
async function moveCanvas(canvas) {
  const names = projectNames();
  const items = names.map(n => ({ label: projectLabel(n), meta: n === (canvas.project || '') ? '当前' : '' }));
  items.push({ label: '未分组', meta: '移出所有项目' });
  items.push({ label: '＋ 新建项目…', meta: '输入一个新项目名并移入' });
  const picked = window.siteChoose
    ? await window.siteChoose({ title: '移动到项目', message: `「${canvas.title || '未命名画布'}」移到哪个项目？`, items })
    : null;
  if (picked === null) return;
  let target;
  if (picked === names.length) {
    const typed = window.sitePrompt
      ? await window.sitePrompt({ title: '新建项目', label: '项目名称', placeholder: '例如：普法剧第二季', okText: '创建并移入' })
      : prompt('新项目名称');
    if (typed === null || !String(typed || '').trim()) return;
    target = String(typed).trim();
    if (!state.customProjects.includes(target)) { state.customProjects.push(target); saveCustomProjects(); }
  } else if (picked === names.length + 1) {
    target = '';
  } else {
    target = names[picked];
  }
  if (target === (canvas.project || '')) return;
  try {
    await api(`/api/canvases/${encodeURIComponent(canvas.id)}/meta`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project: target }),
    });
    toast(target ? `已移到「${projectLabel(target)}」` : '已移回未分组');
    await load();
  } catch (err) { toast('移动失败：' + err.message, true); }
}

async function load() {
  const data = await api(`/api/canvases?kind=${KIND}`);
  state.canvases = Array.isArray(data.canvases) ? data.canvases : [];
  const trash = await api(`/api/canvases/trash?kind=${KIND}`);
  state.trash = Array.isArray(trash.canvases) ? trash.canvases : [];
  renderSide();
  renderGrid();
  $('#trashCount').textContent = state.trash.length;
}

function projectNames() {
  const names = new Set(state.customProjects);
  state.canvases.forEach(c => { if (c.project) names.add(c.project); });
  return [...names].sort((a, b) => a.localeCompare(b, 'zh-CN'));
}

/* 旧工程用 24~32 位十六进制串当项目 id：显示成短名，避免侧边栏被撑爆 */
function projectLabel(name) {
  if (/^[0-9a-f]{24,}$/i.test(name)) return '项目 ' + name.slice(0, 8);
  return name;
}

function renderSide() {
  $('#projectAllCount').textContent = state.canvases.length;
  $('#projectAll').classList.toggle('on', !state.activeProject);
  const box = $('#projectList');
  box.innerHTML = projectNames().map(name => {
    const count = state.canvases.filter(c => (c.project || '') === name).length;
    return `<div class="project-row ${state.activeProject === name ? 'on' : ''}" data-project-row="${esc(name)}">
      <button class="side-item project-jump ${state.activeProject === name ? 'on' : ''}" data-project="${esc(name)}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2z"/></svg>
        <span>${esc(projectLabel(name))}</span><em>${count}</em>
      </button>
      <button class="project-mgmt" data-project-rename="${esc(name)}" title="重命名项目">✎</button>
      <button class="project-mgmt" data-project-del="${esc(name)}" title="删除项目（画布移回未分组）">🗑</button>
    </div>`;
  }).join('');
  box.querySelectorAll('.project-jump').forEach(btn => {
    btn.onclick = () => { state.activeProject = btn.dataset.project; renderSide(); renderGrid(); };
  });
  box.querySelectorAll('[data-project-rename]').forEach(btn => {
    btn.onclick = e => { e.stopPropagation(); renameProject(btn.dataset.projectRename); };
  });
  box.querySelectorAll('[data-project-del]').forEach(btn => {
    btn.onclick = e => { e.stopPropagation(); deleteProject(btn.dataset.projectDel); };
  });
  $('#boardTitle').textContent = state.activeProject ? projectLabel(state.activeProject) : '全部画布';
  // 项目级导入导出组件（独立 JS）靠这个事件在侧栏重建后重新注入导出按钮
  document.dispatchEvent(new CustomEvent('canvaslist:render'));
}

function visibleCanvases() {
  const q = state.search.trim().toLowerCase();
  return state.canvases.filter(c => {
    if (state.activeProject && (c.project || '') !== state.activeProject) return false;
    if (q && !String(c.title || '').toLowerCase().includes(q)) return false;
    return true;
  });
}

function renderGrid() {
  /* state.search 是唯一真相：框里出现的任何不是它写进去的字（浏览器还原、宿主壳
     补写、输入法残留）都在这里被抹掉，不至于「默认就在搜上一次的词」。 */
  const q = $('#searchInput');
  if (q && q.value !== state.search) q.value = state.search;
  const list = visibleCanvases();
  $('#boardCount').textContent = `${list.length} 台`;
  $('#emptyState').hidden = list.length > 0;
  const grid = $('#grid');
  grid.innerHTML = list.map(c => {
    const cover = thumb(c.cover, 520);
    const pos = coverPositionStyle(c.cover_position);
    return `<article class="card" data-id="${esc(c.id)}">
      <div class="card-cover" data-open="${esc(c.id)}">
        ${cover ? `<img src="${esc(cover)}" alt="" loading="lazy" style="${pos}" onerror="this.remove()">`
                : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M9 5v14M15 5v14M3 10h18"/></svg>`}
        <div class="cover-badge">${c.shots || 0} 段 · ${c.node_count || 0} 节点</div>
      </div>
      <div class="card-body">
        <div class="card-title" data-rename="${esc(c.id)}" title="双击重命名">${c.pinned ? '<span class="pin">★ </span>' : ''}${esc(c.title || '未命名画布')}</div>
        <div class="card-meta">
          <span>${timeAgo(c.updated_at)}</span><i class="dot"></i>
          <span>${c.project ? esc(projectLabel(c.project)) : '未分组'}</span>
          <div class="spacer" style="flex:1"></div>
          <div class="card-actions">
            <button class="btn" data-open="${esc(c.id)}">打开</button>
            <button class="btn" data-setcover="${esc(c.id)}" title="自选封面图">封面</button>
            <button class="btn" data-move="${esc(c.id)}" title="改所属项目">移动</button>
            <button class="btn" data-pin="${esc(c.id)}" title="置顶">${c.pinned ? '取消置顶' : '置顶'}</button>
            <button class="btn" data-dup="${esc(c.id)}">复制</button>
            <button class="btn danger" data-del="${esc(c.id)}">删除</button>
          </div>
        </div>
      </div>
    </article>`;
  }).join('');

  grid.querySelectorAll('[data-open]').forEach(el => {
    el.onclick = () => { location.href = `/h3/${encodeURIComponent(el.dataset.open)}`; };
  });
  grid.querySelectorAll('[data-setcover]').forEach(el => {
    el.onclick = e => {
      e.stopPropagation();
      const canvas = state.canvases.find(item => item.id === el.dataset.setcover);
      if (canvas) openCoverDialog(canvas);
    };
  });
  grid.querySelectorAll('[data-move]').forEach(el => {
    el.onclick = e => {
      e.stopPropagation();
      const canvas = state.canvases.find(item => item.id === el.dataset.move);
      if (canvas) moveCanvas(canvas);
    };
  });
  grid.querySelectorAll('[data-dup]').forEach(el => {
    el.onclick = async () => {
      try {
        const data = await api(`/api/canvases/${encodeURIComponent(el.dataset.dup)}/duplicate`, { method: 'POST' });
        toast('已复制画布');
        await load();
        if (data.canvas) location.href = `/h3/${data.canvas.id}`;
      } catch (err) { toast('复制失败：' + err.message, true); }
    };
  });
  grid.querySelectorAll('[data-del]').forEach(el => {
    el.onclick = async () => {
      const ok = window.siteConfirm
        ? await window.siteConfirm({
          title: '移入回收站',
          message: '把这块画布移入回收站？',
          note: '画布里的素材不会被删除，之后能在回收站恢复。',
          okText: '移入回收站'
        })
        : confirm('移入回收站？画布里的素材不会被删除。');
      if (!ok) return;
      try {
        await api(`/api/canvases/${encodeURIComponent(el.dataset.del)}`, { method: 'DELETE' });
        toast('已移入回收站');
        await load();
      } catch (err) { toast('删除失败：' + err.message, true); }
    };
  });
  grid.querySelectorAll('[data-pin]').forEach(el => {
    el.onclick = async () => {
      const canvas = state.canvases.find(item => item.id === el.dataset.pin);
      if (!canvas) return;
      try {
        await api(`/api/canvases/${encodeURIComponent(canvas.id)}/meta`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pinned: !canvas.pinned }),
        });
        await load();
      } catch (err) { toast('操作失败：' + err.message, true); }
    };
  });
  grid.querySelectorAll('[data-rename]').forEach(el => {
    el.ondblclick = () => startRename(el);
  });
}

function startRename(el) {
  const id = el.dataset.rename;
  const old = el.textContent.replace('★ ', '').trim();
  const input = document.createElement('input');
  input.className = 'card-title-input';
  input.value = old;
  el.replaceWith(input);
  input.focus(); input.select();
  const commit = async () => {
    const value = input.value.trim();
    if (!value || value === old) { renderGrid(); return; }
    try {
      await api(`/api/canvases/${encodeURIComponent(id)}/meta`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: value }),
      });
      toast('已重命名');
    } catch (err) { toast('重命名失败：' + err.message, true); }
    await load();
  };
  input.onblur = commit;
  input.onkeydown = e => {
    if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
    if (e.key === 'Escape') { input.onblur = null; renderGrid(); }
  };
}

async function createCanvas() {
  // 站内输入弹窗（原生 prompt 是浏览器顶部一条白条，和深色界面两个世界）
  const title = window.sitePrompt
    ? await window.sitePrompt({
      title: '新建画布', label: '画布名称', value: '画布',
      note: '建好后直接进分镜台，名字随时能改。', okText: '创建'
    })
    : prompt('画布名称', '画布');
  if (title === null) return;
  try {
    const data = await api('/api/canvases', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: title.trim() || '画布', kind: KIND, icon: '🎬', project: state.activeProject || undefined }),
    });
    if (data.canvas) location.href = `/h3/${data.canvas.id}`;
  } catch (err) { toast('新建失败：' + err.message, true); }
}

function renderTrash() {
  const box = $('#trashList');
  if (!state.trash.length) {
    box.innerHTML = '<div class="empty" style="padding:40px 0"><b>回收站是空的</b><small>删除的画布会在这里保留 30 天</small></div>';
    return;
  }
  box.innerHTML = state.trash.map(c => `<div class="trash-row">
    <span>${esc(c.title || '未命名画布')}</span>
    <small>${timeAgo(c.deleted_at)}删除 · ${c.node_count} 节点</small>
    <button class="btn" data-restore="${esc(c.id)}">恢复</button>
    <button class="btn danger" data-purge="${esc(c.id)}">彻底删除</button>
  </div>`).join('');
  box.querySelectorAll('[data-restore]').forEach(el => {
    el.onclick = async () => {
      try {
        await api(`/api/canvases/${encodeURIComponent(el.dataset.restore)}/restore`, { method: 'POST' });
        toast('已恢复');
        await load(); renderTrash();
      } catch (err) { toast('恢复失败：' + err.message, true); }
    };
  });
  box.querySelectorAll('[data-purge]').forEach(el => {
    el.onclick = async () => {
      const ok = window.siteConfirm
        ? await window.siteConfirm({
          title: '彻底删除画布',
          message: '这块画布和它的节点会从磁盘移除，无法恢复。',
          okText: '彻底删除', danger: true
        })
        : confirm('彻底删除后不可恢复，确定？');
      if (!ok) return;
      try {
        await api(`/api/canvases/${encodeURIComponent(el.dataset.purge)}/purge`, { method: 'DELETE' });
        toast('已彻底删除');
        await load(); renderTrash();
      } catch (err) { toast('删除失败：' + err.message, true); }
    };
  });
}

/* 搜索框只认「用户当场敲的字」：浏览器的表单状态还原（刷新 / 后退 / 宿主壳恢复
   标签页）会把上次的值直接写回 input，而且**不派发 input 事件** —— oninput 读不到、
   state.search 也就没动，屏幕上于是变成「默认就在搜『新助手』」。
   autocomplete="off" 只挡后退导航，刷新照样还原（Chromium 长期行为）。
   下面在「脚本启动 / DOMContentLoaded / load / bfcache 恢复」四个点各扫一次：
   只要用户没在本次页面里敲过字，就把框里冒出来的值清掉并重绘。 */
let searchTouched = false;
function resetRestoredSearch() {
  const q = $('#searchInput');
  if (!q || searchTouched || !q.value) return false;
  q.value = '';
  state.search = '';
  renderGrid();
  return true;
}

function bind() {
  $('#createBtn').onclick = createCanvas;
  $('#emptyCreate').onclick = createCanvas;
  $('#searchInput').oninput = e => {
    searchTouched = true;
    state.search = e.target.value;
    renderGrid();
  };
  $('#projectAll').onclick = () => { state.activeProject = ''; renderSide(); renderGrid(); };
  $('#newProjectBtn').onclick = async () => {
    const name = window.sitePrompt
      ? await window.sitePrompt({
        title: '新建项目', label: '项目名称', placeholder: '例如：普法剧第二季',
        note: '项目只是画布的分组，随时能重命名。', okText: '创建'
      })
      : prompt('新项目名称');
    if (!name || !name.trim()) return;
    const clean = name.trim();
    if (!state.customProjects.includes(clean)) {
      state.customProjects.push(clean);
      saveCustomProjects();
    }
    state.activeProject = clean;
    renderSide(); renderGrid();
  };
  $('#trashEntry').onclick = () => { renderTrash(); $('#trashPanel').hidden = false; };
  $('#trashClose').onclick = () => { $('#trashPanel').hidden = true; };
  /* 导入的默认口径是 .zip 包（画布 + 素材一起）：主按钮直接开 zip 选择器，
     JSON 降级成「更多」里的高级项，别让用户默认挑到一个不带素材的格式。 */
  $('#importBtn').onclick = () => $('#importZip').click();
  $('#importMoreBtn').onclick = e => {
    e.stopPropagation();
    const menu = $('#importMenu');
    menu.hidden = !menu.hidden;
    e.currentTarget.setAttribute('aria-expanded', menu.hidden ? 'false' : 'true');
  };
  document.addEventListener('click', e => {
    if (!e.target.closest('.menu-wrap')) {
      $('#importMenu').hidden = true;
      const caret = $('#importMoreBtn');
      if (caret) caret.setAttribute('aria-expanded', 'false');
      $('#exportMenu').hidden = true;
      const exCaret = $('#exportMoreBtn');
      if (exCaret) exCaret.setAttribute('aria-expanded', 'false');
    }
  });
  document.querySelectorAll('[data-import]').forEach(el => {
    el.onclick = () => {
      $('#importMenu').hidden = true;
      const action = el.dataset.import;
      if (action === 'zip') $('#importZip').click();
      else if (action === 'history') openHistory();
      else $('#importFile').click();
    };
  });

  $('#importFile').onchange = async e => {
    const files = [...(e.target.files || [])];
    e.target.value = '';
    if (!files.length) return;
    await submitImport(files);
  };

  $('#importZip').onchange = async e => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    await submitImport([file]);
  };

  /* 右上角统一导出菜单：主按钮按「默认口径」走（选了项目导本项目，否则导全部），
     小箭头展开换范围。真正的导出动作由 canvas-project-transfer 组件提供（它掌握
     能力探测与项目/单画布包口径）；组件缺席时退回全量导出的兜底。 */
  const exportDefault = () => {
    const t = window.__canvasTransfer;
    const proj = state.activeProject;
    if (t && proj) { t.exportProject(proj); return; }
    if (t) { t.exportAll(); return; }
    toast('正在打包全部画布与素材，文件较大时请稍候…');
    location.href = '/api/export/all?kind=' + KIND;
  };
  $('#exportBtn').onclick = exportDefault;
  $('#exportMoreBtn').onclick = e => {
    e.stopPropagation();
    const menu = $('#exportMenu');
    menu.hidden = !menu.hidden;
    e.currentTarget.setAttribute('aria-expanded', menu.hidden ? 'false' : 'true');
  };
  document.querySelectorAll('#exportMenu [data-export]').forEach(el => {
    el.onclick = () => {
      if (el.disabled) return;
      $('#exportMenu').hidden = true;
      $('#exportMoreBtn').setAttribute('aria-expanded', 'false');
      const scope = el.dataset.export;
      const t = window.__canvasTransfer;
      if (scope === 'project') {
        if (t && state.activeProject) t.exportProject(state.activeProject);
        return;
      }
      if (scope === 'canvas') {
        if (t && t.pickCanvas) t.pickCanvas();
        return;
      }
      // all
      if (t) t.exportAll();
      else { toast('正在打包全部画布与素材…'); location.href = '/api/export/all?kind=' + KIND; }
    };
  });

  $('#dockClose').onclick = () => {
    clearTimeout(dockTimer);
    dockTimer = null;
    $('#importDock').hidden = true;
  };

  // 换封面弹窗
  $('#cmClose').onclick = closeCoverDialog;
  $('#cmCancel').onclick = closeCoverDialog;
  $('#cmSave').onclick = saveCover;
  $('#cmAuto').onclick = resetCover;
  bindCoverCrop();
  $('#cmFile').onchange = function () {
    const file = this.files && this.files[0];
    this.value = '';
    if (file) uploadCoverFile(file);
  };
  $('#coverModal').addEventListener('mousedown', e => {
    if (e.target.id === 'coverModal') closeCoverDialog();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('#coverModal').hidden) closeCoverDialog();
  });
  $('#dockHistory').onclick = () => openHistory();
  $('#historyClose').onclick = () => { $('#historyPanel').hidden = true; };
}

/* ------------------------------ 导入任务 ------------------------------ */

const IMPORT_LABEL = {
  json: '画布 JSON', package: '全量包',
  queued: '排队中', running: '导入中', succeeded: '已完成', partial: '部分完成', failed: '失败',
};
let importTimer = null;
let dockTimer = null;
let watchingJob = '';

async function submitImport(files) {
  const form = new FormData();
  files.forEach(file => form.append('files', file, file.name));
  try {
    const data = await api('/api/imports', { method: 'POST', body: form });
    if (data.job) {
      toast(`已提交导入任务：${files.length} 个文件，后台执行中`);
      watchImport(data.job);
    }
  } catch (err) {
    toast('导入提交失败：' + err.message, true);
  }
}

function watchImport(job) {
  watchingJob = job.id;
  clearTimeout(dockTimer);
  dockTimer = null;
  renderDock(job);
  $('#importDock').hidden = false;
  clearInterval(importTimer);
  importTimer = setInterval(async () => {
    if (!watchingJob) return;
    try {
      const data = await api('/api/imports/' + encodeURIComponent(watchingJob));
      const current = data.job;
      renderDock(current);
      if (['succeeded', 'partial', 'failed'].includes(current.status)) {
        clearInterval(importTimer);
        importTimer = null;
        const ok = current.status !== 'failed';
        if (ok) {
          toast(`导入完成：${current.imported} 台画布`
            + (current.failed ? `，${current.failed} 项失败` : '')
            + (current.assets ? `，${current.assets} 个素材` : ''));
          // 成功/部分成功：留 6 秒给用户看清条数，然后自己收起来。
          // 失败态不自动关——错误原因要留在屏幕上等用户读。
          clearTimeout(dockTimer);
          dockTimer = setTimeout(() => { $('#importDock').hidden = true; }, 6000);
        } else {
          toast('导入失败：' + (current.error || '未知错误'), true);
        }
        await load();
      }
    } catch (err) {
      clearInterval(importTimer);
      importTimer = null;
    }
  }, 900);
}

function renderDock(job) {
  const dock = $('#importDock');
  dock.hidden = false;
  dock.classList.toggle('done', job.status === 'succeeded' || job.status === 'partial');
  dock.classList.toggle('error', job.status === 'failed');
  const total = Number(job.total || 0);
  const processed = Number(job.processed || 0);
  let percent = total ? Math.round(Math.min(1, processed / total) * 100) : 0;
  if (job.status === 'succeeded') percent = 100;
  if (job.status === 'queued') percent = 0;
  // 解包完成后还要重建索引，未真正结束前不显示 100%
  if (job.status === 'running' && percent >= 100) percent = 99;
  $('#dockTitle').textContent = `${IMPORT_LABEL[job.kind] || '导入'} · ${IMPORT_LABEL[job.status] || job.status}`;
  $('#dockPct').textContent = percent + '%';
  $('#dockBar').style.width = Math.max(percent, job.status === 'running' ? 4 : 0) + '%';
  const bits = [];
  if (total) bits.push(`进度 ${processed}/${total}`);
  if (job.imported) bits.push(`画布 ${job.imported}`);
  if (job.assets) bits.push(`素材 ${job.assets}`);
  if (job.failed) bits.push(`失败 ${job.failed}`);
  if (job.project) bits.push(`项目 ${job.project}`);
  if (job.current) bits.push(job.current);
  if (job.error) bits.push(job.error);
  $('#dockMeta').textContent = bits.join(' · ') || (job.sources || []).join('、');
}

async function openHistory() {
  try {
    const data = await api('/api/imports?limit=100&items=true');
    renderHistory(data.jobs || []);
    $('#historyPanel').hidden = false;
  } catch (err) {
    toast('读取导入记录失败：' + err.message, true);
  }
}

function renderHistory(jobs) {
  const box = $('#historyList');
  if (!jobs.length) {
    box.innerHTML = '<div class="empty" style="padding:40px 0"><b>还没有导入记录</b><small>导入画布或全量包后，这里会保留服务端的执行结果</small></div>';
    return;
  }
  box.innerHTML = jobs.map(job => {
    const items = job.items || [];
    const failedItems = items.filter(item => item.status === 'failed');
    return `<div class="history-row" data-job="${esc(job.id)}">
      <div class="history-top">
        <i class="status-dot ${esc(job.status)}"></i>
        <b>${esc(IMPORT_LABEL[job.kind] || job.kind)} · ${esc(IMPORT_LABEL[job.status] || job.status)}</b>
        <span style="color:var(--text3);font-size:11px">${timeAgo(job.created_at)}</span>
        <div class="history-actions">
          <button class="btn" data-detail>详情</button>
          <button class="btn danger" data-del>删除记录</button>
        </div>
      </div>
      <div class="history-sub">
        <span>${esc((job.sources || []).join('、'))}</span>
        <span>画布 ${job.imported || 0}${job.failed ? ` / 失败 ${job.failed}` : ''}</span>
        ${job.assets ? `<span>素材 ${job.assets}</span>` : ''}
        ${job.project ? `<span>目标项目 ${esc(job.project)}</span>` : ''}
        ${job.source_project && job.source_project !== job.project ? `<span>包内项目 ${esc(job.source_project)}</span>` : ''}
        ${job.status === 'running' && job.total ? `<span>${job.processed || 0}/${job.total}</span>` : ''}
        ${job.error ? `<span style="color:var(--danger)">${esc(job.error)}</span>` : ''}
      </div>
      <div class="history-items" hidden>
        ${items.length ? items.slice(0, 60).map(item => `<div>
          <em>${item.status === 'succeeded' ? '✓' : '✗'}</em>
          <span title="${esc(item.error || item.title || item.name)}">${esc(item.title || item.name)}${item.error ? ' · ' + esc(item.error) : ''}</span>
        </div>`).join('') : '<div><em>—</em><span>没有单项明细</span></div>'}
        ${failedItems.length > 60 ? `<div><em>…</em><span>另外 ${failedItems.length - 60} 条</span></div>` : ''}
      </div>
    </div>`;
  }).join('');

  box.querySelectorAll('[data-job]').forEach(row => {
    const jobId = row.dataset.job;
    row.querySelector('[data-detail]').onclick = () => {
      const detail = row.querySelector('.history-items');
      detail.hidden = !detail.hidden;
    };
    row.querySelector('[data-del]').onclick = async () => {
      const ok = window.siteConfirm
        ? await window.siteConfirm({
          title: '删除导入记录',
          message: '删除这条导入记录？',
          note: '只删记录，已经导入的画布与素材不受影响。',
          okText: '删除记录', danger: true
        })
        : confirm('删除这条导入记录？只会删除记录，不影响已导入的画布与素材。');
      if (!ok) return;
      try {
        await api('/api/imports/' + encodeURIComponent(jobId), { method: 'DELETE' });
        await openHistory();
      } catch (err) { toast('删除失败：' + err.message, true); }
    };
  });
}

async function resumeActiveImports() {
  try {
    const data = await api('/api/imports/active');
    const job = (data.jobs || [])[0];
    if (job) {
      toast('发现未完成的导入任务，已恢复进度显示');
      watchImport(job);
    }
    // 已结束的任务只在「导入记录」里留档，不再刷新页面就弹一次浮窗：
    // 用户反馈过「导完十分钟内每次回列表都弹一遍」。
  } catch (err) { }
}

/* 版本号与作者以服务端为准（/api/status），HTML 里只放兜底文案：
   接口挂了页面也能看出是哪个版本、谁做的。 */
async function loadAbout() {
  try {
    const info = await api('/api/status');
    const ver = $('#appVersion');
    const author = $('#appAuthor');
    if (ver && info.version) ver.textContent = 'v' + info.version;
    if (author && info.author) author.textContent = info.author;
  } catch (err) { }
}

/* ------------------------- 画布封面自选 -------------------------
   封面默认由后端从节点推导（canvas_cover）；这里允许用户上传一张图或从
   画布已有图片素材里挑一张，写到 canvas.cover。后端 record() 优先读它，
   传空串即清掉自选封面、回到自动推导。 */
const coverState = { id: '', picked: '', current: '', choices: [], position: { x: 50, y: 50 }, full: false };

// 取景位置存成 CSS object-position 的百分比（后端也按这个格式校验）。
function parseCoverPosition(value) {
  const m = /^\s*(\d{1,3}(?:\.\d+)?)\s*%\s+(\d{1,3}(?:\.\d+)?)\s*%\s*$/.exec(String(value || ''));
  if (!m) return { x: 50, y: 50 };
  const pct = v => Math.min(100, Math.max(0, Number(v)));
  return { x: pct(m[1]), y: pct(m[2]) };
}

function positionString() {
  return `${Math.round(coverState.position.x)}% ${Math.round(coverState.position.y)}%`;
}

function coverPositionStyle(value) {
  return value ? `object-position:${esc(value)}` : '';
}

function coverUrl(x) {
  if (typeof x === 'string') return x;
  if (x && typeof x === 'object') return String(x.url || x.path || x.src || '');
  return '';
}

function collectCoverSources(full) {
  const out = [];
  const seen = new Set();
  const push = (url, label) => {
    const u = String(url || '').trim();
    // 封面最终交给 <img>，视频 URL 在这里显示不出来，只列图片
    if (!u || !/\.(png|jpe?g|webp|gif|bmp|avif)(\?|$)/i.test(u.split('#')[0]) || seen.has(u)) return;
    seen.add(u);
    out.push({ url: u, label });
  };
  push(full && full.cover, '当前封面');
  for (const node of (full && full.nodes) || []) {
    if (!node || typeof node !== 'object') continue;
    for (const seg of (node.segments || [])) {
      if (!seg || typeof seg !== 'object') continue;
      push(coverUrl(seg.result), '生成结果');
      for (const it of (seg.results || [])) push(coverUrl(it), '生成结果');
    }
    for (const img of (node.images || [])) {
      if (img && (typeof img !== 'object' || img.kind !== 'audio')) push(coverUrl(img), '画布素材');
    }
  }
  return out;
}

function applyCoverPosition() {
  $('#cmCropImg').style.objectPosition = positionString();
}

function paintCoverPreview() {
  const url = coverState.picked || coverState.current;
  const box = $('#cmCrop');
  const img = $('#cmCropImg');
  img.onerror = () => { box.classList.add('empty'); img.removeAttribute('src'); };
  box.classList.toggle('empty', !url);
  if (url) img.src = thumb(url, 600);
  else img.removeAttribute('src');
  applyCoverPosition();
  $('#cmSave').disabled = !coverState.picked;
}

// 拖动取景：object-position 的 100% 正好对应「图片比 16:9 框多出来的那一段」，
// 所以拖动的像素位移可以直接换算成百分比；哪一边没被裁就锁住哪一边。
function bindCoverCrop() {
  const box = $('#cmCrop');
  const img = $('#cmCropImg');
  const clampPct = v => Math.min(100, Math.max(0, v));
  let drag = null;

  box.addEventListener('pointerdown', e => {
    if (box.classList.contains('empty') || box.classList.contains('full')) return;
    if (!img.naturalWidth) return;
    const w = box.clientWidth, h = box.clientHeight;
    const imageRatio = img.naturalWidth / img.naturalHeight;
    const boxRatio = w / h;
    const ox = imageRatio > boxRatio ? imageRatio / boxRatio - 1 : 0;
    const oy = imageRatio < boxRatio ? boxRatio / imageRatio - 1 : 0;
    if (ox <= 0 && oy <= 0) return;
    drag = { sx: e.clientX, sy: e.clientY, px: coverState.position.x, py: coverState.position.y,
             ox, oy, w, h };
    box.classList.add('dragging');
    box.setPointerCapture(e.pointerId);
    e.preventDefault();
  });

  box.addEventListener('pointermove', e => {
    if (!drag) return;
    if (drag.ox > 0) coverState.position.x = clampPct(drag.px - (e.clientX - drag.sx) / drag.w * 100 / drag.ox);
    if (drag.oy > 0) coverState.position.y = clampPct(drag.py - (e.clientY - drag.sy) / drag.h * 100 / drag.oy);
    applyCoverPosition();
  });

  const end = () => { drag = null; box.classList.remove('dragging'); };
  box.addEventListener('pointerup', end);
  box.addEventListener('pointercancel', end);
  box.addEventListener('lostpointercapture', end);

  $('#cmFull').onclick = () => {
    coverState.full = !coverState.full;
    box.classList.toggle('full', coverState.full);
    $('#cmFull').classList.toggle('on', coverState.full);
    $('#cmFull').textContent = coverState.full ? '返回取景' : '查看整图';
  };
  $('#cmCenter').onclick = () => {
    coverState.position = { x: 50, y: 50 };
    coverState.full = false;
    box.classList.remove('full');
    $('#cmFull').classList.remove('on');
    $('#cmFull').textContent = '查看整图';
    applyCoverPosition();
  };
}

function renderCoverChoices() {
  const grid = $('#cmGrid');
  if (!coverState.choices.length) {
    grid.innerHTML = '<div class="cm-empty">这台画布还没有图片素材，可以直接上传一张。</div>';
    return;
  }
  grid.innerHTML = coverState.choices.map((it, i) => `
    <button class="cm-item ${coverState.picked === it.url ? 'on' : ''}" data-cm-i="${i}" title="${esc(it.label)}">
      <img src="${esc(thumb(it.url, 240))}" alt="" loading="lazy">
      <span>${esc(it.label)}</span>
    </button>`).join('');
  // 历史素材可能被清理过（旧合成封面等）：失效的直接禁用，别让用户选到坏封面
  grid.querySelectorAll('.cm-item img').forEach(img => {
    img.addEventListener('error', () => {
      const btn = img.parentElement;
      img.remove();
      btn.classList.add('broken');
      btn.disabled = true;
      btn.title = '图片文件已不存在，不能用作封面';
    });
  });
  grid.querySelectorAll('[data-cm-i]').forEach(btn => {
    btn.onclick = () => {
      coverState.picked = coverState.choices[Number(btn.dataset.cmI)].url;
      renderCoverChoices();
      paintCoverPreview();
    };
  });
}

async function openCoverDialog(canvas) {
  const modal = $('#coverModal');
  if (!modal) return;
  coverState.id = canvas.id;
  coverState.picked = '';
  coverState.current = canvas.cover || '';
  coverState.position = parseCoverPosition(canvas.cover_position);
  coverState.full = false;
  $('#cmCrop').classList.remove('full');
  $('#cmFull').classList.remove('on');
  $('#cmFull').textContent = '查看整图';
  coverState.choices = [];
  $('#cmSub').textContent = `「${canvas.title || '未命名画布'}」的封面`;
  $('#cmAuto').hidden = true;
  $('#cmGrid').innerHTML = '<div class="cm-empty">正在读取画布素材…</div>';
  paintCoverPreview();
  modal.hidden = false;
  try {
    const data = await api('/api/canvases/' + encodeURIComponent(canvas.id));
    const full = data.canvas || {};
    // 只有真的存过手动封面才显示「恢复自动」，避免对自动推导的封面误导
    $('#cmAuto').hidden = !String(full.cover || '').trim();
    coverState.choices = collectCoverSources(full);
    renderCoverChoices();
  } catch (err) {
    $('#cmGrid').innerHTML = '<div class="cm-empty">读取素材失败：' + esc(err.message) + '</div>';
  }
}

function closeCoverDialog() {
  const modal = $('#coverModal');
  if (modal) modal.hidden = true;
}

async function uploadCoverFile(file) {
  if (!file) return;
  if (!/^image\//.test(file.type)) { toast('请选择图片文件', true); return; }
  const btn = $('#cmUploadBtn');
  btn.disabled = true;
  try {
    const form = new FormData();
    form.append('file', file);
    const out = await api('/api/upload', { method: 'POST', body: form });
    const url = (out.files && out.files[0] && out.files[0].url) || '';
    if (!url) throw new Error('上传没返回图片地址');
    coverState.picked = url;
    if (!coverState.choices.some(x => x.url === url)) {
      coverState.choices.unshift({ url, label: '刚上传' });
    }
    renderCoverChoices();
    paintCoverPreview();
    toast('图片已上传，点「保存封面」生效');
  } catch (err) {
    toast('上传失败：' + err.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function saveCover() {
  if (!coverState.picked) return;
  const btn = $('#cmSave');
  btn.disabled = true;
  try {
    await api(`/api/canvases/${encodeURIComponent(coverState.id)}/meta`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cover: coverState.picked, cover_position: positionString() }),
    });
    closeCoverDialog();
    await load();
    toast('封面已更新');
  } catch (err) {
    toast('保存失败：' + err.message, true);
    btn.disabled = false;
  }
}

async function resetCover() {
  const ok = window.siteConfirm
    ? await window.siteConfirm({
      title: '恢复自动封面',
      message: '不再使用自选封面？',
      note: '封面会重新按画布里第一个有结果的节点自动推导。',
      okText: '恢复自动',
    })
    : confirm('恢复自动封面？');
  if (!ok) return;
  try {
    await api(`/api/canvases/${encodeURIComponent(coverState.id)}/meta`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cover: '', cover_position: '' }),
    });
    closeCoverDialog();
    await load();
    toast('已恢复自动封面');
  } catch (err) { toast('操作失败：' + err.message, true); }
}

/* 项目级导入导出组件通过这里读当前项目 / 复用进度浮窗，本文件不引入第二套导入逻辑 */
window.__canvasList = {
  get activeProject() { return state.activeProject; },
  get canvases() { return state.canvases; },
  projectLabel, toast, load, watchImport, renderDock,
  exportAll() {
    toast('正在打包全部画布与素材，文件较大时请稍候…');
    location.href = '/api/export/all?kind=' + KIND;
  },
  addProject(name) {
    const clean = String(name || '').trim();
    if (!clean || state.customProjects.includes(clean)) return;
    state.customProjects.push(clean);
    saveCustomProjects();
  },
  /* 给用例用：模拟浏览器把旧值写回框里（不派发 input），再验证会被清掉 */
  resetRestoredSearch,
};

loadCustomProjects();
bind();
resetRestoredSearch();
document.addEventListener('DOMContentLoaded', resetRestoredSearch);
window.addEventListener('load', () => {
  resetRestoredSearch();
  /* 有的壳把表单还原推迟到 load 之后的宏任务里，再兜一帧 */
  setTimeout(resetRestoredSearch, 0);
});
window.addEventListener('pageshow', e => { if (e.persisted) resetRestoredSearch(); });
/* 切回标签页时再兜一次：长驻的壳有时在页面重新可见时才补写表单状态 */
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') resetRestoredSearch();
});
loadAbout();
load().then(resumeActiveImports).catch(err => toast('加载失败：' + err.message, true));
})();
