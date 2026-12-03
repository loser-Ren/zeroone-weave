/* hardcode-audit: ui-form —— TABS 是分类导航（与 app-nav.js 的导航项同一性质），
   属于界面形态而不是业务模型清单；文件里出现的 `127.0.0.1` 只在说明文案里，
   真正的地址由后端 /api/mcp/config 下发，前端不另存一份。 */
/* 设置 · 全局弹窗（AGENTS 9.3）
 *
 * 为什么从「一页」改成「一层」：设置是一堆互不相干的东西（开关、外观、接入、
 * 插件、互通），做成整页时用户点进去-改一项-再返回，来回三次就不知道自己
 * 从哪来的。收进弹窗之后，脚下那页画布不动，改完关掉就回到原位。
 *
 * 三条规矩：
 *   1. **一份实现**。五个接入分类用 iframe 载入原页面（?embed=1 里 app-nav 已把
 *      侧栏隐藏），功能一字不改；设置这边只负责「摆入口 + 报状态」，不在两处
 *      各长一半表单。所以这里没有第二套「新建连接」。
 *   2. **MCP 是一个开关，不是一张登记表**。打开 = 本项目变成 MCP 服务器，外面的
 *      AI 连 `/api/mcp` 操作画布；关掉端点直接 404。这里只有滑块 + 两个勾选项。
 *   3. **令牌默认遮蔽**。显示 `mcp-••••` + 末四位，点「显示」才去 /api/mcp/token
 *      取明文（后端只对回环请求给）。换令牌立刻生效，旧令牌当场失效。
 *
 * 挂载：任意页面引一行 <script src="/static/js/settings-modal.js">，它会自己往
 * 有 .topbar 的页面顶栏插一个设置按钮，并接管侧栏「设置」项（app-nav.js 的
 * data-settings-open）。画布页没有 .topbar，也不再在侧栏放设置项：那边由
 * canvas-topbar-tools.js 挂顶栏右列的齿轮「设置」，调 __settingsModal.open()。
 * 快捷键 Ctrl/Cmd + , 与 Esc 全站可用。
 */
