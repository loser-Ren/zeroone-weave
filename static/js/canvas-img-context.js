/* canvas-img-context.js —— 图片节点 / 图片素材卡的右键菜单
 * （下载 / 复制 / 复制链接 / 裁剪 / 旋转 / 翻转 / 删除节点）
 *
 * 背景（2026-11-08 第十八轮，图片操作只保留本项目支持的）：
 *   选中图片卡后有底部工具条 + 右键菜单，其中本地管线能对上的只有三项
 *   纯前端操作：下载、复制图片到剪贴板、复制图片链接——其余（元素编辑/高清/
 *   宫格切分/图层分离/全景/评级等）本地无对应能力，不做。
 *   2026-11-09 补「删除节点」：图片卡（含图片素材卡）的右键菜单在这里被整体接管，
 *   上游 nodeContextMenu 的「删除节点」根本轮不到它，导致图片节点只能靠 hover 的
 *   小垃圾桶删（远视角下工具条被隐藏时完全删不掉）。
 *   2026-11-10 补「保存到我的资产」：同理，上游那条入口也被接管掉了——生成的图
 *   有提示词却进不了库。入库走 __h3.saveNodeToAssets（同一条 capture 通道，
 *   带这一版的提示词与生成参数 meta.gen）。
 *   2026-11-28 补「复制节点」，随后按用户要求与「复制图片」合并成一条「复制」：
 *   上游 Ctrl+C /「复制节点」被本菜单接管挡掉，图片节点原先只能「复制图片」（像素进
 *   系统剪贴板），没法整卡粘到别的画布/窗口。现在一条「复制」同时做两件事——图片像素
 *   写系统剪贴板，整卡借 __h3.copyNode 写节点剪贴板（含上游素材、localStorage + 服务端）；
 *   toast 只报一条，不让两个剪贴板各弹一次。
 *
 * 实现：
 *   · document capture 阶段拦 contextmenu：命中「含 <img> 且无 <video> 的节点卡」
 *     时 preventDefault + stopPropagation（上游 bubble 的 nodeContextMenu 不再弹），
 *     自建菜单；其余情况完全不干预（线/空白/视频卡走上游原菜单）；
 *   · 菜单 DOM 复用上游 .h3-ctx / .h3-ctx-item / .h3-ctx-sep class——样式零自有，
 *     与上游菜单观感完全一致（AGENTS.md R3：不改上游 CSS）；
 *   · 下载：fetch blob → a[download]，文件名 = 节点标题 + 原扩展名；
 *   · 复制图片：ClipboardItem(png) 写系统剪贴板（Chromium 支持；失败 toast 提示）；
 *   · 复制链接：location.origin + img src（与上游「复制素材链接」同语义）；
 *   · 删除节点：改 state.nodes / connections 后交给追加组件收 DOM，
 *     不能只删 DOM——下次上游 render() 会按 state 重建，节点又回来了；
 *   · toast 自建（上游 toast 未导出），一次性淡出自毁。
 *
 * 2026-11-12：移除「派生编辑 / 派生放大」。这两项依赖 Krea2 / VOSR2 生成链路，
 * 与「节点和素材保持原子性、核心只做本地工具」冲突；右键只保留浏览器能完成的
 * 裁剪 / 旋转 / 翻转。
 * 2026-11-12：空画布 / 无媒体节点菜单不再显示「保存到我的资产」——没有目标时
 * 这个入口只会提示“先选中一个节点”，纯噪声。
 * 2026-11-15（用户：「素材底下的工具和替换完全没必要，右键已经有了吧」）：
 *   素材卡不再出 dock 浮框，这里成了唯一的本地工具入口 —— 图片五项补全
 *   （裁剪 / 向左向右旋转 / 水平垂直翻转，原来「垂直翻转」只在 dock 里）；
 *   视频素材卡额外补「截帧工作室 / 首帧 / 尾帧」（原来也只在 dock 的「工具」菜单）。
 *   替换仍在卡片右上角的 ⇄ 圆钮（canvas-asset-bridge 的 ab-card-tools），不重复给。
 * 2026-11-21（用户：「图片节点这些裁剪图片的工具都放到二级」）：主菜单只留高频的
 *   入库 / 下载 / 复制 / 删除；裁剪、向左向右旋转、水平垂直翻转、重置尺寸六项收进
 *   「图片工具」二级菜单（悬停或点击展开，靠右放不下时向左翻）。参数内核与
 *   mediaTool 调用完全不变，只是入口层级变了。
 * 2026-11-21（用户：「二级菜单没办法选到」）：二级改成「悬停意图」判定 —— 鼠标从
 *   父项斜穿去二级时必然扫过主菜单其它行，原来扫到普通项就 hideSub()、扫到另一个
 *   父项就换成它的子项（同一坐标上变成别的功能）。现在首次 120ms 开、换父项要停
 *   400ms、收起 240ms/300ms，进到面板一律取消。详见 cancelHover 那段注释。
 * 2026-11-21（用户：「节点分类，重命名」）：图片节点的菜单缺「重命名 / 分类…」——
 *   菜单被本文件整体接管后，上游 nodeContextMenu 里那条也跟着被挡掉了，于是图片
 *   节点成了唯一改不了名字、标不了分类的一类。复用基线同一个弹窗
 *   （__h3.openNodeMetaDialog：标题 + 人物/道具/场景/其他），不在这里再画一套。
 * 2026-11-21（用户：「图片工具这些怎么都没用了」）：四个旋转/翻转一直抛
 *   ReferenceError（canvas-media-tools.js:runImageOp 第二个 then 里读了上一个闭包的
 *   `out`，被 catch 吞成「处理失败：out is not defined」），这里只改了菜单侧的重置尺寸
 *   文案——尺寸由 canvas-media-fit 统一吸附，正常情况下点了本来就没有变化，旧代码一律
 *   回「已重置」，看着就像按钮坏了；现在先比前后尺寸，没变化直说「已经是标准尺寸」。
 * 2026-11-22（用户：「对比是选中了两个节点或素材才出现，然后自动生成，视频还可以
 *   同步播放」）：对比改成「选中两个同类媒体就自动生成」，右键这条只保留一个作用 ——
 *   关掉之后再叫回来。原来「只右键一张 → 二级列最近的 8 张」那条已删：它等于帮用户
 *   挑对象，与「才出现」的口径相反，也多一层菜单。
 *   实现仍在 canvas-img-compare.js（__cmp2.compare），这里只递两个 id。
 *   素材卡与生图节点一视同仁：口径是「有没有最终媒体」，不是节点类型。
 */
