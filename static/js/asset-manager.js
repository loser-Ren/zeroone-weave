/* 资产管理（本版本口径）：库只收手动保存的素材

   入口只有两个：
     * 分镜台右键节点 →「保存到我的资产」（POST /api/hooks/capture）
     * 本页「上传素材」（先传 assets/input，再 capture 一次）
   没有扫描、没有自动同步。页面只负责浏览、归类、打标签、回收站与插回画布。 */
(() => {
'use strict';

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const KIND_LABEL = { image: '图片', video: '视频', audio: '音频', text: '文本', file: '文件' };
const SOURCE_LABEL = { canvas: '画布保存', app: '应用生成', upload: '上传', local: '本地', external: '库外', inspiration: '灵感市集' };
const KIND_ICON = {
  audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.6"/><circle cx="16.5" cy="16" r="2.6"/></svg>',
  text: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M6 3h9l4 4v14H6z"/><path d="M9 12h7M9 16h5M9 8h3"/></svg>',
  file: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="M4 17l5-4 4 3 3-2 4 3"/></svg>',
};

/* 首屏 48 件，滚到底用「加载更多」续（画廊式浏览：顺序可控，也避免一次灌 1000 条） */
const PAGE = 48;

const state = {
  tab: 'media',
  kind: '', category: '', tag: '', model: '', source: '', query: '', sort: 'updated',
  promptOnly: false, favOnly: false, trash: false,
  assets: [], facets: null, stats: null, marketStats: null, canvases: [], current: null,
  total: 0, selectMode: false, selected: new Set(), limit: PAGE,
  templates: [], tpl: null, tplValues: {},
};

function toast(msg, isErr) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('err', !!isErr);
  el.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 5000 : 2200);
}

async function api(url, opt = {}) {
  const res = await fetch(url, opt);
  let data = null;
  try { data = await res.json(); } catch (e) { }
  if (!res.ok) {
    const detail = data && data.detail;
    const text = typeof detail === 'string'
      ? detail : (detail && detail.message) || `请求失败（${res.status}）`;
    const err = new Error(text);
    err.detail = detail;
    err.status = res.status;
    throw err;
  }
  return data || {};
}

