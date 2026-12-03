# CHANGES · 织影改造记录

本文件记录本分发版相对上游项目所做的修改，随分发物一起提供。
按 Apache License 2.0 第 4(b) 条要求标注改动过的文件。

## 来源与归属

- 上游项目：**听音 Canvas**（getway/tingyin-canvas）
- 上游版权所有：© 2026 沈听音（tingyin-canvas contributors）
- 本分发版：**织影 · VidWeave**（仓库 zeroone-weave）
- 本分发版作者：零一（署名；不作为产品名的一部分）
- 许可：核心 Apache License 2.0；`examples/` 下 MIT。完整条款见 `LICENSE`、`examples/LICENSE`、`LICENSING.md`。
- 本分发版与上游维护者无隶属、代理或背书关系。

## 改动摘要

品牌改名与文案中文化：将用户可见的产品名由「听音」改为「织影 / VidWeave」
（初版曾定名「零一织影 / ZeroOneWeave」，同日按「产品名与作者署名分离」的约定改为现名），
英文技术标识由 `tingyin` / `TingyinCanvas` 改为 `zeroone-weave` / `VidWeave`。
未改动任何功能逻辑、数据格式、URL 契约或生成链路。

## 品牌定位调整（2026-12-03）
- 产品名改为「织影 · VidWeave」；旧名「零一织影 / ZeroOneWeave」不再出现在产品位。
- 「零一」只作为本分发版作者署名出现：README 的 byline、`CHANGES.md` 的「本分发版作者」、
  「关于」栏的「分发版作者」行；不进入产品名、logo 旁文字或页面标题。
- 保持不变：仓库地址 `zeroone-weave`、MCP 配置 key、导出格式标识、`sourceType='libtv'`、
  `generator.app`、默认目录名，以及上游 `storyboard-canvas-lite contributors` 版权署名。

## 改动文件清单

### 前端（用户可见品牌位）
`static/` 下 17 个 HTML 页面的 `.brand-name` / `.h3-side-name` 品牌文字、`h3-logo` 的 title/aria-label、
`home.html` 与 `settings.html` 的 `<title>`。

### 前端（归属标注）
`static/js/settings-modal.js` — 「关于」栏新增一行来源标注。

### 后端（品牌文案）
`app/__init__.py`、`app/config.py`、`app/main.py`、`app/depcheck.py`、`app/dependency_check.py`、
`app/distribution.py`、`app/mcp_server.py`、`app/model_fetch.py`、`app/prompt_skills.py`、
`app/routes_canvas_tools.py`、`app/routes_prompt_ai.py`、`app/app_package.py`
（均为 docstring / 启动横幅 / OpenAPI 标题 / 登录页标题 / 提示词人设 / 应用包说明文案）。

### 文档与元数据
`README.md`（按新品牌重写开头）、`llms.txt`、`PRIVACY.md`、`docs/CANVAS.md`、
`docs/node-dev/INDEX.md`、`AGENTS.md`（§2 产品名规约）、
`connectors/workbuddy/` 下的 `connector-meta.json`、`README.md`、`icon.svg`、`mcp.json`
和 `connectors/workbuddy/skills/canvas/SKILL.md`。

### 合规检查脚本
`scripts/open_source_check.py` — 根目录白名单增加 `CHANGES.md`（Apache 2.0 要求改动标注随分发物提供，
不应被判为临时文件）。`.gitignore` — 补 `/docs/share/`、`/docs/history/` 私有目录规则。

### 新增文件
`CHANGES.md`（本文件）。

## 品牌图形换新（2026-12-03）
- `scripts/brand_icon_sync.py` — `BRAND_SVG` 从「五根波形柱」改为「织影框」：圆角影像框 +
  经纬交叉斜线 + 中心镜头点，贴合「织影 / VidWeave」的影像编织意象。
  `draw_icon()` 按同一 24 网格几何重画 `static/images/logo.png`（256×256）。
- 跑 `python scripts/brand_icon_sync.py --icon` 同步 17 个 HTML 页面品牌位与 favicon；
  `--check` 校验 17 页一致。
- `AGENTS.md` §2 命名规约同步更新图形规格与否决清单。
- 验证：`PageTests.test_brand_icon_is_uniform_across_pages` 通过；release 门禁 P0/P1=0；
  21px 深浅底预览可读。

## 明确未改动的部分（数据兼容与法务归属，禁止在后续改动中触碰）

- 导出格式标识：`storyboard-canvas`、`storyboard-package`、`storyboard-channel-plugin`
- `sourceType='libtv'`、`node.libtv`、`__libtv` 协议字段
- 导出元数据 `generator.app`（保留上游值）
- 导出 zip 文件名前缀、`SIMPLE_HOME` 默认目录名与 `.env` 路径注释
- URL 契约：`/assets/<input|output>/<rel>`、`/api/view?filename=&type=&subfolder=`
- 桌面壳 identifier `com.tingyin.canvas`、`TingyinCanvasData` 目录名（数据目录兼容）
- `LICENSE`、`NOTICE`、`examples/LICENSE` 及其中的版权署名（法务归属）
- `app/domains.py` 等处「听音」作为动词（听声音）的用法
- `AGENTS.md` 历史日志与 `tests/功能测试报告.md` 里的旧名（归档记录）
