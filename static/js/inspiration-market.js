/* 灵感市集：精选提示词 + 远端 GitHub 提示词库，一条一个「可复刻的配方」
 *
 * 与 asset-manager.js 的分工：
 *   - 本文件只管市集自己的取数、渲染、详情弹窗；
 *   - tab 切换由 asset-manager.js 调 `window.InspirationMarket.show/hide`，
 *     不在这里监听侧栏，避免两处都绑 click 导致来回切。
 *
 * 两套内容：
 *   * 精选（source=''）：写在 app/inspiration.py 里的 12 条本地条目，自带成片示例与负面词。
 *     首屏默认就是这一栏；条数一律读 facets，不写死（清空时会自动改走「全部来源」）；
 *   * 远端来源（source=<来源 id> / 'all'）：GitHub 提示词库经服务端拉取并缓存，
 *     分页返回。远端条目没有负面词与尺寸，详情里就空着，不编默认值。
 *
 * 三条复刻路径（都在详情弹窗底部）：
 *   * 复刻 · 去生图   → /model-app.html?id=<模型>&prompt=&negative=&width=&height=
 *   * 加入画布        → prompt 节点（提示词）+ output 节点（示例图参考）
 *   * 存入资产库      → 封面图 + 提示词 + 标签 + 推荐参数，落一条资产记录
 * 另有「去 AI 应用」：复制提示词再跳应用库，不猜应用 id（猜错比不跳更烦）。
 */
(() => {
'use strict';

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const PAGE = 60;

const state = {
  items: [],
  facets: null,
  sources: [],
  localTotal: 0,
  ready: false,
  source: '',
  category: '',
  style: '',
  favOnly: false,
  q: '',
  offset: 0,
  total: 0,
  hasMore: false,
  current: null,
  models: null,
  canvases: null,
  cache: null,
  loading: false,
  polls: 0,
  coverFail: 0,
  cmp: { selected: [], running: false, seq: 0, cells: {}, channelId: '' },
};

/* ------------------------------- 执行渠道 -------------------------------
 * 版本对比走 /api/gen/tasks，但没有宿主节点可继承：以前不传 channel_id，
 * 全局默认改到哪台它就跟着跑哪台，用户看不出任务去了哪。这里补一行下拉，
 * 口径与画布节点一致（AGENTS 13.1）：跟随全局 / 随机可用 / 具体渠道，
 * 节点全停用的渠道置灰（后端会回落本机，不让它假装钉住）。 */
const cmpCh = { rows: null, defName: '', any: null, loading: false, failed: false };

function cmpChStatus(c) {
  const live = Array.isArray(c && c.live_nodes) ? c.live_nodes.length : -1;
  if (live === 0) return { rank: 4, txt: '' };
  const h = c && c.health;
  if (!h) return { rank: 2, txt: '' };
  if (!h.online) return { rank: 3, txt: '不可用 · 离线' };
  const busy = (Number(h.queue) || 0) + (Number(h.local) || 0);
  return busy ? { rank: 1, txt: '可用 · 排队 ' + busy } : { rank: 0, txt: '可用 · 闲置' };
}

/* 纯函数：选项表，界面与用例共用 */
function cmpChOptions(rows, defName, anyInfo, cur) {
  const out = [{ value: '', label: defName ? '跟随全局（' + defName + '）' : '跟随全局',
    disabled: false }];
  let a = '';
  if (anyInfo) {
    a = !anyInfo.online ? '当前没有在线执行端'
      : ((Number(anyInfo.queue) || 0) + (Number(anyInfo.local) || 0)) ? '都在排队'
        : '当前 ' + (anyInfo.pick || '最闲那台') + ' 闲置';
  }
  out.push({ value: 'any', label: '随机可用' + (a ? ' · ' + a : ''), disabled: false });
  (rows || []).slice().sort((x, y) => cmpChStatus(x).rank - cmpChStatus(y).rank
    || ((x.health && x.health.queue) || 0) - ((y.health && y.health.queue) || 0)
  ).forEach(c => {
    const live = Array.isArray(c.live_nodes) ? c.live_nodes.length : -1;
    const s = cmpChStatus(c);
    out.push({
      value: String(c.id || ''),
      label: String(c.name || c.id || '') + ' · ' + (Number(c.node_count) || 0) + ' 台'
        + (s.txt ? ' · ' + s.txt : '') + (live === 0 ? ' · 不可用 · 节点全部停用' : ''),
      disabled: live === 0
    });
  });
  if (cur && !out.some(o => o.value === cur)) {
    out.unshift({ value: cur, label: cur + '（已不在列表）', disabled: false });
  }
  return out;
}

function paintCmpChannels() {
  const sel = $('#mkCmpChannel');
  if (!sel) return;
  const cur = state.cmp.channelId || '';
  const opts = cmpChOptions(cmpCh.rows, cmpCh.defName, cmpCh.any, cur);
  if (!cmpCh.rows && !cmpCh.loading) {
    opts.push({ value: '', label: cmpCh.failed
      ? '渠道列表读取失败（按全局默认跑）' : '没有可用的 ComfyUI 渠道', disabled: true });
  }
  sel.innerHTML = opts.map(o => '<option value="' + esc(o.value) + '"'
    + (o.disabled ? ' disabled' : '') + (o.value === cur ? ' selected' : '') + '>'
    + esc(o.label) + '</option>').join('');
}

async function loadCmpChannels() {
  if (cmpCh.loading) return;
  cmpCh.loading = true;
  try {
    const d = await api('/api/exec-channels?probe=1');
    cmpCh.rows = ((d && d.channels) || []).filter(c => c && c.enabled !== false
      && c.protocol === 'comfyui');
    cmpCh.defName = String((d && d.default_name) || '');
    cmpCh.any = (d && d.any) || null;
    cmpCh.failed = false;
  } catch (e) {
    cmpCh.rows = [];
    cmpCh.failed = true;
  } finally {
    cmpCh.loading = false;
    paintCmpChannels();
  }
}

/* 远端封面按需下载，图床挂了（或本地网络连不上 CDN）就是一片空卡。
   连错四张就给一句人话，而不是让用户逐张点开猜。 */
window.__mkCoverFail = function () {
  state.coverFail += 1;
  const hint = $('#mkCoverHint');
  if (!hint || state.coverFail < 4 || !hint.hidden) return;
  hint.textContent = '这个来源的封面图托管在第三方图床，本机连不上，只能看文字；提示词和复刻仍然可用。';
  hint.hidden = false;
};

function toast(msg, isErr) {
  const el = $('#toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle('err', !!isErr);
  el.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove('show'), isErr ? 5200 : 2200);
}

async function api(url, opt = {}) {
  const res = await fetch(url, opt);
  let data = null;
  try { data = await res.json(); } catch (e) { }
  if (!res.ok) {
    const detail = data && data.detail;
    throw new Error(typeof detail === 'string' ? detail : `请求失败（${res.status}）`);
  }
  return data || {};
}

const post = (url, body) => api(url, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body || {}),
});

function thumb(url, w) {
  return `/api/media-preview?url=${encodeURIComponent(url)}&w=${w || 560}`;
}

/* 远端封面走服务端代理（下载 + 落盘缓存），本地示例图走既有缩略图接口。
   远端图没有本地文件，media-preview 认不出来，所以这里分两路。 */
function coverSrc(item, w) {
  if (!item || !item.has_image) return '';
  const width = w || 360;
  if (item.remote) {
    return `${item.image_url}${item.image_url.includes('?') ? '&' : '?'}w=${width}`;
  }
  return thumb(item.image_url, width);
}

/* ------------------------------- 列表 ------------------------------- */