function fmtBytes(n) {
  const value = Number(n) || 0;
  if (value < 1024) return value + ' B';
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + ' KB';
  if (value < 1024 * 1024 * 1024) return (value / 1024 / 1024).toFixed(1) + ' MB';
  return (value / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

function fmtTime(ms) {
  if (!ms) return '—';
  const date = new Date(Number(ms));
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} `
    + `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

function fmtDur(ms) {
  const total = Math.round((Number(ms) || 0) / 1000);
  if (!total) return '';
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function posterUrl(asset, w) {
  return `/api/media-preview?url=${encodeURIComponent(asset.url)}&w=${w || 360}`;
}

/* ------------------------------- 左栏 ------------------------------- */

async function loadFacets() {
  state.facets = await api('/api/assets/facets');
  $('#mediaCount').textContent = state.facets.total || 0;
  renderTree();
  renderTags();
  renderModels();
}

function renderTree() {
  const facet = state.facets || {};
  // 固定类目即使一时为空也显示：它是「该往哪放」的词汇表，藏起来就没法用了
  const rows = (facet.categories || []).filter(item => item.name || item.count > 0);
  const html = rows.map(item => {
    const on = state.category === item.name ? ' on' : '';
    const title = `${item.hint || ''}${item.count ? ' · ' + item.count : ''}`;
    return `<button class="tree-item${on}" data-category="${esc(item.name)}" title="${esc(title)}">
      <i class="dot"></i><span>${esc(item.name || '未分类')}</span><em class="n">${item.count || 0}</em>
    </button>`;
  }).join('');
  const all = `<button class="tree-item${state.category === '' ? ' on' : ''}" data-category="">
      <i class="dot"></i><span>全部</span><em class="n">${facet.total || 0}</em></button>`;
  $('#categoryTree').innerHTML = all + html;
  $('#categoryTree').querySelectorAll('[data-category]').forEach(el => {
    el.onclick = async () => {
      state.category = el.dataset.category;
      await reload();
      renderTree();
    };
  });
}

function renderTags() {
  const facet = state.facets || {};
  const flat = [];
  const walk = (nodes, depth) => {
    (nodes || []).forEach(node => {
      flat.push({ tag: node.tag, label: node.label, count: node.count });
      if (depth < 3) walk(node.children, depth + 1);
    });
  };
  walk(facet.tags, 0);
  flat.sort((a, b) => (b.count - a.count) || a.tag.localeCompare(b.tag));
  $('#tagCloud').innerHTML = flat.slice(0, 48).map(item =>
    `<button class="tag-pill${state.tag === item.tag ? ' on' : ''}" data-tag="${esc(item.tag)}"
       title="${esc(item.tag)}">${esc(item.label)}<i>${item.count}</i></button>`).join('')
    || '<span class="empty-row">还没有标签</span>';
  $('#tagCloud').querySelectorAll('[data-tag]').forEach(el => {
    el.onclick = async () => {
      state.tag = state.tag === el.dataset.tag ? '' : el.dataset.tag;
      await reload();
      renderTags();
    };
  });
}

/* 生成模型 facet：同一句提示词换个模型就是另一种结果，按模型筛是入库后的第一诉求 */
function renderModels() {
  const box = $('#modelCloud');
  if (!box) return;
  const rows = (state.facets && state.facets.models) || [];
  if (!rows.length) {
    box.innerHTML = '<span class="empty-row">还没有生成参数（手动上传的素材没有模型）</span>';
    return;
  }
  box.innerHTML = rows.slice(0, 32).map(item =>
    `<button class="tag-pill${state.model === item.name ? ' on' : ''}"
      data-model="${esc(item.name)}" title="${esc(item.name)}">${esc(item.name)}<i>${item.count}</i></button>`
  ).join('');
  box.querySelectorAll('[data-model]').forEach(el => {
    el.onclick = async () => {
      state.model = state.model === el.dataset.model ? '' : el.dataset.model;
      await reload();
      renderModels();
    };
  });
}

/* ------------------------------- 列表 ------------------------------- */

function activeFilters() {
  const chips = [];
  if (state.kind) chips.push(KIND_LABEL[state.kind] || state.kind);
  if (state.category) chips.push('分类：' + state.category);
  if (state.tag) chips.push('标签：' + state.tag);
  if (state.model) chips.push('模型：' + state.model);
  if (state.query) chips.push('关键词：' + state.query);
  if (state.promptOnly) chips.push('有提示词');
  if (state.favOnly) chips.push('收藏');
  if (state.trash) chips.push('回收站');
  $('#activeFilter').innerHTML = chips.length
    ? `<span class="active-filter">${esc(chips.join(' · '))}</span>` : '';
}

function listParams(offset, limit) {
  const params = new URLSearchParams({ limit: String(limit || state.limit), sort: state.sort });
  if (state.kind) params.set('kind', state.kind);
  if (state.category) params.set('category', state.category);
  if (state.tag) params.set('tag', state.tag);
  if (state.model) params.set('model', state.model);
  if (state.source) params.set('source', state.source);
  if (state.query) params.set('q', state.query);
  if (state.promptOnly) params.set('prompt', 'true');
  if (state.favOnly) params.set('favorite', 'true');
  if (state.trash) params.set('trash', 'true');
  if (offset) params.set('offset', String(offset));
  return params;
}

async function loadAssets() {
  const data = await api('/api/assets?' + listParams(0, state.limit).toString());
  state.assets = data.assets || [];
  state.total = Number(data.total) || state.assets.length;
  // 换筛选后旧的选中项可能已经不在列表里，剪掉，避免「删了看不见的东西」
  const visible = new Set(state.assets.map(item => item.id));
  [...state.selected].forEach(id => { if (!visible.has(id)) state.selected.delete(id); });
  renderAssets();
  activeFilters();
  updateBulkBar();
}

/* 换筛选条件：回到第一页（加载更多的进度不跨筛选保留） */
async function reload() {
  state.limit = PAGE;
  await loadAssets();
}

/* 空态分两种：库真空 vs 「按来源筛出来是空」。
   后者如果还写「资产库还是空的」，用户会以为素材丢了。 */
function renderEmpty() {
  const box = $('#assetEmpty');
  const empty = state.assets.length === 0;
  box.hidden = !empty;
  if (!empty) { box.innerHTML = ''; return; }
  if (state.source) {
    const label = SOURCE_LABEL[state.source] || state.source;
    box.innerHTML = `<b>还没有来自「${esc(label)}」的素材</b>
      <small>在灵感市集里点「存入资产库」，素材会带着提示词和标签落到这里</small>
      <button class="btn ghost" id="clearSourceFilter">看全部素材</button>`;
    const btn = $('#clearSourceFilter');
    if (btn) {
      btn.onclick = () => {
        state.source = '';
        const sel = $('#sourceSelect');
        if (sel) sel.value = '';
        reload();
      };
    }
    return;
  }
  box.innerHTML = `<b>资产库还是空的</b>
    <small>在分镜台里右键节点 →「保存到我的资产」，或点右上角「上传素材」</small>
    <small>库空着不知道放什么？去 <a href="/asset-manager.html?tab=market" class="empty-link">灵感市集</a> 挑一条，一键存进来</small>`;
}

function placeholder(asset) {
  if (asset.kind === 'image' || asset.kind === 'video') return '';
  const icon = KIND_ICON[asset.kind] || KIND_ICON.file;
  return `<div class="placeholder">${icon}<span>${KIND_LABEL[asset.kind] || asset.kind}</span></div>`;
}

function renderAssets() {
  $('#pageCount').textContent = `${state.total ?? state.assets.length} 项`;
  const grid = $('#assetGrid');
  renderEmpty();
  grid.innerHTML = state.assets.map(asset => {
    const thumb = (asset.kind === 'image' || asset.kind === 'video') ? posterUrl(asset) : '';
    const tags = (asset.tags || []).slice(0, 3);
    const gen = asset.gen || {};
    const genChip = gen.model
      ? `<span class="gen-chip" title="生成参数可点开详情查看">⚒ ${esc(gen.model)}</span>` : '';
    const picked = state.selected.has(asset.id);
    const trashed = !!asset.deleted_at;
    const promptText = String(asset.prompt || '').trim();
    const cls = ['asset'];
    if (trashed) cls.push('deleted');
    if (picked) cls.push('sel');
    if (state.selectMode) cls.push('picking');
    if (asset.missing) cls.push('missing');
    /* 画廊式悬停操作：提示词/收藏/详情都在卡片上直接可达，不用先点开抽屉 */
    const hover = trashed ? '' : `<div class="asset-hover">
        ${promptText ? `<button class="asset-act" data-copy="${esc(asset.id)}"
          title="复制这条素材的提示词">复制提示词</button>` : ''}
        <button class="asset-act" data-fav="${esc(asset.id)}"
          title="${asset.favorite ? '取消收藏' : '收藏'}">${asset.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
        <button class="asset-act" data-open="${esc(asset.id)}">详情</button>
      </div>`;
    return `<article class="${cls.join(' ')}" data-id="${esc(asset.id)}">
      ${state.selectMode ? `<span class="pick" data-pick="${esc(asset.id)}"></span>`
        : (trashed ? '' : '<button class="quick-del" data-quick="' + esc(asset.id)
          + '" title="移入回收站（可恢复）">×</button>')}
      <div class="asset-thumb">
        ${placeholder(asset)}
        ${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy" onerror="this.remove()">` : ''}
        ${asset.kind === 'video'
        ? `<video class="asset-video" muted loop playsinline preload="none"
            data-preview="${esc(asset.url)}"></video>` : ''}
        <span class="badge ${esc(asset.kind)}">${KIND_LABEL[asset.kind] || asset.kind}</span>
        ${asset.category ? `<span class="asset-cat">${esc(asset.category)}</span>` : ''}
        ${asset.missing || asset.refs || asset.source ? `<div class="asset-foot">
          ${asset.missing ? '<span class="src src-missing">文件缺失</span>' : ''}
          ${asset.source ? `<span class="src">${esc(SOURCE_LABEL[asset.source] || asset.source)}</span>` : ''}
          ${asset.refs ? `<span class="refs" title="被画布节点引用">↗${asset.refs}</span>` : ''}
        </div>` : ''}
        ${hover}
      </div>
      <div class="asset-info">
        <div class="asset-name" title="${esc(asset.name)}">${esc(asset.name)}</div>
        <div class="asset-meta"><span>${fmtBytes(asset.size)}</span><span>${fmtTime(asset.created_at)}</span>${genChip}</div>
        ${promptText ? `<div class="asset-prompt" title="${esc(promptText)}">${esc(promptText)}</div>` : ''}
        ${tags.length ? `<div class="card-tags">${tags.map(tag => `<span>${esc(tag.split('/').pop())}</span>`).join('')}</div>` : ''}
      </div>
    </article>`;
  }).join('');
  grid.querySelectorAll('[data-id]').forEach(el => {
    const id = el.dataset.id;
    el.onclick = event => {
      // Shift/Ctrl 点 = 直接多选，不用先切「选择」模式
      if (state.selectMode || event.ctrlKey || event.metaKey) {
        togglePick(id);
        return;
      }
      openAsset(id);
    };
  });
  grid.querySelectorAll('[data-quick]').forEach(btn => {
    btn.onclick = event => {
      event.stopPropagation();
      quickTrash(btn.dataset.quick);
    };
  });
  grid.querySelectorAll('[data-open]').forEach(btn => {
    btn.onclick = event => {
      event.stopPropagation();
      openAsset(btn.dataset.open);
    };
  });
  grid.querySelectorAll('[data-copy]').forEach(btn => {
    btn.onclick = event => {
      event.stopPropagation();
      const asset = state.assets.find(item => item.id === btn.dataset.copy);
      if (asset && asset.prompt) copyText(asset.prompt, '提示词已复制');
    };
  });
  grid.querySelectorAll('[data-fav]').forEach(btn => {
    btn.onclick = event => {
      event.stopPropagation();
      toggleFavorite(btn.dataset.fav);
    };
  });
  /* 视频卡片悬停静音预览：src 到第一次 hover 才挂，避免一屏几十个视频同时拉流 */
  grid.querySelectorAll('video[data-preview]').forEach(video => {
    const card = video.closest('.asset');
    if (!card) return;
    card.addEventListener('mouseenter', () => {
      if (!video.getAttribute('src')) video.src = video.dataset.preview;
      video.play().catch(() => { });
    });
    card.addEventListener('mouseleave', () => { video.pause(); });
  });
  const more = state.assets.length < state.total;
  $('#loadMoreWrap').hidden = !more;
  $('#loadMoreHint').textContent = more
    ? `已显示 ${state.assets.length} / ${state.total}` : '';
}

/* ------------------------------- 批量 ------------------------------- */

function setSelectMode(on) {
  state.selectMode = !!on;
  if (!state.selectMode) state.selected.clear();
  $('#selectBtn').classList.toggle('on', state.selectMode);
  renderAssets();
  updateBulkBar();
}

function togglePick(id) {
  if (!state.selectMode) {
    state.selectMode = true;
    $('#selectBtn').classList.add('on');
  }
  if (state.selected.has(id)) state.selected.delete(id);
  else state.selected.add(id);
  renderAssets();
  updateBulkBar();
}

function selectedSize() {
  return state.assets.reduce(
    (sum, asset) => sum + (state.selected.has(asset.id) ? (Number(asset.size) || 0) : 0), 0);
}

function updateBulkBar() {
  const bar = $('#bulkBar');
  const count = state.selected.size;
  bar.hidden = !state.selectMode;
  if (!state.selectMode) return;
  $('#bulkCount').textContent = `已选 ${count} 项`;
  $('#bulkSize').textContent = count
    ? fmtBytes(selectedSize()) : '点卡片或勾选左上角';
  // 回收站里只能「恢复 / 彻底删除」，正常视图只能「移入回收站 / 彻底删除」
  $('#bulkRestore').hidden = !state.trash;
  $('#bulkTrash').hidden = state.trash;
  ['bulkRestore', 'bulkTrash', 'bulkPurge'].forEach(sel => {
    $(sel).disabled = count === 0;
  });
}

function batchSummary(data) {
  const n = data.done || 0;
  const parts = [];
  if (data.action === 'trash') parts.push(`已移入回收站 ${n} 个`);
  else if (data.action === 'restore') parts.push(`已恢复 ${n} 个`);
  else parts.push(`已彻底删除 ${n} 个 · 释放 ${fmtBytes(data.freed || 0)}`);
  const skipped = (data.skipped || []).length;
  if (skipped) parts.push(`跳过 ${skipped} 个（画布仍在引用）`);
  if ((data.missing || []).length) parts.push(`${data.missing.length} 个已不存在`);
  return parts.join(' · ');
}

async function runBatch(action) {
  const ids = [...state.selected];
  if (!ids.length) return;
  if (action === 'purge') {
    const ok = window.siteConfirm
      ? await window.siteConfirm({
        title: `彻底删除 ${ids.length} 个文件`,
        message: `约 ${fmtBytes(selectedSize())}，文件会从磁盘移除，无法恢复。`,
        note: '仍被画布引用的会先跳过，随后再单独问你要不要强删。',
        okText: '彻底删除', danger: true
      })
      : confirm(`彻底删除 ${ids.length} 个文件（约 ${fmtBytes(selectedSize())}）？\n文件会从磁盘移除，无法恢复。被画布引用的会先跳过。`);
    if (!ok) return;
  }
  try {
    const data = await api('/api/assets/batch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids, action }),
    });
    if (action === 'purge' && (data.skipped || []).length) {
      const forced = window.siteConfirm
        ? await window.siteConfirm({
          title: `仍有 ${data.skipped.length} 个文件被引用`,
          message: '强删之后，引用它们的画布上会留下失效素材。',
          okText: '仍要强删', danger: true
        })
        : confirm(`有 ${data.skipped.length} 个仍被画布引用。仍要强删？强删后画布上会留下失效素材。`);
      if (forced) {
        const out = await api('/api/assets/batch', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ids, action, force: true }),
        });
        toast(batchSummary(out));
      } else {
        toast(batchSummary(data));
      }
    } else {
      toast(batchSummary(data));
    }
    state.selected.clear();
    await refreshAll();
  } catch (err) {
    toast('操作失败：' + err.message, true);
  }
}

async function refreshAll() {
  await Promise.all([loadAssets(), loadFacets(), loadStats()]);
  updateBulkBar();
}

/* 卡片上的「×」：不弹确认、先本地移除再落库。软删可恢复，值得这个速度。 */
async function quickTrash(id) {
  const asset = state.assets.find(item => item.id === id);
  state.assets = state.assets.filter(item => item.id !== id);
  state.selected.delete(id);
  state.total = Math.max(0, state.total - 1);
  renderAssets();
  updateBulkBar();
  try {
    await api('/api/assets/batch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids: [id], action: 'trash' }),
    });
    toast('已移入回收站 · ' + (asset ? asset.name : ''));
    await Promise.all([loadFacets(), loadStats()]);
  } catch (err) {
    toast('删除失败：' + err.message, true);
    await refreshAll();
  }
}

async function emptyTrash() {
  const count = (state.facets && state.facets.trash) || 0;
  if (!count) { toast('回收站是空的'); return; }
  const ok = window.siteConfirm
    ? await window.siteConfirm({
      title: '清空回收站',
      message: `${count} 个文件会从磁盘移除，无法恢复。`,
      okText: '清空回收站', danger: true
    })
    : confirm(`清空回收站？${count} 个文件会从磁盘移除，无法恢复。`);
  if (!ok) return;
  try {
    const data = await api('/api/assets/trash/empty', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    toast(batchSummary(data));
    state.selected.clear();
    await refreshAll();
  } catch (err) {
    toast('清空失败：' + err.message, true);
  }
}

/* ------------------------------- 详情抽屉 ------------------------------- */

async function openAsset(assetId) {
  try {
    const data = await api(`/api/assets/${encodeURIComponent(assetId)}`);
    state.current = data.asset;
    renderDrawer(data.asset);
    $('#drawer').hidden = false;
    try {
      /* 保留 query：只写 '#asset=…' 会把 ?tab=media&source=inspiration 整段冲掉，
         刷新后既不在正确的 tab，筛选也没了。 */
      const qs = location.search;
      history.replaceState(null, '', location.pathname + qs + '#asset=' + encodeURIComponent(assetId));
    } catch (e) { }
  } catch (err) { toast('读取资产失败：' + err.message, true); }
}

/* 卡片上的收藏：乐观更新，失败再回滚（收藏是轻操作，不值得整页重拉） */
async function toggleFavorite(assetId) {
  const asset = state.assets.find(item => item.id === assetId);
  if (!asset) return;
  const next = !asset.favorite;
  try {
    await api(`/api/assets/${encodeURIComponent(assetId)}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ favorite: next }),
    });
    asset.favorite = next;
    if (state.favOnly && !next) {
      state.assets = state.assets.filter(item => item.id !== assetId);
      state.total = Math.max(0, state.total - 1);
    }
    toast(next ? '已收藏' : '已取消收藏');
    renderAssets();
  } catch (err) {
    toast('收藏失败：' + err.message, true);
  }
}