(function () {
  'use strict';

  var VERSION = '2026.11.22.3';
  var menu = null;
  var submenu = null;          // 二级菜单（图片基础操作 / AI 图像工具共用，懒建）
  var subHost = null;          // 二级挂在哪个菜单上：自建菜单，或上游那份共用的 .h3-ctx
  var openedAt = 0;

  /* 图片节点判定：卡内有 <img>、无 <video>（视频卡走上游原菜单，不掺和） */
  function imgNodeOf(e) {
    var t = e && e.target;
    var card = t && t.closest ? t.closest('.h3-node') : null;
    if (!card || card.closest('.h3-panel, .h3-pop, .h3-ctx')) return null;
    if (!card.querySelector('img')) return null;
    if (card.querySelector('video')) return null;
    /* 取最大的那张图（封面/最终版缩略图） */
    var imgs = [].slice.call(card.querySelectorAll('img'));
    var best = null, area = 0;
    imgs.forEach(function (im) {
      var r = im.getBoundingClientRect();
      var a = r.width * r.height;
      if (im.src && a >= area) { area = a; best = im; }
    });
    return best ? { card: card, img: best } : null;
  }

  /* ------------------------------ toast ------------------------------ */
  var toastEl = null, toastTimer = 0;
  function toast(msg, bad) {
    if (!toastEl) {
      toastEl = document.createElement('div');
      toastEl.className = 'nd-ctx-toast';
      toastEl.style.cssText = 'position:fixed;left:50%;bottom:64px;transform:translateX(-50%);' +
        'z-index:130;padding:8px 16px;border-radius:10px;font:12.5px/1.5 system-ui,sans-serif;' +
        'background:#1b1b1f;color:#e8e8ea;border:1px solid rgba(255,255,255,.12);' +
        'box-shadow:0 12px 40px rgba(0,0,0,.5);pointer-events:none;opacity:0;' +
        'transition:opacity .18s ease;';
      document.body.appendChild(toastEl);
    }
    toastEl.textContent = msg;
    toastEl.style.color = bad ? '#ff9f9f' : '#e8e8ea';
    toastEl.style.opacity = '1';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { if (toastEl) toastEl.style.opacity = '0'; }, 2200);
  }

  /* ------------------------------ 菜单 ------------------------------ */
  /* 菜单项文本一律走这里：2026-11-22 起「滑动对比」的二级是**节点标题**
     （用户自己输入的名字，可能带 < > & "），原来直接拼进 innerHTML 会被当成标签。 */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  /* 二级面板要做「悬停意图」延迟（2026-11-21 用户：「二级菜单没办法选到」）。
     不是面板挡不住点击，而是鼠标从父项斜着移向二级时**必然扫过主菜单的其它行**：
       ① 扫到普通项 → 原实现立刻 hideSub()，手还没到面板，二级就没了；
       ② 扫到另一个父项 → 原实现立刻 openSub()，面板内容当场换成别人家的子项，
          此时「水平翻转」那个坐标上已经变成「元素移除…」，点下去就是误操作。
     探针真实折线复现：第 3 步面板就空了 / 变成蒙版三项。所以分两档延迟：
       · 面板还没开 → 120ms 就开（第一次悬停不能让人等）；
       · 面板已开但要换父项 → 必须停住 400ms（横穿一行只要 60~90ms，不会误切）；
       · 面板开着悬停普通项 → 240ms 收起（想点别的项才收）；
       · 离开菜单 → 300ms 收起（横穿那 2px 缝去面板的路上不收起）。
     所有定时器共用一个槽位，鼠标一动就被下一次 mouseover 覆盖；进到面板就取消。 */
  var hoverTimer = 0;
  function cancelHover() {
    if (hoverTimer) { clearTimeout(hoverTimer); hoverTimer = 0; }
  }
  function scheduleHover(fn, ms) {
    cancelHover();
    hoverTimer = setTimeout(function () { hoverTimer = 0; fn(); }, ms == null ? 180 : ms);
  }
  function close() {
    cancelHover();
    hideSub();
    if (menu) { menu.hidden = true; menu._items = null; }
    if (subHost && subHost !== menu) { subHost = null; }
  }
  function hideSub() { cancelHover(); if (submenu) submenu.hidden = true; }

  /* 任一面板开着（自建菜单 / 上游菜单 / 二级）。上游那份 .h3-ctx 是基线复用的同一个
     DOM，不是我们的 menu，所以要单独算进来，否则点外部 / Esc 都收不掉二级。 */
  function anyOpen() {
    return !!((menu && !menu.hidden) ||
      (subHost && subHost !== menu && !subHost.hidden) ||
      (submenu && !submenu.hidden));
  }

  /* 二级菜单：复用上游 .h3-ctx 那套皮（R3 不改基线 CSS），独立挂在 body 上，
     用 fixed 坐标贴着父项右侧；右侧放不下就翻到左边，纵向夹在视口内。 */
  function ensureSub() {
    if (submenu) return submenu;
    submenu = document.createElement('div');
    submenu.className = 'h3-ctx nd-img-sub';
    submenu.hidden = true;
    submenu.style.zIndex = '121';
    document.body.appendChild(submenu);
    submenu.addEventListener('mousedown', function (e) { e.stopPropagation(); });
    /* 鼠标进到面板（含面板里的分隔线/按钮）就取消收起：跨过那 2px 缝时
       menu 会先 mouseleave，面板接下来这一下就是「选中」的信号 */
    ['mouseover', 'mousemove', 'mouseenter'].forEach(function (ev) {
      submenu.addEventListener(ev, cancelHover);
    });
    submenu.addEventListener('click', function (e) {
      var b = e.target.closest('[data-nd-subctx]');
      if (!b) return;
      var item = (submenu._items || [])[Number(b.getAttribute('data-nd-subctx'))];
      close();
      if (item && item.onClick) item.onClick();
    });
    return submenu;
  }

  function subHtml(items) {
    return items.map(function (it, i) {
      if (it.sep) return '<div class="h3-ctx-sep"></div>';
      return '<button type="button" class="h3-ctx-item" data-nd-subctx="' + i +
        '" title="' + esc(it.title || it.label) + '"><span>' + esc(it.label) + '</span></button>';
    }).join('');
  }

  /* 当前菜单上 index 那一项：自建菜单用数组下标（数字），上游菜单里我们插的父项
     只用几个字符串 key（不动它的 _items 数组，否则上游 click 会取错项）。 */
  function itemAt(index) {
    var host = subHost || menu;
    var box = host && (host._ndItems || host._items);
    if (!box) return null;
    return (box[index] != null) ? box[index] : box[Number(index)];
  }

  function openSub(index) {
    cancelHover();              // 打开/重建面板本身就该压掉挂起的定时器
    var it = itemAt(index);
    var host = subHost || menu;
    if (!it || !it.children || !it.children.length) { hideSub(); return; }
    var panel = ensureSub();
    /* 同一个父项（在 span / em 之间挪鼠标会连发 mouseover）不重建：
       重建会让面板里的按钮换一份新 DOM，正要点的那一下可能落空 */
    if (panel._index === index && !panel.hidden) return;
    /* 换父项每次都重建：children 的 onClick 闭包捕获了这次右键的 target.card，
       缓存 DOM 会让「换一个节点再右键」点到上一个节点上 */
    panel._index = index;
    panel._items = it.children;
    panel.innerHTML = subHtml(it.children);
    panel.hidden = false;
    var btn = host && host.querySelector('[data-nd-sub="' + index + '"]');
    var r = (btn || host || panel).getBoundingClientRect();
    var w = panel.offsetWidth, h = panel.offsetHeight;
    var vw = (typeof window.innerWidth === 'number') ? window.innerWidth : 1280;
    var vh = (typeof window.innerHeight === 'number') ? window.innerHeight : 800;
    var left = r.right + 8;   // 父项右侧留缝；右边贴边就翻到左侧
    if (left + w > vw - 8) left = Math.max(8, r.left - w - 8);
    panel.style.left = left + 'px';
    panel.style.top = Math.min(Math.max(r.top - 6, 8), Math.max(8, vh - h - 8)) + 'px';
  }

  /* img.src 可能是 media-preview 缩略（/api/media-preview?url=%2Fassets%2F...&w=640）——
     取 url 参数还原真实资源路径；已是 /assets/ 原图的原样返回。 */
  function realUrl(src) {
    try {
      var u = new URL(src, (window.location && window.location.origin) || "http://localhost");
      var inner = u.searchParams.get('url');
      if (inner && inner.charAt(0) === '/') return inner;
    } catch (e) { }
    return src;
  }

  /* 一套菜单接线：自建菜单（图片）与上游共享的 .h3-ctx（视频）都走这里，
     免得「二级菜单在视频节点上点不开」这种双份实现的老毛病。
     · 悬停父项：面板没开 120ms 就开；已开但要换父项得停住 400ms；
     · 悬停普通项：面板开着就 240ms 后收；
     · 离开菜单：面板已开就挂起 300ms（往往是横穿缝去二级，进面板会取消）；
     · 点父项也展开（触屏 / 手抖点下去不会误关整个菜单）。 */
  function wireMenu(el) {
    if (!el || el._ndWired) return;
    el._ndWired = 1;
    el.addEventListener('mousedown', function (e) { e.stopPropagation(); });
    el.addEventListener('mouseover', function (e) {
      if (!e.target.closest) return;
      var parent = e.target.closest('[data-nd-sub]');
      if (parent) {
        var idx = parent.getAttribute('data-nd-sub');
        var shown = !!(submenu && !submenu.hidden);
        if (shown && submenu._index === idx) { cancelHover(); return; }
        scheduleHover(function () { openSub(idx); }, shown ? 400 : 120);
        return;
      }
      if (submenu && !submenu.hidden) scheduleHover(hideSub, 240);
    });
    el.addEventListener('mouseleave', function () {
      if (submenu && !submenu.hidden) scheduleHover(hideSub, 300);
      else cancelHover();
    });
    el.addEventListener('click', function (e) {
      if (!e.target.closest) return;
      var parent = e.target.closest('[data-nd-sub]');
      if (parent) {
        subHost = el;
        openSub(parent.getAttribute('data-nd-sub'));
        return;
      }
      var b = e.target.closest('[data-nd-ctx]');
      if (!b) return;
      var box = el._ndItems || el._items || [];
      var key = b.getAttribute('data-nd-ctx');
      var item = box[key] != null ? box[key] : box[Number(key)];
      close();
      if (item && item.onClick) item.onClick();
    });
  }

  /* 按条件返回 null 的菜单项（比如「滑动对比」只选中两个时才出现）会让数组里
     多出空洞和连续分隔线，这里收拾成：没有空项、没有连续分隔线、首尾不留分隔线。 */
  function normItems(list) {
    var out = [];
    (list || []).forEach(function (it) {
      if (!it) return;
      if (it.sep) {
        if (!out.length || out[out.length - 1].sep) return;
        out.push(it);
        return;
      }
      out.push(it);
    });
    while (out.length && out[out.length - 1].sep) out.pop();
    return out;
  }

  function open(cx, cy, target) {
    if (!menu) {
      menu = document.createElement('div');
      menu.className = 'h3-ctx';
      menu.hidden = true;
      document.body.appendChild(menu);
      wireMenu(menu);
    }
    /* 每次开菜单都把二级归零：面板里的闭包绑的是「上一次」右键的卡片，
       哪怕调用方没先 close()（脚本直接 open）也不能让它复用旧面板 */
    if (submenu) { submenu.hidden = true; submenu._index = -1; }
    subHost = menu;
    var raw = target.img.src;
    var url = realUrl(raw);              // 真实资源路径（相对），下载/复制图都用它
    var origin = (window.location && window.location.origin) || "";
    var abs = url.charAt(0) === '/' ? origin + url : url;
    var title = nodeTitle(target.card);
    var ext = (url.split('?')[0].match(/\.(\w{3,4})$/) || [, 'png'])[1];
    var fname = (title || 'image') + '.' + ext;

    menu._items = [
      /* 重命名 / 分类：本文件把图片节点的右键菜单整体接管了，上游 nodeContextMenu 里
         那条「重命名 / 分类…」也跟着到不了这儿——图片节点反而成了唯一改不了名字、
         标不了分类的一类。这里复用基线同一个弹窗（__h3.openNodeMetaDialog），
         分类按钮（人物/道具/场景/其他）与写回 n.title / n.category 的逻辑只有一份。 */
      {
        label: '重命名 / 分类…',
        title: '改节点标题，并标成人物 / 道具 / 场景（分类总览按它排版）',
        onClick: function () { openMeta(target.card); }
      },
      { sep: true },
      {
        label: '保存到我的资产', onClick: function () { saveToLibrary(target.card); }
      },
      { sep: true },
      {
        label: '下载图片', onClick: function () { download(abs, fname); }
      },
      /* 2026-11-28 用户「复制节点和复制图片合并，默认就是复制就行」：
         一条「复制」同时做两件事——图片像素写系统剪贴板（粘到微信/文档），
         整卡写节点剪贴板（Ctrl+V 粘到别的画布/窗口，带提示词/参数/素材）。
         不再让用户分「复制图片」「复制节点」；toast 只报一条，别两条打架。 */
      {
        label: '复制',
        title: '复制图片 + 整卡：图片粘到外部应用，Ctrl+V 粘到别的画布/窗口（含提示词 / 参数 / 素材）',
        onClick: function () { copyBoth(target.card, abs); }
      },
      {
        label: '复制图片链接', onClick: function () { copyText(abs, '图片链接已复制'); }
      },
      { sep: true },
      /* 本地媒体工具收进二级：裁剪 / 旋转 / 翻转 / 重置尺寸 / 放大，主菜单只留高频项。
         产物仍是新节点 + 连线，原图不动（R2）。这一类都作用在已有像素上，不重新生成画面。 */
      {
        label: '图片基础操作',
        title: '裁剪 · 旋转 · 翻转 · 重置尺寸 · 放大 · 出图后极清（本地处理，不重新生成画面）',
        children: [
          {
            label: '裁剪图片…', onClick: function () { mediaTool('crop', target.card); }
          },
          {
            label: '向左旋转 90°', onClick: function () { mediaTool('rot-l', target.card); }
          },
          {
            label: '向右旋转 90°', onClick: function () { mediaTool('rot-r', target.card); }
          },
          {
            label: '水平翻转', onClick: function () { mediaTool('flip-h', target.card); }
          },
          {
            label: '垂直翻转', onClick: function () { mediaTool('flip-v', target.card); }
          },
          {
            /* 用户 2026-11-12「大的叠小的，这个图片大小可以重置吗」：按素材比例把这张卡
               重算回规范档位。现在的尺寸是 canvas-media-fit 每 2.5s 统一吸附的（缩放柄
               早已隐藏），所以正常情况下点它本来就没有变化——旧文案一律回「已重置」，
               看着就像按钮坏了。这里先记原尺寸、扫完再比一次，没变化就直说「已经是标准尺寸」。 */
            label: '重置尺寸',
            title: '按素材比例把这张卡重算回标准档位（尺寸由规范统一吸附，通常已经是标准尺寸）',
            onClick: function () {
              var id = target.card && target.card.getAttribute('data-id');
              var mf = window.__mf;
              if (!id || !mf || !mf.auto) { toast('自动适配还没加载，刷新后再试', true); return; }
              var h3 = window.__h3;
              var n = (h3 && h3.nodeById) ? h3.nodeById(id) : null;
              var box = function () {
                return n ? ((Number(n.cardW) || 0) + '×' + (Number(n.cardH) || 0)) : '';
              };
              var before = box();
              mf.auto(id);
              if (mf.scan) mf.scan();      // 立即扫，不等 30ms 的调度
              if (mf.rescan) mf.rescan();
              var after = box();
              toast(before && before === after ? '这张卡已经是标准尺寸' : '已按素材比例重置尺寸');
            }
          },
          {
            /* 2026-11-22 用户：「图片放大放到这个工具中，替换之前的」——
               放大从「AI 图像工具」挪到本地处理组：它同样是作用在已有像素上的后处理，
               不生成新画面。一条入口问「放大到多大」，里面再分快速超分与高清修复。 */
            label: '放大图片…',
            title: '快速 4 倍（ESRGAN），或高清修复到 2K / 4K / 6K（VOSR2 + SeedVR2）',
            onClick: function () { upscalePick(target.card); }
          },
          {
            /* 2026-11-28 用户：「极清开关还是放到鼠标右键的图片工具里面，看看是不是和
               之前放大是一样的」——是同一套东西：都走 builtin/upscale-vosr2-seedvr2
               （同一条组装函数、同一个本地任务通道），差别只在
                 · 这条：出图后**自动**跑，档位是「原长边 ×2 / ×4」；
                 · 上面那条：对**已经有的**这张图**现在**跑，档位是「长边到 2048/4096/6144」。
               所以它不该占参数条（参数条只放比例/清晰度/张数这类「下一次怎么出」的旋钮），
               收进这一组；默认关，点一下按 关 → ×2 → ×4 → 关 循环，标签上直接写当前状态。 */
            label: upscaleItemLabel(target.card),
            title: '出图后自动极清：默认关。和「放大图片…」同一条 VOSR2 + SeedVR2 链路，'
              + '只是让下一次出图后自动再放一遍（原长边 ×2 / ×4）。点一下切档：关 → ×2 → ×4',
            onClick: function () { cycleUpscale(target.card); }
          }
        ]
      },
      { sep: true },
      /* AI 图像工具（2026-11-21 用户：「把遮罩和蒙版技术都搞到画布来」；
         2026-11-22：「扩图 / 局部重绘 / 超分属于节点工具，不放到选模型里」）：
         这几条都作用于「已经有的这张图」，所以入口只在这张图的右键里，
         不进选模型下拉 —— 下拉是「换一个生成模型」，它们是「对这张图做一道处理」。
         产物一律是新节点（R2），原图不动。
         11-22 晚：放大两项已挪进「图片基础操作」，这一组只剩真正会重画画面的三条。 */
      {
        label: 'AI 图像工具',
        title: '局部重绘 · 元素移除 · 扩图：作用在这张图上，产物落成新节点',
        children: [
          {
            label: '局部重绘…', title: '涂出要重画的区域，按提示词重画',
            onClick: function () { maskStudio('inpaint', target.card); }
          },
          {
            label: '元素移除…', title: '涂掉要去掉的东西，模型自然补背景',
            onClick: function () { maskStudio('remove', target.card); }
          },
          {
            label: '扩图画板…', title: '四边外补 / 向内裁，按比例或自由扩图',
            onClick: function () { maskStudio('outpaint', target.card); }
          }
        ]
      },
      { sep: true },
      /* 滑动对比：只在这张图属于「恰好两个同类选中集」时才出现（compareItem 返回
         null 时整条连同多余的分隔线一起被 normItems 去掉）。
         纯查看，不改任何东西，所以放在工具组最后、删除之前。 */
      compareItem(target.card, 'image'),
      { sep: true },
      {
        label: '删除节点', danger: true,
        onClick: function () { removeNode(target.card); }
      }
    ];
    menu._items = normItems(menu._items);
    /* 与上游 openContextMenu 同一套模板：sep 出分隔线、danger 走红字，
       样式全部由上游 .h3-ctx-* 提供 */
    menu.innerHTML = menu._items.map(function (it, i) {
      if (it.sep) return '<div class="h3-ctx-sep"></div>';
      if (it.children) {
        /* 父项：右侧一个 › 提示还有一层，em 的样式由上游 .h3-ctx-item em 提供 */
        return '<button type="button" class="h3-ctx-item nd-ctx-parent" data-nd-sub="' + i +
          '" title="' + esc(it.title || it.label) + '"><span>' + esc(it.label) + '</span>' +
          '<em>›</em></button>';
      }
      return '<button class="h3-ctx-item' + (it.danger ? ' danger' : '') + '" data-nd-ctx="' +
        i + '" title="' + esc(it.title || it.label) + '"><span>' + esc(it.label) + '</span></button>';
    }).join('');
    menu.hidden = false;
    openedAt = Date.now();
    var w = menu.offsetWidth, h = menu.offsetHeight;
    var vw = (typeof window.innerWidth === 'number') ? window.innerWidth : 1280;
    var vh = (typeof window.innerHeight === 'number') ? window.innerHeight : 800;
    menu.style.left = Math.min(Math.max(cx, 8), vw - w - 8) + 'px';
    menu.style.top = Math.min(Math.max(cy, 8), vh - h - 8) + 'px';
  }

  /* 本地媒体工具（裁剪 / 旋转 / 翻转）：交给 canvas-media-tools.js。
     它不动原节点，产物是新节点 + 连线；不依赖生成链路。 */
  function mediaTool(action, card) {
    var id = card && card.getAttribute('data-id');
    var mt = window.__mt;
    if (!id || !mt) { toast('媒体工具还没加载，刷新后再试', true); return; }
    if (action === 'crop') mt.crop(id);
    else mt.runImageOp(id, action);
  }

  /* ------------------------- 滑动对比（只在选中两个时出现） -------------------------
     2026-11-22 用户口径：「对比是选中了两个节点或素材才出现，然后自动生成」——
     所以这里不再替用户挑对象（原来「只右键一张 → 二级列最近的 8 个」已经删掉）：
     入口的判定条件就是「恰好选中两个同类媒体、且右键的是其中之一」，此时对比
     其实已经自动弹出来了，这条的作用只是关掉后再叫回来。 */
  function compareItem(card, kind) {
    var id = card && card.getAttribute('data-id');
    var cmp = window.__cmp2;
    if (!id || !cmp || typeof cmp.compare !== 'function') return null;
    var sel = (window.__msel && window.__msel.selection) ? (window.__msel.selection() || []) : [];
    if (sel.length !== 2 || sel.indexOf(id) < 0) return null;
    var other = sel[0] === id ? sel[1] : sel[0];
    var noun = (kind === 'video') ? '视频' : '图片';
    return {
      label: '滑动对比',
      title: '两层' + noun + '叠放，拖中间的分割线擦除查看差异',
      onClick: function () { cmp.compare(id, other); }
    };
  }

  /* 蒙版工作室（涂选区重绘 / 移除 / 扩图）：canvas-mask-studio.js 提供 __maskstudio。
     没加载时按「刷新后再试」处理，不静默失败。 */
  function maskStudio(mode, card) {
    var id = card && card.getAttribute('data-id');
    var studio = window.__maskstudio;
    if (!id || !studio) { toast('蒙版工作室还没加载，刷新后再试', true); return; }
    studio.open(id, mode);
  }

  /* 超分：不开弹窗，直接送当前这张图去放大。
     走同一个 __maskstudio，轮询与产物落盘不另写一份。 */
  function upscale(card) {
    var id = card && card.getAttribute('data-id');
    var studio = window.__maskstudio;
    if (!id || !studio || typeof studio.upscale !== 'function') {
      toast('超分入口还没加载，刷新后再试', true);
      return;
    }
    studio.upscale(id);
  }

  /* 出图后自动极清（节点字段 n.upscale / n.upscaleScale）：默认关。
     与「放大图片…」是同一条 builtin/upscale-vosr2-seedvr2 链路（同一份组装、
     同一个本地任务通道），差别只有两处：
       · 跑的时间：这条是「下一次出图之后自动跑」，那条是「现在对这张图跑」；
       · 档位口径：这条是「原长边 ×2 / ×4」，那条是「长边到 2048 / 4096 / 6144」。
     2026-11-28 用户要求把开关从参数条挪进右键图片工具 —— 参数条只放比例 /
     清晰度 / 张数这类「下一次怎么出」的旋钮，后处理归同一组。 */
  function upscaleLevel(card) {
    var id = card && card.getAttribute('data-id');
    var h3 = window.__h3;
    var n = (id && h3 && h3.nodeById) ? h3.nodeById(id) : null;
    if (!n || n.upscale !== true) return 0;
    return Number(n.upscaleScale) === 4 ? 4 : 2;
  }

  function upscaleItemLabel(card) {
    var k = upscaleLevel(card);
    if (!k) return '出图后极清：关（点一下开 ×2）';
    return '出图后极清：×' + k + '（点一下切 ' + (k === 2 ? '×4' : '关') + '）';
  }

  function cycleUpscale(card) {
    var id = card && card.getAttribute('data-id');
    var h3 = window.__h3;
    var n = (id && h3 && h3.nodeById) ? h3.nodeById(id) : null;
    if (!n) { toast('节点还没准备好，刷新后再试', true); return; }
    var cur = upscaleLevel(card);
    var next = cur === 0 ? 2 : (cur === 2 ? 4 : 0);
    if (next) { n.upscale = true; n.upscaleScale = next; }
    else { delete n.upscale; delete n.upscaleScale; }   // 关掉 = 删键，别留个 false 在画布里
    try { h3.render(); h3.scheduleSave(); } catch (e) { }
    toast(next
      ? '出图后极清 ×' + next + ' 已开：下次出图后在本地再放一遍（原长边 ×' + next + '）'
      : '出图后极清已关：出图就是成品，不再跑本地放大');
  }

  /* 放大图片（2026-11-22 用户：「图片放大放到这个工具中，替换之前的」）：
     入口从「AI 图像工具」挪到「图片基础操作」，两种放大合成一条 —— 用户心里的问题
     只有一个「放大到多大」，不必先知道哪条模板叫什么。第 0 档是老入口（ESRGAN 4x），
     后三档是 VOSR2 先放大到目标长边、SeedVR2 再修复细节。
     长边直接决定耗时（4K 一单几十秒到分钟级），所以先问一句再跑，
     别让人按一下、等三分钟还不知道在等什么。 */
  function upscalePick(card) {
    var id = card && card.getAttribute('data-id');
    var studio = window.__maskstudio;
    if (!id || !studio || typeof studio.upscale !== 'function') {
      toast('放大入口还没加载，刷新后再试', true);
      return;
    }
    var ask = window.siteChoose ? window.siteChoose({
      title: '放大图片',
      message: '第一项是本地超分，最快；后三项先放大到目标长边再修复细节，越往后越慢。',
      items: [
        { label: '×4 快速放大', meta: 'ESRGAN，秒级，只补细节不改构图' },
        { label: '2048 · 2K', meta: '高清修复，最快' },
        { label: '4096 · 4K（推荐）', meta: '细节与耗时平衡' },
        { label: '6144 · 6K', meta: '大图 / 印刷，明显更慢' }
      ]
    }) : Promise.resolve(2);      /* 没有站内弹层时按 4K 兜底，不能点了没反应 */
    ask.then(function (idx) {
      if (idx === null || idx === undefined) return;
      if (!idx) { upscale(card); return; }             /* 第 0 档 = 原「超分放大 4x」 */
      var sides = [0, 2048, 4096, 6144];
      var side = sides[idx] || 4096;
      studio.upscale(id, {
        model: 'builtin/upscale-vosr2-seedvr2',
        label: '高清修复',
        resultLabel: '高清修复 · ' + side,
        long_side: side
      });
    });
  }

  /* 保存到我的资产：走上游同一条 capture 通道（__h3.saveNodeToAssets），
     提示词与生成参数（模型 / 尺寸 / 步数 / 种子）由它一并提交。 */
  function saveToLibrary(card) {
    var id = card && card.getAttribute('data-id');
    var fn = window.__h3 && window.__h3.saveNodeToAssets;
    if (!id || typeof fn !== 'function') { toast('保存入口还没加载，刷新后再试', true); return; }
    try { fn(id); } catch (e) { toast('保存失败：' + (e && e.message ? e.message : e), true); }
  }

  /* 复制：一条入口做两件事——图片像素写系统剪贴板（粘到微信/文档等外部应用），
     整卡写节点剪贴板（Ctrl+V 粘到别的画布/窗口）。上游 Ctrl+C / nodeContextMenu 的
     「复制节点」被本菜单接管挡掉，整卡那半借 __h3.copyNode 复用同一实现。
     toast 只由 __h3.copyNode 报一条（它自己说「已复制…可粘贴到其他窗口/画布」），
     copyImage 传 quiet=true 成功时静默，失败才报错——两条 toast 会打架。 */
  function copyBoth(card, abs) {
    copyNode(card);
    copyImage(abs, true);
  }

  /* 复制节点：整卡复制到节点剪贴板（含提示词 / 参数 / 上游素材）。
     借 __h3.copyNode 复用上游同一实现（它自己 toast + 双写 localStorage/服务端）。 */
  function copyNode(card) {
    var id = card && card.getAttribute('data-id');
    var fn = window.__h3 && window.__h3.copyNode;
    if (!id || typeof fn !== 'function') { toast('复制入口还没加载，刷新后再试', true); return; }
    try { fn(id); } catch (e) { toast('复制失败：' + (e && e.message ? e.message : e), true); }
  }

  /* 重命名 / 分类：弹窗在基线里（openNodeMetaDialog），这里只递节点 id。
     它自己会 render() + scheduleSave()，所以不用在这儿补落盘。 */
  function openMeta(card) {
    var id = card && card.getAttribute('data-id');
    var fn = window.__h3 && window.__h3.openNodeMetaDialog;
    if (!id || typeof fn !== 'function') { toast('节点信息弹窗还没加载，刷新后再试', true); return; }
    try { fn(id); } catch (e) { toast('打开失败：' + (e && e.message ? e.message : e), true); }
  }

  function nodeTitle(card) {
    var el = card.querySelector('.h3-node-head b, .h3-node-head .h3-title, .h3-title');
    if (el && el.textContent) return el.textContent.trim().replace(/[\\/:*?"<>|]/g, '_').slice(0, 60);
    return (card.getAttribute('data-id') || 'image').slice(0, 24);
  }

  /* 删除节点：只走 state（画布 JSON 是唯一真相），DOM 交给追加组件摘：
     · __ab.renderBridge() 会移除 state 里已不存在的卡（含上游 renderNodes 建的）；
     · renderWires() 重画连线（连线也按 state 过滤过了）；
     · scheduleSave() 落库（PUT 整份画布，与上游 deleteNode 同语义）。
     顺序不能反：先删 DOM 再改 state 的话，上游下一次 render() 会把节点重建出来。 */
  function removeNode(card) {
    var st = window.__h3 && window.__h3.state;
    var id = card && card.getAttribute('data-id');
    if (!st || !id) { toast('找不到这个节点的数据，刷新后再试', true); return; }
    var title = nodeTitle(card);
    // 站内弹窗（canvas-dialog 的 siteConfirm）；脚本没加载时退回原生 confirm
    var ask = window.siteConfirm
      ? window.siteConfirm({
        title: '删除节点',
        message: '删除节点「' + title + '」？相关连线会一起移除。',
        note: '删除后可用 Ctrl+Z 撤销。',
        okText: '确定删除', danger: true
      })
      : Promise.resolve(window.confirm('删除节点「' + title + '」？相关连线会一起移除。'));
    ask.then(function (ok) {
      if (ok) doRemoveNode(st, id, title);
    });
  }

  function doRemoveNode(st, id, title) {
    st.nodes = (st.nodes || []).filter(function (x) { return x.id !== id; });
    st.connections = (st.connections || []).filter(function (c) { return c.from !== id && c.to !== id; });
    if (st.selId === id) st.selId = '';
    if (st.panelId === id) {
      st.panelId = '';
      var panel = document.getElementById('panel');
      if (panel) panel.hidden = true;
    }
    try { if (window.__ab && window.__ab.renderBridge) window.__ab.renderBridge(); } catch (e) { }
    try { if (window.__h3.renderWires) window.__h3.renderWires(); } catch (e) { }
    try { if (window.__h3.scheduleSave) window.__h3.scheduleSave(); } catch (e) { }
    toast('已删除「' + title + '」');
  }

  function download(url, fname) {
    if (window.TingyinSave) { window.TingyinSave.url(url, fname); return; }
    fetch(url).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.blob();
    }).then(function (blob) {
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 800);
      toast('已开始下载 ' + fname);
    }).catch(function () {
      /* fetch 失败（跨域/离线）退回直接开链接 */
      var a = document.createElement('a');
      a.href = url; a.download = fname; a.target = '_blank';
      document.body.appendChild(a); a.click(); a.remove();
      toast('已用浏览器下载', true);
    });
  }

  /* quiet=true 时成功不弹 toast（合并进「复制」后由 copyNode 统一报一条）；失败仍要报。 */
  function copyImage(url, quiet) {
    if (!navigator.clipboard || !window.ClipboardItem) {
      toast('浏览器不支持写图片剪贴板', true); return;
    }
    fetch(url).then(function (r) { if (!r.ok) throw new Error(r.status); return r.blob(); })
      .then(function (blob) {
        /* 剪贴板只认 image/png：jpg/webp 先转画布再导出 */
        var write = blob.type === 'image/png'
          ? Promise.resolve(blob)
          : new Promise(function (res, rej) {
            var im = new Image();
            im.onload = function () {
              var cv = document.createElement('canvas');
              cv.width = im.naturalWidth; cv.height = im.naturalHeight;
              cv.getContext('2d').drawImage(im, 0, 0);
              cv.toBlob(function (b) { b ? res(b) : rej(new Error('toBlob')); }, 'image/png');
            };
            im.onerror = function () { rej(new Error('decode')); };
            im.src = URL.createObjectURL(blob);
          });
        return write.then(function (png) {
          return navigator.clipboard.write([new ClipboardItem({ 'image/png': png })]);
        });
      })
      .then(function () { if (!quiet) toast('图片已复制到剪贴板'); })
      .catch(function () { toast('复制图片失败（可改用下载）', true); });
  }

  function copyText(text, okMsg) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast(okMsg); }, function () { toast('复制失败', true); });
    } else toast('浏览器不允许写剪贴板', true);
  }

  /* ------------------------------ 事件接线 ------------------------------ */
  function onCtx(e) {
    /* 菜单自身的右键不管（二级菜单也算自己人） */
    if (menu && !menu.hidden && menu.contains(e.target)) return;
    if (submenu && !submenu.hidden && submenu.contains(e.target)) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    var target = imgNodeOf(e);
    if (!target) return;   // 非图片节点：不干预，上游原菜单照常
    e.preventDefault();
    e.stopPropagation();
    close();
    open(e.clientX, e.clientY, target);
  }

  /* 视频节点仍走上游菜单；在冒泡末尾把依赖 VOSR2 的「放大」项摘掉，
     不修改基线 h3-canvas.js（R3），也不留下孤立分隔线。 */
  function pruneUpscale() {
    var ctx = document.querySelector('.h3-ctx:not([hidden])');
    if (!ctx) return;
    Array.prototype.forEach.call(ctx.querySelectorAll('.h3-ctx-item'), function (b) {
      if (!/放大/.test(b.textContent) || !/VOSR2/i.test(b.title || b.textContent)) return;
      var prev = b.previousElementSibling;
      if (prev && prev.classList.contains('h3-ctx-sep')) prev.remove();
      b.remove();
    });
  }

  /* 空画布没有目标，上游 boardContextMenu 仍塞「保存到我的资产」；节点菜单在没有
     最终媒体时也会留一个 disabled 的同名项。补丁层统一摘掉，有媒体的图片/节点保留。 */
  function pruneAssetSave(blank) {
    var ctx = document.querySelector('.h3-ctx:not([hidden])');
    if (!ctx) return;
    Array.prototype.forEach.call(ctx.querySelectorAll('.h3-ctx-item'), function (b) {
      if (b.textContent.trim() !== '保存到我的资产') return;
      if (!blank && !b.disabled) return;
      b.remove();
    });
  }

  /* 视频节点没有浮框了，截帧 / 插帧不能在右键缺席。
     2026-11-15（用户：「素材底下的工具完全没必要，右键已经有了吧」）：素材卡不再出
     dock，dock 的「工具」菜单（截帧工作室 / 首帧 / 尾帧）随之下线；上游视频卡的菜单
     里没有这些，所以在菜单弹出后补一组。
     2026-11-22（用户：「插帧的入口也太难找了，选中节点，鼠标右键也要支持工具」）：
     判定从「视频素材卡」放宽到「任何有最终视频的节点」—— 视频生成节点也有 dock
     浮框，但 dock 的「工具」按钮在卡片底部、镜头拉远时还会被隐藏，插帧只有那一个
     入口等于没有。判定口径改用成片 URL 的扩展名（__mt.finalUrl = 资产桥 nodeFinalUrl），
     素材卡 / 生成节点 / 插帧产物一视同仁。
     按钮自己挂 click（不占上游的 data-ctx-i，它的索引读取不会错位）。 */
  function videoNodeOf(node) {
    var id = node && node.getAttribute && node.getAttribute('data-id');
    if (!id) return null;
    var h = window.__h3, mt = window.__mt;
    var s = h && h.state;
    var n = h && typeof h.nodeById === 'function' ? h.nodeById(id) : null;
    if (!n && s) n = (s.nodes || []).filter(function (x) { return x && x.id === id; })[0];
    if (!n || !mt) return null;
    var url = '';
    try { url = mt.finalUrl(n) || ''; } catch (e) { url = ''; }
    if (!/\.(mp4|webm|mov|m4v)$/i.test(String(url).split('?')[0])) return null;
    return { id: id, node: n };
  }

  function appendVideoTools(node) {
    var ctx = document.querySelector('.h3-ctx:not([hidden])');
    if (!ctx || ctx.querySelector('[data-nd-vtool]')) return;
    var hit = videoNodeOf(node);
    if (!hit) return;
    var mt = window.__mt;
    var id = hit.id;
    /* 上游菜单是复用同一个 DOM（innerHTML 整体重写），我们每次插入的都是新按钮，
       容器上的接线只需要一次；_ndItems 只放我们自己的字符串 key，不碰它的数组。 */
    wireMenu(ctx);
    subHost = ctx;
    openedAt = Date.now();
    /* 上游每次右键都整体重写 innerHTML，我们的按钮也随之作废；这里同时把上一次
       的 _ndItems 丢掉 —— 留着的话「滑动对比」的闭包还绑着上一个节点。 */
    ctx._ndItems = {};

    var items = [
      { label: '截帧工作室…', tip: '时间轴选帧、逐帧步进，可连续截多张', run: function () { mt.frame(id); } },
      { label: '截取首帧', tip: '后端 ffmpeg 抽第一帧（新节点 + 连线）', run: function () { mt.quickFrame(id, 'first'); } },
      { label: '截取尾帧', tip: '尾帧往回收几帧，避开末帧不可解码', run: function () { mt.quickFrame(id, 'last'); } }
    ];
    /* 插帧：RIFE 出帧率翻倍 / 三倍，音轨原样保留，产物落新节点、原片一个字节不动。
       与 dock「工具」菜单同一个 __mt.interpolate，不另写一份提交/轮询逻辑。 */
    items.push({
      label: '插帧 ×2（帧率翻倍）',
      tip: 'RIFE 插帧，音轨原样保留；生成一个新节点，原片不动',
      run: function () { mt.interpolate(id, 2); }
    });
    items.push({
      label: '插帧 ×3',
      tip: '帧率变成原来的 3 倍（源 24fps → 72fps）',
      run: function () { mt.interpolate(id, 3); }
    });

    var danger = ctx.querySelector('.h3-ctx-item.danger');
    var anchor = danger
      ? (danger.previousElementSibling && danger.previousElementSibling.classList.contains('h3-ctx-sep')
        ? danger.previousElementSibling : danger)
      : null;
    var put = function (el) { if (anchor) ctx.insertBefore(el, anchor); else ctx.appendChild(el); };

    var sep = document.createElement('div');
    sep.className = 'h3-ctx-sep';
    sep.setAttribute('data-nd-vtool', '1');
    put(sep);
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'h3-ctx-item';
      b.setAttribute('data-nd-vtool', '1');
      b.title = it.tip || it.label;
      b.innerHTML = '<span>' + esc(it.label) + '</span>';
      b.addEventListener('click', function () { ctx.hidden = true; hideSub(); it.run(); });
      put(b);
    });

    /* 滑动对比：只在「恰好选中两段视频、且右键的是其中一段」时追加 ——
       和图片侧同一条 judging（选中两个时对比已经自动弹出来，这条是关掉后
       再叫回来的入口），没有二级。 */
    var cmp = compareItem(node, 'video');
    if (cmp) {
      var pb = document.createElement('button');
      pb.type = 'button';
      pb.className = 'h3-ctx-item';
      pb.setAttribute('data-nd-vtool', '1');
      pb.title = cmp.title || cmp.label;
      pb.innerHTML = '<span>' + esc(cmp.label) + '</span>';
      pb.addEventListener('click', function () {
        ctx.hidden = true;
        hideSub();
        if (cmp.onClick) cmp.onClick();
      });
      put(pb);
    }
  }

  function onCtxAfter(e) {
    if (!e.target || !e.target.closest) return;
    var node = e.target.closest('.h3-node');
    var board = !node && e.target.closest('#board');
    if (!node && !board) return;
    setTimeout(function () {
      if (node) {
        pruneUpscale();
        /* 视频节点（素材卡 / 生成节点 / 插帧产物）统一补工具组；
           不是视频就什么都不做，上游菜单保持原样 */
        appendVideoTools(node);
      }
      pruneAssetSave(!!board);
    }, 0);
  }

  /* 点外部/滚轮/Esc 关菜单。上游那份 .h3-ctx 自己会关（它的 closeContextMenu 绑在
     document mousedown 上），我们只负责把二级面板一并收掉，别让它孤零零留在屏幕上。 */
  function onDocDown(e) {
    if (!anyOpen()) return;
    if (Date.now() - openedAt < 120) return;   // 刚弹出的事件不关（上游同款防误关）
    var host = subHost || menu;
    if (host && host.contains && host.contains(e.target)) return;
    if (menu && menu.contains(e.target)) return;
    if (submenu && submenu.contains(e.target)) return;
    close();
  }
  function onKey(e) {
    if (!anyOpen()) return;
    if (e.key === 'Escape') { close(); e.stopPropagation(); }
  }

  function boot() {
    if (window.__nicx) return;
    document.addEventListener('contextmenu', onCtx, true);
    document.addEventListener('contextmenu', onCtxAfter, false);
    document.addEventListener('mousedown', onDocDown, true);
    document.addEventListener('wheel', onDocDown, true);
    document.addEventListener('keydown', onKey, true);
    window.__nicx = {
      version: VERSION,
      imgNodeOf: imgNodeOf,
      open: open,
      close: close,
      removeNode: removeNode,
      pruneUpscale: pruneUpscale,
      pruneAssetSave: pruneAssetSave,
      toast: toast,
      openSub: openSub,
      menu: function () { return menu; },
      submenu: function () { return submenu; }
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
