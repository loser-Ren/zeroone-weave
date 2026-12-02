# 内部结构

实现细节：目录结构、注册表、画布节点标准、资源模型、导入导出。改代码前请同时读 `AGENTS.md`（合约与红线）。

---

## 目录结构

```
app/
  main.py           应用装配、页面、剪贴板、501 占位、状态
  routes_canvas.py  画布 CRUD / 版本 / 导入导出 / 全量 zip / 节点追加
  routes_node_pack.py 节点类型包：上传 / 列表 / 卸载（只写 data/canvas-node-types/）
  routes_media.py   /assets 与 /api/view、缩略图、尺寸、上传
  routes_imports.py 导入任务（提交 / 进度 / 记录）
  routes_assets.py  资产库：列表 / 分面 / 详情 / 编辑 / 回收站 / 手动入库钩子
  routes_gen.py     生成：/api/gen/*、旧契约 /api/canvas-comfy-tasks、工作流、快照
  gen_api.py        提交编排（窄接口 + 旧格式 → 同一张任务表）
  gen_catalog.py    provider / 模型 / 参数声明（内置 + data/*.json 覆盖 + 模型接入选录）
  comfy.py          本地 ComfyUI 客户端：上传、提交、轮询、取产物（地址由渠道注册表解析）
  plugin_spec.py    渠道插件包规范：manifest Fail-loud 校验 + zip 安全检查与流式解包
  channel_plugins.py 渠道插件注册表：插件级设置 / 状态机 / 默认执行端解析
  channel_protocols.py 协议桥接：把启用的 REST 插件模型同步进通用适配器
  routes_plugins.py 渠道插件路由：导入 zip / 设置 / 检查连接 / 启停 / 卸载 / 配置备份
  tasks.py          任务表：提交、轮询历史、落盘、取消（tasks_remote / task_outputs 配合）
  progress_hub.py   WS 采样进度合成：步骤计划 + 百分比；二进制预览帧按事件流认领 prompt
  preview_frames.py 生成过程预览帧：魔数切图 / 节流落盘 / 取回（供 /api/gen/preview）
  video_interpolate.py 视频插帧（RIFE）：探源帧率 + 上传 + 三段固定图，走任务通道
  snapshots.py      跑片快照：请求 + 最终 workflow + 指纹 + 可重跑
  workflows.py      模板读取（占位符替换在这里发生）
  workflow_*.py     三层 spec（locked/standard/custom）、变量、槽位、契约反推
  workflow_exchange.py  ComfyUI ⇄ 画布互通：导出来源 / 可绑定目标清单 / 双读法分析 / 导出 API JSON / 带乐观锁绑定画布节点
  workflow_registry.py  内置工作流能力矩阵：11 个能力槽位 / 切默认 / 自定义 / 恢复内置 / 配置导入导出
  apps.py           AI 应用库聚合：导入模型 + 外部 API 模型按分类分组、来源/积分、转内置状态
  external_api.py   通用外部 REST 模型适配器：provider/模型注册、请求/响应映射、提交/轮询/下载、消耗回显
  tasks_external.py 外部模型任务执行器（复用任务表，与云端通道同构）
  export_params.py  导出侧规范化可选参数：清单 + 分辨率下拉 + 写进节点 + .params.json 参数卡
  param_studio.py   参数面板设计器：全量变量清单 / 三态（开放·固定·不暴露）/ 节点图 / 简化面板
  canvas_store.py   画布 JSON 读写、原子写、备份、回收站、命名版本、导入导出
  media.py          /assets 与 /api/view 解析、缩略图（webp）、尺寸
  transfer.py       全量 / 项目级 zip 导出导入（素材流式落盘，兼容完整版包）
  imports.py        导入任务：服务端执行 + 进度持久化 + 记录
  clipboard_store.py 节点剪贴板的服务端副本（跨窗口复制粘贴）
  assets.py         资产库门面：capture（手动入库）/ 编辑 / 软删 / 回收站
  asset_db.py       资产索引库（SQLite，schema v1）
  asset_query.py    列表筛选、分面、详情、画布引用（现扫画布 JSON）
  asset_taxonomy.py 分类常量 + 层级标签（`/` 分隔）+ 弱推断
  config.py / sysenv.py / procutil.py / diag.py
static/
  h3.html + js/h3-canvas.js + css/h3-canvas.css   画布基线（与 storyboard-canvas 同一份）
  canvas-*.css / canvas-*.js + gg-inline-workflow / h3-anchor-source / task-cancel
                                                  画布补丁层（整套，见 AGENTS.md 第 4 节）
  js/edition-simple.js                            顶栏版本徽标 + 侧栏资产入口兜底
  home.html + js/home.js + css/home.css            主页（总览）：融合画壁 + 继续创作 + 画布 × 灵感 + 来源
  canvas-list.html + js/canvas-list.js + css/canvas-list.css   画布管理页
  asset-manager.html + js/asset-manager.js + css/asset-manager.css   资产管理页
  workflow-exchange.html + js/workflow-exchange.js + css/workflow-exchange.css
                                                  模型接入与互通（唯一入口）：导入 / 导出 × 引导 / 专家；
                                                  左侧改参数 / 右侧常驻工作流预览，点参数 ↔ 点节点双向定位
  js/workflow-graph-view.js + css/workflow-graph-view.css
                                                  节点图视图：滚轮缩放 / 拖拽平移 / 框选局部放大 /
                                                  大图浮层 / 小地图定位（独立组件，只挂导入页）
  js/workflow-models.js                           页尾「已接入的模型」：上线到画布 / 参数 / 试跑 /
                                                  导出到 ComfyUI / 编辑门面 / 移除（老 /workflow-hub 302 到这里）
  param-panel.html + js/param-panel.js + css/param-panel.css
                                                  参数面板设计器（节点图 + 三态 + 面板预览）；
                                                  节点图滚轮缩放 / 拖拽平移 / 适应，搜索 Enter 定位，
                                                  图上字段 ⇄ 右栏字段双向跳转，自定义参数带 C 标记
  js/canvas-workflow-io.js                        画布「更多」菜单的互通入口（补丁层）
  js/canvas-model-menu.js                         画布节点接「已接入的模型」：视频/图片/语音
                                                  三类节点选模型 + 模型开放参数表单 + 请求改写
  apps.html + js/apps.js + css/apps.css            模型统一管控台：内置/云端/已接入/外部 API 全部模型，
                                                  封面/说明/参数数 + 设默认 / 隐藏 / 转内置 / 配置导出导入
                                                  （内置工作流的旧配置页已退役，能力并入这里）
  js/app-nav.js + css/app-nav.css                  统一侧栏导航：一份配置按工作台/创作/资产/配置
                                                  四组生成、按路径自动高亮，7 个自建页共用
  js/canvas-app-nav.js                            画布页 h3 侧栏四组重排（独立追加组件，不改基线）
  js/settings-modal.js + css/settings.css          设置浮层：左栏六分类分三段（应用 / 接入与扩展 / 其它），
                                                  任意页面顶栏按钮、侧栏「设置」、Ctrl+, 三条入口；
                                                  接入分类用 iframe 载原页面（?embed=1），不另写一套表单；
                                                  尺寸随窗口自适应，小屏铺满，右栏自滚 + 到底渐隐
  settings.html                                    设置落地壳：书签 / 深链 / 刷新落到这里并自动开浮层
  css/shell.css                                   自建页共享深色外壳
workflows/
  canvas/      随仓库分发的工作流模板 + 同名 .config.json（只写模型占位符；现存 14 条：
               11 条 H3 视频 / 1 条 VREV 竖屏 / 1 条 MOSS 文生图 / 1 条 LongCat 语音克隆）
  _spec/builtin_apps.json  内置模板清单（id 带 builtin/ 前缀；门面/参数/落点三层，见 AGENTS 26（原 4.4））
  _spec/       标准变量表与自定义参数目录
examples/node-types/markdown.json   可直接装的纯展示节点示例（Markdown 笔记卡）
scripts/open_source_check.py   开源发布检查（AGENTS.md 第 2 节规则的实现）
scripts/hardcode_audit.py      硬编码审计门禁（工具清单/节点号/模板名不许写回代码，基线只减不增）
scripts/check_model_map.py     模型映射体检（.env 里的文件名 ComfyUI 认不认，按「有没有工具在用」分级）
tests/test_core.py    382 项冒烟测试（unittest，走 TestClient，需要 httpx；含插件 v2 包规范 / 沙箱宿主页 / 桥权限与命名空间 / 生成任务代理 / AI 应用出入参契约与归属上下架 / 参数 schema 与界面控件 / release 档包内脚本扫描 / 示例包可导入）
tests/test_e2e.py     187 项端到端测试（真实服务 + 假 ComfyUI + 官方 MCP SDK；含插件应用生命周期 / 配置台四标签与侧栏徽标回归、插件 v2 导入与桥接闭环、生成任务代理与动态侧栏闭环、产物分类、分辨率下拉、画布同参数对照、工作流互通闭环、导出规范化可选参数、重复参数导入、双输出成片排序、种子预填、参数面板设计器与固定值写回、节点图缩放与字段双向定位、滚动可见性与底部渐隐提示、分辨率 1K/2K/4K 分组、画布三类节点接模型与参数改写回归、高级面板与助手栏层级/避让回归、AI 助手后端生命周期与 SSE 契约、合并后导入预览与参数映射落盘、导入分析页全宽双栏与参数⇄节点双向联动、单画布「画布 JSON + 资源」包导出回导、内置工作流能力矩阵与生图/生视频绑定闭环、画布节点分组（组框/组头与框内空白整组拖动/整组执行/解组）、左侧节点列表搜索、节点空态文案与模型映射守卫、内置模板清单三层自洽与 compose 落点、换内置模板不丢参数条、参数条按模板能力面出与模板自定义参数可编辑可提交、图片节点参数条与参数区同一份能力面）
tests/ui_shot.py      界面验收入口（兼容壳）：实现在下面的 skill 里，实现只保留一份
.codebuddy/skills/ui-visual-verify/
                      UI 验收规范：截图 + 布局体检（压扁/越界/硬裁/重叠）+ CDP 接管 +
                      SVG 专项探针 + 坑位手册 + 提交前清单（见 SKILL.md）
```