(function () {
  'use strict';

  if (window.__settingsModal) return;

  var CSS_HREF = '/static/css/settings.css?v=' + (window.__ASSET_V__ || '');
  /* iframe 里的页面（?embed=1）不再套一层设置：那层在外头，里头上设置只会叠罗汉 */
  var IN_FRAME = /[?&]embed=1(?:&|$)/.test(location.search) && window.self !== window.top;

  var CFG = '/api/mcp/config';

  var ICON = {
    slider: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.2"/><circle cx="8" cy="17" r="2.2"/>',
    palette: '<path d="M12 3a9 9 0 100 18h1.4a2.2 2.2 0 001.6-3.8c-.5-.5-.1-1.5.6-1.5H18a3 3 0 003-3A8.8 8.8 0 0012 3z"/><circle cx="7.6" cy="11.6" r="1"/><circle cx="10.6" cy="7.9" r="1"/><circle cx="15.2" cy="8.6" r="1"/>',
    box: '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/>',
    swap: '<path d="M4 8h13l-3-3M20 16H7l3 3"/>',
    comfy: '<rect x="3" y="3" width="18" height="18" rx="4"/><rect x="8" y="8" width="8" height="8" rx="1"/><path d="M12 3v5M12 16v5M3 12h5M16 12h5"/>',
    flow: '<circle cx="6" cy="6" r="2.4"/><circle cx="6" cy="18" r="2.4"/><circle cx="18" cy="12" r="2.4"/><path d="M8.2 7.2l7.6 3.6M8.2 16.8l7.6-3.6"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.6v.01"/>',
    close: '<path d="M6 6l12 12M18 6L6 18"/>'
  };

  /* 分类就是这几个，顺序按「越常用越靠上」，并按三段收拢：
     应用（外观 / 常规）→ 接入与扩展（ComfyUI / 模型接入 / 工作流互通）→ 其它（关于）。
     2026-11-17 外观提到第一位并作为默认打开的那栏：常规里只有 MCP 一个低频开关，
     不该占着「打开设置第一眼」的位置。MCP 本身没动，仍在常规里。
     七条平铺时用户要一条条读完才知道哪几条说的是同一件事，分段之后扫三个小标题就够。
     接入页各自带自己的页面，收在这里以后侧栏就不用再排四五条。
     4.25 新增 ComfyUI：一页汇总地址 / 工作流 / 显存，同样是 iframe，不写第二套表单。
     4.31 执行端并进来：那一栏原来单列，点开是第二个「执行端」整页，与本页的地址摘要
     说同一件事却分两处改。现在执行端由 exec-pool.js 就地挂在 ComfyUI 页里，
     分类表里不再有「执行端」，它的人头数挂到 ComfyUI 这一栏的徽标上。
     4.36 插件撤掉：渠道插件是后台能力，本机 ComfyUI 已经内置且 ComfyUI 那一栏就是
     它的配置入口，再单列一栏只是让人以为「插件要自己配」。页面 /plugins 仍在（ZIP 导入、
     启停、检查连接），入口收进 ComfyUI 页「高级」里的一个链接——平时看不见，要用点得到。 */
  var GROUPS = [
    { id: 'app', label: '应用' },
    { id: 'link', label: '接入与扩展' },
    { id: 'other', label: '其它' }
  ];
  var TABS = [
    { id: 'appearance', label: '外观', icon: 'palette', group: 'app' },
    { id: 'general', label: '常规', icon: 'slider', group: 'app' },
    { id: 'comfy', label: 'ComfyUI', icon: 'comfy', page: '/comfy-simple', count: 'navComfy', group: 'link' },
    { id: 'models', label: '模型接入', icon: 'box', page: '/model-providers', count: 'navProviders', group: 'link' },
    /* 2026-11-28 用户口径「助手配置放到配置 UI 里」：这一栏从「iframe 载 /pipelines」
       改成弹窗内直接管理助手（新建 / 编辑 / 删除 / 测连接）。/pipelines 那页（步骤、
       技能、厂商）仍在，入口收在本栏底部一个链接里——两件事别混成一件。 */
    { id: 'pipelines', label: 'AI 助手', icon: 'flow', group: 'link' },
    { id: 'interop', label: '工作流互通', icon: 'swap', page: '/workflow-exchange', group: 'link' },
    { id: 'about', label: '关于', icon: 'info', group: 'other' }
  ];

  /* 默认落在外观：打开设置第一眼是选主题（高频），MCP 留在常规那一栏（低频）。
     深链 /settings?tab=xxx 与侧栏 data-settings-tab 仍可覆盖它。 */
  var state = { tab: 'appearance', mcp: null, tokenShown: false, plain: '', frames: {},
                status: null, lastFocus: null, built: false,
                auth: null, net: null,
                agents: null, agDraft: null,
                /* 「拉取模型」拉回来的清单：只活在内存里，保存助手时不带它 */
                agCatalog: [], agShowAll: false };

  /* UI 画质：只改界面渲染细节，不进画布 JSON、不改生成参数。
     与主题分开存——液态玻璃 2.0 消费它，其它主题也能用「流畅」档关动画。 */
  var QUALITY_KEY = 'libtvs.uiQuality.v1';
  var QUALITY_LEVELS = [
    { key: 'lite', label: '流畅', hint: '关闭毛玻璃与动画，低配机 / 远程桌面' },
    { key: 'standard', label: '标准', hint: '默认观感' },
    { key: 'fine', label: '精细', hint: '更强模糊、饱和与阴影' }
  ];

  function svg(body) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
      + 'stroke-linecap="round" stroke-linejoin="round">' + body + '</svg>';
  }
  function esc(v) {
    return String(v == null ? '' : v).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function $(id) { return document.getElementById(id); }

  function toast(msg, bad) {
    var el = $('smToast');
    if (!el) return;
    el.textContent = msg;
    el.style.borderColor = bad ? 'var(--danger)' : 'var(--line2)';
    el.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { el.hidden = true; }, bad ? 7000 : 4200);
  }

  async function api(path, method, body) {
    var res = await fetch(path, {
      method: method || 'GET',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
      cache: 'no-store'
    });
    var text = await res.text();
    var data;
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { detail: text }; }
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    return data;
  }

  function copyText(text) {
    if (!text) return Promise.reject(new Error('没有可复制的内容'));
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    // 127.0.0.1 在老浏览器里不算安全上下文：退回执行命令
    var box = document.createElement('textarea');
    box.value = text;
    box.style.position = 'fixed';
    box.style.opacity = '0';
    document.body.appendChild(box);
    box.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(box);
    return ok ? Promise.resolve() : Promise.reject(new Error('浏览器不允许复制，请手动选中'));
  }

  /* ------------------------------------------------------------ 弹窗骨架 */

  function injectCss() {
    if (document.querySelector('link[data-sm-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-sm-css', '1');
    document.head.appendChild(link);
  }

  /* 画布页（h3.html）没有引 shell.css，`--card` 这类变量名在那边不存在，
     sm-bare 兜底块（settings.css）里有全套自带默认值的变量。以前按「--card 是否
     为空」猜有没有外壳：外观设置过一次后，canvas-themes.css 会在画布页把 --card
     映射出来（映射块不带 --st-overlay / --st-shadow 这批结构量），弹窗就误判成
     有外壳——遮罩和阴影全丢，整个叠在画布上。改看 shell.css 这张表在不在，
     与主题无关，怎么都不会猜错。 */
  function bareHost() {
    try {
      return !document.querySelector('link[href*="shell.css"]');
    } catch (e) {
      return false;
    }
  }

  /* 「常规」= 服务监听 + MCP 服务 + 访问鉴权。
     监听是整站的地址，排最前面；它与另外两块不同：**改完要重启才生效**
     （socket 在启动时就绑定了），所以这里是「表单 + 保存 + 重启」，
     不是开关。MCP 与鉴权都是「只有开不开一个决定」，用开关 + 说明牌。 */
  function generalHtml() {
    return ''
      + '<div class="sm-tab" data-tab="general">'
      + '  <div class="sm-sec">'
      + '    <h3>服务监听</h3>'
      + '    <p>这一套在哪个地址、哪个端口上提供服务。改完点保存，<b>重启后生效</b>——'
      + '       监听地址在启动那一刻就绑定了，运行中换不掉。改成「所有网卡」之前，'
      + '       先打开下面的访问鉴权。</p>'
      + '    <div class="mcp-panel" id="netPanel">'
      + '      <div class="mcp-hero">'
      + '        <div>'
      + '          <div class="mcp-state"><span class="mcp-dot"></span>'
      + '            <b id="netState">127.0.0.1:3200</b>'
      + '            <span class="mcp-badge" id="netBadge">仅本机</span>'
      + '            <span class="mcp-badge write" id="netPending" hidden>待重启</span></div>'
      + '          <p class="mcp-sub" id="netSub">读取中…</p>'
      + '        </div>'
      + '      </div>'
      + '      <div class="mcp-rows">'
      + '        <div class="mcp-row"><label>监听地址</label>'
      + '          <div class="mcp-copy"><select class="auth-input" id="netHost">'
      + '            <option value="127.0.0.1">仅本机（127.0.0.1）</option>'
      + '            <option value="0.0.0.0">所有网卡（0.0.0.0，局域网可访问）</option>'
      + '            <option value="__custom">自定义 IP…</option>'
      + '          </select></div></div>'
      + '        <div class="mcp-row" id="netCustomRow" hidden><label>自定义地址</label>'
      + '          <div class="mcp-copy"><input class="auth-input" id="netHostCustom"'
      + '            type="text" spellcheck="false" placeholder="比如 192.168.1.10"></div></div>'
      + '        <div class="mcp-row"><label>端口</label>'
      + '          <div class="mcp-copy"><input class="auth-input" id="netPort" type="number"'
      + '            min="1" max="65535" step="1" inputmode="numeric"></div></div>'
      + '      </div>'
      + '      <div class="mcp-foot-row">'
      + '        <button class="btn primary" type="button" id="netSave">保存</button>'
      + '        <button class="btn ghost" type="button" id="netRestart" hidden>立即重启</button>'
      + '        <span class="mcp-check" id="netHint"></span>'
      + '      </div>'
      + '      <p class="sm-hint" id="netFoot"></p>'
      + '    </div>'
      + '  </div>'
      + '  <div class="sm-sec">'
      + '    <h3>MCP 服务</h3>'
      + '    <p>打开后，本项目就是一台 MCP 服务器：外面的 AI（Claude Desktop、Cursor、'
      + '       其它 agent）连上这个地址，就能读画布、加节点、改提示词、连线、提交生成。'
      + '       默认可写，令牌必填。AI 助手里改画布会先问你确认范围；改开关不用重启。</p>'
      + '    <div class="mcp-panel" id="mcpPanel">'
      + '      <div class="mcp-hero">'
      + '        <div>'
      + '          <div class="mcp-state"><span class="mcp-dot"></span><b id="mcpState">已关闭</b>'
      + '            <span class="mcp-badge write" id="mcpMode">可写</span></div>'
      + '          <p class="mcp-sub" id="mcpSub">关闭时端点回 404，外面连不上。打开即生效。</p>'
      + '        </div>'
      + '        <label class="st-switch" title="打开后外面的 AI 才能连进来">'
      + '          <input type="checkbox" id="mcpSwitch"><span class="st-switch-track"><i></i></span>'
      + '        </label>'
      + '      </div>'
      + '      <div class="mcp-rows">'
      + '        <div class="mcp-row"><label>连接地址</label>'
      + '          <div class="mcp-copy"><code id="mcpUrl">读取中…</code>'
      + '            <button class="btn ghost" type="button" data-copy="mcpUrl">复制</button></div></div>'
      + '        <div class="mcp-row"><label>访问令牌</label>'
      + '          <div class="mcp-copy"><code id="mcpToken">—</code>'
      + '            <button class="btn ghost" type="button" id="mcpTokenToggle">显示</button>'
      + '            <button class="btn ghost" type="button" data-copy="mcpToken">复制</button>'
      + '            <button class="btn ghost" type="button" id="mcpRotate" title="换一个令牌，旧的立刻失效">换一个</button>'
      + '          </div></div>'
      + '      </div>'
      + '      <div class="mcp-opts">'
      + '        <label class="mcp-opt"><input type="checkbox" id="mcpReadOnly">'
      + '          <div><b>只读模式</b><span>只放开查询类工具；加节点、改提示词、连线、提交生成'
      + '            连清单里都不出现</span></div></label>'
      + '        <label class="mcp-opt"><input type="checkbox" id="mcpLan">'
      + '          <div><b>允许局域网访问</b><span>关着时只有本机 <code>127.0.0.1</code> 能连；'
      + '            打开后同网段可连，令牌照样要</span></div></label>'
      + '      </div>'
      + '      <div class="mcp-tools">'
      + '        <div class="mcp-tools-head"><b>开放的工具</b><span id="mcpToolCount">—</span></div>'
      + '        <div class="mcp-tool-list" id="mcpToolList"></div>'
      + '      </div>'
      + '      <div class="mcp-snippet">'
      + '        <div class="mcp-snippet-head"><b>客户端配置</b>'
      + '          <span>粘到 Claude Desktop 的 <code>claude_desktop_config.json</code> 或 '
      + '            Cursor 的 MCP 设置里，重启客户端即生效</span>'
      + '          <button class="btn ghost" type="button" id="mcpCopySnippet">复制</button></div>'
      + '        <pre id="mcpSnippet">读取中…</pre>'
      + '      </div>'
      + '      <div class="mcp-foot-row">'
      + '        <button class="btn primary" type="button" id="mcpSelfCheck">自检</button>'
      + '        <span class="mcp-check" id="mcpCheck">自检只做握手 + 拉工具清单，不调工具、不会产生生成任务。</span>'
      + '      </div>'
      + '      <p class="sm-hint" id="mcpLast"></p>'
      + '    </div>'
      + '  </div>'
      + '  <div class="sm-sec">'
      + '    <h3>访问鉴权</h3>'
      + '    <p>默认关闭，只有本机能打开这一套。打开后浏览器会要用户名和密码，'
      + '       页面、图片、iframe 嵌入页一起受保护（<code>/api/mcp</code> 除外，'
      + '       那里仍用 MCP 自己的令牌）。改完点保存，立即生效。</p>'
      + '    <div class="mcp-panel" id="authPanel">'
      + '      <div class="mcp-hero">'
      + '        <div>'
      + '          <div class="mcp-state"><span class="mcp-dot"></span><b id="authState">已关闭</b>'
      + '            <span class="mcp-badge" id="authBadge">不需要密码</span></div>'
      + '          <p class="mcp-sub" id="authSub">关闭时打开这一页不需要任何凭据。</p>'
      + '        </div>'
      + '        <label class="st-switch" title="打开后访问需要用户名和密码">'
      + '          <input type="checkbox" id="authSwitch"><span class="st-switch-track"><i></i></span>'
      + '        </label>'
      + '      </div>'
      + '      <div class="mcp-rows">'
      + '        <div class="mcp-row"><label>用户名</label>'
      + '          <div class="mcp-copy"><input class="auth-input" id="authUser" type="text"'
      + '            autocomplete="username" spellcheck="false" placeholder="比如 admin"></div></div>'
      + '        <div class="mcp-row"><label>密码</label>'
      + '          <div class="mcp-copy"><input class="auth-input" id="authPass" type="password"'
      + '            autocomplete="new-password" placeholder="留空表示不修改"></div></div>'
      + '      </div>'
      + '      <div class="mcp-foot-row">'
      + '        <button class="btn primary" type="button" id="authSave">保存</button>'
      + '        <span class="mcp-check" id="authHint">密码只存派生值，不存明文。</span>'
      + '      </div>'
      + '      <p class="sm-hint" id="authFoot"></p>'
      + '    </div>'
      /* 风险提醒常驻，不做成弹一次就被点掉的确认框：它说的四件事
         （明文传输、账号即权限、与局域网开关是两道闸、端口不归软件管）
         在打开鉴权之后依然成立，属于「用的时候要记得」而不是「开的时候点一下」。 */
      + '    <div class="auth-risk" id="authRisk">'
      + '      <h4><span class="auth-risk-dot"></span>开启前的风险提醒</h4>'
      + '      <ul>'
      + '        <li><b>它只拦「不知道密码的人」。</b>用户名和密码是明文随请求发出去的，'
      + '          HTTP 下同网段抓包能看到凭据和页面内容。要防这一层，得在前面套 HTTPS '
      + '          反向代理——本软件不做加密。</li>'
      + '        <li><b>能登录就等于能用你的一切。</b>画布、素材、生成记录、已配置的模型'
      + '          凭据都在同一个数据目录里；账号给出去，别人看到的是这些，'
      + '          也能消耗你的模型额度。</li>'
      + '        <li><b>和「允许局域网访问」是两道闸。</b>上面 MCP 面板那个开关放行网络，'
      + '          这里要求密码；只开其中一个，都挡不住同网段的人。</li>'
      + '        <li><b>端口、防火墙、路由器映射不归本软件管。</b>把 3200 暴露到公网之前，'
      + '          先确认这三层，再打开鉴权。</li>'
      + '      </ul>'
      + '      <span class="auth-risk-note">继续开启或使用，即表示你已知悉上述风险，'
      + '        并同意自行承担对外暴露带来的后果；完整条款见「关于 → 风险提醒与免责条款」。</span>'
      + '    </div>'
      + '  </div>'
      + '</div>';
  }

  function appearanceHtml() {
    return ''
      + '<div class="sm-tab" data-tab="appearance" hidden>'
      + '  <div class="sm-sec">'
      + '    <h3>全站主题</h3>'
      + '    <p>一个页面上切换，画布与其它页面一起生效。主题只改色板与连线基调，'
      + '       不动任何数据。</p>'
      + '    <div class="sm-themes" id="smThemes"></div>'
      + '    <p class="sm-hint" id="smThemeHint"></p>'
      + '  </div>'
      + qualityHtml()
      + windowSizeHtml()
      + '</div>';
  }

  /* UI 画质档位：偏好只存 localStorage，样式表按需注入一次。 */
  function readQuality() {
    var v = null;
    try { v = localStorage.getItem(QUALITY_KEY); } catch (e) { v = null; }
    return QUALITY_LEVELS.filter(function (q) { return q.key === v; }).length ? v : 'standard';
  }

  function injectQualityCss() {
    if (document.querySelector('link[data-ui-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/css/ui-quality.css?v=' + (window.__ASSET_V__ || '');
    link.setAttribute('data-ui-css', '1');
    document.head.appendChild(link);
  }

  function applyQuality(key) {
    var valid = QUALITY_LEVELS.filter(function (q) { return q.key === key; }).length ? key : 'standard';
    injectQualityCss();
    document.documentElement.setAttribute('data-ui-quality', valid);
    try { localStorage.setItem(QUALITY_KEY, valid); } catch (e) { /* 隐私模式：仅当前页生效 */ }
    renderQuality();
  }

  function qualityHtml() {
    return ''
      + '<div class="sm-sec" id="smQualitySec">'
      + '  <h3>UI 画质</h3>'
      + '  <p>只影响界面渲染：流畅档关掉毛玻璃、大范围阴影与动画，低配机和远程桌面更跟手。'
      + '     不改生成参数、画布数据或版本号。</p>'
      + '  <div class="sm-wratio" id="smQuality" role="group" aria-label="界面画质">'
      + QUALITY_LEVELS.map(function (q) {
        return '<button type="button" data-sm-quality="' + esc(q.key) + '" title="' + esc(q.hint) + '">'
          + esc(q.label) + '</button>';
      }).join('')
      + '  </div>'
      + '  <p class="sm-hint" id="smQualityHint"></p>'
      + '</div>';
  }

  function renderQuality() {
    var host = $('smQuality');
    if (!host) return;
    var cur = readQuality();
    var btns = host.querySelectorAll('[data-sm-quality]');
    for (var i = 0; i < btns.length; i += 1) {
      btns[i].classList.toggle('on', btns[i].getAttribute('data-sm-quality') === cur);
    }
    var hint = $('smQualityHint');
    if (hint) {
      var hit = QUALITY_LEVELS.filter(function (q) { return q.key === cur; })[0];
      hint.textContent = hit ? (cur === 'standard' ? '当前：标准（默认）' : '当前：' + hit.label + ' — ' + hit.hint) : '';
    }
  }

  /* 应用窗口大小只对桌面版有意义：浏览器里窗口是浏览器自己的，页面既改不了也
     记不住。所以整块默认 hidden，由 loadWinSize 确认有壳、且有这条命令才显示——
     和「更新」块一个口径，不给假入口。 */
  function windowSizeHtml() {
    return ''
      + '<div class="sm-sec" id="smWinSec" hidden>'
      + '  <h3>应用窗口大小</h3>'
      + '  <p>只影响桌面版窗口本身，不改画布内容。选一档立刻生效，下次打开也按这一档来；'
      + '     手动拖过的尺寸只在本次有效。</p>'
      + '  <div class="sm-wratio" id="smWinRatio" role="group" aria-label="窗口宽高比">'
      + WIN_RATIOS.map(function (r) {
        return '<button type="button" data-win-ratio="' + esc(r.key) + '">' + esc(r.key) + '</button>';
      }).join('')
      + '  </div>'
      + '  <div class="sm-wsize" id="smWinSizes"></div>'
      + '  <p class="sm-hint" id="smWinHint"></p>'
      + '</div>';
  }

  /* 「AI 助手」栏（2026-11-28）：直接管 data/agents.json 里的助手，不再 iframe 载
     /pipelines。理由：用户问「DS-flash 在哪配」——它其实是一条助手记录，配置入口
     以前只在画布面板的齿轮里，任务台/设置里都只能选不能改。现在收进设置弹窗，
     与 ComfyUI、模型接入并列；步骤/技能那套仍在 /pipelines，底部留一个链接。 */
  function agentsHtml() {
    return ''
      + '<div class="sm-tab" data-tab="pipelines" hidden>'
      + '  <div class="sm-sec">'
      + '    <div class="sm-ag-head">'
      + '      <div><h3>AI 助手</h3>'
      + '        <p>一层助手 = 一套「API 地址 + Key + 模型 + 画布权限」。这里改完，画布面板与'
      + '           任务台立即读到同一份配置；Key 只存服务端，不回传前端。</p></div>'
      + '      <div class="sm-acts sm-ag-headacts">'
      + '        <button class="btn primary" type="button" id="smAgNew">＋ 新建助手</button>'
      + '        <a class="btn ghost" href="/pipelines" target="_blank" rel="noopener">步骤 / 技能</a>'
      + '      </div>'
      + '    </div>'
      + '    <div class="sm-ag-list" id="smAgList"><p class="sm-hint">读取中…</p></div>'
      + '  </div>'
      + '  <div class="sm-sec" id="smAgEditSec" hidden>'
      + '    <h3 id="smAgEditTitle">新建助手</h3>'
      + '    <p id="smAgEditSub">填完保存即可；编辑已有助手时 Key 留空表示不修改。</p>'
      + '    <div class="sm-ag-form">'
      + '      <label class="sm-ag-field"><span>显示名</span>'
      + '        <input id="smAgName" placeholder="例如 DS-flash"></label>'
      + '      <label class="sm-ag-field"><span>API 地址</span>'
      + '        <input id="smAgBase" placeholder="https://api.deepseek.com/v1"></label>'
      + '      <label class="sm-ag-field"><span>API Key</span>'
      + '        <input id="smAgKey" type="password" autocomplete="off" placeholder="尚未设置"></label>'
      + '      <div class="sm-ag-field"><span>模型</span>'
      + '        <div class="sm-ag-modelrow">'
      + '          <input id="smAgModels" placeholder="逗号或换行分隔，第一个为默认">'
      + '          <button class="btn ghost sm-ag-fetch" type="button" id="smAgFetch">拉取模型</button>'
      + '        </div>'
      + '        <p class="sm-ag-note" id="smAgFetchHint"></p>'
      + '        <div class="sm-ag-models" id="smAgModelBox" hidden></div>'
      + '      </div>'
      + '      <div class="sm-ag-caps"><b>画布操作权限</b>'
      + '        <label class="sm-ag-check"><input type="checkbox" id="smAgRead"> 读取</label>'
      + '        <label class="sm-ag-check"><input type="checkbox" id="smAgWrite"> 写入</label>'
      + '        <label class="sm-ag-check"><input type="checkbox" id="smAgDelete"> 删除节点</label>'
      + '        <label class="sm-ag-check"><input type="checkbox" id="smAgEnabled"> 启用</label>'
      + '      </div>'
      + '      <div class="sm-acts">'
      + '        <button class="btn primary" type="button" id="smAgSave">保存</button>'
      + '        <button class="btn ghost" type="button" id="smAgCancel">取消</button>'
      + '        <button class="btn ghost" type="button" id="smAgTest" hidden>测试连接</button>'
      + '        <span class="sm-ag-msg" id="smAgMsg"></span>'
      + '      </div>'
      + '    </div>'
      + '  </div>'
      + '</div>';
  }

  /* 安装包不在仓库里、也不在本机服务上，实际放在网盘共享目录。
     这一块全部由 /api/dist 下发（配置在数据目录的 distribution.json），
     页面上不留第二份地址：换网盘只需要改那个 JSON，刷新即生效。 */
  function distHtml() {
    return ''
      + '<div class="sm-sec" id="smDistSec">'
      + '  <h3>Windows 安装包</h3>'
      + '  <p>安装包放在网盘共享目录里，仓库与服务都不存这份二进制。版本以网盘里的实际'
      + '     文件为准——这里的清单只记地址，可能落后于网盘。</p>'
      + '  <div class="sm-rows" id="smDist"></div>'
      + '  <p class="sm-hint" id="smDistHint"></p>'
      + '  <div class="sm-acts">'
      + '    <button class="btn primary" type="button" id="smDistOpen">打开网盘</button>'
      + '    <button class="btn ghost" type="button" id="smDistCopy">复制链接</button>'
      + '  </div>'
      + '</div>';
  }

  /* 桌面壁纸是分发层的东西，跟软件内主题无关：只提供一张品牌壁纸下载，
     由用户在系统设置里设为背景。不假装应用能改 Windows 壁纸。 */
  function wallpaperHtml() {
    return ''
      + '<div class="sm-sec" id="smWallpaper">'
      + '  <h3>桌面壁纸</h3>'
      + '  <p>织影品牌壁纸，1920 × 1080。下载后在系统桌面设置里设为背景即可；'
      + '     它不影响软件内的主题与画质。</p>'
      + '  <a class="sm-mini" style="text-decoration:none" '
      + '     href="/static/images/wallpaper-1920x1080.png" '
      + '     download="zhiying-wallpaper-1920x1080.png">下载壁纸</a>'
      + '</div>';
  }

  function aboutHtml() {
    return ''
      + '<div class="sm-tab" data-tab="about" hidden>'
      + '  <div class="sm-sec">'
      + '    <h3>本机环境</h3>'
      + '    <p>排错时对一下这几行：页面与静态资源的版本戳不一致，说明浏览器拿的是旧缓存。</p>'
      + '    <div class="sm-rows" id="smAbout"></div>'
      /* 桌面版才有的说明：换目录会把 data/assets/library.db 整份复制过去，
         由后端做（SQLite 在线备份），页面只负责选目录与重启。 */
      + '    <p class="sm-hint" id="smHomeHint" hidden></p>'
      + '  </div>'
      + distHtml()
      + wallpaperHtml()
      + updateHtml()
      + disclaimerHtml()
      + '</div>';
  }

  /* 免责条款常驻「关于」栏，不做勾选流程。开源软件把「同意」做成阻断式弹窗，
     等于在 Apache-2.0 之上加了额外条件——许可不允许。所以这里只做「可查」：
     条款可读、可复制，权利仍以 LICENSE 全文为准。 */
  function disclaimerHtml() {
    return ''
      + '<div class="sm-sec" id="smTerms">'
      + '  <h3>风险提醒与免责条款</h3>'
      + '  <p>这一节写给两种用法：要拿它交付东西，和要把它开放给别的机器。'
      + '     条款不改变开源许可授予你的权利，冲突时以 <code>LICENSE</code> 为准。</p>'
      + '  <ol class="sm-terms">'
      + '    <li><b>按「现状」提供。</b>软件不附带任何明示或默示担保，包括适销性、'
      + '      特定用途适用性与不侵权担保。代码以 Apache-2.0 授权，'
      + '      本页提示不构成对该许可的额外限制。</li>'
      + '    <li><b>生成内容由使用者负责。</b>图片、视频、音频、文本由第三方模型生成，'
      + '      可能有错误、偏见或与事实不符。商用、发布或用于训练之前，请自行核验'
      + '      著作权、肖像权、商标权与平台规则；因发布内容产生的纠纷与处罚，'
      + '      由使用者承担。</li>'
      + '    <li><b>对外开放的风险自负。</b>内置鉴权只是基础的账号密码门槛，'
      + '      不加密传输，也不替代防火墙与访问控制。开放到局域网或公网'
      + '      （含 <code>SIMPLE_ALLOW_REMOTE=1</code>）之前，请自行配置 HTTPS、'
      + '      网络隔离与备份；因暴露导致的未授权访问、额度消耗、数据泄露，'
      + '      作者不承担责任。</li>'
      + '    <li><b>数据与密钥自负。</b>画布、素材、模型凭据保存在本机数据目录，'
      + '      请自行备份与保管。磁盘故障、误删、系统重装造成的丢失，'
      + '      以及凭据泄露后的损失，作者不承担责任。</li>'
      + '    <li><b>不承诺不中断、无错误。</b>软件可能出错、卡住，或与新版模型/接口'
      + '      不兼容；在法律允许的范围内，作者不对间接损失、利润损失与商誉损失'
      + '      承担责任。</li>'
      + '    <li><b>第三方服务另有条款。</b>调用外部模型、云盘、更新源时，适用其各自的'
      + '      服务条款与隐私政策；本软件不对第三方服务的行为负责。</li>'
      + '  </ol>'
      + '  <p class="sm-hint">许可与来源见 <code>LICENSING.md</code>'
      + '    （核心 Apache-2.0 / 示例 MIT）；数据处理口径见 <code>PRIVACY.md</code>。</p>'
      + '</div>';
  }

  /* 更新只对桌面版有意义：浏览器里没有安装包可换，也不该假装能换。
     整块默认 hidden，由 loadUpdate 判断有壳才显示。 */
  function updateHtml() {
    return ''
      + '<div class="sm-sec" id="smUpdateSec" hidden>'
      + '  <h3>更新</h3>'
      + '  <p>桌面版按整包更新：应用代码与内置模板一起换。画布、素材、导入的应用都在数据目录，'
      + '     升级不会动它们。</p>'
      + '  <div class="sm-rows">'
      + '    <div class="sm-row"><span>桌面程序版本</span><b id="smUpdNow">—</b></div>'
      + '  </div>'
      + '  <p class="sm-hint" id="smUpdHint">下载页会列出所有版本；对照上面的版本号，选更新的安装。</p>'
      + '  <button class="btn primary" type="button" id="smUpdBtn">前往下载页</button>'
      + '</div>';
  }

  function frameHtml(tab) {
    return ''
      + '<div class="sm-tab" data-tab="' + tab.id + '" hidden>'
      + '  <iframe class="sm-frame" title="' + esc(tab.label) + '" hidden></iframe>'
      + '</div>';
  }

  function build() {
    /* boot() 会建一次，深链 `?tab=` 的 open() 也会建一次：没有这道闸，
       从 /settings?tab=general 进来会得到两个 #smRoot（同 id 的元素取第一个，
       显示的是它，但两份事件监听与两套 iframe 都挂着）。只许建一次。 */
    if (state.built) return;
    injectCss();

    /* 左栏按 GROUPS 分段渲染：保持 TABS 里的顺序，分段只是插小标题。
       分段信息只在这一处，别在别处再手写一遍分类顺序。 */
    var nav = '';
    GROUPS.forEach(function (g) {
      var rows = TABS.filter(function (t) { return t.group === g.id; });
      if (!rows.length) return;
      nav += '<div class="smodal-nav-cap"><span>' + esc(g.label) + '</span></div>';
      rows.forEach(function (t) {
        var em = t.count ? '<em id="' + t.count + '">—</em>' : '';
        nav += '<button class="smodal-item" type="button" data-sm-tab="' + t.id + '">'
          + svg(ICON[t.icon]) + '<span>' + esc(t.label) + '</span>' + em + '</button>';
      });
    });

    var panes = generalHtml() + appearanceHtml() + agentsHtml();
    TABS.forEach(function (t) { if (t.page) panes += frameHtml(t); });
    panes += aboutHtml();

    var root = document.createElement('div');
    root.className = 'smodal';
    root.id = 'smRoot';
    root.hidden = true;
    root.innerHTML = ''
      + '<div class="smodal-mask" data-sm-close></div>'
      + '<div class="smodal-win" role="dialog" aria-modal="true" aria-label="设置">'
      + '  <div class="smodal-head"><b>设置</b><div class="spacer"></div>'
      + '    <div class="smodal-acts" id="smActs" hidden></div>'
      + '    <button class="smodal-x" type="button" data-sm-close aria-label="关闭设置">'
      + svg(ICON.close) + '</button></div>'
      + '  <div class="smodal-body">'
      + '    <div class="smodal-nav"><div class="smodal-nav-list">' + nav + '</div>'
      + '      <div class="smodal-nav-foot"><span class="dot" id="smDot"></span>'
      + '        <span id="smVer">v0.1.0</span></div></div>'
      + '    <div class="smodal-pane" id="smPane">' + panes + '</div>'
      + '    <i class="smodal-fade" id="smFade" hidden></i>'
      + '  </div>'
      + '</div>';
    document.body.appendChild(root);

    var box = document.createElement('div');
    box.className = 'sm-toast';
    box.id = 'smToast';
    box.hidden = true;
    document.body.appendChild(box);

    if (bareHost()) {
      root.classList.add('sm-bare');
      box.classList.add('sm-bare');
    }

    bind();
    state.built = true;
  }

  /* ------------------------------------------------------------- 分类切换 */

  function frameOf(id) {
    var tab = paneOf(id);
    return tab ? tab.querySelector('iframe') : null;
  }
  function paneOf(id) {
    return document.querySelector('#smPane .sm-tab[data-tab="' + id + '"]');
  }

  /* iframe 只在第一次切到该分类时载入，之后切走不销毁：来回点几下不该
     让「模型接入」重新拉一次三张表。 */
  /* iframe 的 URL 带上全站版本戳：改过接入页的 JS（如模型删除从显示名改成
     slug）后，用户重开设置 / 点刷新能拿到新脚本，不会继续跑缓存里的旧逻辑。
     戳由 render() 注入的 window.__ASSET_V__ 提供，出 HTML 时已按 static/ 最新
     mtime 算好，跟页内其它 /static/ 引用同一个值（app/asset_version.py）。 */
  function frameUrl(page) {
    var sep = page.indexOf('?') < 0 ? '?' : '&';
    var v = window.__ASSET_V__ || '';
    return page + sep + 'embed=1' + (v ? '&v=' + encodeURIComponent(v) : '');
  }

  function ensureFrame(id) {
    var tab = TABS.filter(function (t) { return t.id === id; })[0];
    if (!tab || !tab.page) return;
    var fr = frameOf(id);
    if (!fr || fr.getAttribute('data-loaded')) return;
    fr.src = frameUrl(tab.page);
    fr.setAttribute('data-loaded', '1');
    fr.hidden = false;
  }

  /* 「下面还有」提示：右栏内容超出一屏时，底部浮一层渐隐；滚到底自动收掉。
     iframe 分类由页面自己滚，这里不管——否则会在页面上盖一层假影子。
     纯 CSS 做不到（要读 scrollHeight），所以按滚动 / 尺寸变化实时算。 */
  function syncFade() {
    var pane = $('smPane'), fade = $('smFade');
    if (!pane || !fade) return;
    if (pane.classList.contains('has-frame')) {
      fade.hidden = true;
      fade.classList.remove('more');
      return;
    }
    var more = pane.scrollHeight - pane.scrollTop - pane.clientHeight > 8;
    fade.hidden = !more;
    fade.classList.toggle('more', more);
  }

  function showTab(id) {
    if (!state.built) build();
    if (!paneOf(id)) id = 'general';
    state.tab = id;
    Array.prototype.forEach.call(document.querySelectorAll('#smPane .sm-tab'), function (el) {
      el.hidden = el.getAttribute('data-tab') !== id;
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-sm-tab]'), function (el) {
      el.classList.toggle('on', el.getAttribute('data-sm-tab') === id);
    });
    var pane = $('smPane');
    var cur = TABS.filter(function (t) { return t.id === id; })[0] || {};
    /* 嵌入页要整块给 iframe（不要内边距，否则页面里再滚一层）；
       「刷新 / 新标签打开」放在弹窗头部右侧——它属于这一栏，不属于页面内容。 */
    if (pane) {
      pane.scrollTop = 0;
      pane.classList.toggle('has-frame', !!cur.page);
    }
    if (window.requestAnimationFrame) requestAnimationFrame(syncFade);
    else syncFade();
    var acts = $('smActs');
    if (acts) {
      if (cur.page) {
        acts.innerHTML = '<button class="btn ghost" type="button" data-frame-reload="' + id + '">刷新</button>'
          + '<a class="btn ghost" href="' + esc(cur.page) + '" target="_blank" rel="noopener">新标签打开</a>';
        acts.hidden = false;
      } else {
        acts.innerHTML = '';
        acts.hidden = true;
      }
    }
    if (id === 'general') { loadNet(); loadMcp(); loadAuth(); }
    else if (id === 'appearance') { renderThemes(); loadWinSize(); }
    else if (id === 'pipelines') loadAgents();
    else if (id === 'about') loadAbout();
    else ensureFrame(id);
  }

  /* --------------------------------------------------------------- 开关 */

  function open(tab) {
    if (!state.built) build();
    if (tab) state.tab = tab;
    var root = $('smRoot');
    if (root.hidden) {
      state.lastFocus = document.activeElement;
      root.hidden = false;
      document.documentElement.setAttribute('data-sm-open', '1');
      document.body.style.overflow = 'hidden';
    }
    showTab(state.tab);
    loadStatus();
    loadCounts();
    var btn = document.querySelector('[data-sm-tab="' + state.tab + '"]');
    if (btn && btn.focus) btn.focus({ preventScroll: true });
    /* 弹窗铺满整屏后，背后那个输入框不该再吃键盘：焦点没落进弹窗时（宿主壳/输入法
       抢焦点），用户敲的字会写进页面上的搜索框，看着像「自己冒出来的」。 */
    var ae = document.activeElement;
    if (ae && ae !== root && !root.contains(ae)
        && /^(INPUT|TEXTAREA|SELECT)$/.test(String(ae.tagName || ''))) {
      try { ae.blur(); } catch (e) { /* 已不在 */ }
    }
  }

  function close() {
    var root = $('smRoot');
    if (!root || root.hidden) return;
    root.hidden = true;
    document.documentElement.removeAttribute('data-sm-open');
    document.body.style.overflow = '';
    /* 焦点还回去，但**不还给输入框**：用户 2026-11-28 截图「新建助手后
       『新助手』自己出现在画布搜索框里」——画布搜索框没有 name、也没有任何
       代码给它写值，唯一能落进去的路径就是关闭弹窗时焦点还给了它，
       输入法/宿主壳的残留字符在焦点回来的那一瞬写进了框里。文本框只 blur。 */
    var t = state.lastFocus;
    state.lastFocus = null;
    if (!t || !t.focus) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(String(t.tagName || ''))) {
      try { t.blur(); } catch (e) { /* 元素已不在 */ }
      return;
    }
    try { t.focus({ preventScroll: true }); } catch (e) { /* 元素已不在 */ }
  }

  /* --------------------------------------------------------- 计数与版本 */

  function loadStatus() {
    api('/api/status').then(function (s) {
      state.status = s;
      if ($('smVer') && s.version) $('smVer').textContent = 'v' + s.version;
      var dot = $('smDot');
      if (dot) dot.className = 'dot' + (s.generation === false ? '' : ' ok');
      var nav = document.querySelector('[data-nav="settings"]');
      if (nav) nav.title = '设置（v' + s.version + '）';
    }).catch(function () {
      if ($('smVer')) $('smVer').textContent = '离线';
    });
  }

  /* 计数都从各自原页面的接口取：弹窗里不另存一份统计，省得两边对不上。
     任何一项失败只影响它自己那一格（显示「—」），不把整块卡成空白。 */
  function setCount(id, value) {
    var el = $(id);
    if (el) el.textContent = value == null ? '—' : String(value);
  }

  function loadCounts() {
    api('/api/model-providers').then(function (d) {
      var c = d.counts || {};
      setCount('navProviders', (c.providers || 0) + ' 条');
    }).catch(function () { setCount('navProviders', '—'); });

    /* 执行端的人头数挂在 ComfyUI 那一栏（4.31 起它并进去了）。
       口径与老「执行端」栏一致：/api/exec-channels 的总数，含历史外部 API 行。 */
    api('/api/exec-channels').then(function (d) {
      var n = d.total != null ? d.total : (d.channels || []).length;
      setCount('navComfy', n + ' 台');
    }).catch(function () { setCount('navComfy', '—'); });
  }

  /* ---------------------------------------------------------------- 外观 */

  /* 窗口尺寸档位：宽度定死三档，高度按选中的比例算出来。
     为什么不是九宫格（3 比例 × 3 尺寸全列）：那要摆九个按钮，读起来像价目表；
     常见需求只有「小一点 / 默认 / 大屏」三档，比例是附属微调。
     1280×720 / 1600×900 / 1920×1080 这三档在 1080p、2K、笔记本上都落得下，
     更大的屏选 1920 也不会被撑爆（壳里还有一层屏幕收敛）。 */
  var WIN_RATIOS = [
    { key: '16:9', ar: 9 / 16 },
    { key: '16:10', ar: 10 / 16 },
    { key: '4:3', ar: 3 / 4 }
  ];
  var WIN_STEPS = [
    { w: 1280, tag: '紧凑' },
    { w: 1600, tag: '标准' },
    { w: 1920, tag: '大屏' }
  ];
  /* ratio/info/busy 是这一块的运行时状态：info 是壳回报的当前值（含 hasPrefs），
     ratio 是 UI 上选中的比例——点比例但还没点尺寸时，两者可以暂时不一致。 */
  var WIN = { ratio: '16:9', info: null, busy: false };

  function winAr(ratio) {
    var hit = WIN_RATIOS.filter(function (r) { return r.key === ratio; })[0];
    return hit ? hit.ar : 9 / 16;
  }

  /* 点比例时落到哪一档：优先当前选过的宽度，没选过就就近取档
     （1280 的窗口点 16:10 应该是 1280×800，而不是跳去 1600×1000）。 */
  function winBaseWidth() {
    var cur = WIN.info ? (WIN.info.targetWidth || WIN.info.width) : 0;
    if (!cur) return WIN_STEPS[1].w;
    var best = WIN_STEPS[1], gap = Infinity;
    WIN_STEPS.forEach(function (s) {
      var d = Math.abs(s.w - cur);
      if (d < gap) { gap = d; best = s; }
    });
    return best.w;
  }

  function renderWinSize() {
    var sizes = $('smWinSizes');
    if (!sizes) return;
    var info = WIN.info;
    var ar = winAr(WIN.ratio);
    sizes.innerHTML = WIN_STEPS.map(function (s) {
      var h = Math.round(s.w * ar);
      var on = !!info && info.targetWidth === s.w && info.targetHeight === h
        && (!info.ratio || info.ratio === WIN.ratio);
      return '<button type="button" class="sm-wstep' + (on ? ' on' : '') + '"'
        + ' data-win-size="' + s.w + '" aria-pressed="' + (on ? 'true' : 'false') + '">'
        + '<b>' + s.w + ' × ' + h + '</b><span>' + s.tag + '</span></button>';
    }).join('');

    Array.prototype.forEach.call(document.querySelectorAll('[data-win-ratio]'), function (b) {
      var on = b.getAttribute('data-win-ratio') === WIN.ratio;
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });

    var hint = $('smWinHint');
    if (!hint) return;
    if (!info) { hint.textContent = '正在读取窗口大小…'; return; }
    if (info.hasPrefs) {
      hint.textContent = '下次打开按 ' + info.targetWidth + ' × ' + info.targetHeight
        + '（' + (info.ratio || WIN.ratio) + '）来。此刻窗口 '
        + info.width + ' × ' + info.height
        + (info.width !== info.targetWidth || info.height !== info.targetHeight
          ? '——屏幕放不下，已收缩' : '') + '。';
    } else {
      hint.textContent = '还没选过，当前窗口 ' + info.width + ' × ' + info.height
        + '。选一档之后，每次打开都固定用它。';
    }
  }

  function loadWinSize() {
    var sec = $('smWinSec');
    if (!sec) return;
    var bridge = desk();
    if (!bridge || typeof bridge.windowSize !== 'function') {
      sec.hidden = true;               // 浏览器：不出现，不给假入口
      return;
    }
    sec.hidden = false;
    renderWinSize();
    bridge.windowSize().then(function (info) {
      WIN.info = info || null;
      WIN.ratio = (info && info.ratio) || '16:9';
      renderWinSize();
    }).catch(function (err) {
      WIN.info = null;
      var hint = $('smWinHint');
      if (hint) hint.textContent = '读不到窗口大小：' + why(err);
    });
  }

  /* 改窗由壳执行（页面改不了原生窗口），返回的 width/height 是**生效后**的尺寸，
     拿它重画而不是拿自己算的数——屏幕小的时候壳会收缩，两者会不一样。

     4 秒超时是保险：0.2.31 的壳在命令线程里直接调窗口 API，会和 WebView2 的
     消息循环互等，命令永不返回；那时 busy 会一直为 true，之后点任何档位都没反应，
     看起来就是「点一下程序死了」。超时只是把控制权还给页面并说清原因。 */
  async function applyWinSize(width, ratio) {
    var bridge = desk();
    if (!bridge || typeof bridge.windowSize !== 'function' || WIN.busy) return;
    var height = Math.round(width * winAr(ratio));
    WIN.busy = true;
    try {
      var info = await Promise.race([
        bridge.windowSize({ width: width, height: height, ratio: ratio }),
        new Promise(function (_, reject) {
          setTimeout(function () { reject(new Error('改窗口超时')); }, 4000);
        })
      ]);
      WIN.info = info || null;
      WIN.ratio = (info && info.ratio) || ratio;
      renderWinSize();
      var shrunk = info && (info.width !== width || info.height !== height);
      toast('窗口已设为 ' + width + ' × ' + height
        + (shrunk ? '；屏幕放不下，实际 ' + info.width + ' × ' + info.height : ''));
    } catch (err) {
      toast('改窗口失败：' + why(err), true);
    } finally {
      WIN.busy = false;
    }
  }

  function pickWinRatio(ratio) {
    WIN.ratio = ratio;
    applyWinSize(winBaseWidth(), ratio);
  }

  /* 主题表在 site-theme.js（自建页）与 canvas-theme.js（画布页）里各有一份，
     但都是同一批 key。这里只借它们的表和 setTheme，不复制第三份色板。 */
  function themeSource() {
    if (window.__siteTheme && window.__siteTheme.THEMES) return 'site';
    if (window.__ct && window.__ct.THEMES && window.__ct.ui && window.__ct.ui.setTheme) return 'canvas';
    return '';
  }

  function currentTheme() {
    var src = themeSource();
    if (src === 'site') return window.__siteTheme.current();
    if (src === 'canvas') {
      var el = document.documentElement.getAttribute('data-h3-theme');
      return el || 'default';
    }
    return '';
  }

  function applyTheme(key) {
    var src = themeSource();
    if (src === 'site') window.__siteTheme.setTheme(key);
    else if (src === 'canvas') window.__ct.ui.setTheme(key);
    renderThemes();
  }

  function renderThemes() {
    var host = $('smThemes');
    if (!host) return;
    var src = themeSource();
    var list = src === 'site' ? window.__siteTheme.THEMES
      : (src === 'canvas' ? window.__ct.THEMES : []);
    var cur = currentTheme();
    if (!list.length) {
      host.innerHTML = '';
      if ($('smThemeHint')) {
        $('smThemeHint').textContent = '这个页面没有加载主题组件：在画布左侧面板或自建页顶栏里切换。';
      }
      return;
    }
    host.innerHTML = list.map(function (t) {
      return '<button class="sm-theme' + (t.key === cur ? ' on' : '') + '" type="button" '
        + 'data-sm-theme="' + esc(t.key) + '">'
        + '<i class="sm-sw" style="background:' + esc(t.bg || '#000') + ';'
        + 'box-shadow:inset 0 0 0 2px ' + esc(t.accent || '#888') + '"></i>'
        + '<div><b>' + esc(t.label) + '</b><span>' + esc(t.hint || '') + '</span></div></button>';
    }).join('');
    if ($('smThemeHint')) {
      $('smThemeHint').textContent = '连线样式（粗细 / 形状 / 颜色）仍只在画布的左侧面板里调。';
    }
    syncFade();
  }

  /* ---------------------------------------------------------------- 关于 */

  function loadAbout(force) {
    var host = $('smAbout');
    if (!host) return;
    loadUpdate();
    loadDist();
    /* force：换过数据目录 / 改过配置后要拿最新值。先用缓存画一版（不闪空白），
       接口回来再重画一次。 */
    if (force) {
      api('/api/status').then(function (data) { state.status = data; loadAbout(); }).catch(function () {});
    }
    var s = state.status;
    if (!s) {
      host.innerHTML = '<div class="sm-row"><span>状态</span><b>正在读取…</b></div>';
      api('/api/status').then(function (data) { state.status = data; loadAbout(); })
        .catch(function (err) {
          host.innerHTML = '<div class="sm-row"><span>状态</span><b>接口没响应：'
            + esc(err.message) + '</b></div>';
        });
      return;
    }
    var rows = [
      ['版本', 'v' + (s.version || '—')],
      ['作者', s.author || '零一'],
      ['上游作者', s.upstream_author || 'getway'],
      ['来源', '基于听音 Canvas（© 2026 沈听音）修改'],
      ['静态版本戳', s.asset_version || '—'],
      /* 「数据目录」= 整个家（data / assets / logs 的上一级）。老后端没有
         home_dir，退回 data_dir 至少不会显示空行。 */
      ['数据目录', s.home_dir || s.data_dir || '—', 'home'],
      ['素材目录', s.asset_dir || '—'],
      ['画布 / 素材', (s.canvas_count || 0) + ' 台 / ' + (s.asset_count || 0) + ' 个'],
      ['端口', s.port || '—']
    ];
    var canMove = !!window.__TINGYIN_CANVAS_DESKTOP__;
    host.innerHTML = rows.map(function (r) {
      var body = '<div class="sm-row"><span>' + esc(r[0]) + '</span><b>' + esc(r[1]) + '</b></div>';
      if (r[2] === 'home' && canMove) {
        body = '<div class="sm-row with-act"><span>' + esc(r[0]) + '</span><b>' + esc(r[1])
          + '</b><button class="sm-mini" type="button" id="smHomeBtn">更改</button></div>';
      }
      return body;
    }).join('');

    var hint = $('smHomeHint');
    if (hint) {
      hint.hidden = !canMove;
      if (canMove) {
        hint.innerHTML = '画布、素材、素材库索引都在数据目录下。换目录会把它们<strong>复制</strong>到新位置，'
          + '旧目录保留不删；复制完应用自动重启。安装时也可以直接选这个位置。';
      }
    }
    syncFade();
  }

  /* ---------------------------------------------------------- 换数据目录 */

  /* 顺序不能变：**先复制、再写指针、最后重启**。
   * 复制失败就停在这里，指针仍是旧的——最坏结果是「多了一份拷贝」，而不是
   * 「切到空目录、原数据找不回来」。反过来（先切后拷）一旦中途失败，用户下次
   * 打开就是一片空白，那种事故没法用日志补救。
   *
   * 复制由后端做（`/api/home/relocate`）：它能在自己进程里用 SQLite 的在线备份
   * 接口拿到一致的 library.db，壳没法安全地拷一个正在写的库。 */
  async function changeHome() {
    var bridge = window.__TINGYIN_CANVAS_DESKTOP__;
    if (!bridge) {
      toast('网页版的数据目录由启动参数 SIMPLE_HOME 决定，改启动命令即可', true);
      return;
    }
    var picked;
    try {
      picked = await bridge.pickFiles({ directory: true });
    } catch (err) {
      toast('打开选择框失败：' + err.message, true);
      return;
    }
    var dir = picked && picked[0];
    if (!dir) return;                       // 用户取消

    var plan;
    try {
      plan = await api('/api/home/relocate', 'POST', { target: dir, migrate: false });
    } catch (err) {
      toast('这个位置不能用：' + err.message, true);
      return;
    }

    var size = plan.bytes ? (plan.bytes / 1048576).toFixed(1) + ' MB' : '不到 1 MB';
    var where = plan.empty ? '目标目录是空的。' : '目标目录里已有内容，同名文件会被覆盖。';
    var ok = window.confirm(
      '把数据复制到：\n' + plan.target + '\n\n'
      + plan.files + ' 个文件 · ' + size + '\n' + where
      + '\n\n复制完会重启应用；旧目录原样保留，随时可以再改回来。'
    );
    if (!ok) return;

    var btn = $('smHomeBtn');
    if (btn) { btn.disabled = true; btn.textContent = '复制中…'; }
    toast('正在复制到新目录，文件多时可能要几分钟…');

    var res;
    try {
      res = await api('/api/home/relocate', 'POST', { target: dir, migrate: true });
    } catch (err) {
      // 复制失败：数据目录没动，可以直接再来一次。
      toast('复制失败：' + err.message + '（数据目录没变）', true);
      if (btn) { btn.disabled = false; btn.textContent = '更改'; }
      return;
    }

    try {
      await bridge.setHome(res.target);
    } catch (err) {
      toast('数据已复制到新目录，但写配置失败：' + err.message, true);
      if (btn) { btn.disabled = false; btn.textContent = '更改'; }
      return;
    }

    if (res.db && String(res.db).indexOf('skipped') === 0) {
      // 索引没备成不影响用，但要说明白：新目录里首次打开会重建素材库索引。
      toast('已切换，素材库索引需要重建（' + String(res.db).slice(8) + '）');
    } else {
      toast('已切换到新目录，正在重启…');
    }
    setTimeout(function () { bridge.restart(); }, 900);
  }

  /* ------------------------------------------------------------ 安装包分发 */

  /* 全部来自 /api/dist（配置在数据目录的 distribution.json）。页面上不留第二份
     地址：换网盘 / 换提取码只改那个 JSON，刷新即生效。
     `ensure_file=1` 让后端在首次读取时把默认配置落成文件——用户想改时就有东西可改。 */
  var DIST = null;

  function loadDist() {
    var host = $('smDist');
    if (!host) return;
    if (DIST) { renderDist(); return; }
    host.innerHTML = '<div class="sm-row"><span>状态</span><b>正在读取…</b></div>';
    api('/api/dist?ensure_file=1').then(function (d) {
      DIST = d;
      renderDist();
    }).catch(function (err) {
      host.innerHTML = '<div class="sm-row"><span>状态</span><b>接口没响应：'
        + esc(err.message) + '</b></div>';
    });
  }

  function renderDist() {
    var host = $('smDist'), hint = $('smDistHint');
    if (!host || !DIST) return;
    var w = DIST.windows || {};
    /* 刻意不显示清单里的版本号、也不拿它跟本机比：这份清单是首次安装时用代码
       默认值生成的用户数据，升级不覆盖，永远停在装那一刻的版本。拿它做版本
       比较只会产生假警报（网盘其实早有新版）。这里只留静态、正确的信息，
       版本对照交给网盘里的实际文件——和下面的「更新」块一个口径。 */
    var rows = [
      ['提取码', w.passcode || '（不需要）'],
      ['共享目录', w.folder || '—'],
      ['配置文件', DIST.config_path || '—']
    ];
    host.innerHTML = rows.map(function (r) {
      return '<div class="sm-row"><span>' + esc(r[0]) + '</span><b>'
        + esc(r[1]) + '</b></div>';
    }).join('');

    if (hint) {
      /* 版本对照不看这张本地清单：它永不同步，比出来的「旧」是假警报。
         只校验链接可用，把版本判断交给网盘里的实际文件。 */
      hint.textContent = w.link
        ? '版本以网盘目录里的实际安装包为准；这里的清单只提供下载地址。'
        : '配置里没有可用的共享链接（share_url 必须 http/https）。';
    }
    var open = $('smDistOpen'), copy = $('smDistCopy');
    /* 按钮把链接挂在 dataset 上：点开走的是同一个值，「链接到底是什么」也能
       直接从 DOM 读出来核对（不用为了一次断言再去请求一遍接口）。 */
    if (open) { open.disabled = !w.link; open.dataset.link = w.link || ''; }
    if (copy) copy.disabled = !w.link;
    syncFade();
  }

  /* ---------------------------------------------------------------- 更新 */

  /* 这里刻意**不判断版本**：桌面版没有可达的版本查询源（Tauri updater 地址是
     编译期写死的占位符，GitHub 仓库也没有 Release），用户机器上的 distribution.json
     只记录「自己这一版」，拿它比大小只会永远显示「已是最新」。所以只做一件事 ——
     把人带到下载客户端页，版本对照由人自己看。不撒谎、不发注定失败的请求。 */
  var UPD = { current: '', busy: false, message: '' };

  function desk() { return window.__TINGYIN_CANVAS_DESKTOP__ || null; }

  function why(e) { return (e && e.message) ? e.message : String(e || '未知错误'); }

  function loadUpdate() {
    var sec = $('smUpdateSec');
    if (!sec || !desk()) return;   // 浏览器：整块不出现，不给假入口
    sec.hidden = false;
    if (!UPD.current) {
      desk().info().then(function (info) {
        if (info && info.version) { UPD.current = info.version; renderUpdate(); }
      }).catch(function () { /* 读不到版本就让「—」顶着，不影响打开下载页 */ });
    }
    renderUpdate();
  }

  function renderUpdate() {
    var now = $('smUpdNow'), hint = $('smUpdHint'), btn = $('smUpdBtn');
    if (!now || !hint || !btn) return;
    now.textContent = UPD.current ? 'v' + UPD.current : '—';
    btn.disabled = UPD.busy;
    btn.textContent = UPD.busy ? '打开中…' : '前往下载页';
    hint.textContent = UPD.message
      || '下载页会列出所有版本；对照上面的版本号，选更新的安装。';
  }

  function openUpdatePage() {
    if (UPD.busy) return;
    UPD.busy = true;
    UPD.message = '';
    renderUpdate();
    /* 链接只从 /api/dist 取（数据目录的 distribution.json），换网盘只改那份 JSON。
       ensure_file=1 兜住首次安装还没有文件的情况；时间戳绕开代理缓存。 */
    api('/api/dist?ensure_file=1&_=' + Date.now()).then(function (d) {
      var win = (d && d.windows) || {};
      var link = String(win.link || '').trim();
      if (!link || !/^https?:\/\//i.test(link)) throw new Error('发布清单里没有可用的下载链接');
      var bridge = desk();
      var done = function () {
        UPD.busy = false;
        UPD.message = '已打开下载页：对照版本号选更新的安装包，下载后手动运行。';
        renderUpdate();
      };
      var fail = function (e) {
        UPD.busy = false;
        UPD.message = '打不开下载页：' + why(e);
        renderUpdate();
      };
      if (bridge && typeof bridge.openExternal === 'function') {
        return bridge.openExternal(link).then(done).catch(fail);
      }
      window.open(link, '_blank', 'noopener');
      done();
    }).catch(function (e) {
      UPD.busy = false;
      UPD.message = '打不开下载页：' + why(e);
      renderUpdate();
    });
  }

  /* ------------------------------------------------------------- MCP 状态 */

  function fmtTime(ms) {
    if (!ms) return '';
    var d = new Date(Number(ms));
    var pad = function (n) { return n < 10 ? '0' + n : String(n); };
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) +
      ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }

  function renderTools(data) {
    var host = $('mcpToolList');
    if (!host) return;
    var rows = data.tools || [];
    var writes = rows.filter(function (t) { return t.write; }).length;
    setCount('mcpToolCount', rows.length + ' 个' + (data.read_only
      ? '（只读：' + data.write_count + ' 个写工具已隐藏）'
      : '，其中 ' + writes + ' 个会改画布'));
    host.innerHTML = rows.map(function (t) {
      return '<span class="mcp-tool' + (t.write ? ' write' : '') + '" title="'
        + esc(t.description || '') + '">' + esc(t.name) + '</span>';
    }).join('') || '<span class="mcp-tool">没有可用工具</span>';
  }

  function renderMcp() {
    var data = state.mcp;
    if (!data || !$('mcpPanel')) return;
    var on = !!data.enabled;
    $('mcpPanel').classList.toggle('is-on', on);
    $('mcpState').textContent = on ? '已开启' : '已关闭';
    $('mcpMode').textContent = data.read_only ? '只读' : '可写';
    $('mcpMode').className = 'mcp-badge' + (data.read_only ? '' : ' write');
    $('mcpSub').textContent = on
      ? (data.read_only
        ? '外面的 AI 现在能连进来读画布；要让它改画布，关掉下面的「只读模式」。'
        : '外面的 AI 现在能连进来读写画布；内置助手改画布前会先问你确认范围。')
      : '关闭时端点回 404，外面连不上。打开即生效，不用重启。';

    $('mcpSwitch').checked = on;
    $('mcpReadOnly').checked = !!data.read_only;
    $('mcpLan').checked = !!data.allow_lan;

    $('mcpUrl').textContent = data.url || '—';
    $('mcpToken').textContent = (state.tokenShown && state.plain)
      ? state.plain : (data.token || '—');
    $('mcpTokenToggle').textContent = state.tokenShown ? '隐藏' : '显示';
    $('mcpSnippet').textContent = data.snippet || '—';

    renderTools(data);

    var st = data.stats || {};
    $('mcpLast').innerHTML = st.calls
      ? '已经接过 <b>' + st.calls + '</b> 次调用（失败 ' + (st.errors || 0) + ' 次），上次 '
        + esc(fmtTime(st.last_at)) + ' 调了 <code>' + esc(st.last_tool || '') + '</code>'
        + (st.last_client ? '，来源 ' + esc(st.last_client) : '') + '。'
      : '还没有外部调用过。工具表与 stdio 模式共用同一份（'
        + '<code>scripts/listening_bridge.py</code>），客户端不支持 http 时可以让它直接起 '
        + '<code>' + esc(data.stdio_command || 'python scripts/listening_bridge.py mcp') + '</code>。';
    syncFade();
  }

  /* ------------------------------------------------------- AI 助手管理 */
  /* 与画布面板（canvas-agent.js）的齿轮读写同一份 data/agents.json：
     这里不复制 Key，也不另开一套字段——只把 REST 接口搬到一个全局能到的地方。 */

  function agMsg(text, bad) {
    var el = $('smAgMsg');
    if (el) {
      el.textContent = text || '';
      el.className = 'sm-ag-msg' + (bad ? ' bad' : '');
    }
    if (text && bad) toast(text, true);
  }

  function agModelCount(a) {
    var opts = (a && a.model_options) || [];
    return opts.length || ((a && a.models) || []).length;
  }

  function renderAgentList() {
    var box = $('smAgList');
    if (!box) return;
    var rows = state.agents || [];
    if (!rows.length) {
      box.innerHTML = '<p class="sm-hint">还没有助手。点右上角「新建助手」，填一个 API 地址、'
        + 'Key 和模型就能用；模型也可以先到「模型接入」登记再关联。</p>';
      return;
    }
    box.innerHTML = rows.map(function (a) {
      var n = agModelCount(a);
      var linked = !!(a.provider_ref || a.model_ref);
      var dead = a.enabled === false;
      return '<div class="sm-ag-card' + (dead ? ' off' : '') + '">'
        + '<div class="sm-ag-main">'
        + '<div class="sm-ag-name"><b>' + esc(a.name || a.id) + '</b>'
        + '<span class="sm-ag-badge">' + (n ? n + ' 个模型' : '未关联模型') + '</span>'
        + (linked ? '<span class="sm-ag-badge link">来自模型接入</span>' : '')
        + (dead ? '<span class="sm-ag-badge off">已停用</span>' : '')
        + '</div>'
        + '<code>' + esc(a.base_url || '（未填地址）') + '</code>'
        + '</div>'
        + '<div class="sm-ag-acts">'
        + '<button class="sm-mini" type="button" data-ag-edit="' + esc(a.id) + '">编辑</button>'
        + '<button class="sm-mini" type="button" data-ag-test="' + esc(a.id) + '">测试</button>'
        + '<button class="sm-mini" type="button" data-ag-del="' + esc(a.id) + '">删除</button>'
        + '</div></div>';
    }).join('');
  }

  async function loadAgents() {
    var box = $('smAgList');
    if (box && !(state.agents || []).length) box.innerHTML = '<p class="sm-hint">读取中…</p>';
    try {
      var d = await api('/api/agents');
      state.agents = (d && d.agents) || [];
      renderAgentList();
    } catch (err) {
      state.agents = [];
      if (box) box.innerHTML = '<p class="sm-hint">读取失败：' + esc(err.message) + '</p>';
    }
  }

  function showAgentForm(id) {
    var rows = state.agents || [];
    var a = id ? rows.filter(function (x) { return x.id === id; })[0] : null;
    state.agDraft = a ? Object.assign({}, a) : {
      id: '', name: '', base_url: '', models: [], enabled: true,
      capabilities: { read: true, write: true, delete: false },
      has_key: false, key_hint: ''
    };
    var sec = $('smAgEditSec'), list = $('smAgList');
    if (!sec) return;
    sec.hidden = false;
    if (list) list.hidden = true;
    $('smAgEditTitle').textContent = a ? ('编辑 · ' + (a.name || a.id)) : '新建助手';
    $('smAgEditSub').textContent = a
      ? ((a.provider_ref || a.model_ref)
        ? '这条助手关联了「模型接入」，模型清单由那边管理；下面只改名字、地址与权限。'
        : '改完保存即可；Key 留空表示不修改已保存的值。')
      : '填完保存即可。模型可填多个，逗号或换行分隔，第一个为默认。';
    var d = state.agDraft;
    $('smAgName').value = d.name || '';
    $('smAgBase').value = d.base_url || '';
    $('smAgModels').value = (d.models || []).join(', ');
    /* 换助手就得把上一条的型号清单清掉，否则会勾到别人家的型号 */
    state.agCatalog = [];
    state.agShowAll = false;
    agPaintModelBox();
    var linked = !!(d.provider_ref || d.model_ref);
    if ($('smAgFetch')) $('smAgFetch').hidden = linked;
    if ($('smAgModels')) $('smAgModels').disabled = linked;
    agSetFetchHint(linked
      ? '模型清单来自「模型接入」里那条连接，这里只读；要加减型号去那边改。'
      : '');
    var key = $('smAgKey');
    key.value = '';
    key.placeholder = d.has_key
      ? ('已保存 ' + (d.key_hint || '••••') + '，留空不修改') : '尚未设置';
    var caps = d.capabilities || {};
    $('smAgRead').checked = caps.read !== false;
    $('smAgWrite').checked = caps.write !== false;
    $('smAgDelete').checked = !!caps.delete;
    $('smAgEnabled').checked = d.enabled !== false;
    /* 测试连接按 id 打，新建草稿还没有 id */
    $('smAgTest').hidden = !d.id;
    agMsg('');
    if ($('smAgName')) $('smAgName').focus();
  }

  function hideAgentForm() {
    var sec = $('smAgEditSec'), list = $('smAgList');
    if (sec) sec.hidden = true;
    if (list) list.hidden = false;
    state.agDraft = null;
    agMsg('');
  }

  function collectAgentForm() {
    var d = state.agDraft || {};
    var models = ($('smAgModels').value || '').split(/[,，\n]+/)
      .map(function (s) { return s.trim(); }).filter(Boolean);
    var payload = {
      name: ($('smAgName').value || '').trim() || '新助手',
      base_url: ($('smAgBase').value || '').trim(),
      models: models,
      capabilities: {
        read: !!($('smAgRead') && $('smAgRead').checked),
        write: !!($('smAgWrite') && $('smAgWrite').checked),
        delete: !!($('smAgDelete') && $('smAgDelete').checked)
      },
      enabled: !!($('smAgEnabled') && $('smAgEnabled').checked),
      type: d.type || 'openai-http'
    };
    /* 关联「模型接入」的助手：原样带回引用，别因为表单里没有这两项就把关联清掉 */
    if (d.provider_ref) payload.provider_ref = d.provider_ref;
    if (d.model_ref) payload.model_ref = d.model_ref;
    var k = ($('smAgKey').value || '').trim();
    if (k) payload.api_key = k;
    return payload;
  }

  async function saveAgent() {
    var d = state.agDraft || {};
    var payload = collectAgentForm();
    var btn = $('smAgSave');
    if (btn) btn.disabled = true;
    try {
      await (d.id
        ? api('/api/agents/' + encodeURIComponent(d.id), 'PUT', payload)
        : api('/api/agents', 'POST', payload));
      await loadAgents();
      hideAgentForm();
      toast(d.id ? '助手已保存' : '助手已创建');
    } catch (err) {
      agMsg(String((err && err.message) || err), true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function deleteAgent(id) {
    var a = (state.agents || []).filter(function (x) { return x.id === id; })[0] || {};
    if (!window.confirm('删除助手「' + (a.name || id) + '」？\n\n'
      + '会话记录会保留，只是从助手清单里移除。')) return;
    try {
      await api('/api/agents/' + encodeURIComponent(id), 'DELETE');
      await loadAgents();
      toast('已删除');
    } catch (err) {
      toast('删除失败：' + err.message, true);
    }
  }

  async function testAgent(id, btn) {
    var a = (state.agents || []).filter(function (x) { return x.id === id; })[0] || {};
    var model = ((a.model_options || [])[0] || {}).name || (a.models || [])[0] || '';
    var prev = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
    try {
      var out = await api('/api/agents/' + encodeURIComponent(id) + '/test', 'POST',
        { model: model });
      toast(out.ok
        ? ('连接正常 · ' + out.latency_ms + 'ms · ' + (out.model || model))
        : ('连不上：' + (out.reason || '未知原因')), !out.ok);
    } catch (err) {
      toast('测试失败：' + err.message, true);
    }
    if (btn) { btn.disabled = false; btn.textContent = prev; }
  }

  /* --------------------------------------------------- 「拉取模型」 */
  /* 复用「模型接入」向导那条只读端口（POST /api/provider-wizard/catalog）：
     只打一次 GET /models，不落盘、不扣费，分类口径也同一份（见 §13.4）。
     以前这里只能手输型号名，用户得先去别处查一遍、再用逗号拼回来。
     编辑已有助手时 Key 在服务端，前端拿不到明文，所以只传 agent_id 让后端补。 */

  var AG_CHAT_USE = 'chat';

  function agModelTokens() {
    var el = $('smAgModels');
    return (el ? el.value : '').split(/[,，\n]+/)
      .map(function (s) { return s.trim(); }).filter(Boolean);
  }

  function agHasToken(name) {
    var low = String(name || '').toLowerCase();
    return agModelTokens().some(function (x) { return x.toLowerCase() === low; });
  }

  function agSetFetchHint(text, bad) {
    var el = $('smAgFetchHint');
    if (!el) return;
    el.textContent = text || '';
    el.className = 'sm-ag-note' + (bad ? ' bad' : '') + (text ? ' on' : '');
  }

  /* 勾选直接写回「模型」输入框：不另存一份清单，避免「界面勾了、保存时没带上」。
     手输的型号不会被这里吞掉——只增删被点的那一个。 */
  function agToggleModel(name, on) {
    var rows = agModelTokens();
    var low = String(name || '').toLowerCase();
    var hit = rows.filter(function (x) { return x.toLowerCase() === low; }).length > 0;
    if (on && !hit) rows.push(name);
    if (!on && hit) rows = rows.filter(function (x) { return x.toLowerCase() !== low; });
    var el = $('smAgModels');
    if (el) el.value = rows.join(', ');
    agPaintModelBox();
  }

  function agPaintModelBox() {
    var box = $('smAgModelBox');
    if (!box) return;
    var all = state.agCatalog || [];
    if (!all.length) { box.hidden = true; box.innerHTML = ''; return; }
    var chat = all.filter(function (r) {
      return (r.uses || []).indexOf(AG_CHAT_USE) >= 0;
    });
    /* 助手只吃对话模型：默认只列能 chat 的，剩下那些是生图 / 生视频型号。
       有些中转站型号名没法分类，所以留一个「看全部」的开关兜底。 */
    var list = state.agShowAll ? all : chat;
    var head = '<div class="sm-ag-mhead">'
      + '<b>' + (state.agShowAll ? '全部型号' : '可用于对话')
      + ' ' + list.length + ' 个</b>'
      + '<button class="sm-mini" type="button" data-ag-mshow="1">'
      + (state.agShowAll ? '只看对话' : '看全部 ' + all.length + ' 个') + '</button>'
      + '</div>';
    var body = list.map(function (r) {
      var on = agHasToken(r.name);
      return '<label class="sm-ag-mrow' + (on ? ' on' : '') + '">'
        + '<input type="checkbox" data-ag-model="' + esc(r.name) + '"'
        + (on ? ' checked' : '') + '>'
        + '<span>' + esc(r.label || r.name) + '</span>'
        + '<code>' + esc(r.name) + '</code>'
        + '<em>' + esc(r.capability_label || r.capability || '') + '</em>'
        + '</label>';
    }).join('');
    box.hidden = false;
    box.innerHTML = head + (body || '<p class="sm-ag-note">这条连接下没有可识别的对话模型，'
      + '可以点「看全部」手挑，或直接在输入框里填型号名。</p>');
  }

  async function fetchAgentModels() {
    var d = state.agDraft || {};
    var base = ($('smAgBase') ? $('smAgBase').value : '').trim();
    if (!/^https?:\/\//i.test(base)) {
      agSetFetchHint('先填 API 地址（http:// 或 https:// 开头），再拉模型', true);
      if ($('smAgBase')) $('smAgBase').focus();
      return;
    }
    var typed = ($('smAgKey') ? $('smAgKey').value : '').trim();
    /* Key 三种来源：刚输的 / 服务端已存的（只给 id）/ 都没有（本地服务可留空） */
    var stored = !!(d.id && d.has_key);
    var btn = $('smAgFetch');
    var prev = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '拉取中…'; }
    agSetFetchHint('正在向厂商要模型清单（只读 GET /models，不扣费）…');
    try {
      var body = { base: base, policy_id: 'openai-compatible' };
      if (typed) body.key = typed;
      else if (stored) body.agent_id = d.id;
      var r = await api('/api/provider-wizard/catalog', 'POST', body);
      if (!r || !r.ok) {
        agSetFetchHint('拉取失败：' + ((r && r.reason) || '未知原因')
          + ((typed || stored) ? '' : '（这条还没存 Key，先在上面填一次）'), true);
        return;
      }
      state.agCatalog = r.models || [];
      state.agShowAll = false;
      agPaintModelBox();
      var chat = state.agCatalog.filter(function (x) {
        return (x.uses || []).indexOf(AG_CHAT_USE) >= 0;
      }).length;
      agSetFetchHint('拉到 ' + (r.count || state.agCatalog.length) + ' 个型号，其中 '
        + chat + ' 个能用于对话；勾上就写进上面的输入框。');
    } catch (err) {
      agSetFetchHint('拉取失败：' + ((err && err.message) || err), true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = prev; }
    }
  }

  /* ------------------------------------------------------------ 服务监听 */
  /* 「改完重启生效」不是偷懒：uvicorn 在启动那一刻就把 socket 绑死了，运行中
     换不掉。所以保存只写 `<数据目录>/network.json`，页面必须把「待重启」讲清楚。
     桌面版顺手给一个「立即重启」——bridge.restart() 会重新走 prepare → pick_port，
     后端也跟着换到新端口；网页版没法自我重启，只能把新地址告诉用户。 */
  var NET = '/api/net/config';
  var NET_HOSTS = { '127.0.0.1': 1, '0.0.0.0': 1 };

  async function loadNet() {
    try {
      state.net = await api(NET);
      renderNet();
    } catch (err) {
      if ($('netHint')) {
        $('netHint').className = 'mcp-check bad';
        $('netHint').textContent = '读不到监听配置：' + err.message;
      }
    }
  }

  function renderNet() {
    var d = state.net;
    if (!d || !$('netPanel')) return;
    var host = d.host || '127.0.0.1';
    var port = d.port || 3200;
    var running = (d.running_host || host) + ':' + (d.running_port || port);
    $('netState').textContent = host + ':' + port;
    var badge = $('netBadge');
    badge.textContent = host === '0.0.0.0' ? '所有网卡'
      : (host === '127.0.0.1' ? '仅本机' : '自定义地址');
    badge.className = 'mcp-badge' + (host === '127.0.0.1' ? '' : ' write');
    if ($('netPending')) $('netPending').hidden = !d.pending;
    $('netPanel').classList.toggle('is-on', !!d.pending);
    $('netSub').textContent = d.pending
      ? '当前监听 ' + running + '；已保存 ' + host + ':' + port + '，重启后生效。'
      : '当前监听 ' + running + '。';

    var sel = $('netHost');
    if (sel) sel.value = NET_HOSTS[host] ? host : '__custom';
    var custom = $('netHostCustom');
    var isCustom = !NET_HOSTS[host];
    if ($('netCustomRow')) $('netCustomRow').hidden = !isCustom;
    if (custom && document.activeElement !== custom) custom.value = isCustom ? host : '';
    var portEl = $('netPort');
    if (portEl && document.activeElement !== portEl) portEl.value = String(port);

    if ($('netRestart')) $('netRestart').hidden = !(d.pending && !!desk());

    var hint = $('netHint');
    if (hint) {
      hint.className = 'mcp-check';
      hint.textContent = d.external
        ? '对外监听：Host 白名单已随之放行，但访问仍要账号密码。'
        : '端口 1–65535；小于 1024 的需要管理员权限。';
    }
    var foot = $('netFoot');
    if (foot) {
      var bits = [];
      var envs = [];
      if (d.env_host) envs.push('SIMPLE_HOST=' + d.env_host);
      if (d.env_port) envs.push('SIMPLE_PORT=' + d.env_port);
      if (envs.length) bits.push('环境变量里有 ' + envs.join('、') + '，这里保存的值优先于它。');
      bits.push('配置写在 ' + (d.config_path || 'network.json') + '。');
      foot.textContent = bits.join(' ');
    }
    syncFade();
  }

  function setNetHint(msg, bad) {
    var el = $('netHint');
    if (!el) return;
    el.className = 'mcp-check' + (bad ? ' bad' : '');
    el.textContent = msg || '';
  }

  async function saveNet() {
    var sel = (($('netHost') || {}).value) || '127.0.0.1';
    var host = sel === '__custom'
      ? ((($('netHostCustom') || {}).value) || '').trim()
      : sel;
    var port = parseInt(((($('netPort') || {}).value) || '').trim(), 10);
    if (!host) { setNetHint('自定义地址不能为空', true); return; }
    if (!(port >= 1 && port <= 65535)) {
      setNetHint('端口要填 1–65535 之间的数字', true);
      return;
    }
    var btn = $('netSave');
    var old = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      var view = await api(NET, 'POST', { host: host, port: port });
      state.net = view;
      renderNet();
      setNetHint(view.hint || '');
      if (!view.pending) { toast('已保存，与当前监听一致'); return; }
      if (desk()) {
        toast('已保存，正在重启…');
        setTimeout(function () { desk().restart(); }, 900);
      } else {
        toast('已保存：重启后用 http://' + view.host + ':' + view.port + '/ 打开');
      }
    } catch (err) {
      setNetHint(err.message, true);
      toast(err.message, true);
      await loadNet();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = old; }
    }
  }

  /* ------------------------------------------------------------ 访问鉴权 */
  /* 和 MCP 的开关不同：这里三样东西（开关 / 用户名 / 密码）是一个表单，
     点「保存」一次性提交。开启要求已有密码，所以不能做成「勾一下就生效」。 */
  var AUTH = '/api/auth/config';

  async function loadAuth() {
    try {
      state.auth = await api(AUTH);
      renderAuth();
    } catch (err) {
      if ($('authHint')) {
        $('authHint').className = 'mcp-check bad';
        $('authHint').textContent = '读不到鉴权配置：' + err.message;
      }
    }
  }

  function renderAuth() {
    var d = state.auth;
    if (!d || !$('authPanel')) return;
    var on = !!d.enabled;
    $('authPanel').classList.toggle('is-on', on);
    $('authState').textContent = on ? '已开启' : '已关闭';
    $('authBadge').textContent = on ? '需要登录' : '不需要密码';
    $('authBadge').className = 'mcp-badge' + (on ? ' write' : '');
    $('authSub').textContent = on
      ? '访问这一套需要用户名和密码；浏览器记住后，图片与嵌入页也会自动带上。'
      : '关闭时打开这一页不需要任何凭据，和以前一样。';
    $('authSwitch').checked = on;
    var user = $('authUser');
    if (user && document.activeElement !== user) user.value = d.username || '';
    var foot = $('authFoot');
    if (!foot) return;
    if (d.forced_off) {
      foot.textContent = '环境变量 SIMPLE_AUTH_DISABLED=1 正在强制关闭鉴权，'
        + '这个开关现在不生效；去掉它重启才会按这里的设置走。';
    } else if (d.has_password) {
      foot.textContent = '密码已设好。忘了的话：删掉 ' + (d.config_path || 'auth.json')
        + '，或设 SIMPLE_AUTH_DISABLED=1 重启，都能进来重新设。';
    } else {
      foot.textContent = '还没有密码：填好用户名和密码，打开开关，再点保存。';
    }
  }

  function setAuthHint(msg, bad) {
    var el = $('authHint');
    if (!el) return;
    el.className = 'mcp-check' + (bad ? ' bad' : '');
    el.textContent = msg || '密码只存派生值，不存明文。';
  }

  async function saveAuth() {
    var btn = $('authSave');
    var old = btn ? btn.textContent : '';
    var body = {
      enabled: !!($('authSwitch') || {}).checked,
      username: (($('authUser') || {}).value || '').trim()
    };
    var pw = (($('authPass') || {}).value || '');
    if (pw) body.password = pw;
    var turningOn = body.enabled && !(state.auth && state.auth.enabled);
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      state.auth = await api(AUTH, 'POST', body);
      if ($('authPass')) $('authPass').value = '';
      renderAuth();
      setAuthHint('');
      toast(turningOn
        ? '鉴权已开启：浏览器马上会弹出登录框，用刚设的账号密码'
        : (body.enabled ? '已保存' : '鉴权已关闭：之后访问不再要密码'));
    } catch (err) {
      setAuthHint(err.message, true);
      toast(err.message, true);
      await loadAuth();
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = old; }
    }
  }

  async function loadMcp() {
    try {
      state.mcp = await api(CFG);
      state.tokenShown = false;
      state.plain = '';
    } catch (err) {
      if ($('mcpCheck')) {
        $('mcpCheck').className = 'mcp-check bad';
        $('mcpCheck').textContent = '读不到 MCP 配置：' + err.message
          + '（服务是旧进程时重启一次；接口在 /api/mcp/config）';
      }
      return;
    }
    renderMcp();
  }

  /* 改动一律「先打接口、再用返回重画」：本地先改 UI 再等服务端确认，会出现
     「界面显示已开、端点实际还 404」的错觉。 */
  async function patch(payload, msg) {
    try {
      state.mcp = await api(CFG, 'POST', payload);
      state.tokenShown = false;
      state.plain = '';
      renderMcp();
      if (msg) toast(msg);
    } catch (err) {
      toast(err.message, true);
      await loadMcp();
    }
  }

  async function toggleToken() {
    if (state.tokenShown) {
      state.tokenShown = false;
      renderMcp();
      return;
    }
    try {
      var out = await api('/api/mcp/token');
      state.plain = out.token || '';
      state.tokenShown = true;
      renderMcp();
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function rotate() {
    if (!window.confirm('换一个令牌后，已经连着的老客户端会立刻掉线，要在那边改成新令牌。继续？')) return;
    try {
      var out = await api('/api/mcp/rotate', 'POST', {});
      await loadMcp();
      state.plain = out.token || '';
      state.tokenShown = true;
      renderMcp();
      toast('已换新令牌：复制到客户端即可，旧的已失效');
    } catch (err) {
      toast(err.message, true);
    }
  }

  async function selfcheck() {
    var btn = $('mcpSelfCheck');
    var line = $('mcpCheck');
    if (!btn || !line) return;
    var old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '自检中…';
    try {
      var res = await api('/api/mcp/selfcheck', 'POST', {});
      line.className = 'mcp-check ' + (res.ok ? 'ok' : 'bad');
      line.textContent = (res.ok ? '通过 · ' : '没通过 · ') + (res.detail || '')
        + (res.ms != null ? ' · ' + res.ms + 'ms' : '');
      await loadMcp();
    } catch (err) {
      line.className = 'mcp-check bad';
      line.textContent = err.message;
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  /* --------------------------------------------------------------- 事件 */

  function bind() {
    var root = $('smRoot');
    root.addEventListener('click', function (ev) {
      var t = ev.target;
      if (!t || !t.closest) return;

      if (t.closest('[data-sm-close]')) { close(); return; }

      var tabBtn = t.closest('[data-sm-tab]');
      if (tabBtn) { showTab(tabBtn.getAttribute('data-sm-tab')); return; }

      var th = t.closest('[data-sm-theme]');
      if (th) { applyTheme(th.getAttribute('data-sm-theme')); return; }

      var qu = t.closest('[data-sm-quality]');
      if (qu) { applyQuality(qu.getAttribute('data-sm-quality')); return; }

      var wr = t.closest('[data-win-ratio]');
      if (wr) { pickWinRatio(wr.getAttribute('data-win-ratio')); return; }

      var ws = t.closest('[data-win-size]');
      if (ws) { applyWinSize(Number(ws.getAttribute('data-win-size')), WIN.ratio); return; }

      var reload = t.closest('[data-frame-reload]');
      if (reload) {
        var rid = reload.getAttribute('data-frame-reload');
        var fr = frameOf(rid);
        // 重建带戳 URL：单纯把 src 赋回自身会命中浏览器缓存，改过的 JS 不生效，
        // 用户会继续拿旧逻辑删模型 / 测连接（2026-11-18 实测踩过）。
        if (fr && fr.getAttribute('data-loaded')) {
          var rt = TABS.filter(function (t2) { return t2.id === rid; })[0];
          fr.src = rt && rt.page ? frameUrl(rt.page) : fr.src;
        }
        return;
      }

      var copyBtn = t.closest('button[data-copy]');
      if (copyBtn) {
        var el = $(copyBtn.getAttribute('data-copy'));
        copyText(el ? (el.textContent || '').trim() : '')
          .then(function () { toast('已复制'); })
          .catch(function (err) { toast(err.message, true); });
      }
    });

    /* AI 助手：列表行用 data-ag-*，表单按钮用固定 id，统一委托到弹窗根。
       与画布面板共用同一套 REST，不在这里另写一份落盘逻辑。 */
    root.addEventListener('click', function (ev) {
      var t = ev.target;
      if (!t || !t.closest) return;
      if (t.closest('#smAgNew')) { showAgentForm(''); return; }
      if (t.closest('#smAgSave')) { saveAgent(); return; }
      if (t.closest('#smAgCancel')) { hideAgentForm(); return; }
      if (t.closest('#smAgTest')) {
        if (state.agDraft && state.agDraft.id) testAgent(state.agDraft.id, $('smAgTest'));
        return;
      }
      if (t.closest('#smAgFetch')) { fetchAgentModels(); return; }
      if (t.closest('[data-ag-mshow]')) {
        state.agShowAll = !state.agShowAll;
        agPaintModelBox();
        return;
      }
      var eb = t.closest('[data-ag-edit]');
      if (eb) { showAgentForm(eb.getAttribute('data-ag-edit')); return; }
      var tb = t.closest('[data-ag-test]');
      if (tb) { testAgent(tb.getAttribute('data-ag-test'), tb); return; }
      var db = t.closest('[data-ag-del]');
      if (db) { deleteAgent(db.getAttribute('data-ag-del')); return; }
    });

    /* 勾选的型号直接写回「模型」输入框；改地址就把上次拉的清单作废。 */
    root.addEventListener('change', function (ev) {
      var t = ev.target;
      if (!t || !t.closest) return;
      if (t.id === 'smAgBase') {
        state.agCatalog = [];
        agPaintModelBox();
        agSetFetchHint('');
        return;
      }
      var box = t.closest('input[data-ag-model]');
      if (box) agToggleModel(box.getAttribute('data-ag-model'), !!box.checked);
    });

    root.addEventListener('change', function (ev) {
      var id = ev.target && ev.target.id;
      if (id === 'netHost') {
        // 只在「自定义」时才露出输入框；切走时把值清掉，避免切换回预置值后
        // 还拿着上一次手填的地址去保存。
        var custom = ev.target.value === '__custom';
        if ($('netCustomRow')) $('netCustomRow').hidden = !custom;
        if (custom && $('netHostCustom')) $('netHostCustom').focus();
        else if ($('netHostCustom')) $('netHostCustom').value = '';
        return;
      }
      if (id === 'mcpSwitch') {
        var on = ev.target.checked;
        patch({ enabled: on }, on ? '已打开：外面的 AI 现在可以连了' : '已关闭：端点现在回 404');
      } else if (id === 'mcpReadOnly') {
        var ro = ev.target.checked;
        patch({ read_only: ro }, ro ? '已切回只读：写工具从清单里隐藏了' : '已允许改画布：写工具已放开');
      } else if (id === 'mcpLan') {
        var lan = ev.target.checked;
        patch({ allow_lan: lan }, lan ? '已允许局域网访问（仍需令牌）' : '只允许本机访问了');
      } else if (id === 'authSwitch') {
        setAuthHint('改动还没生效：点「保存」后才开始要求登录（或不再要求）。');
      }
    });

    root.addEventListener('click', function (ev) {
      var id = ev.target && ev.target.id;
      if (id === 'mcpTokenToggle') toggleToken();
      else if (id === 'mcpRotate') rotate();
      else if (id === 'mcpSelfCheck') selfcheck();
      else if (id === 'netSave') saveNet();
      else if (id === 'netRestart') {
        if (!desk()) return;
        toast('正在重启应用…');
        setTimeout(function () { desk().restart(); }, 400);
      }
      else if (id === 'authSave') saveAuth();
      else if (id === 'smHomeBtn') changeHome();
      else if (id === 'smUpdBtn') openUpdatePage();
      else if (id === 'smDistOpen') {
        var link = DIST && DIST.windows && DIST.windows.link;
        if (link) window.open(link, '_blank', 'noopener');
      }
      else if (id === 'smDistCopy') {
        var url = DIST && DIST.windows && DIST.windows.link;
        copyText(url || '')
          .then(function () { toast('下载链接已复制，提取码也在链接里'); })
          .catch(function (err) { toast(err.message, true); });
      }
      else if (id === 'mcpCopySnippet') {
        copyText(($('mcpSnippet') || {}).textContent || '')
          .then(function () { toast('配置已复制，粘到客户端里重启就生效'); })
          .catch(function (err) { toast(err.message, true); });
      }
    });

    document.addEventListener('keydown', function (ev) {
      var key = (ev.key || '').toLowerCase();
      if ((ev.ctrlKey || ev.metaKey) && key === ',') { ev.preventDefault(); open(); return; }
      if (key === 'escape' && root && !root.hidden) { ev.preventDefault(); close(); }
    });

    /* 鉴权表单里敲回车 = 点保存（两个输入框都算），省得每次去够鼠标 */
    root.addEventListener('keydown', function (ev) {
      var t = ev.target;
      if (ev.key !== 'Enter' || !t || (t.id !== 'authUser' && t.id !== 'authPass')) return;
      ev.preventDefault();
      saveAuth();
    });

    /* 右栏滚动 / 窗口改尺寸都会改变「下面还有没有」 */
    var pane = $('smPane');
    if (pane) pane.addEventListener('scroll', syncFade, { passive: true });
    window.addEventListener('resize', syncFade);
  }

  /* ------------------------------------------------------ 顶栏按钮注入 */

  /* 每个页面都能直达设置：有 .topbar 的页面在右侧挂一个滑块按钮（主题按钮旁边）。
     画布页没有 .topbar，也不再有侧栏项——顶栏右列的齿轮「设置」由
     canvas-topbar-tools.js 挂，它调本组件的 open()。
     /settings 落地页自己已经有按钮（data-sm-host），不再叠一个。 */
  function mountButton() {
    var bar = document.querySelector('.topbar');
    if (!bar || bar.querySelector('#smBtn')) return;
    if (document.body.getAttribute('data-sm-host') === '1') return;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'smBtn';
    btn.className = 'icon-btn st-btn';
    btn.title = '设置（Ctrl+,）';
    btn.setAttribute('aria-label', '设置');
    btn.innerHTML = svg(ICON.slider);
    btn.addEventListener('click', function (ev) { ev.stopPropagation(); open(); });
    var themeBtn = bar.querySelector('#stBtn');
    if (themeBtn) bar.insertBefore(btn, themeBtn);
    else bar.appendChild(btn);
  }

  function boot() {
    if (IN_FRAME) return;              // iframe 里不叠第二层设置
    applyQuality(readQuality());       // 刷新后仍保持画质档位
    build();
    renderQuality();
    mountButton();
    window.addEventListener('storage', function (e) {
      if (e.key === QUALITY_KEY) applyQuality(e.newValue || 'standard');
    });
    // 侧栏「设置」项：app-nav / canvas-app-nav 用 data-settings-open 标它
    document.addEventListener('click', function (ev) {
      var link = ev.target && ev.target.closest
        ? ev.target.closest('[data-settings-open]') : null;
      if (!link) return;
      ev.preventDefault();
      open(link.getAttribute('data-settings-tab') || undefined);
    });
  }

  window.__settingsModal = {
    open: open, close: close, tab: function () { return state.tab; },
    quality: { levels: QUALITY_LEVELS, current: readQuality, set: applyQuality },
    /* 「AI 助手」栏的读写出口：用例直接调这里的纯逻辑，不必真点 DOM。
       与画布面板的 window.__agent.openConfig 写的是同一份 data/agents.json。 */
    agents: {
      load: loadAgents,
      list: function () { return state.agents || []; },
      open: showAgentForm,
      save: saveAgent,
      remove: deleteAgent,
      test: testAgent
    },
    /* refresh 是「我改了配置，重读一次」的入口：分发配置也要跟着重新拉，
       否则改完 distribution.json 还得重启页面才看到。 */
    refresh: function () {
      DIST = null;
      loadStatus();
      loadCounts();
      if (state.tab === 'general') loadMcp();
      /* 关于页要整块重画：数据目录、版本戳、安装包版本都可能刚变过。
         loadAbout 内部会重新拉 /api/status 并顺带 loadUpdate / loadDist。 */
      else if (state.tab === 'about') loadAbout(true);
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