function closeDrawer() {
  $('#drawer').hidden = true;
  try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { }
}

function previewBlock(asset) {
  if (asset.kind === 'image') return `<img src="${esc(asset.url)}" alt="">`;
  if (asset.kind === 'video') return `<video src="${esc(asset.url)}" controls playsinline preload="metadata"></video>`;
  if (asset.kind === 'audio') return `<audio src="${esc(asset.url)}" controls preload="metadata"></audio>`;
  if (asset.kind === 'text') return `<iframe src="${esc(asset.url)}" style="width:100%;height:220px;border:0;background:#fff"></iframe>`;
  return '<div class="placeholder">该格式暂不支持预览</div>';
}

function categoryOptions(asset) {
  const rows = (state.facets && state.facets.categories) || [];
  const names = rows.map(item => item.name).filter(name => name);
  if (asset.category && names.indexOf(asset.category) < 0) names.push(asset.category);
  return [`<option value=""${asset.category ? '' : ' selected'}>未分类</option>`]
    .concat(names.map(name => `<option value="${esc(name)}"${asset.category === name ? ' selected' : ''}>${esc(name)}</option>`))
    .join('');
}

/* 生成参数快照（meta.gen）：入库那一版的模型 / 尺寸 / 步数 / 种子。
   旧资产没有这一段（手动上传的本来就没有生成参数），整段不渲染。 */