## 注册表：能力槽位 / 默认 / 隐藏（后端）

内置工作流不再有独立配置页（早期的能力矩阵 UI 已退役），
**默认绑定、隐藏、转内置、配置管理全部在应用库 `/apps` 完成**；`/settings` 是设置浮层的
落地页，与这套绑定无关。后端 `app/workflow_registry.py`
仍在，按 **11 个能力槽位** 记录 `data/workflow_registry.json` 里的 `defaults` / `custom` /
`hidden` / `promoted`：

- **设为默认**：应用库卡片 → `POST /api/workflow-registry/default`，只改注册表，
  立即改变画布生图 / 生视频实际调用的模型（`gen_catalog.default_model(kind)` 优先读注册表），
  不动 `workflows/` 文件与已存画布。
- **隐藏 / 恢复显示**：`POST /api/workflow-registry/hide`（`hidden: true|false`）把内置/云端
  模型从目录列表里摘掉。`gen_catalog.models()` 过滤 hidden，但 `model(id)` 走
  `include_hidden=True` 仍能解析——老画布的 `customModel` 绑定与任务提交不受影响。
- **转内置**：用户导入的工作流 promote 后带 `promoted:true`（提示词面板按它自己的
  参数契约动态重绘）；只写标记，不复制 / 不改工作流文件。