function query(extra) {
  const qs = new URLSearchParams();
  if (state.category) qs.set('category', state.category);
  if (state.style) qs.set('style', state.style);
  if (state.q) qs.set('q', state.q);
  if (state.favOnly) qs.set('favorite', 'true');
  if (state.source) qs.set('source', state.source);
  qs.set('limit', String(PAGE));
  qs.set('offset', String(state.offset || 0));
  const more = extra || {};
  Object.keys(more).forEach(k => qs.set(k, more[k]));
  return qs.toString();
}

async function load(append) {
  if (state.loading) return;
  state.loading = true;
  if (!append) {
    state.offset = 0;
    state.coverFail = 0;
    const hint = $('#mkCoverHint');
    if (hint) hint.hidden = true;
  }
  const more = $('#mkMore');
  if (more) more.disabled = true;
  try {
    const [list, facets] = await Promise.all([
      api('/api/inspirations?' + query()),
      api('/api/inspirations/facets?source=' + encodeURIComponent(state.source || '')),
    ]);
    state.facets = facets;
    state.total = list.total || 0;
    state.hasMore = !!list.has_more;
    if (append) {
      const known = new Set(state.items.map(row => row.id));
      state.items = state.items.concat((list.items || []).filter(row => !known.has(row.id)));
    } else {
      state.items = list.items || [];
    }
    state.offset = state.items.length;
    renderStats();
    renderSources();
    renderChips();
    renderGrid();
  } catch (err) {
    toast('灵感市集读取失败：' + err.message, true);
  } finally {
    state.loading = false;
    if (more) more.disabled = false;
  }
}

/* ------------------------------- 来源 ------------------------------- */

async function loadSources(keepPolls) {
  try {
    const [data, local] = await Promise.all([
      api('/api/inspirations/sources'),
      api('/api/inspirations/facets?source=local').catch(() => ({ total: 0 })),
    ]);
    state.sources = data.sources || [];
    state.localTotal = local.total || 0;
    /* 精选已整批下线（ITEMS 清空）时，默认落点不能停在空网格上：
       还没定过来源就直接切「全部来源」，用户自己点回精选就不再抢。
       放在这里是为了让 bind 里 `loadSources().then(load)` 第一次 load 就带着正确的 source。 */
    if (!state.ready && !state.localTotal && !state.source
        && (data.sources || []).some(s => s.enabled)) {
      state.source = 'all';
    }
    state.ready = true;
    if (!keepPolls) state.polls = 0;
    renderSources();
    renderStats();
    // 首次打开时后台在拉 7 个源，拉完计数才有值：轮询到齐或到次数上限为止。
    // 不限次数的话，某个源一直连不上就会永远在轮询。
    const waiting = state.sources.some(s => s.enabled && s.state !== 'ready' && s.state !== 'error');
    clearTimeout(loadSources._t);
    if (waiting && state.polls < 14) {
      state.polls += 1;
      loadSources._t = setTimeout(() => loadSources(true), 3500);
    }
  } catch (err) {
    /* 来源面板挂了不影响精选展示 */
  }
}

function renderSources() {
  const box = $('#mkSources');
  if (!box) return;
  const chips = [];
  chips.push(`<button class="chip mk-src-chip${state.source === '' ? ' on' : ''}" data-src="">
    精选<i class="mk-n">${state.localTotal || 0}</i></button>`);
  const remote = state.sources.filter(s => s.enabled);
  const cachedTotal = remote.reduce((sum, s) => sum + (s.count || 0), 0);
  chips.push(`<button class="chip mk-src-chip${state.source === 'all' ? ' on' : ''}" data-src="all"
    title="精选 + 所有已加载的远端来源">全部来源<i class="mk-n">${cachedTotal ? cachedTotal + (state.localTotal || 0) : '—'}</i></button>`);
  chips.push('<span class="mk-div"></span>');
  state.sources.forEach(src => {
    if (!src.enabled) return;
    const on = state.source === src.id;
    const mark = src.state === 'warming' ? '…'
      : src.state === 'error' ? '×'
        : (src.count || 0);
    const cls = src.state === 'error' ? ' bad' : (src.state === 'warming' ? ' wait' : '');
    chips.push(`<button class="chip mk-src-chip${on ? ' on' : ''}${cls}" data-src="${esc(src.id)}"
      title="${esc(src.note || src.url)}">${esc(src.name)}<i class="mk-n">${mark}</i></button>`);
  });
  chips.push(`<button class="chip ghost-chip" id="mkSrcManage" title="添加自定义来源 / 停用 / 刷新">＋ 来源</button>`);
  box.innerHTML = chips.join('');
  box.querySelectorAll('[data-src]').forEach(el => {
    el.onclick = () => {
      state.source = el.dataset.src || '';
      state.category = '';
      state.style = '';
      state.favOnly = false;
      load();
    };
  });
  const manage = $('#mkSrcManage');
  if (manage) manage.onclick = openSources;
}

function renderStats() {
  const f = state.facets || {};
  /* `/facets` 只按来源统计，不认识关键词 / 分类 / 收藏这三层筛选。
     所以「当前结果」不能一律读 f.total——搜「猫」时明明只剩 1 条，
     右上角却还写着 12，看着像搜索没生效。有筛选就看本次返回的 total。 */
  const filtered = !!(state.q || state.category || state.style || state.favOnly);
  const shown = filtered ? state.total : (f.total || 0);
  $('#mkStatTotal').textContent = shown;
  $('#mkStatFav').textContent = f.favorites || 0;
  $('#mkStatCollected').textContent = f.collected || 0;
  // 侧栏那个数字代表「市集里总共有多少条」= 精选 + 已加载的远端来源，
  // 只写 12 会让人以为远端那 1700 条不存在。
  const remoteTotal = state.sources.filter(src => src.enabled)
    .reduce((sum, src) => sum + (src.count || 0), 0);
  $('#marketCount').textContent = (state.localTotal || 0) + remoteTotal || f.total || 0;
  const scope = state.source === 'all' ? '全部来源'
    : state.source ? (state.sources.find(s => s.id === state.source) || {}).name || '远端来源'
      : '精选';
  $('#pageCount').textContent = `${scope} ${shown} 条 · 收藏 ${f.favorites || 0} · 已入库 ${f.collected || 0}`;
  $('#mkFavOnly').classList.toggle('on', state.favOnly);
  const heroSrc = $('#mkHeroSrc');
  if (heroSrc) {
    const on = state.sources.filter(src => src.enabled).length;
    const head = on
      ? `精选 ${state.localTotal || 0} 条 · GitHub 提示词库 ${remoteTotal} 条（${on} 个来源已启用）`
      : `精选 ${state.localTotal || 0} 条 · 还没有启用远端来源`;
    // 封面本地化进度放在这里：入口在来源管理里，但得先让人看见「还差多少」才会去点
    const c = state.cache;
    const link = c && c.total_covers
      ? ` · <a href="#" class="mk-hero-link" id="mkHeroCache">封面本地 ${c.cached_covers}/${c.total_covers} · ${fmtBytes(c.bytes)}</a>`
      : '';
    heroSrc.innerHTML = esc(head) + link;
    const hook = $('#mkHeroCache');
    if (hook) hook.onclick = e => { e.preventDefault(); openSources(); };
  }
}

/* 分类与风格是两条不同的轴：分类答「这是什么」，风格答「什么味道」。
   同一行里用一条细隔线分开，避免十个胶囊连成一片看不出层次。
   远端来源没有风格轴（上游不提供），这时只剩分类，隔线也跟着不画。 */