function genSection(asset) {
  const gen = (asset.meta && asset.meta.gen) || {};
  const rows = [];
  const push = (label, value) => {
    if (value === undefined || value === null || value === '') return;
    rows.push(`<div class="kv"><b>${esc(label)}</b><span>${esc(String(value))}</span></div>`);
  };
  push('模型', gen.model);
  push('引擎', gen.engine);
  push('模型键', gen.model_key);
  push('尺寸', gen.width && gen.height ? `${gen.width}×${gen.height}` : '');
  push('画幅', gen.aspect_ratio);
  push('清晰度', gen.megapixels ? `${gen.megapixels} MP` : '');
  push('时长', gen.duration ? `${gen.duration}s` : '');
  push('步数', gen.steps);
  push('张数', gen.count);
  push('放大', gen.upscale ? `×${gen.upscale}` : '');
  push('种子', gen.seed);
  push('参考素材', Array.isArray(gen.refs) ? `${gen.refs.length} 个` : '');
  push('工作流', gen.workflow);
  if (!rows.length) return '';
  const sameModel = gen.model
    ? `<button class="btn ghost" id="sameModel" title="按这个模型筛整个资产库">看同模型</button>` : '';
  return `<div class="drawer-section"><h4>生成参数</h4>
    ${rows.join('')}
    <div class="drawer-actions">
      <button class="btn ghost" id="copyGen">复制生成参数</button>${sameModel}
    </div>
    <div class="empty-row">入库那一版的参数快照；提示词在上面「分类 / 标签 / 提示词」里。</div></div>`;
}

function usageSection(asset) {
  const groups = asset.used_by || [];
  if (!groups.length) {
    return `<div class="drawer-section"><h4>画布引用（0）</h4>
      <div class="empty-row">还没有画布节点用到它。保存它的那个节点被删掉后，这里也会变成 0（文件仍在库内）。</div></div>`;
  }
  const body = groups.map(group => `
    <div class="usage-canvas">
      <b>${esc(group.canvas_title || group.canvas_id)}</b>
      ${(group.nodes || []).map(node => `<div class="usage-node" data-canvas="${esc(group.canvas_id)}">
        <span>${esc(node.node_title || node.node_type || '节点')} · ${esc(node.node_id)}</span>
      </div>`).join('')}
    </div>`).join('');
  return `<div class="drawer-section"><h4>画布引用（${(asset.usage || []).length}）</h4>${body}</div>`;
}

/* 从灵感市集存进来的资产，标签里留了 `灵感/<条目 id>`。
   这里把它还原成回链：市集那份是原件，库里的副本可以随便改，
   想回看出处/作者就点回去，而不是只剩一个「灵感市集」来源标签。 */
function inspirationSection(asset) {
  const hit = (asset.tags || [])
    .map(tag => /^灵感\/(.+)$/.exec(String(tag)))
    .find(Boolean);
  if (!hit) return '';
  const itemId = hit[1];
  return `<div class="drawer-section">
    <h4>灵感来源</h4>
    <div class="empty-row">这条是市集原件的副本，改名称/提示词只影响库内这份。</div>
    <div class="drawer-actions">
      <button class="btn ghost" id="backToMarket">在市集里看原件 →</button>
    </div>
  </div>`;
}

function inspirationItemId(asset) {
  const hit = (asset.tags || [])
    .map(tag => /^灵感\/(.+)$/.exec(String(tag)))
    .find(Boolean);
  return hit ? hit[1] : '';
}