- **配置管理**：导出 / 导入（合并）/ 全部清空（先自动备份到 `data/`）；升级只补新增内置项，
  不覆盖自定义项与用户选中的默认。`features` 带 `workflow-registry` / `workflow-promote`。

接口：`GET /api/workflow-registry`、`POST /default | /items | /reset | /import | /hide |
/promote | /demote | /clear-all`、`DELETE /items`、`GET /export`。

## 画布封面：拖动选显示区域

卡片封面是 16:9 + `object-fit:cover`，一张竖图默认只露中间一条。卡片上的「封面」按钮
打开的「换封面」弹窗里，预览框本身就是卡片同款 16:9 取景框：选好图后**按住拖动**即可
选择卡片上显示哪一块；「查看整图」临时切成完整预览（不改取景值），「重置居中」回到
50% 50%。只有真的被裁掉的那一方向能拖，没溢出时不会误动。

取景位置存在画布的 `cover_position`，格式是 CSS `object-position` 的 `x% y%`，
跟 `cover` 一起由 `POST /api/canvases/{id}/meta` 保存，列表接口会带出来。存百分比而不是
像素，换卡片宽度或设备都还落在同一块画面；旧画布没有这个字段就保持居中，行为不变。
「恢复自动封面」会连位置一起清掉，避免自动封面套着上一次手动选的区域。

