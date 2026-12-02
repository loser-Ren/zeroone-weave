# 接口一览

所有接口都是本机 `127.0.0.1:3200` 上的 HTTP JSON。访问鉴权默认关闭；在「设置 → 常规 → 访问鉴权」里打开后，除 `/api/mcp`（用自己的 Bearer 令牌）外，所有请求都要带 HTTP Basic 凭据。在线文档：启动后打开 `/docs`（OpenAPI）。

---

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/status` | 版本、端口、画布数、数据目录、降级记录 |
| GET | `/api/edition` | `{edition:"simple", generation:bool, version, author}`；前端据此显示生成入口 |
| GET/POST | `/api/canvases` | 列表 / 新建 |
| GET/PUT | `/api/canvases/{id}` | 读 / 整体保存（带 `base_updated_at`，落后返回 409） |
| GET/POST | `/api/canvases/{id}/meta` | 元信息；改名、置顶、项目分组 |
| POST | `/api/canvases/{id}/duplicate` | 复制画布 |
| DELETE / POST / DELETE | `/api/canvases/{id}` · `/restore` · `/purge` | 软删 / 恢复 / 彻底删除 |
| GET/POST | `/api/canvases/{id}/versions` | 命名版本列表 / 打一个版本 |
| POST | `/api/canvases/{id}/versions/{vid}/restore` | 恢复到某版（默认先留一版当前状态） |
| GET | `/api/canvases/{id}/export` | 单画布导出 JSON（`version:2`，`nodeTypes` 内嵌非内置节点类型） |
| POST | `/api/canvases/import` | 单/多画布导入；响应 `node_types.{accepted,rejected,unknown}` 是节点类型体检结果 |
| GET | `/api/canvas/node-types` | 节点类型目录（`?ids=a,b` 只取这些，`missing` 报缺口） |
| GET | `/api/canvas/node-types/{type_id}` | 单个类型描述；未定义时回 `external` 占位而不是 404 |
| POST | `/api/canvas/node-types/validate` | 第三方自查节点类型描述，通过则回归一化结果 |
| GET | `/api/canvas/node-type-pack` | 本机扩展目录装了什么（文件 → 类型 + `problems`） |
| POST | `/api/canvas/node-type-pack/install` | 装一份类型声明（写 `data/canvas-node-types/<id>.json`，内置 id 拒） |
| POST | `/api/canvas/node-type-pack/register` | 只登记到内存（导入文件自带类型时用；重启即忘，不落盘） |
| DELETE | `/api/canvas/node-type-pack/{type_id}` | 卸载：删对应扩展文件（内置 id 无文件可删，400） |
| GET | `/api/canvas/resources` | 资源类目录（继承已展开，含槽位、模式规则与工具绑定） |
| GET | `/api/canvas/resources/ui` | 面板档位：画幅/清晰度/长边/张数/时长上下限/参考槽上限/seed 上限/默认工具/分类/布局预设/接续模板落点 |
| GET | `/api/canvas/resources/{class}` | 单个资源类；未知类给 404 + 可用列表 |
| POST | `/api/canvas/resources/resolve` | 算一张画布每个节点的模式、工具与冲突（`{canvas_id}` 或 `{nodes,connections}`） |
| POST | `/api/canvas/resources/tools` | 某节点可换的工具，按当前模式排序（`{node_id, canvas_id}` 或 `{class, mode}`） |
| POST | `/api/canvas/resources/compose` | 按工具声明组装调用请求体（`{class, tool, node, values, refs}` 或 `{class:"custom", type_id, node, refs}`） |
| POST | `/api/canvas/resources/validate` | 自定义节点自查 `{ui, runtime}` |
| GET | `/api/export/all?kind=h3&canvas_ids=&project=` | 导出 zip（完整画布 JSON + 引用到的素材）；带 `canvas_ids` 只导指定画布（不含历史记录），带 `project` 只导该项目 |
| POST | `/api/import/package` | 上传 zip 导入（同步），可带 `project` / `project_mode` |
| POST/GET | `/api/imports` · `/api/imports/{id}` | 导入任务（异步、带进度、刷新不丢），可带 `project` / `project_mode` |
| POST | `/api/upload` | 上传到 `assets/input`（**不自动入资产库**） |
| GET | `/assets/{input\|output}/{path}` · `/api/view` | 素材访问（支持 Range） |
| GET | `/api/media-preview?url=&w=` · `/api/media-size?url=` | 缩略图（webp）/ 图片尺寸 |
| GET/PUT | `/api/clipboard` | 节点剪贴板服务端副本 |
| GET | `/api/workflow-registry` | 内置工作流能力矩阵（分组 / 槽位 / 候选 / 默认 / 可用文件） |
| POST | `/api/workflow-registry/default` · `/items` · `/reset` · `/import` | 设默认 / 登记自定义 / 恢复内置 / 合并导入配置 |
| POST | `/api/workflow-registry/hide` · `/clear-all` | 隐藏或恢复显示模型（不删资产）/ 全部恢复出厂（先自动备份） |
| POST | `/api/workflow-registry/promote` · `/demote` | 把用户上传/登记的工作流设为内置（在内置清单体现、可设为默认、参数随模型动态变化）/ 取消内置 |
| DELETE | `/api/workflow-registry/items` | 移除自定义项（内置项只隐藏，可恢复） |
| GET | `/api/workflow-registry/export` | 导出整份注册表配置 JSON |
| GET | `/api/apps` | AI 应用库：导入模型 + 外部 API 模型按图片/视频/文本/音频/多模态分组，含来源/积分/转内置状态 |
| GET | `/api/apps/{id}/package` | 导出单个应用包 `.libapp`（门面 + 参数 + 工作流 + 契约 + 封面，zip） |
| POST | `/api/apps/package` | 导入应用包：`file`（`.libapp`）+ `overwrite`；同名应用已存在回 409，确认后带 `overwrite=1` 重试 |
| GET | `/api/apps/{id}/dependencies` | 依赖检查：权重与节点三态清单（`ready` / `elsewhere` / `missing`）、建议放置路径、大小、下载来源 |
| POST | `/api/apps/dependencies/relink` | 把「别处已有」的权重关联进账本（JSON body `file` / `role` / `path`），以后任何应用导入都直接跳过 |
| GET | `/api/apps/dependencies/manifest?app_id=` | 导出可复制的依赖清单文本（名称 + 路径 + 安装来源） |
| POST | `/api/apps/dependencies/download` | 建模型下载任务：`file` / `role` / `url` / `dir` / `sha256` / `on_conflict`（`skip`\|`overwrite`\|`backup`）；目标已存在回 **409** 且 `detail.code="exists"` 带现有文件大小 |
| GET | `/api/apps/dependencies/download/{id}` | 查下载进度（`state` / `received` / `total` / `percent` / `error`） |
| POST | `/api/apps/dependencies/download/{id}/cancel` | 取消下载（保留 `.part`，下次续传） |
| GET | `/api/gen/models` `?capability=&source_kind=&billing=&purpose=` | 统一模型目录（含分类 / 来源 / 计费 / 用途元数据，支持四者筛选） |
| GET | `/api/gen/models/presets` | 统一视频模型选择器：按用途分组 → 按来源分节，带默认 / 计费 / 推荐，画布与设置页共用一份 |
| GET/POST/DELETE | `/api/external-models` | 外部 REST API 模型：配置摘要（不回显 key）/ 登记 provider 或模型 / 移除 |
| POST | `/api/external-models/test` | 外部模型配置连通性探测（不产生成品） |
| GET | `/api/channel-plugins` · `/api/channels` | 渠道插件列表（含内置）/ 可用执行端与默认渠道 |
| POST | `/api/channel-plugins/install?confirm=0\|1&overwrite=0\|1` | 导入插件 ZIP：`0` 只校验回预览摘要，`1` 才落盘（未启用）；v2 可带 Form 字段 `data_dir` / `config_dir`，同名 appid 要 `overwrite=1` |
| GET/PUT | `/api/channel-plugins/{id}/settings` | 插件级设置 schema + 脱敏当前值 / 保存 |
| POST | `/api/channel-plugins/{id}/verify` · `/enable` · `/disable` · `/default` | 检查连接配置 / 启用 / 停用 / 设为默认执行端 |
| DELETE | `/api/channel-plugins/{id}?purge=1` | 卸载插件（默认软删进 `.trash`，`purge=1` 才真删） |
| GET/POST | `/api/channel-plugins/config` | 插件配置导出 / 导入（只含环境变量名，不含密钥值） |
| GET | `/plugin/{appid}/` | v2 插件宿主页：静态壳 + sandbox iframe，凭证由 bootstrap 单独签发 |
| GET | `/api/plugin-host/{appid}/bootstrap` | 签发短期会话凭证，返回入口页 / 权限 / 通道（不下发注册密钥） |
| GET | `/plugin/{appid}/assets/{rel}` | 包内 `ui/` 资源，流式回传并带 CSP；防路径穿越 |
| POST | `/api/plugin-bridge/{appid}/{method}` | 插件数据桥：服务端校验凭证 + 权限 + 命名空间；读写自己的配置 / 数据，显式引入工作流、提交与查询本插件的生成任务 |
| POST | `/api/channels/default` | 切换全局默认执行端（仅已启用的 comfyui 协议渠道） |
| POST | `/api/hooks/capture` | 手动入库：`{url\|path, name, prompt, tags, source}`，按 URL/sha1 去重 |
| GET | `/api/assets` `?kind=&q=&tag=&category=&prompt=&favorite=&trash=` | 资产列表（分页 / 排序） |
| GET | `/api/assets/facets` · `/api/assets/stats` | 左栏分面计数 / 存储概览 |
| GET/PATCH/DELETE | `/api/assets/{id}` | 详情（含画布引用）/ 改名分类标签 / 软删（`purge=1` 才删文件） |
| POST | `/api/assets/{id}/restore` · `/api/assets/batch` · `/api/assets/trash/empty` | 恢复 / 批量回收站·恢复·强删 / 清空回收站 |
| GET | `/api/gen/providers` · `/api/gen/models` | 生成目录：provider 配置状态 / 模型与参数声明；每条模型带 `output_kind`（image/video/audio）、`inputs.*.slots`（契约真实槽名，无契约时 `slot_mode=none`）、`params.prompt` 声明（决定应用页是否显示提示词框）与图片/视频模型的 `params.resolution` 下拉 + 展开能力 |
| POST | `/api/gen/tasks` | 统一提交：`{model_id, prompt, params, vars, refs}`；**主提示词走顶层 `prompt`**（画布/应用页/脚本共用）；无契约本地模板的 `seed`/`steps`/`width`/`height` 等语义参数由后端按工作流连线与节点类翻译成节点补丁；枚举值做同义归一（`16:9` ⇄ `16:9 (Widescreen)`），语义不同的值报错不猜 |
| POST | `/api/canvas-comfy-tasks` | 旧契约提交（画布 inline `workflow_json + params`），与上者同一张任务表；带 `snapshot.node_id` 时，画布若给该节点选了接入模型，前端会把它改写成 `/api/gen/tasks` |
| GET/POST/DELETE | `/api/gen/tasks/{id}` · `/cancel` | 轮询 / 取消 / 清理 |
| GET | `/api/task-center/tasks` `?q=&status=&source=&since=&until=&limit=&offset=` | 任务记录列表：本机 / 外部 / 云端同一张表；`status=active` 是「还在跑」的伪状态；返回当页 + 过滤后全集的汇总（条数 / 成功失败 / 执行时长 / 积分） |
| GET | `/api/task-center/tasks/{id}` | 任务详情：`io.in`（提示词 / 参数 / 变量 / 素材 / 最终 workflow）+ `io.out`（产物 / usage）+ `audit`（脱敏报文）+ `events`（状态流水） |
| POST | `/api/task-center/tasks/{id}/retry` | 按记录重跑：本地走快照（素材对齐 + 原 seed），外部 / 云端重发留存入参；产出一条新任务 |
| GET | `/api/workflows` · `/api/workflows/{name}` · `/api/workflows/{name}/spec` | 模板列表 / 内容 / 参数契约 |
| POST | `/api/workflow-exchange/import-simple` | **极简导入**：选类型 + 拖 json，自动反推契约并按类型收窄开放面；返回带 `dependencies`（权重/节点体检） |
| POST | `/api/gen/workflows/preview` · `/import` · `/import-file` | 经典导入：预览契约 / 提交 JSON / 传文件 |
| GET/POST | `/api/workflow-exchange/sources` · `/analyze` · `/params` · `/export` | 模型接入与互通：可导出来源 + **可绑定目标清单 `bind_targets`**（所有生成节点，含未绑模型的图片/视频/语音节点）/ 小白摘要+专家节点表 / **导出侧规范化可选参数清单（含分辨率下拉、可用性落点）** / 导出 ComfyUI API JSON（支持节点裁剪、参数固化、附带契约、参数卡、回导自检） |
| POST | `/api/workflow-exchange/apply-mapping` | 导入时的参数映射（勾选开放 / 中文名 / 默认值 / 类型）→ 合法契约，改动写进 `ui.labels` / `ui.defaults`，随 `/import` 落盘 |
| — | 导出的随附文件 | `<名称>.api.json` 是 ComfyUI 直接打开的工作流（参数已写进节点）；`<名称>.params.json` 记录本次选了什么、可选档位与节点落点；`<名称>.config.json` 带 `ui_params`，导回本画布可复原下拉 |
| POST | `/api/workflow-exchange/import` · `/validate-contract` · `/bind` | 专家导入（可自带契约、可带 `bind` 一步绑定；`bind.base_updated_at` 过画布乐观锁，绑定失败不回滚已落盘的导入）/ 契约预校验 / 把模型绑到画布节点（patch 式写入，返回新 `updated_at`，停用模型与类型不符明确拒绝） |
| POST | `/api/workflow-exchange/panel` · `/panel/save` | 参数面板设计器：全量变量清单 + 节点/连线 + 建议处置 + 配额 → 保存为契约（开放→standard/custom、固定→locked、不暴露→不写；有同名 `.config.json` 就原子写盘，内嵌图只回 `contract_json`） |
| GET/DELETE | `/api/gen/workflows/imported` · `/api/gen/models/{id}` | 已导入清单 / 撤下（`purge=1` 把文件挪进 `.trash`） |
| GET | `/api/comfy-status` · `/api/comfy-options` | 本地执行端探活 / 节点选项 |
| GET/POST | `/api/snapshots` · `/api/snapshots/{id}/rerun` | 跑片快照列表 / 按当时字节原样重跑 |
| GET | `/api/snapshots/{id}/workflow` · `/verify` | 当次最终 workflow / 指纹校验 |
| POST | `/api/prompt-tasks` | **501**：提示词改写需要对话模型，仍未实现 |
| GET/POST/PUT/DELETE | `/api/agents*` · `/bind` · `/session` · `/chat`(SSE) | AI 助手：配置 CRUD、连通性测试、画布绑定、会话落盘、流式对话 |

### MCP 与实况桥

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET/POST | `/api/mcp` | MCP 服务端（JSON-RPC over HTTP）：默认开启、令牌必填、只听本机；关掉后回 404 |
| GET/POST | `/api/mcp/config` | 读 / 改 MCP 设置（`enabled` / `read_only` / `allow_lan`）；改完不用重启 |
| GET · POST | `/api/mcp/token` · `/api/mcp/rotate` | 取令牌 / 换新（旧的立刻失效） |
| GET | `/api/mcp/selfcheck` | 自检：工具数、写工具数、只读态、可连地址 |
| GET | `/api/live/events` | 画布页的 SSE 长连接（`hello` / `tool_call` / `ping`） |
| POST | `/api/live/state` · `/ping` · `/result` | 页面上报状态 / 回心跳 / 回传工具调用结果 |
| POST | `/api/live/tool` | AI 客户端执行一个实况工具，**必须带 `X-Live-Token`** |
| GET | `/api/live/status` | 连了几屏、当前目标是哪一屏、有哪些工具 |

### 运行状态与维护

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET/PUT | `/api/gen-concurrency` | 全局执行位：`mode`（`serial`\|`parallel`）、`limit` 1–32；降上限不砍在跑的 |
| POST | `/api/gen-concurrency/reset` | 恢复默认（串行、上限取 `SIMPLE_COMFY_CONCURRENCY`） |
| GET | `/api/update` | 当前版本与更新说明 |
| GET | `/api/dist` | 分发信息（下载页地址、版本），桌面版「关于」用它 |
| POST | `/api/comfy/free` · GET `/api/comfy/memory` | 让执行端卸载模型释放显存 / 查显存占用 |
| GET | `/api/prompt-skills` | 提示词技能清单 |
| POST | `/api/prompt-skills/install` · `/import` · `/upload` | 装内置技能 / 导入 JSON / 上传文件 |