function renderChips() {
  const f = state.facets || {};
  const cat = (f.categories || []).map(item =>
    `<button class="chip${state.category === item.name && !state.style ? ' on' : ''}"
      data-cat="${esc(item.name)}">${esc(item.name)}<i class="mk-n">${item.count}</i></button>`).join('');
  const sty = (f.styles || []).map(item =>
    `<button class="chip${state.style === item.name && !state.category ? ' on' : ''}"
      data-style="${esc(item.name)}">${esc(item.name)}<i class="mk-n">${item.count}</i></button>`).join('');
  const all = `<button class="chip${!state.category && !state.style && !state.favOnly ? ' on' : ''}"
    data-cat="" data-style="">全部</button>`;
  const box = $('#mkChips');
  box.innerHTML = all + cat + (sty ? '<span class="mk-div"></span>' + sty : '');
  box.querySelectorAll('[data-cat]').forEach(el => {
    el.onclick = () => {
      // 分类与风格互斥：同时选中会得到 0 条，用户以为是 bug
      state.category = el.dataset.cat || '';
      state.style = '';
      load();
    };
  });
  box.querySelectorAll('[data-style]').forEach(el => {
    el.onclick = () => {
      state.style = el.dataset.style || '';
      state.category = '';
      load();
    };
  });
}

function cardHtml(item) {
  const src = coverSrc(item, 360);
  const cover = src
    ? `<img src="${esc(src)}" alt="" loading="lazy"
        onerror="this.parentNode.classList.add('bad');this.remove();window.__mkCoverFail&&window.__mkCoverFail()">`
    : '<div class="mk-ph"><span>没有封面图</span></div>';
  // 竖构图条目用 3:4 封面，横构图保持 4:3：统一 4:3 会把竖幅人像裁掉半个头
  const tall = /^(2:3|3:4|9:16)$/.test(String(item.aspect || '')) ? ' tall' : '';
  const badge = item.remote
    ? esc(item.source_name || '远端')
    : esc(item.category || '') + (item.style ? ' · ' + esc(item.style) : '');
  const meta = item.remote
    ? [item.category || '', ...(item.tags || []).slice(0, 2)].filter(Boolean)
    : [item.aspect || '', ...(item.tags || []).slice(0, 2)];
  return `<article class="mk-card" data-id="${esc(item.id)}">
    <div class="mk-cover${tall}">
      ${cover}
      <span class="mk-cat${item.remote ? ' remote' : ''}">${badge}</span>
      <button class="mk-fav${item.favorite ? ' on' : ''}" data-fav="${esc(item.id)}"
        title="${item.favorite ? '取消收藏' : '收藏'}">${item.favorite ? '★' : '☆'}</button>
      ${item.collected ? '<span class="mk-hit">已入库</span>' : ''}
      <div class="mk-hover">
        <button class="mk-act" data-open="${esc(item.id)}">看提示词</button>
        <button class="mk-act primary" data-rep="${esc(item.id)}">复刻</button>
      </div>
    </div>
    <div class="mk-info">
      <div class="mk-title" title="${esc(item.title)}">${esc(item.title)}</div>
      <div class="mk-summary">${esc(item.summary || '')}</div>
      <div class="mk-meta">
        ${meta.map(t => `<i>${esc(t)}</i>`).join('')}
      </div>
    </div>
  </article>`;
}

function renderGrid(append) {
  const grid = $('#mkGrid');
  if (append) {
    grid.insertAdjacentHTML('beforeend', state.items.slice(grid.children.length).map(cardHtml).join(''));
  } else {
    grid.innerHTML = state.items.map(cardHtml).join('');
  }
  const empty = $('#mkEmpty');
  empty.hidden = state.items.length > 0;
  if (!empty.hidden) {
    /* 精选已下线：点「精选」进来是空的，文案要说清「不是坏了」，别让人以为筛选出错 */
    const title = empty.querySelector('b');
    const hint = empty.querySelector('small');
    if (title.dataset.def === undefined) {
      title.dataset.def = title.textContent;
      hint.dataset.def = hint.textContent;
    }
    const localGone = state.source === '' && !state.localTotal;
    title.textContent = localGone ? '精选已清空' : title.dataset.def;
    hint.textContent = localGone
      ? '本地精选条目已下线，改看「全部来源」里的 GitHub 提示词库'
      : hint.dataset.def;
  }
  const more = $('#mkMore');
  more.hidden = !state.hasMore;
  more.textContent = `加载更多（已显示 ${state.items.length} / ${state.total}）`;
  grid.querySelectorAll('.mk-card').forEach(card => {
    const id = card.dataset.id;
    card.onclick = () => openDetail(id);
  });
  grid.querySelectorAll('[data-fav]').forEach(btn => {
    btn.onclick = event => {
      event.stopPropagation();
      toggleFavorite(btn.dataset.fav);
    };
  });
  grid.querySelectorAll('[data-open]').forEach(btn => {
    btn.onclick = event => { event.stopPropagation(); openDetail(btn.dataset.open); };
  });
  grid.querySelectorAll('[data-rep]').forEach(btn => {
    btn.onclick = event => { event.stopPropagation(); replicate(btn.dataset.rep); };
  });
}

/* ------------------------------- 收藏 / 入库 ------------------------------- */

function findItem(id) {
  return state.items.find(row => row.id === id)
    || (state.current && state.current.id === id ? state.current : null);
}

async function toggleFavorite(id) {
  const item = findItem(id);
  if (!item) return;
  const next = !item.favorite;
  try {
    await post(`/api/inspirations/${encodeURIComponent(id)}/favorite`, { favorite: next });
    item.favorite = next;
    if (state.favOnly && !next) {
      state.items = state.items.filter(row => row.id !== id);
    }
    if (state.current && state.current.id === id) {
      state.current.favorite = next;
      syncModalFav();
    }
    state.facets = await api('/api/inspirations/facets?source=' + encodeURIComponent(state.source || ''));
    renderStats();
    renderGrid();
    toast(next ? '已收藏 · ' + item.title : '已取消收藏');
  } catch (err) {
    toast('操作失败：' + err.message, true);
  }
}

async function collect(id) {
  const item = findItem(id);
  if (!item) return;
  const btn = $('#mkCollect');
  if (item.remote) {
    btn.disabled = true;
    btn.textContent = '下载封面…';
  }
  try {
    const data = await post(`/api/inspirations/${encodeURIComponent(id)}/collect`, {});
    const assetId = data.asset && data.asset.id;
    item.collected = true;
    item.asset_id = assetId || '';
    // state.current 是详情读回来的副本，不同一个对象：不改它，弹窗按钮文案不会变
    if (state.current && state.current.id === id) {
      state.current.collected = true;
      state.current.asset_id = assetId || '';
    }
    state.facets = await api('/api/inspirations/facets?source=' + encodeURIComponent(state.source || ''));
    renderStats();
    renderGrid();
    syncModalCollect();
    // 资产库那边的计数与列表要跟着变，否则切过去看不到刚存的
    if (window.AssetManager && window.AssetManager.refresh) window.AssetManager.refresh();
    toast('已存入资产库，可在「媒体资产」里编辑和插回画布');
  } catch (err) {
    toast('入库失败：' + err.message, true);
  } finally {
    btn.disabled = false;
    syncModalCollect();
  }
}

/* ------------------------------- 详情 ------------------------------- */

async function openDetail(id) {
  try {
    const [detail, pack] = await Promise.all([
      api(`/api/inspirations/${encodeURIComponent(id)}`),
      api(`/api/inspirations/${encodeURIComponent(id)}/pack`),
      loadModels(),
    ]);
    state.current = Object.assign({}, detail.item, { pack });
    renderModal();
    $('#mkMask').hidden = false;
  } catch (err) {
    toast('读取灵感失败：' + err.message, true);
  }
}

function closeDetail() {
  if (!$('#mkCmpMask').hidden) closeCompare();
  $('#mkMask').hidden = true;
  state.current = null;
}