function renderDrawer(asset) {
  const canvasOptions = state.canvases.map(c => `<option value="${esc(c.id)}">${esc(c.title)}</option>`).join('');
  const trashed = !!asset.deleted_at;
  $('#drawerTitle').textContent = asset.name || '资产详情';
  $('#drawerBody').innerHTML = `
    <div class="drawer-preview">${asset.missing ? '<div class="placeholder">文件已不在磁盘上（记录还在）</div>' : previewBlock(asset)}</div>
    <div class="kv"><b>类型</b><span>${KIND_LABEL[asset.kind] || asset.kind}</span></div>
    <div class="kv"><b>尺寸</b><span>${asset.width ? `${asset.width}×${asset.height}` : '—'}${asset.duration_ms ? ' · ' + fmtDur(asset.duration_ms) : ''}</span></div>
    <div class="kv"><b>体积</b><span>${fmtBytes(asset.size)}</span></div>
    <div class="kv"><b>来源</b><span>${esc(SOURCE_LABEL[asset.source] || asset.source)}</span></div>
    <div class="kv"><b>入库</b><span>${fmtTime(asset.created_at)} · 更新 ${fmtTime(asset.updated_at)}</span></div>
    <div class="kv"><b>路径</b><span>${esc(asset.path)}</span></div>

    <div class="drawer-section">
      <h4>分类 / 标签 / 提示词</h4>
      <input class="inline-input" id="assetName" value="${esc(asset.name)}" placeholder="名称">
      <div style="display:flex;gap:6px;margin-top:6px">
        <select class="select" id="assetCategory" style="height:30px;flex:1">${categoryOptions(asset)}</select>
        <button class="btn ghost" id="favBtn" title="收藏">${asset.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
      </div>
      <input class="inline-input" id="assetTags" style="margin-top:6px"
        placeholder="标签用逗号分隔，层级用 / ：人物/美女/宋朝" value="${esc((asset.tags || []).join(','))}">
      <textarea class="inline-area" id="assetPrompt" style="margin-top:6px"
        placeholder="这条素材的提示词 / 备注">${esc(asset.prompt || '')}</textarea>
      <div class="drawer-actions"><button class="btn primary" id="saveMeta">保存</button>
        <button class="btn ghost" id="copyPrompt" ${asset.prompt ? '' : 'disabled'}>复制提示词</button></div>
    </div>

    ${inspirationSection(asset)}

    ${genSection(asset)}

    ${usageSection(asset)}

    <div class="drawer-section">
      <h4>插入画布</h4>
      ${canvasOptions ? `<div style="display:flex;gap:6px;flex-wrap:wrap">
          <select class="select" id="insertCanvas" style="flex:1;min-width:120px;height:30px">${canvasOptions}</select>
          <button class="btn ghost" id="insertBtn">插入素材</button>
          ${asset.prompt ? '<button class="btn ghost" id="insertPromptBtn" title="提示词与参考图放同一个生成节点，不额外连线">加入画布（带提示词）</button>' : ''}
        </div>
        <div class="empty-row" id="insertHint">${asset.prompt
          ? '带提示词会按素材类型建成一个图片/视频生成节点，提示词与参考图在同一个节点里。'
          : '这条没有提示词，只放素材节点。'}</div>`
        : '<div class="empty-row">还没有画布，先去画布管理新建一台</div>'}
    </div>

    <div class="drawer-actions">
      <button class="btn ghost" id="copyUrl">复制链接</button>
      ${trashed ? '<button class="btn primary" id="restoreBtn">从回收站恢复</button>'
        : '<button class="btn danger" id="trashBtn">移入回收站</button>'}
      <button class="btn danger" id="purgeBtn">彻底删除</button>
    </div>
  `;
  bindDrawer(asset);
}

function bindDrawer(asset) {
  $('#saveMeta').onclick = async () => {
    const tags = $('#assetTags').value.split(/[,，、]/).map(t => t.trim()).filter(Boolean);
    try {
      await api(`/api/assets/${encodeURIComponent(asset.id)}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: $('#assetName').value.trim(),
          category: $('#assetCategory').value,
          tags,
          prompt: $('#assetPrompt').value,
        }),
      });
      toast('已保存');
      await Promise.all([loadAssets(), loadFacets(), loadStats()]);
      await openAsset(asset.id);
    } catch (err) { toast('保存失败：' + err.message, true); }
  };

  $('#favBtn').onclick = async () => {
    try {
      await api(`/api/assets/${encodeURIComponent(asset.id)}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ favorite: !asset.favorite }),
      });
      await loadAssets();
      await openAsset(asset.id);
    } catch (err) { toast('操作失败：' + err.message, true); }
  };

  $('#copyPrompt').onclick = () => copyText(asset.prompt, '提示词已复制');
  const copyGen = $('#copyGen');
  if (copyGen) {
    copyGen.onclick = () => copyText(
      JSON.stringify((asset.meta && asset.meta.gen) || {}, null, 2), '生成参数已复制');
  }
  const sameModel = $('#sameModel');
  if (sameModel) {
    sameModel.onclick = async () => {
      const gen = (asset.meta && asset.meta.gen) || {};
      if (!gen.model) return;
      state.model = gen.model;
      closeDrawer();
      await reload();
      renderModels();
      toast('已按模型筛选：' + gen.model);
    };
  }
  $('#copyUrl').onclick = () => copyText(location.origin + asset.url, '链接已复制');

  document.querySelectorAll('.usage-node').forEach(el => {
    el.onclick = () => { location.href = '/h3/' + encodeURIComponent(el.dataset.canvas); };
  });

  const backToMarket = $('#backToMarket');
  if (backToMarket) {
    backToMarket.onclick = () => {
      const itemId = inspirationItemId(asset);
      if (!itemId) return;
      closeDrawer();
      /* 同一页里切 tab 比整页刷新快，市集组件自己会把详情打开 */
      if (window.InspirationMarket && window.InspirationMarket.open) {
        switchTab('market').then(() => window.InspirationMarket.open(itemId));
      } else {
        location.href = '/asset-manager.html?tab=market&item=' + encodeURIComponent(itemId);
      }
    };
  }

  const insertBtn = $('#insertBtn');
  if (insertBtn) {
    /* 插入画布走服务端的 /to-canvas：一次把素材（和提示词）落好并算好落点。
       前端自己拼节点的话，提示词一定丢——这正是以前「插进去只有图」的原因。 */
    const doInsert = async withPrompt => {
      const sel = $('#insertCanvas');
      if (!sel || !sel.value) { toast('先选一台画布', true); return; }
      const btn = withPrompt ? $('#insertPromptBtn') : insertBtn;
      const label = btn ? btn.textContent : '';
      if (btn) { btn.disabled = true; btn.textContent = '插入中…'; }
      try {
        const data = await api(`/api/assets/${encodeURIComponent(asset.id)}/to-canvas`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ canvas_id: sel.value, with_prompt: withPrompt }),
        });
        toast(data.with_prompt ? '已插入：提示词与参考图一个生成节点' : '已插入素材节点');
        const hint = $('#insertHint');
        if (hint) {
          hint.innerHTML = `已插入到画布。<a class="empty-link" href="${esc(data.canvas_url)}" target="_blank">打开画布 →</a>`;
        }
      } catch (err) {
        toast('插入失败：' + err.message, true);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = label; }
      }
    };
    insertBtn.onclick = () => doInsert(false);
    const withPromptBtn = $('#insertPromptBtn');
    if (withPromptBtn) withPromptBtn.onclick = () => doInsert(true);
  }

  const trashBtn = $('#trashBtn');
  if (trashBtn) {
    trashBtn.onclick = async () => {
      const ok = window.siteConfirm
        ? await window.siteConfirm({
          title: '移入回收站',
          message: '把这个素材移入回收站？',
          note: '文件与画布引用都保留，随时可以恢复。',
          okText: '移入回收站'
        })
        : confirm('移入回收站？文件与画布引用都保留，可随时恢复。');
      if (!ok) return;
      try {
        await api(`/api/assets/${encodeURIComponent(asset.id)}`, { method: 'DELETE' });
        toast('已移入回收站');
        closeDrawer();
        await refreshAll();
      } catch (err) { toast('操作失败：' + err.message, true); }
    };
  }

  const restoreBtn = $('#restoreBtn');
  if (restoreBtn) {
    restoreBtn.onclick = async () => {
      try {
        await api(`/api/assets/${encodeURIComponent(asset.id)}/restore`, { method: 'POST' });
        toast('已恢复');
        await refreshAll();
        await openAsset(asset.id);
      } catch (err) { toast('恢复失败：' + err.message, true); }
    };
  }

  $('#purgeBtn').onclick = async () => {
    const first = window.siteConfirm
      ? await window.siteConfirm({
        title: '彻底删除素材',
        message: '文件会被物理删除，不可恢复。',
        okText: '彻底删除', danger: true
      })
      : confirm('彻底删除？文件会被物理删除，不可恢复。');
    if (!first) return;
    const run = async force => api(
      `/api/assets/${encodeURIComponent(asset.id)}?purge=1${force ? '&force=1' : ''}`,
      { method: 'DELETE' });
    try {
      await run(false);
      toast('已彻底删除');
      closeDrawer();
      await refreshAll();
    } catch (err) {
      const usage = err.detail && err.detail.usage;
      if (!usage || !usage.length) { toast('删除失败：' + err.message, true); return; }
      const names = usage.map(item => item.canvas_title).slice(0, 4).join('、');
      const forced = window.siteConfirm
        ? await window.siteConfirm({
          title: `仍有 ${usage.length} 处引用`,
          message: `引用它的是：${names}。`,
          note: '强删之后，这些画布上会出现失效素材。',
          okText: '仍要强删', danger: true
        })
        : confirm(`仍有 ${usage.length} 处引用（${names}）。仍要强删？画布会出现失效素材。`);
      if (!forced) return;
      try {
        await run(true);
        toast('已强制删除');
        closeDrawer();
        await refreshAll();
      } catch (e2) { toast('删除失败：' + e2.message, true); }
    }
  };
}

