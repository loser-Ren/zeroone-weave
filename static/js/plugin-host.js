/* 插件 v2 宿主页：sandbox iframe + postMessage 桥（原生 ES，无构建链）。
 *
 * iframe 不加同源放行标记，插件是 opaque origin，拿不到主站身份；
 * 包内文档还带 CSP connect-src 'none'，只能经这条桥访问项目数据。
 * 服务端会独立校验 HMAC 凭证 / 权限 / 命名空间，前端校验只是第一道。
 */
(function () {
  'use strict';

  var $ = function (sel) { return document.querySelector(sel); };
  var appid = decodeURIComponent(location.pathname.split('/')[2] || '');
  var ctx = null;
  var frame = null;

  function note(text, ready) {
    var box = $('#phAlert');
    box.hidden = !text;
    box.textContent = text || '';
    $('#phSideState').textContent = text ? '异常' : (ready ? '沙箱已就绪' : '读取凭证中…');
    $('#phDot').classList.toggle('ok', !!ready && !text);
  }

  function hello() {
    if (!ctx || !frame || !frame.contentWindow) return;
    frame.contentWindow.postMessage({
      __libtv: 1, type: 'hello', appid: ctx.appid,
      channel_id: ctx.channel_id,
      permissions: ctx.permissions
    }, '*');
  }

  function reply(id, data, error) {
    if (!frame || !frame.contentWindow) return;
    frame.contentWindow.postMessage({
      __libtv: 1, type: 'result', id: id,
      ok: !error, data: data || null, error: error || ''
    }, '*');
  }

  function onMessage(ev) {
    if (!frame || ev.source !== frame.contentWindow) return;
    var msg = ev.data;
    if (!msg || msg.__libtv !== 1 || !ctx) return;
    if (msg.type === 'ready') { hello(); return; }
    if (msg.type !== 'call') return;
    if (msg.appid !== ctx.appid || msg.channel_id !== ctx.channel_id) return;
    if (typeof msg.method !== 'string' || !msg.method) {
      reply(msg.id, null, '接口方法不能为空');
      return;
    }
    var url = '/api/plugin-bridge/' + encodeURIComponent(ctx.appid) + '/' +
      encodeURIComponent(msg.method);
    fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: ctx.token, channel_id: ctx.channel_id,
                             payload: msg.payload || {} })
    }).then(function (res) {
      return res.json().then(function (data) {
        if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
        return data;
      });
    }).then(function (data) {
      reply(msg.id, data, '');
    }).catch(function (exc) {
      reply(msg.id, null, exc.message);
    });
  }

  async function boot() {
    if (!appid) throw new Error('URL 里缺插件 appid');
    var res = await fetch('/api/plugin-host/' + encodeURIComponent(appid) + '/bootstrap');
    var data = await res.json();
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    ctx = data;
    $('#phTitle').textContent = data.name;
    $('#phBadge').textContent = (data.permissions || []).length + ' 项权限 · 沙箱隔离';
    $('#phAppid').textContent = data.appid;
    document.title = data.name + ' · 插件界面';

    frame = document.createElement('iframe');
    frame.setAttribute('sandbox', 'allow-scripts allow-forms');
    frame.setAttribute('title', data.name);
    frame.setAttribute('src', data.entry_url);
    frame.addEventListener('load', hello);
    window.addEventListener('message', onMessage);
    $('#phStage').appendChild(frame);
    note('', true);
    window.setTimeout(hello, 300);  // 兼容脚本比 load 晚注册监听器的包
  }

  boot().catch(function (exc) {
    note('插件界面打不开：' + exc.message, false);
    $('#phBadge').textContent = '启动失败';
  });
})();