/* 大图慢一点没关系：先让 360 顶上，下好了再静默换掉。
   换之前确认弹窗还停在这一条 —— 否则翻得快时会把上一条的图盖到当前条目上。 */
function preloadBig(itemId, url) {
  const probe = new Image();
  probe.onload = () => {
    if (!state.current || state.current.id !== itemId) return;
    const box = $('#mkPreview');
    const el = box.querySelector('img');
    if (el) {
      if (el.getAttribute('src') !== url) el.src = url;
      return;
    }
    // 360 那张也挂了（本地还没预取）→ 大图既然下来了就直接铺上去
    box.innerHTML = `<img src="${esc(url)}" alt="">`;
  };
  probe.src = url;
}

function renderModal() {
  const item = state.current;
  if (!item) return;
  const p = item.pack || {};
  const params = p.params || {};
  $('#mkModalTitle').textContent = item.title;
  $('#mkModalSub').textContent = item.remote
    ? [item.source_name, item.author].filter(Boolean).join(' · ')
    : [item.category, item.style].filter(Boolean).join(' · ');
  const big = coverSrc(item, 1100);
  const small = coverSrc(item, 360);
  if (!big) {
    $('#mkPreview').innerHTML = '<div class="mk-ph">这条来源没有封面图</div>';
  } else {
    // 先挂 360（本地预取过的立刻出图），大图下好了再换上去。
    // 图床连不上时大图会失败，这里就停在 360，不让预览整块变占位。
    $('#mkPreview').innerHTML = small && small !== big
      ? `<img src="${esc(small)}" alt="" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'mk-ph',textContent:'封面图加载失败（源站可能不可达）'}))">`
      : `<img src="${esc(big)}" alt="" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'mk-ph',textContent:'封面图加载失败（源站可能不可达）'}))">`;
    if (small && small !== big) preloadBig(item.id, big);
  }
  $('#mkSummary').textContent = item.summary || '';
  $('#mkTags').innerHTML = (item.tags || []).map(t => `<span>${esc(t)}</span>`).join('');
  const kv = [];
  if (params.width && params.height) kv.push(['尺寸', `${params.width}×${params.height}`]);
  if (item.aspect) kv.push(['比例', item.aspect]);
  if (item.remote) {
    kv.push(['来源', item.source_name || '远端']);
    kv.push(['作者', item.author || '—']);
    kv.push(['模型', item.model || '不限']);
  } else {
    kv.push(['推荐模型', modelLabel(p.model_hint)]);
  }
  $('#mkMeta').innerHTML = kv.slice(0, 4)
    .map(([k, v]) => `<div><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join('');
  $('#mkPrompt').value = p.prompt || item.prompt || '';
  const negative = $('#mkNegative');
  negative.value = p.negative_prompt || item.negative || '';
  negative.placeholder = item.remote ? '这条来源没有提供负面词，按模型默认走' : '';
  $('#mkTip').innerHTML = item.remote
    ? (item.source_url
      ? `<b>原始出处：</b><a href="${esc(item.source_url)}" target="_blank" rel="noreferrer">${esc(item.source_url)}</a>`
      : '')
    : (item.tip ? `<b>改法：</b>${esc(item.tip)}` : '');
  syncModalFav();
  syncModalCollect();
  loadCanvasOptions();
}

function syncModalFav() {
  const item = state.current;
  if (!item) return;
  const btn = $('#mkFav');
  btn.textContent = item.favorite ? '★ 已收藏' : '☆ 收藏';
  btn.classList.toggle('on', !!item.favorite);
}

function syncModalCollect() {
  const newBox = $('#mkNewCanvasName');
  if (newBox) { newBox.hidden = true; newBox.value = ''; }
  const item = state.current;
  if (!item) return;
  const btn = $('#mkCollect');
  btn.textContent = item.collected ? '已入库 · 再存一份' : '存入资产库';
  const openAsset = $('#mkOpenAsset');
  if (openAsset) openAsset.hidden = !item.asset_id;
  $('#mkFootHint').textContent = item.collected
    ? '这条已经在媒体资产里，改提示词请去那边改' : '';
}

function modelLabel(hint) {
  const model = pickModel(hint);
  if (!model) return hint ? `${hint}（未接入）` : '任意生图模型';
  return model.label || model.name || String(model.id || '').split('/').pop();
}

async function loadCanvasOptions() {
  const sel = $('#mkCanvas');
  if (state.canvases) {
    sel.innerHTML = state.canvases.map(c => `<option value="${esc(c.id)}">${esc(c.title)}</option>`).join('')
      + '<option value="__new">＋ 新建画布…</option>';
    return;
  }
  try {
    const data = await api('/api/canvases?kind=h3');
    state.canvases = data.canvases || [];
  } catch (e) { state.canvases = []; }
  if (!state.canvases.length) {
    /* 一台画布都没有：下拉只有「新建」，那就把名称框一并露出来，
       否则用户点了加入也不知道会建出个什么名字的画布。 */
    sel.innerHTML = '<option value="__new">＋ 新建画布…</option>';
    const box = $('#mkNewCanvasName');
    if (box) {
      box.hidden = false;
      box.value = (state.current && state.current.title) || '灵感复刻';
    }
    return;
  }
  if (state.current) loadCanvasOptions();
}

function loadModels() {
  if (state.models) return Promise.resolve(state.models);
  return api('/api/gen/models')
    .then(data => { state.models = data.models || []; return state.models; })
    .catch(() => { state.models = []; return state.models; });
}

/* 模型偏好：条目里写的是粗标签（moss / krea2 / gpt-image-2），这里按 id 子串挑。
   挑不到就退到「第一个同时有 prompt 与宽高的图片模型」——比报错让人自己去选强。 */
function pickModel(hint) {
  const models = (state.models || []).filter(m => m && m.kind === 'image' && m.params && m.params.prompt);
  if (!models.length) return null;
  const want = String(hint || '').toLowerCase();
  if (want) {
    const hit = models.find(m => String(m.id || '').toLowerCase().includes(want));
    if (hit) return hit;
    const soft = models.find(m => want.includes(String(m.id || '').split('/').pop().toLowerCase()));
    if (soft) return soft;
  }
  return models.find(m => m.params.width && m.params.height) || models[0];
}

async function replicate(id) {
  const item = findItem(id);
  if (!item) return;
  try {
    const [pack, models] = await Promise.all([
      item.pack ? Promise.resolve(item.pack) : api(`/api/inspirations/${encodeURIComponent(id)}/pack`),
      loadModels(),
    ]);
    const model = pickModel(pack.model_hint);
    if (!model) { toast('还没有可用的生图模型，先去「模型接入」登记', true); return; }
    const qs = new URLSearchParams();
    qs.set('id', model.id);
    qs.set('prompt', pack.prompt || '');
    const params = pack.params || {};
    if (pack.negative_prompt && model.params && model.params.negative_prompt) {
      qs.set('negative', pack.negative_prompt);
    }
    if (params.width && model.params && model.params.width) qs.set('width', String(params.width));
    if (params.height && model.params && model.params.height) qs.set('height', String(params.height));
    location.href = '/model-app.html?' + qs.toString();
  } catch (err) {
    toast('复刻失败：' + err.message, true);
  }
}

async function toCanvas() {
  const item = state.current;
  if (!item) return;
  let canvasId = $('#mkCanvas').value;
  if (!canvasId) { toast('先建一台画布，再回来加入', true); return; }
  try {
    /* 没有合适的画布时不用先去画布管理建一台再回来：这里直接建一台空画布接上。
       新建完不刷新列表也没关系——本次已经拿到 id，下次开详情会重新拉。 */
    if (canvasId === '__new') {
      const box = $('#mkNewCanvasName');
      const name = ((box && box.value) || item.title || '灵感复刻').trim();
      if (!name) { toast('先给新画布起个名字', true); return; }
      const made = await post('/api/canvases', { title: name.trim(), kind: 'h3' });
      canvasId = (made.canvas || {}).id || '';
      state.canvases = null;
      if (!canvasId) { toast('建画布失败，请重试', true); return; }
    }
    const data = await post(`/api/inspirations/${encodeURIComponent(item.id)}/to-canvas`,
      { canvas_id: canvasId });
    const first = (data.nodes || [])[0] || {};
    toast(first.nodeKind === 'gen'
      ? '已加入画布：提示词与参考图一个生成节点'
      : (first.type === 'prompt' ? '已加入画布：提示词节点（这条没有可用封面）' : '已加入画布：参考图'));
    setTimeout(() => { location.href = data.canvas_url || '/canvases'; }, 700);
  } catch (err) {
    toast('加入失败：' + err.message, true);
  }
}

/* 去 AI 应用：应用库里没有固定 id 可猜，就把提示词塞进剪贴板再带过去，
   到那边粘贴即可。比「跳到一个空页面」有用，也不假装能自动填参数。 */
async function toApps() {
  const item = state.current;
  if (!item) return;
  const text = $('#mkPrompt').value;
  try { if (text) await navigator.clipboard.writeText(text); } catch (e) { }
  window.open('/apps', '_blank');
  toast(text ? '提示词已复制，在应用里粘贴即可' : '已打开 AI 应用');
}

async function copyText(text, okMsg) {
  if (!text) { toast('这里没有内容', true); return; }
  try {
    await navigator.clipboard.writeText(text);
    toast(okMsg);
  } catch (e) {
    toast('浏览器不允许写剪贴板', true);
  }
}

/* ------------------------------- 版本对比 -------------------------------
 * 一条提示词 × N 个本地模型：`/api/gen/tasks` 是统一入口，各模型默认值从
 * `/api/gen/models` 的 params[].default 取，和模型应用页首屏一致。每个模型
 * 一次提交、并行轮询，谁先出图谁先显示，不互相等。
 * 注意：这里只发光生图模型（kind=image），且跳过带参考图槽的编辑模型 ——
 * 市集条目只有提示词，没有参考图，硬塞给编辑模型必然失败。
 */
const CMP_MAX = 6;          // 一次最多 6 个，避免把本地队列塞满
const CMP_POLL_MS = 1600;
const CMP_MAX_TRIES = 240;  // 约 6 分钟上限

function cmpImageModels() {
  return (state.models || []).filter(m => {
    if (!m || m.kind !== 'image' || m.enabled === false) return false;
    // 只跑本地工作流、不消耗积分：云端计费模型（provider=runninghub / billing=credits）一律不参与
    if (m.provider && m.provider !== 'comfy-local') return false;
    if (m.billing === 'credits' || m.billing === 'paid') return false;
    // 市集条目只有提示词：必须有 prompt 入参才跑得起来
    if (!(m.params && m.params.prompt)) return false;
    const id = String(m.id || '').toLowerCase();
    // 编辑 / 角色 / 场景这类专用流要参考图或自带固定提示词，不适合纯提示词对比
    if (/-edit|krea2-character|krea2-scene/.test(id)) return false;
    // fx-* 是测试夹具，不是给人用的生图模型
    if (/(^|\/)fx-/.test(id)) return false;
    return true;
  });
}

/** 默认对比的本地免费文生图主力（不同家族，横向看效果最直观）。 */
const CMP_PREFERRED = [
  'custom/krea2', 'custom/qwen21-t2i', 'custom/moss-t2i',
  'custom/mj-krea', 'builtin/qwen21-turbo-t2i',
];

async function openCompare() {
  const item = state.current;
  if (!item) return;
  const models = cmpImageModels();
  if (!models.length) {
    toast('还没有可用的生图模型，先去「模型接入」登记', true);
    return;
  }
  $('#mkCmpSub').textContent = item.title || '';
  const prompt = $('#mkPrompt').value || item.prompt || '';
  $('#mkCmpPrompt').textContent = prompt;
  /* 每次开弹窗重探一轮：队列是实时量，服务端 5 秒缓存兜底 */
  loadCmpChannels();
  // 默认勾 3 个本地免费主力模型；这份清单是真实存在的本地模型，不再依赖写死的云端子串
  const byId = new Map(models.map(m => [m.id, m]));
  const picked = [];
  CMP_PREFERRED.forEach(id => { if (byId.has(id) && picked.length < 3) picked.push(byId.get(id)); });
  if (!picked.length) picked.push(...models.slice(0, Math.min(3, models.length)));
  state.cmp.selected = picked.map(m => m.id);
  state.cmp.seq += 1;
  state.cmp.running = false;
  state.cmp.cells = {};
  renderCmpModels(models);
  renderCmpCells(models);
  $('#mkCmpMask').hidden = false;
}

function closeCompare() {
  state.cmp.seq += 1;   // 作废在飞的轮询
  state.cmp.running = false;
  $('#mkCmpMask').hidden = true;
}

function renderCmpModels(models) {
  const box = $('#mkCmpModels');
  box.innerHTML = models.map(m => {
    const on = state.cmp.selected.indexOf(m.id) >= 0;
    const label = m.label || m.name || String(m.id).split('/').pop();
    return `<label class="mk-cmp-chip${on ? ' on' : ''}" title="${esc(m.id)}">
      <input type="checkbox" data-cmpmodel="${esc(m.id)}" ${on ? 'checked' : ''}>
      <i></i><span>${esc(label)}</span></label>`;
  }).join('');
  box.querySelectorAll('[data-cmpmodel]').forEach(input => {
    input.onchange = () => {
      const id = input.dataset.cmpmodel;
      const on = input.checked;
      const sel = state.cmp.selected;
      if (on && sel.indexOf(id) < 0) {
        if (sel.length >= CMP_MAX) {
          input.checked = false;
          toast('一次最多对比 ' + CMP_MAX + ' 个模型', true);
          return;
        }
        sel.push(id);
      } else if (!on) {
        state.cmp.selected = sel.filter(x => x !== id);
      }
      input.parentElement.classList.toggle('on', input.checked);
      renderCmpCells(models);
    };
  });
}

function renderCmpCells(models) {
  const grid = $('#mkCmpGrid');
  const chosen = models.filter(m => state.cmp.selected.indexOf(m.id) >= 0);
  if (!chosen.length) {
    grid.innerHTML = '<div class="mk-cmp-empty">先勾几个模型，再点「开始对比」。</div>';
    $('#mkCmpRun').disabled = true;
    return;
  }
  $('#mkCmpRun').disabled = state.cmp.running;
  grid.innerHTML = chosen.map(m => {
    const label = m.label || m.name || String(m.id).split('/').pop();
    const cell = state.cmp.cells[m.id] || {};
    return `<div class="mk-cmp-cell" data-cell="${esc(m.id)}">
      <div class="mk-cmp-cell-head"><b title="${esc(m.id)}">${esc(label)}</b>
        <span class="mk-cmp-state ${cell.stateClass || ''}">${esc(cell.stateText || '待运行')}</span></div>
      <div class="mk-cmp-run"><i style="width:${cell.pct || 0}%"></i></div>
      <div class="mk-cmp-shot">${cell.html || '<div class="mk-cmp-ph">等待开始</div>'}</div>
      <div class="mk-cmp-cell-foot">${cell.foot || ''}</div>
    </div>`;
  }).join('');
}

function cmpSetCell(modelId, patch) {
  state.cmp.cells[modelId] = Object.assign({}, state.cmp.cells[modelId] || {}, patch);
  const grid = $('#mkCmpGrid');
  const cell = grid && grid.querySelector('[data-cell="' + CSS.escape(modelId) + '"]');
  if (!cell) return;
  const data = state.cmp.cells[modelId];
  const st = cell.querySelector('.mk-cmp-state');
  if (st) { st.textContent = data.stateText || ''; st.className = 'mk-cmp-state ' + (data.stateClass || ''); }
  const bar = cell.querySelector('.mk-cmp-run i');
  if (bar) bar.style.width = (data.pct || 0) + '%';
  const shot = cell.querySelector('.mk-cmp-shot');
  if (shot && data.html !== undefined) shot.innerHTML = data.html;
  const foot = cell.querySelector('.mk-cmp-cell-foot');
  if (foot && data.foot !== undefined) foot.innerHTML = data.foot;
}

/** 取模型的默认参数：与模型应用页首屏一致，prompt 不在 params 里（走顶层）。 */
function cmpDefaults(model) {
  const params = {};
  Object.entries(model.params || {}).forEach(([key, spec]) => {
    if (!spec || key === 'prompt') return;
    if (spec.default !== undefined && spec.default !== '') params[key] = spec.default;
  });
  return params;
}

/** 从任务结果里挑出第一张图：结果可能是 items[] / images[] / outputs[]。 */
function cmpFirstImage(result) {
  if (!result) return '';
  const pools = [result.items, result.images, result.outputs];
  for (const pool of pools) {
    if (!Array.isArray(pool)) continue;
    for (const row of pool) {
      const url = typeof row === 'string' ? row : (row && (row.url || row.path));
      if (url && /\.(png|jpe?g|webp|gif)(\?|$)/i.test(String(url))) return String(url);
    }
  }
  return '';
}

async function cmpWaitTask(taskId, modelId, seq) {
  for (let tries = 0; tries < CMP_MAX_TRIES; tries += 1) {
    if (seq !== state.cmp.seq) return null;   // 用户关窗 / 重跑：作废
    await new Promise(r => setTimeout(r, CMP_POLL_MS));
    let cur;
    try {
      cur = await api('/api/gen/tasks/' + encodeURIComponent(taskId));
    } catch (e) {
      cmpSetCell(modelId, { stateText: '查询失败', stateClass: 'err' });
      return null;
    }
    if (seq !== state.cmp.seq) return null;
    const pct = cur.progress && cur.progress.percent;
    if (cur.status === 'running') {
      cmpSetCell(modelId, { stateText: '生成中…' + (pct !== undefined ? ' ' + Math.round(pct) + '%' : ''),
        pct: pct || 0, html: '<div class="mk-cmp-ph">正在生成…</div>' });
    } else if (cur.status === 'succeeded') {
      cmpSetCell(modelId, { stateText: '完成', stateClass: 'ok', pct: 100 });
      return cur;
    } else if (['failed', 'canceled'].indexOf(cur.status) >= 0) {
      cmpSetCell(modelId, { stateText: cur.status === 'failed' ? '失败' : '已取消', stateClass: 'err',
        html: '<div class="mk-cmp-ph">' + esc(cur.error || '任务没有成功') + '</div>' });
      return null;
    }
  }
  cmpSetCell(modelId, { stateText: '超时', stateClass: 'err', html: '<div class="mk-cmp-ph">等待超时，可单独重试</div>' });
  return null;
}

async function runCompare() {
  if (state.cmp.running) return;
  const item = state.current;
  if (!item) return;
  const prompt = $('#mkPrompt').value || item.prompt || '';
  if (!prompt.trim()) { toast('这条没有提示词，没法跑对比', true); return; }
  const models = cmpImageModels().filter(m => state.cmp.selected.indexOf(m.id) >= 0);
  if (!models.length) return;
  const seq = ++state.cmp.seq;
  state.cmp.running = true;
  $('#mkCmpRun').disabled = true;
  $('#mkCmpSelAll').disabled = true;
  renderCmpCells(models);
  // 负面词：仅本地模型合约里有该字段时才带（远端条目本身没有负面词）
  const negative = $('#mkNegative').value || '';
  models.forEach(m => {
    cmpSetCell(m.id, { stateText: '排队…', pct: 0,
      html: '<div class="mk-cmp-ph">已提交，排队中…</div>', foot: '' });
  });
  const negativeFor = m => (negative && (m.params || {}).negative_prompt) ? negative : '';
  // 并行提交：谁先受理谁先跑，不串行等
  const runs = models.map(async m => {
    const params = cmpDefaults(m);
    const neg = negativeFor(m);
    if (neg) params.negative_prompt = neg;
    const payload = { model_id: m.id, params, prompt,
      channel_id: state.cmp.channelId || '',   // 空串 = 跟随全局默认
      snapshot: { label: '灵感版本对比' } };
    let task;
    try {
      task = await post('/api/gen/tasks', payload);
    } catch (e) {
      cmpSetCell(m.id, { stateText: '提交失败', stateClass: 'err',
        html: '<div class="mk-cmp-ph">' + esc(e.message) + '</div>' });
      return;
    }
    if (seq !== state.cmp.seq) return;
    cmpSetCell(m.id, { stateText: '已排队', pct: 2 });
    const done = await cmpWaitTask(task.task_id, m.id, seq);
    if (!done || seq !== state.cmp.seq) return;
    const url = cmpFirstImage(done.result);
    if (!url) {
      cmpSetCell(m.id, { stateText: '无图片', stateClass: 'err',
        html: '<div class="mk-cmp-ph">任务成功但没返回图片</div>' });
      return;
    }
    cmpSetCell(m.id, {
      html: '<img src="' + esc(url) + '" alt="' + esc(m.label || m.id) + '">',
      foot: '<a href="' + esc(url) + '" target="_blank" rel="noreferrer">查看原图 ↗</a>'
        + '<span style="font-size:10px;color:var(--text3);margin-left:auto">点图看大图</span>',
    });
  });
  await Promise.all(runs);
  if (seq === state.cmp.seq) {
    state.cmp.running = false;
    $('#mkCmpRun').disabled = false;
    $('#mkCmpSelAll').disabled = false;
    toast('对比完成 · 点图可看大图');
  }
}

/* --------------------------- 本地封面缓存 --------------------------- */

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(0) + ' KB';
  if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
  return (n / 1073741824).toFixed(2) + ' GB';
}

/* 下载跑在服务端后台，这里只负责把进度画出来：
   窗口关掉、切 tab 都不影响它继续拉，回来时 `running` 还在就接着轮询。 */
function pollCache(immediate) {
  clearTimeout(pollCache._t);
  const tick = async () => {
    try {
      const p = await api('/api/inspirations/cache/prefetch');
      state.cache = state.cache || {};
      state.cache.prefetch = p;
      renderCache();
      if (p.running) {
        pollCache._t = setTimeout(tick, 1200);
        return;
      }
      // 收尾时后端统计有 5s 缓存，强制刷一次，否则数字还是下载前的
      state.cache = await api('/api/inspirations/cache?fresh=1');
      renderCache();
      renderSourcePanel();
      if (p.ok) toast(`封面已下载 ${p.ok} 张${p.fail ? `，失败 ${p.fail} 张` : ''}`);
    } catch (err) {
      pollCache._t = setTimeout(tick, 2500);
    }
  };
  pollCache._t = setTimeout(tick, immediate ? 400 : 1200);
}

async function loadCache() {
  try {
    state.cache = await api('/api/inspirations/cache');
    renderCache();
    renderStats();
    // 来源行里的「封面 x/y」依赖这份统计，弹窗开着就跟着重画一次
    if (!$('#mkSrcMask').hidden) renderSourcePanel();
    if (state.cache.prefetch && state.cache.prefetch.running) pollCache();
  } catch (err) {
    /* 统计拿不到不影响来源列表 */
  }
}

function renderCache() {
  const c = state.cache;
  const stat = $('#mkCacheStat');
  if (!c || !stat) return;
  const p = c.prefetch || {};
  const bar = $('#mkCacheBar');
  const fill = $('#mkCacheFill');
  const stop = $('#mkCacheStop');
  const all = $('#mkCacheAll');
  const legacy = $('#mkCacheLegacy');
  const note = $('#mkCacheNote');

  if (p.running) {
    const pct = p.total ? Math.min(100, Math.round((p.done / p.total) * 100)) : 0;
    stat.textContent = `${p.scope_name || '全部来源'} · ${p.done}/${p.total}`;
    bar.hidden = false;
    fill.style.width = pct + '%';
    stop.hidden = false;
    all.disabled = true;
    legacy.hidden = true;
    note.classList.remove('done');
    note.textContent = `正在下载 ${p.done}/${p.total} · 成功 ${p.ok} · 失败 ${p.fail}${p.skip ? ` · 已有的 ${p.skip} 张直接跳过` : ''}。关掉这个窗口也会继续。`;
    return;
  }

  const w360 = (c.widths || []).find(w => w.width === 360) || { files: 0, bytes: 0 };
  const avg = w360.files ? w360.bytes / w360.files : 0;
  const rest = Math.max(0, (c.total_covers || 0) - (c.cached_covers || 0));
  stat.textContent = `${fmtBytes(c.bytes)} · ${c.files} 个文件 · 卡片封面 ${c.cached_covers || 0}/${c.total_covers || 0}`;
  bar.hidden = true;
  stop.hidden = true;
  all.disabled = false;
  all.textContent = rest && avg ? `全部下载到本地（约 ${fmtBytes(avg * rest)}）` : '全部下载到本地';
  const hasLegacy = c.legacy && c.legacy.files > 0;
  legacy.hidden = !hasLegacy;
  if (hasLegacy) legacy.textContent = `清理旧尺寸（${c.legacy.files} 个 · ${fmtBytes(c.legacy.bytes)}）`;
  if (p.finished_at && p.ok) {
    note.classList.add('done');
    note.textContent = `上次下载 ${p.ok} 张 · 新增 ${fmtBytes(p.bytes)}${p.fail ? ` · 失败 ${p.fail} 张（图床连不上，稍后重试即可）` : ''}。`;
  }
}

async function startPrefetch(sourceId) {
  const running = state.cache && state.cache.prefetch && state.cache.prefetch.running;
  if (running) { toast('正在下载，等这一批结束或点「停止」', true); return; }
  try {
    const p = await post('/api/inspirations/cache/prefetch', { source: sourceId || '' });
    if (!p.total) { toast('这个来源还没有条目缓存，先点「刷新」', true); return; }
    if (!p.running) { toast(`封面已经都在本地了（${p.skip} 张）`); return; }
    toast(`开始下载 ${p.total - p.skip} 张封面`);
    await loadCache();
    pollCache(true);
  } catch (err) {
    toast('下载失败：' + err.message, true);
  }
}

async function clearCache(legacy) {
  const c = state.cache || {};
  const size = legacy ? fmtBytes((c.legacy || {}).bytes) : fmtBytes(c.bytes);
  const what = legacy ? '早期尺寸的封面' : '全部本地封面';
  if (!confirm(`清掉${what}（约 ${size}）？之后翻页会重新按需下载；资产库里已入库的图不受影响。`)) return;
  try {
    const r = await api('/api/inspirations/cache' + (legacy ? '?legacy=true' : ''), { method: 'DELETE' });
    toast(`已清理 ${r.removed} 个文件，释放 ${fmtBytes(r.freed)}`);
    await loadCache();
    renderSourcePanel();
  } catch (err) {
    toast('清理失败：' + err.message, true);
  }
}

/* ------------------------------- 来源管理 ------------------------------- */

function openSources() {
  $('#mkSrcMask').hidden = false;
  renderSourcePanel();
  loadCache();
}

function closeSources() {
  $('#mkSrcMask').hidden = true;
}

function renderSourcePanel() {
  const box = $('#mkSrcList');
  const rows = state.sources || [];
  $('#mkSrcSub').textContent = `${rows.filter(s => s.enabled).length} 个启用 / 共 ${rows.length} 个`;
  box.innerHTML = rows.map(src => {
    const status = src.state === 'warming' ? '拉取中…'
      : src.state === 'error' ? '拉取失败'
        : src.count ? `${src.count} 条` : '还没有缓存';
    const when = src.fetched_at
      ? new Date(src.fetched_at).toLocaleString('zh-CN', { hour12: false }).slice(5, 16) : '';
    const cov = ((state.cache && state.cache.sources) || []).find(r => r.id === src.id);
    const covText = cov && cov.total ? `封面 ${cov.cached}/${cov.total}` : '';
    const covFull = cov && cov.total && cov.cached >= cov.total;
    return `<div class="mk-src-row${src.enabled ? '' : ' off'}">
      <div class="mk-src-main">
        <div class="mk-src-name">${esc(src.name)}${src.builtin ? '' : '<i class="mk-src-badge">自定义</i>'}</div>
        <div class="mk-src-meta">
          <span>${esc(status)}</span>${when ? `<span>更新于 ${esc(when)}</span>` : ''}
          ${covText ? `<span class="mk-src-cov${covFull ? ' full' : ''}" title="卡片封面已下载到本地的张数">${esc(covText)}</span>` : ''}
          ${src.error ? `<span class="mk-src-err" title="${esc(src.error)}">${esc(src.error.slice(0, 40))}</span>` : ''}
        </div>
        <div class="mk-src-url" title="${esc(src.url)}">${esc(src.url)}</div>
      </div>
      <div class="mk-src-acts">
        <button class="btn ghost" data-toggle="${esc(src.id)}">${src.enabled ? '停用' : '启用'}</button>
        <button class="btn ghost" data-cover="${esc(src.id)}" title="把这个来源的卡片封面下到本地，翻页不再等图床">下载封面</button>
        <button class="btn ghost" data-refresh="${esc(src.id)}">刷新</button>
        ${src.builtin ? '' : `<button class="btn ghost danger" data-del="${esc(src.id)}">删除</button>`}
      </div>
    </div>`;
  }).join('') || '<div class="mk-src-empty">还没有来源</div>';

  box.querySelectorAll('[data-toggle]').forEach(btn => {
    btn.onclick = async () => {
      const src = state.sources.find(s => s.id === btn.dataset.toggle);
      if (!src) return;
      try {
        await api(`/api/inspirations/sources/${encodeURIComponent(src.id)}`, {
          method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: !src.enabled }),
        });
        await loadSources();
        renderSourcePanel();
        if (state.source === src.id && !src.enabled) state.source = '';
        load();
      } catch (err) { toast('操作失败：' + err.message, true); }
    };
  });
  box.querySelectorAll('[data-cover]').forEach(btn => {
    btn.onclick = () => startPrefetch(btn.dataset.cover);
  });
  box.querySelectorAll('[data-refresh]').forEach(btn => {
    btn.onclick = async () => {
      btn.disabled = true;
      btn.textContent = '拉取中';
      try {
        const data = await api(`/api/inspirations/sources/${encodeURIComponent(btn.dataset.refresh)}/refresh`, { method: 'POST' });
        if (data.error) toast('拉取失败：' + data.error, true);
        else toast(`已更新 ${data.count} 条`);
        await loadSources();
        renderSourcePanel();
        load();
      } catch (err) { toast('刷新失败：' + err.message, true); }
      finally { btn.disabled = false; }
    };
  });
  box.querySelectorAll('[data-del]').forEach(btn => {
    btn.onclick = async () => {
      if (!confirm('删除这个自定义来源？条目缓存会一起清掉（不影响已存入资产库的内容）')) return;
      try {
        await api(`/api/inspirations/sources/${encodeURIComponent(btn.dataset.del)}`, { method: 'DELETE' });
        if (state.source === btn.dataset.del) state.source = '';
        await loadSources();
        renderSourcePanel();
        load();
      } catch (err) { toast('删除失败：' + err.message, true); }
    };
  });
}

async function addSource() {
  const name = $('#mkSrcName').value.trim();
  const url = $('#mkSrcUrl').value.trim();
  if (!url) { toast('先把 JSON 地址填上', true); return; }
  const btn = $('#mkSrcAdd');
  btn.disabled = true;
  btn.textContent = '拉取中…';
  try {
    const data = await post('/api/inspirations/sources', { name, url });
    $('#mkSrcName').value = '';
    $('#mkSrcUrl').value = '';
    toast(`已添加：${data.source.name}`);
    await loadSources();
    renderSourcePanel();
    state.source = data.source.id;
    load();
  } catch (err) {
    toast('添加失败：' + err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = '添加来源';
  }
}

/* ------------------------------- 对外 ------------------------------- */

function bind() {
  $('#mkFavOnly').onclick = () => {
    state.favOnly = !state.favOnly;
    load();
  };
  let timer = null;
  $('#mkSearch').oninput = e => {
    clearTimeout(timer);
    const value = e.target.value;
    timer = setTimeout(() => { state.q = value.trim(); load(); }, 260);
  };
  $('#mkMore').onclick = () => load(true);
  $('#mkModalClose').onclick = () => closeDetail();
  $('#mkMask').onclick = e => { if (e.target === $('#mkMask')) closeDetail(); };
  $('#mkFav').onclick = () => { if (state.current) toggleFavorite(state.current.id); };
  $('#mkCollect').onclick = () => { if (state.current) collect(state.current.id); };
  $('#mkOpenAsset').onclick = () => {
    const id = state.current && state.current.asset_id;
    if (!id) return;
    if (window.AssetManager && window.AssetManager.showAsset) {
      closeDetail();
      window.AssetManager.showAsset(id);
    } else {
      location.href = '/asset-manager.html?tab=media#asset=' + encodeURIComponent(id);
    }
  };
  $('#mkApps').onclick = () => toApps();
  $('#mkToCanvas').onclick = () => toCanvas();
  /* 选「＋ 新建画布…」时在旁边露一个名称输入框：
     原生 prompt() 在深色主题下是白底系统框，而且会打断页面。 */
  $('#mkCanvas').onchange = e => {
    const box = $('#mkNewCanvasName');
    if (!box) return;
    box.hidden = e.target.value !== '__new';
    if (!box.hidden) {
      box.value = (state.current && state.current.title) || '灵感复刻';
      box.focus();
      box.select();
    }
  };
  $('#mkReplicate').onclick = () => { if (state.current) replicate(state.current.id); };
  $('#mkCompare').onclick = () => openCompare();
  $('#mkCmpClose').onclick = () => closeCompare();
  $('#mkCmpMask').onclick = e => { if (e.target === $('#mkCmpMask')) closeCompare(); };
  $('#mkCmpSelAll').onclick = () => {
    const models = cmpImageModels();
    const all = models.length <= CMP_MAX;
    state.cmp.selected = all ? models.map(m => m.id) : models.slice(0, CMP_MAX).map(m => m.id);
    if (!all) toast('一次最多对比 ' + CMP_MAX + ' 个，已选前 ' + CMP_MAX + ' 个');
    renderCmpModels(models);
    renderCmpCells(models);
  };
  $('#mkCmpRun').onclick = () => runCompare();
  $('#mkCmpChannel').addEventListener('change', e => {
    state.cmp.channelId = e.target.value || '';
  });
  $('#mkCopyPrompt').onclick = () => copyText($('#mkPrompt').value, '提示词已复制');
  $('#mkCopyNegative').onclick = () => copyText($('#mkNegative').value, '负面提示词已复制');
  $('#mkSrcClose').onclick = () => closeSources();
  $('#mkSrcMask').onclick = e => { if (e.target === $('#mkSrcMask')) closeSources(); };
  $('#mkSrcAdd').onclick = () => addSource();
  $('#mkCacheAll').onclick = () => startPrefetch('');
  $('#mkCacheLegacy').onclick = () => clearCache(true);
  $('#mkCacheClear').onclick = () => clearCache(false);
  $('#mkCacheStop').onclick = async () => {
    try { await post('/api/inspirations/cache/prefetch/cancel'); toast('已停止下载'); } catch (e) { }
  };
  $('#mkStatCollectedBox').onclick = () => {
    // 市集与资产库是一体的：点「已入库」直接落到媒体资产、来源筛到「灵感市集」，
    // 而不是让人自己回侧栏找、再猜哪个筛选项。
    if (window.AssetManager && window.AssetManager.showSource) {
      window.AssetManager.showSource('inspiration');
    } else {
      location.href = '/asset-manager.html?tab=media&source=inspiration';
    }
  };
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (!$('#mkCmpMask').hidden) closeCompare();
    else if (!$('#mkSrcMask').hidden) closeSources();
    else if (!$('#mkMask').hidden) closeDetail();
  });
  /* 主页跳过来的深链：`?q=` 关键词、`?src=<来源 id>`。
     只在首次装载套一次——之后切 tab 由市集自己的控件接管，不再被 URL 抢回去。
     放在 loadSources() 之前：来源条首帧就要把选中的那枚标亮。 */
  const deepParams = new URLSearchParams(location.search);
  const deepQ = (deepParams.get('q') || '').trim();
  const deepSrc = (deepParams.get('src') || '').trim();
  if (deepQ) {
    state.q = deepQ;
    const box = $('#mkSearch');
    if (box) box.value = deepQ;
    /* 带关键词进来却没指定来源：范围自动放到「全部来源」。
       主页搜索框说的是「搜灵感、提示词、画风」，只搜这几十条精选等于骗人。 */
    if (!deepSrc) state.source = 'all';
  }
  if (deepSrc) state.source = deepSrc;

  /* 来源要先落地再取列表：精选为空时下面会把默认来源改成「全部来源」，
     同时发的话第一次 load 会带着空来源跑，网格空一下再重画，像坏了。 */
  loadSources().then(() => { load(); });
  loadCache();
  /* ?item=<id> 深链：从资产库「在市集里看原件」跳回来时直接开这条详情 */
  const deepItem = new URLSearchParams(location.search).get('item');
  if (deepItem) setTimeout(() => openDetail(deepItem), 80);
}

let booted = false;

window.InspirationMarket = {
  /** 切到市集 tab：首屏只取一次，之后靠内存里的 state 过滤 */
  show() {
    if (!booted) {
      booted = true;
      bind();
    } else {
      loadSources();
      load();
    }
  },
  hide() {
    if (!$('#mkCmpMask').hidden) closeCompare();
    if (!$('#mkMask').hidden) closeDetail();
    if (!$('#mkSrcMask').hidden) closeSources();
  },
  /** 外部（资产库 / 画布）按条目 id 直接开详情 */
  open(id) { if (id) openDetail(id); },
  /** 资产库改动后由外部调用，保证「已入库」角标不过期 */
  refresh() { if (booted) load(); },
  /** 渠道选项表（纯函数，给 e2e 验算排序与置灰语义） */
  cmpChannelOptions: cmpChOptions,
};
})();