## 单画布 / 项目级导入导出

单画布导出不需要选中项目；项目级操作先在画布管理页左侧选中项目。

- **导出这台画布（画布 + 资源）**：画布管理页右上角「导出 ▾ → 单画布 + 素材」，
  从列表里挑一台；卡片**封面右下角的「导出」按钮**（鼠标移到卡片上才显示）也走同一接口。
  `GET /api/export/all?kind=h3&canvas_ids=<画布 id>`（多个 id 用逗号分隔）。
  zip = 该画布**整份 JSON**（nodes / connections / params / logs / settings 等全部关系）
  \+ 递归扫出的全部 `/assets/`、`/api/view` 引用素材（含 logs 里的成片、本机绝对地址），
  `manifest.json` 写 `scope:"canvas"` 与画布 id / 标题。
  **不含**历史版本、快照、自动备份、生成任务记录。
  导入直接用「导入 → 全量导入包」上传这个 zip，会生成一台新画布、素材按原路径落盘所以 URL 不变。
- **导出本项目**（顶栏「导出」主按钮，或菜单里的「当前项目 + 素材」；先在左侧选中项目）：
  `GET /api/export/all?kind=h3&project=<项目名>`，
  zip 里只含该项目全部画布 JSON + 画布引用到的素材，`manifest.json` 写 `scope:"project"` 与项目名。
- **导入到**（导入菜单）：三种归属，对「画布 JSON」多选和 zip 包都生效：
  - `keep` 保持文件 / 包内分组（默认；项目包换机自动恢复项目名）
  - `target` 强制挂到左侧当前选中的项目
  - `clear` 全部不分组

`project_mode` 与 `project` 同时支持异步任务 `/api/imports` 和同步 `/api/import/package`；
任务记录里多出 `project` / `project_mode` / `source_project`，导入记录面板也显示目标项目与包内项目。

**跨仓库交接**：本版导出写 `format:"storyboard-package"`，导入同时接受完整版
完整版的 `libtvs-package`（两者结构一致，仅标识不同）。两种包都能恢复画布分组，
素材按原 URL 路径流式落盘，同路径同大小会跳过，重复导入不产生多份。
`/api/status` 的 `features` 带 `project-transfer` 表示后端已支持；旧进程时前端会停用
项目级操作，避免「导出本项目」被旧接口悄悄当成全量导出。

不带 `project` 时，原「全量导出 / 全量导入」行为不变（`scope:"all"`）。

## 画布节点标准：扩展自己的节点