async function copyText(text, okMsg) {
  if (!text) return;
  try { await navigator.clipboard.writeText(text); toast(okMsg); }
  catch (e) { toast('浏览器不允许写剪贴板', true); }
}

/* ------------------------------- 统计 ------------------------------- */

async function loadStats() {
  // 灵感市集也是资产库的一部分：存储概览要把它那 80MB 封面缓存算进来，
  // 否则「占用空间」永远比实际小一截。取不到就只显示资产库，不挡主路径。
  const [stats, market] = await Promise.all([
    api('/api/assets/stats'),
    api('/api/inspirations/cache').catch(() => null),
  ]);
  state.stats = stats;
  state.marketStats = market;
  $('#mediaCount').textContent = stats.assets || 0;
  renderStats();
  primeMarketCount();
}

/* 侧栏「灵感市集」的计数：精选 + 已加载的远端来源。
   市集 tab 没打开过时也得给个数字，否则合并到资产库后它就是一条「0」，
   看着像空的。 */
async function primeMarketCount() {
  try {
    const [local, sources] = await Promise.all([
      api('/api/inspirations/facets?source=local'),
      api('/api/inspirations/sources'),
    ]);
    const remote = (sources.sources || []).filter(row => row.enabled)
      .reduce((sum, row) => sum + (row.count || 0), 0);
    $('#marketCount').textContent = (local.total || 0) + remote;
  } catch (e) { /* 计数拿不到不影响列表 */ }
}

function renderStats() {
  const s = state.stats || {};
  const kinds = s.by_kind || {};
  const cats = s.categories || {};
  const cards = [
    { label: '媒体资产', value: s.assets || 0 },
    { label: '资产库占用', value: fmtBytes(s.total_size || 0) },
    { label: '画布数量', value: s.canvases || 0 },
    { label: '流程片段', value: s.shots || 0 },
    { label: '标签数', value: s.tags || 0 },
    { label: '回收站', value: s.trash || 0 },
    { label: '图片', value: kinds.image || 0 },
    { label: '视频', value: kinds.video || 0 },
    { label: '音频', value: kinds.audio || 0 },
  ];
  const m = state.marketStats;
  if (m) {
    cards.push({ label: '灵感封面缓存', value: fmtBytes(m.bytes || 0) });
    cards.push({ label: '灵感封面张数', value: `${m.cached_covers || 0}/${m.total_covers || 0}` });
  }
  Object.keys(cats).sort().forEach(name => cards.push({ label: '分类 · ' + name, value: cats[name] }));
  $('#statGrid').innerHTML = cards.map(card =>
    `<div class="stat-card"><b>${esc(String(card.value))}</b><span>${esc(card.label)}</span></div>`).join('');
  $('#libraryPath').textContent = `素材目录：${s.library || '—'}　索引：${s.db || '—'}`;
}

/* ------------------------------- 提示词模板 ------------------------------- */

async function loadTemplates() {
  const data = await api('/api/asset-templates');
  state.templates = data.templates || [];
  $('#templateCount').textContent = state.templates.length;
  renderTemplateGrid();
}

function renderTemplateGrid() {
  const box = $('#templateGrid');
  if (!state.templates.length) {
    box.innerHTML = '<div class="empty"><b>暂无模板</b><small>内置模板会显示在这里</small></div>';
    return;
  }
  box.innerHTML = state.templates.map(t => {
    const tags = (t.tags || []).slice(0, 3).map(x => `<span class="tpl-tag">${esc(x)}</span>`).join('');
    const params = t.params || {};
    const size = params.width && params.height ? `${params.width}×${params.height}` : '';
    return `<button class="tpl-card" data-tpl="${esc(t.id)}">
      <div class="tpl-card-icon">${esc(t.icon || '▤')}</div>
      <div class="tpl-card-main">
        <div class="tpl-card-title">${esc(t.name)}${size ? `<span class="tpl-card-size">${esc(size)}</span>` : ''}</div>
        <div class="tpl-card-desc">${esc(t.desc || '')}</div>
        <div class="tpl-card-tags">${tags}</div>
      </div>
      <div class="tpl-card-go">使用 →</div>
    </button>`;
  }).join('');
  box.querySelectorAll('[data-tpl]').forEach(el => {
    el.onclick = () => openTemplateModal(el.dataset.tpl);
  });
}

