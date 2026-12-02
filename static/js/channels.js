/* /channels：执行端的独立视图（AGENTS 9.5）
 *
 * 管理界面只有一份：`exec-pool.js`。设置弹窗的 ComfyUI 那一栏挂着同一个组件，
 * 这里只是「整页打开」的壳——顶栏计数 + 左下角状态灯 + 把组件挂上去。
 *
 * 为什么这一页还留着：任务记录 / AI 应用 / 插件管理里都有「去管理执行端」的深链，
 * 删页就得改四条链接与两组用例；留着不亏——它和 ComfyUI 页用的是同一份组件，
 * 不存在「两处各长一半表单」。侧栏与设置弹窗都不再单列「执行端」。
 */
(function () {
  'use strict';

  var toastEl = document.getElementById('toast');
  function toast(msg, bad) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.style.borderColor = bad ? 'var(--danger)' : 'var(--line2)';
    toastEl.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { toastEl.hidden = true; }, 4200);
  }

  async function api(path) {
    var res = await fetch(path, { cache: 'no-store' });
    var data = await res.json().catch(function () { return {}; });
    if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
    return data;
  }

  function paintCount(d) {
    var el = document.getElementById('chCount');
    if (!el) return;
    var rows = (d && d.channels) || [];
    var ext = rows.filter(function (c) { return c.protocol === 'external'; }).length;
    el.textContent = '共 ' + rows.length + ' 个执行端（' + (rows.length - ext) + ' 个 ComfyUI' +
      (ext ? ' · ' + ext + ' 个外部 API 已迁出，去模型接入管理' : '') + '）';
  }

  var pool = window.__execPool.mount(document.getElementById('chMount'), {
    intro: true, foot: true, toast: toast, onData: paintCount
  });

  async function boot() {
    try {
      var st = await api('/api/status');
      var dot = document.getElementById('engineDot');
      if (dot) dot.classList.add('ok');
      var line = document.getElementById('engineText');
      if (line) line.textContent = '服务在线';
      if ((st.features || []).indexOf('channels') < 0) {
        toast('画布服务是旧进程，缺少执行端能力，请重启服务后再试。', true);
      }
    } catch (e) {
      var off = document.getElementById('engineText');
      if (off) off.textContent = '服务离线';
    }
  }

  boot();
  window.__channelsPage = pool;
})();