节点类型是**数据**，不是代码。一套描述同时给前端渲染、后端校验、导入导出和插件复用，
所以「加一种节点」不需要改后端逻辑。

内置 5 种（`workflows/_spec/node_types.json`）：`image` / `minimax`（视频）/ `voice` /
`prompt` / `output`。要加自己的，三条路，按「离你最近」选：

| 想做的事 | 怎么做 |
| --- | --- |
| 本机试作 / 私有节点 | 画布双击空白 →「添加节点 → **上传节点类型…**」选一个 JSON；或直接丢进 `<SIMPLE_HOME>/data/canvas-node-types/`，刷新即生效 |
| 换台机器 / 发给同事 | 「添加节点 → **导出我的节点类型…**」打成一个 json，对方「上传节点类型…」选这份包，一次装回 |
| 插件自带节点 | 插件 `manifest.json` 加 `nodes` 段，id 必须以 `<appid>.` 开头，停用即消失 |
| 只让别人的机器看懂我的画布 | 什么都不用做：导出自动内嵌类型描述 |

```jsonc
// data/canvas-node-types/acme.json
{ "types": [ { "id": "acme.storyboard", "label": "场记板", "kind": "gen",
               "card": "generic", "ports": { "in": ["text"], "out": ["any"] },
               "fields": [ { "key": "note", "type": "textarea", "label": "备注" } ] } ] }
```

规则只有三条：扩展 id **必须带点**（内置 id 是保留字，覆盖不了）；导入画布自带的类型
**只在内存生效**，不落盘、不执行；认不出的节点**不丢数据**——能开、能存、能导出，
只是暂时不能生成，卡片上会挂「外部」角标。

```bash
# 自查一条描述是否合规
curl -s http://127.0.0.1:3200/api/canvas/node-types/validate \
  -H 'Content-Type: application/json' \
  -d '{"id":"acme.storyboard","label":"场记板","namespace":"acme"}'
```

### 笔记 / 说明这类「不生成东西」的节点

不是所有节点都要出片。声明里不写 `runtime`，改用 `x-render` 定画法，卡片就只是个
能摆、能连、能跟着导出走的版面：

```jsonc
{ "id": "md.markdown", "label": "Markdown 笔记", "kind": "asset", "card": "generic",
  "ports": { "in": ["text","any"], "out": ["text"] }, "caps": [],
  "fields": [ { "key": "prompt", "type": "textarea" } ],
  "x-render": "markdown", "x-icon": "note", "x-size": [380, 260],
  "x-sample": "# 新节点\n\n双击卡片写正文。" }
```

装好后「添加节点」菜单底部多一组 **自定义**，点一下就在落点建出卡片；改字即时重画，
源文存在节点 `prompt` 字段里，跟着画布一起存。正文在选中节点后浮出来的那条坞里写；
声明里 `prompt` 之外的字段渲染在坞的正文框上方（`title` 那个键直接改卡片标题）。
`x-` 键共七个（`x-render` / `x-icon` / `x-size` / `x-sample` / `x-empty` / `x-menu` /
`x-nodekind`），完整表在规范第 2 节。可直接装的例子：`examples/node-types/markdown.json`。

### 这类节点跟着文件走吗

跟着走。三条导出通道（单画布 JSON、全量 zip 包、画布页「导出画布 JSON」）都会写一段
`nodeTypes`，只带**非内置**类型；导入侧的四条入口（后端导入接口、画布管理页多文件导入、
zip 导入、画布页「导入画布」）都会先把这段登记上，再落盘。所以把画布发给别人，
对方不用预先装类型也能看到笔记内容。

要留意的只有一件事：**导入时登记的类型只在那台机器的当前进程里有效**，重启即忘 ——
这是刻意的（导入别人的画布不该顺带往你机器上装东西）。想长期用，仍然要
「上传节点类型…」把它装到 `data/canvas-node-types/`。两边差别只有落不落盘。
装错了想撤掉：菜单里 hover 那条节点类型，右侧出现 × ，点了确认即卸载
（删的是磁盘上那个声明文件，已建的节点数据不丢，会退回「本机没有定义」）。