function openTemplateModal(id) {
  const tpl = state.templates.find(t => t.id === id);
  if (!tpl) return;
  state.tpl = tpl;
  // 初值：必填留空，非必填用模板 defaults（风格默认已带在 defaults 里）
  state.tplValues = {};
  (tpl.fields || []).forEach(f => {
    if (!f.required && tpl.defaults && tpl.defaults[f.key] !== undefined) {
      state.tplValues[f.key] = tpl.defaults[f.key];
    }
  });
  $('#tplTitle').textContent = tpl.name;
  renderTplFields();
  refreshTplOutput();
  $('#tplMask').hidden = false;
}

function closeTemplateModal() {
  $('#tplMask').hidden = true;
  state.tpl = null;
}

function renderTplFields() {
  const tpl = state.tpl;
  const box = $('#tplFields');
  box.innerHTML = (tpl.fields || []).map(f => {
    const val = state.tplValues[f.key] || '';
    let control;
    if (f.type === 'textarea') {
      control = `<textarea class="tpl-input" data-key="${esc(f.key)}" rows="5"
        placeholder="${esc(f.placeholder || '')}">${esc(val)}</textarea>`;
    } else if (f.type === 'select') {
      const opts = (f.options || []).map(o =>
        `<option value="${esc(o.prompt)}"${o.prompt === val ? ' selected' : ''}>${esc(o.label)}</option>`).join('');
      control = `<select class="tpl-input tpl-select" data-key="${esc(f.key)}">${opts}</select>`;
    } else {
      control = `<input class="tpl-input" data-key="${esc(f.key)}" value="${esc(val)}"
        placeholder="${esc(f.placeholder || '')}">`;
    }
    return `<label class="tpl-field">
      <span class="tpl-label">${esc(f.label)}${f.required ? '<i class="req">*</i>' : ''}</span>
      ${control}
      ${f.hint ? `<small class="tpl-hint">${esc(f.hint)}</small>` : ''}
    </label>`;
  }).join('');
  box.querySelectorAll('[data-key]').forEach(el => {
    const handler = () => { state.tplValues[el.dataset.key] = el.value; refreshTplOutput(); };
    el.addEventListener('input', handler);
    el.addEventListener('change', handler);
  });
}

async function refreshTplOutput() {
  if (!state.tpl) return;
  try {
    const out = await api('/api/asset-templates/render', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: state.tpl.id, values: state.tplValues }),
    });
    $('#tplPrompt').value = out.prompt || '';
    $('#tplNegative').value = out.negative_prompt || '';
    const p = out.params || {};
    $('#tplOutMeta').textContent = p.width ? `${p.width}×${p.height}` : '';
    const miss = out.missing || [];
    $('#tplMissing').textContent = miss.length ? '还需填写：' + miss.join('、') : '';
    $('#tplGenerate').disabled = miss.length > 0;
    state.tplRendered = out;
  } catch (err) {
    $('#tplMissing').textContent = '生成失败：' + err.message;
  }
}

async function tplCopyPrompt() {
  const text = $('#tplPrompt').value;
  if (!text) return toast('还没有提示词', true);
  try {
    await navigator.clipboard.writeText(text);
    toast('提示词已复制');
  } catch (e) {
    $('#tplPrompt').select();
    document.execCommand('copy');
    toast('提示词已复制');
  }
}

function tplGenerate() {
  const out = state.tplRendered;
  if (!out || (out.missing || []).length) return;
  // 选一个生图模型：优先 krea2（本项目常用），否则第一个图片模型。
  const imgs = (state.genModels || []).filter(m => m.kind === 'image' && m.id);
  const imgModel = imgs.find(m => /krea2/.test(m.id)) || imgs[0];
  const qs = new URLSearchParams();
  if (imgModel) qs.set('id', imgModel.id);
  qs.set('prompt', out.prompt || '');
  if (out.negative_prompt) qs.set('negative', out.negative_prompt);
  const p = out.params || {};
  if (p.width) qs.set('width', String(p.width));
  if (p.height) qs.set('height', String(p.height));
  location.href = '/model-app.html?' + qs.toString();
}

/* ------------------------------- 交互 ------------------------------- */

async function switchTab(tab, keepSource) {
  // 从侧栏点「媒体资产」是「看全部」的意思，把上次的来源筛选清掉；
  // 只有「已入库」跳转 / 深链才保留（否则点回列表会莫名其妙是空的）。
  if (!keepSource && state.source) {
    state.source = '';
    const sel = $('#sourceSelect');
    if (sel) sel.value = '';
  }
  state.tab = tab;
  closeDrawer();
  document.querySelectorAll('[data-tab]').forEach(el => el.classList.toggle('on', el.dataset.tab === tab));
  $('#pageTitle').textContent = tab === 'stats' ? '存储概览'
    : tab === 'templates' ? '提示词模板'
      : tab === 'market' ? '灵感市集' : '媒体资产';
  try {
    /* 只改 tab，别把别的参数一起冲掉：`?item=<灵感 id>`（市集深链）
       和 `?source=` 都要能挺过这次切换，否则从资产详情跳回市集时弹窗打不开。 */
    const qs = new URLSearchParams(location.search);
    if (tab === 'media') qs.delete('tab'); else qs.set('tab', tab);
    if (!keepSource) qs.delete('source');
    const search = qs.toString();
    history.replaceState(null, '', '/asset-manager.html' + (search ? '?' + search : ''));
  } catch (e) { }
  $('#mediaView').hidden = tab !== 'media';
  $('#templateView').hidden = tab !== 'templates';
  $('#statsView').hidden = tab !== 'stats';
  $('#marketView').hidden = tab !== 'market';
  // 分面树（分类/模型/标签）属于媒体资产；市集自己有分类与风格筛选
  const facetsBox = $('#assetFacets');
  if (facetsBox) facetsBox.hidden = tab === 'market';
  $('#searchWrap').style.visibility = tab === 'stats' || tab === 'templates' || tab === 'market'
    ? 'hidden' : 'visible';
  $('#uploadBtn').style.display = tab === 'media' ? '' : 'none';
  $('#emptyTrashBtn').hidden = !(tab === 'media' && state.trash);
  if (tab !== 'media' && state.selectMode) setSelectMode(false);
  // 市集有自己的取数与弹窗，切走时把它顺手收干净，避免 Esc 关错东西
  if (window.InspirationMarket) {
    if (tab === 'market') window.InspirationMarket.show();
    else window.InspirationMarket.hide();
  }
  if (tab === 'media') await reload();
  if (tab === 'templates') await loadTemplates();
  if (tab === 'stats') await loadStats();
}

async function uploadFiles(files) {
  if (!files || !files.length) return;
  const form = new FormData();
  [...files].forEach(file => form.append('files', file, file.name));
  toast(`上传 ${files.length} 个文件…`);
  try {
    const data = await api('/api/upload', { method: 'POST', body: form });
    const uploaded = data.files || [];
    let saved = 0;
    for (const file of uploaded) {
      await api('/api/hooks/capture', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: file.url, name: file.name || file.filename, source: 'upload' }),
      });
      saved += 1;
    }
    toast(`已保存 ${saved} 个素材到资产库`);
    await refreshAll();
  } catch (err) { toast('上传失败：' + err.message, true); }
}

function bind() {
  document.querySelectorAll('[data-tab]').forEach(el => {
    el.onclick = () => switchTab(el.dataset.tab).catch(err => toast(err.message, true));
  });
  document.querySelectorAll('[data-kind]').forEach(el => {
    el.onclick = async () => {
      state.kind = el.dataset.kind;
      document.querySelectorAll('[data-kind]').forEach(item => item.classList.toggle('on', item === el));
      await reload();
    };
  });
  $('#sortSelect').onchange = async e => { state.sort = e.target.value; await reload(); };
  $('#sourceSelect').onchange = async e => { state.source = e.target.value; await reload(); };
  $('#promptOnly').onclick = async () => {
    state.promptOnly = !state.promptOnly;
    $('#promptOnly').classList.toggle('on', state.promptOnly);
    await reload();
  };
  $('#favOnly').onclick = async () => {
    state.favOnly = !state.favOnly;
    $('#favOnly').classList.toggle('on', state.favOnly);
    await reload();
  };
  $('#trashToggle').onclick = async () => {
    state.trash = !state.trash;
    $('#trashToggle').classList.toggle('on', state.trash);
    $('#emptyTrashBtn').hidden = !state.trash;
    // 换了视图，选中项不能跨视图留着（回收站里选中的按「恢复」还是「清空」会歧义）
    state.selected.clear();
    await reload();
    updateBulkBar();
  };
  $('#loadMore').onclick = async () => {
    state.limit = Math.min(1000, state.limit + PAGE);
    await loadAssets();
  };
  $('#modelToggle').onclick = () => {
    const cloud = $('#modelCloud');
    const hidden = cloud.hidden = !cloud.hidden;
    $('#modelToggle').textContent = hidden ? '▸' : '▾';
  };
  $('#selectBtn').onclick = () => setSelectMode(!state.selectMode);
  $('#emptyTrashBtn').onclick = () => emptyTrash();
  $('#bulkAll').onclick = () => {
    state.assets.forEach(asset => state.selected.add(asset.id));
    renderAssets();
    updateBulkBar();
  };
  $('#bulkClear').onclick = () => {
    state.selected.clear();
    renderAssets();
    updateBulkBar();
  };
  $('#bulkExit').onclick = () => setSelectMode(false);
  $('#bulkTrash').onclick = () => runBatch('trash');
  $('#bulkPurge').onclick = () => runBatch('purge');
  $('#bulkRestore').onclick = () => runBatch('restore');
  $('#categoryToggle').onclick = () => {
    const tree = $('#categoryTree');
    tree.hidden = !tree.hidden;
    $('#categoryToggle').textContent = tree.hidden ? '▸' : '▾';
  };
  $('#tagToggle').onclick = () => {
    const cloud = $('#tagCloud');
    cloud.hidden = !cloud.hidden;
    $('#tagToggle').textContent = cloud.hidden ? '▸' : '▾';
  };
  let searchTimer = null;
  $('#searchInput').oninput = e => {
    clearTimeout(searchTimer);
    const value = e.target.value;
    searchTimer = setTimeout(async () => {
      state.query = value;
      if (state.tab === 'media') await reload();
    }, 260);
  };
  $('#uploadBtn').onclick = () => $('#uploadFile').click();
  $('#uploadFile').onchange = async e => {
    const files = e.target.files;
    await uploadFiles(files);
    e.target.value = '';
  };
  $('#drawerClose').onclick = () => closeDrawer();
  // 模板面板
  $('#tplClose').onclick = () => closeTemplateModal();
  $('#tplMask').onclick = e => { if (e.target === $('#tplMask')) closeTemplateModal(); };
  $('#tplCopyPrompt').onclick = () => tplCopyPrompt();
  $('#tplGenerate').onclick = () => tplGenerate();
  document.addEventListener('keydown', e => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    if (e.key === 'Escape') {
      if (!$('#tplMask').hidden) closeTemplateModal();
      else if (!$('#drawer').hidden) closeDrawer();
      else if (state.selectMode) setSelectMode(false);
      return;
    }
    if (typing || state.tab !== 'media' || !state.selectMode) return;
    if (e.key === 'Delete' || e.key === 'Backspace') {
      if (!state.selected.size) return;
      e.preventDefault();
      runBatch(e.shiftKey ? 'purge' : 'trash');
    }
  });
  document.addEventListener('dragover', e => { e.preventDefault(); });
  document.addEventListener('drop', async e => {
    e.preventDefault();
    if (state.tab !== 'media') return;
    await uploadFiles(e.dataTransfer.files);
  });
}

async function boot() {
  const canvases = await api('/api/canvases?kind=h3');
  state.canvases = canvases.canvases || [];
  // 生图模型列表：模板「去生图」跳转要用，失败也不影响资产页主功能。
  try {
    const gen = await api('/api/gen/models');
    state.genModels = gen.models || [];
  } catch (e) { state.genModels = []; }
  // 深链要先读：#asset=<id> 直接打开详情。必须早于 switchTab —— 关抽屉时会清 hash。
  const deepLink = new URLSearchParams(location.hash.slice(1)).get('asset');
  bind();
  /* 浏览器的表单状态还原会把上次的搜索词直接写回框里（不派发 input），而
     state.query 还是空的 —— 看上去就像「默认就在搜某个词」。把框对齐到 state。 */
  const qBox = $('#searchInput');
  if (qBox && qBox.value !== state.query) qBox.value = state.query;
  await loadStats();
  await loadFacets();
  const params = new URLSearchParams(location.search);
  const wanted = params.get('tab');
  // ?source=inspiration 这类深链：市集里点「已入库」可以直接落在这批素材上
  const presetSource = params.get('source') || '';
  if (presetSource) {
    state.source = presetSource;
    const sel = $('#sourceSelect');
    if (sel) sel.value = presetSource;
  }
  await switchTab(wanted === 'stats' ? 'stats'
    : wanted === 'templates' ? 'templates'
      : wanted === 'market' ? 'market' : 'media', Boolean(presetSource));
  if (deepLink) await openAsset(deepLink);
}

/* 供灵感市集回调：那边「存入资产库」之后要让本页的计数和列表立刻跟上，
   否则用户切回媒体资产还得手动刷新。 */
window.AssetManager = {
  refresh: () => refreshAll(),
  open: id => openAsset(id),
  /** 跳到媒体资产并按来源筛选。市集顶部「已入库 N」点进来就走这条。 */
  showSource: async source => {
    state.source = source || '';
    const sel = $('#sourceSelect');
    if (sel) sel.value = state.source;
    await switchTab('media', true);
  },
};

boot().catch(err => toast('初始化失败：' + err.message, true));
})();