### 以后再想加一种节点，要改代码吗

自己定义的节点零改动：写一份 JSON 装上就出现在菜单里，卡片按 `x-render` 画，
导出导入自动带着类型走。要参数面板且能真的跑，也只要在声明里写 `runtime.driver`
（`comfyui` / `http` / `plugin`），界面和提交由补丁层接管。

真正要动代码的只有两处：**换一种卡片画法**（`canvas-ext-nodes.js` 里加一个
`x-render` 分支；没声明 `x-render` 的类型会画成图片空态，文案换成「类型名 · 双击写正文」），
以及**新增字段控件类型**（后端白名单与前端控件要成对加）。往仓库里加内置类型
只要在 `node_types.json` 补一条 —— 基线菜单没接的 id 会自动进「自定义」组。

完整契约（字段表、`x-` 键、端口、纯展示节点的渲染口径、兼容矩阵、插件声明、
装 / 列 / 卸 / 临时登记接口）见 `workflows/_spec/NODE_STANDARD.md`。

## 画布资源：每个节点都是一个资源

节点不只是画布上的方块，它是一份有类型、有输入、有产物、有来源的资源。
类定义「有哪些槽位」，子类声明「槽位从哪个字段读」，模式**由输入推导**：

| 资源类 | 产物 | 模式 |
| --- | --- | --- |
| `image` | 图片 | 素材（没绑模型）/ **图片编辑（连了参考图）** / 文生图 |
| `video` | 视频 | 文生视频 / 图生视频（1 个上游）/ 参考生视频（多参考）/ 对口型（接音频） |
| `audio` | 音频 | 文本转语音 / 音色克隆（接音频） |
| `text` | 文本 | 手写提示词，不触发生成 |
| `output` | — | 汇总上游产物，不生成 |
| `custom` | 由声明 | ComfyUI / 外部 API / 插件 |

「有参考图就是编辑」这条规则写在 `workflows/_spec/resource_model.json` 里，不在代码里。
模式**不落盘**：删掉一条连线、换个模型，它就该跟着变。连了还没出图的上游，模式显示
「图片编辑 · 等底图」并报一条 `refs_pending`，而不是悄悄退回文生图。

### Qwen2.1 Turbo 九步：一张工作流，五种玩法

参考「▶▷Qwen2.1-Turbo-9步-编辑&扩图&移除&重绘&生图（整合）」原工作流，
按模式拆成五条 API 工作流放在 `workflows/canvas/IMG-Qwen21Turbo-*.json`，
注册为 `builtin/qwen21-turbo-{t2i,edit,inpaint,remove,outpaint}`：

| 模式 | 上传什么 | 提示词写什么 |
| --- | --- | --- |
| 生图 `t2i` | 不用底图 | 画面描述；比例/百万像素可调 |
| 多图编辑 `edit` | 主图 + 可选图 2/3 | 用 `<image1>` `<image2>` 指代 |
| 局部重绘 `inpaint` | 带透明区的 PNG + 可选参考图 | 透明处改成什么 |
| 元素移除 `remove` | 带透明区的 PNG | 要抹掉什么、背景怎么补 |
| 扩图 `outpaint` | 带外扩灰底的 PNG | 新画幅补成什么样 |

**透明区 = 要改的区域**（alpha 语义），由 `LoadImageGoohai` 同时吐出底图和蒙版，
AI 应用页与画布节点走同一条 `/api/gen/tasks` 链路。应用页顶部有五个模式胶囊可一键切换；
画布侧这五个玩法在模型菜单里收成**一张系列卡**（标题「Qwen2.1 Turbo 九步」+「5 种玩法」），
展开后一行一个玩法，带底图的模式会照常提示「需底图」；正在使用的那一族默认摊开。
条目本身仍是五条，模型 id / 参数契约 / 参考槽各自成立，提交链路不变。

**多图编辑的引用顺序**：连进节点的图按先后编号 P1、P2、P3，提示词里拖进来的引用徽标
与提交时一一对应（`<image1>` = 画布上的 P1）。连几张就送几张，没连的槽不会拿模板自带
样图凑数；只连两张时第三个槽整条摘掉。画布统一写 `<Picture N>`，提交前按模型声明
（`prompt_ref_style`）改成 Qwen 的 `<imageN>`。

**画布上直接涂（蒙版工作室）**：图片节点右键 →「遮罩与蒙版」→ 局部重绘 / 元素移除 / 扩图画板。

**节点重命名 / 分类**：任意节点右键 →「重命名 / 分类…」→ 改标题 + 标成人物 / 道具 / 场景 / 其他。
标题进卡片头，分类角标跟着换色，侧栏「分类总览」按它排版；图片节点也走这一条（此前菜单被接管漏掉了）。

- **选区就是 alpha**：涂过的地方导出为 `alpha=0`，直接喂给重绘/移除；画笔、橡皮、矩形、套索、
  羽化、反选、撤销都在弹窗里，`B/E/R/L` 切工具、`[ ]` 调笔刷、`Ctrl+Z` 撤销。
  也能「导入蒙版」——一张 PNG 有透明通道就按 alpha 算，没有就按亮色区域算。
- **选区也能单独存节点**（白=选区、黑=保留），给需要独立蒙版图的链路复用。
- **扩图画板**：四条边各自外补（百分比，左右按宽、上下按高，负值向内裁），
  对应契约参数 `c_pad_left/right/top/bottom`；点 `1:1` / `16:9` 之类档位会自动算对称边距，
  可以直接拖边改，也可以填数字。
- 产物都是**新节点**（`__mt.derive`，与裁剪/旋转/截帧同一套落点与连线），原图一个字节不动。

**自定义节点**（比如自己接一个 ComfyUI 节点）继承 `custom`，只声明两样：

```jsonc
{
  "id": "acme.style", "label": "风格迁移", "resource": "custom", "card": "image",
  "ports": { "in": ["image"], "out": ["image"] },
  "fields": [ { "key": "strength", "type": "number", "label": "强度", "min": 0, "max": 1 } ],
  "ui": { "sections": [ { "title": "输入", "fields": ["strength"] } ] },
  "runtime": {
    "driver": "comfyui",
    "workflow": "workflows/acme/style.json",
    "bind": { "params.strength": { "node": "12", "input": "strength" },
              "refs.images[0]": { "node": "10", "input": "image" } },
    "outputs": [ { "node": "9", "kind": "image", "slot": "versions" } ]
  }
}
```

`ui` 决定界面怎么分组（控件类型来自字段 `type`），`runtime` 决定怎么调（参数映射到
工作流节点输入，产物映射回槽位）。**不带任何可执行代码**——脚本要么在 ComfyUI 工作流里，
要么在插件宿主里；真要任意界面，用 `ui.frame = "plugin://<appid>/<page>"` 走 iframe。
`driver` 还支持 `http`（外部 API）与 `plugin`（插件处理函数）。

细节见 `workflows/_spec/RESOURCE_MODEL.md`（槽位表、模式规则、冲突分级、工具绑定、三种驱动）。

**工具绑定**：节点上存的工具标识可以是目录 id、别名短名（`krea2`）或工作流文件名，
资源层三种都能解析；工具能力（t2i / edit / i2v / lipsync…）优先读声明，其次从
`inputs` 与 `endpoint` 推。绑错工具（连了参考图却挂文生图模型）会报
`tool_mode_unsupported`，画布角标直接变红。
可直接跑的示例是 `examples/custom-node.json`：复制到 `<SIMPLE_HOME>/data/canvas-node-types/`
就出现在类型目录里，画布上连一张图就显示「风格迁移」，不连就是「纯文生」。
