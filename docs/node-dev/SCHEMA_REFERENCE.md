# Schema 速查（代码契约）

> 事实来源：`app/node_spec.py`、`app/resource_spec.py`、`app/import_guard.py`、`app/routes_canvas_tools.py`、`app/plugin_v2.py`。数值为源码原值。

## 1. 节点类型声明（node spec v1）

**格式**：`format="storyboard-node-types"`、`version=1`

**正则**
- id：`^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$`，≤64
- field.key：`^[A-Za-z][A-Za-z0-9_]{0,31}$`
- x- 键：`^x-[a-z0-9-]{1,24}$`

**枚举**
- kind：`gen | media | asset`（默认 gen）
- card：`video | image | audio | text | generic`（默认 generic）
- port：`image | video | audio | text | any`
- caps：`generate | asset | container | passthrough`
- field.type：`text | textarea | number | int | bool | select | media | model | aspect | json`

**上限**：types 200 / fields 24 / ports 每侧 8 / select options 32

**顶层字段白名单**（其余键或 `x-` 前缀之外 → `bad_type`）：
`id, label, kind, card, ports, caps, fields, note, version, since, source, external, resource, ui, runtime, modes, slots, resource_label, resource_chain`

**x- 扩展键约定**（透传到前端，不是脚本）：
`x-render`（渲染方式，如 markdown）、`x-icon`、`x-size`（[宽,高]）、`x-sample`（初始正文）、`x-empty`、`x-menu`（菜单分组）、`x-nodekind`、`x-compose`（配方，工具包用）

**错误码**：`bad_type / bad_id / bad_kind / bad_card / bad_caps / bad_field / bad_ports / bad_resource / bad_bind`

## 2. 运行时（resource spec）

`runtime.driver` ∈ `comfyui | http | plugin`

| driver | 必须字段 | bind 目标必填 | outputs |
|---|---|---|---|
| comfyui | `workflow`（路径） | `node` + `input` | 非空，kind∈image/video/audio/text |
| http | `endpoint`（`/` 开头或 http(s)） | `body` | 同上 |
| plugin | `handler` | — | 同上 |

- bind 键必须以 `params.` 或 `refs.` 开头，≤48 条
- `outputs[].slot` 默认 `versions`
- 错误码：`bad_ui / bad_runtime / bad_bind / bad_outputs`

**bind 取值**：`params.X` → `node.params.X`（退到 `node.X`）；`refs.images` → 连线素材列表；`refs.images[0]` → 第 0 个。修饰：`optional`（空值不阻塞）、`upload`（comfyui 先上传）、`node/input`（comfyui 落点）、`body`（http 落点）。

**endpoint 实际口径**：校验层允许 `http(s)://` 或 `/`，但导入沙箱与前端执行**只接受 `/` 开头同源路径**（`^/[A-Za-z0-9._~/-]{1,254}$`）。

## 3. 工具包清单（canvas-tool）

**格式**：`format="storyboard-canvas-tool"`、`version∈{1,2}`、包 ≤8MB

**顶层**：`id`（`_safe_id`：小写+`._-`）、`name`、`description`、`node`（节点声明）、`recipe`、`studio`（接受但忽略）

**recipe**：`engine`、`steps`（数组）、`subtitle_style`、`notes`
- steps op 白名单：`normalize | join | subtitle | cover`
- join.mode：`concat | xfade | auto`
- 字符串兼容：`normalize / concat / xfade / concat|xfade / subtitle / cover`
- 对象写法：`{"op":"join","mode":"xfade","duration":0.8}`
- ≤32 步；非法步丢弃并记日志，全非法回落默认 `["normalize","concat|xfade","subtitle","cover"]`

**compose 端点** `POST /api/canvas/tools/compose`
- body：`clips`（≤24，本机文件）、`order`、`subtitle`、`transition`(none/fade)、`resolution`(keep/各档)、`fps`、`cover`、`tool`、`steps`
- 返回：`{ok, items, videos, images, applied_ops}`（`applied_ops` 为实际执行的 op 序列）

**工作台路由**：`/tools/<id>`、`/tools/<id>/ui/<rel>` 恒 410 `studio_disabled`（安全禁用）。

## 4. 沙箱阈值与禁项（import_guard）

**阈值**
- 包压缩 8MB（超限 413）、解压总量 64MB（413）、条目 256、单条目压缩比 200（size>1MB 才判）
- 单标量值 4096、嵌套深度 12、对象键数/数组元素 512
- 字幕样式 200

**禁脚本键**（递归）：`script / python / backend / entrypoint / exec / shell / onload / on_install / hook / eval / code`

**字幕样式**：拒单双引号、反斜杠、控制字符；正则 `^[^\x00-\x1f\x7f']*$`

**zip 安全**：拒 `..`/绝对路径/盘符/UNC/NUL/符号链接；`target.resolve()` 必须在 `dest.resolve()` 内

**错误**：统一 `HTTP 400 {code:"unsafe_import", message}`；体积超限 413

## 5. 渠道插件 v2

**常量**（`app/plugin_v2.py`）
- MANIFEST_VERSIONS `(1, 2)`
- PERMISSIONS 10 项：`data.read / data.write / config.read / config.write / gen.models.read / gen.tasks.submit / gen.tasks.read / apps.import / apps.list / apps.revoke`
- BACKEND_KEYS（拒）：`script / python / backend / entrypoint`
- entry：`^ui/[a-z0-9][a-z0-9._-]{0,63}\.html$`
- 打包文件白名单：`.json/.md/.txt/.svg/.png/.css/.html/.js`，≤64 项，解压 ≤16MB

**沙箱**：iframe `allow-scripts allow-forms`（无 same-origin）；CSP `connect-src 'none'`；桥 token TTL 3600s；文件扩展名白名单 `.json/.txt/.md/.csv/.yaml/.yml`，单文件 ≤512KB

**密钥**：只写 `key_env`（`^SIMPLE_PLUGIN_KEY_...`），注册表存哈希，明文只在 `<DATA_DIR>/plugin-data/<appid>/plugin.env`

## 6. REST API（节点/工具包/插件相关）

**节点类型包** `app/routes_node_pack.py`
- `GET /api/canvas/node-type-pack` — 列出已装扩展；`disabled: [{id,label,at}]` 是禁用清单
- `POST /api/canvas/node-type-pack/install` — Body 单声明/`{types:[]}`/`{doc:{}}`，≤20；全拒 400 `all_rejected`
- `GET /api/canvas/node-type-pack/export` — 导出扩展声明（含被禁用类型的原始声明）
- `POST /api/canvas/node-type-pack/register` — 内存登记（不落盘）；禁用中的类型会被拒
- `DELETE /api/canvas/node-type-pack/{type_id}` — 卸载 = 删文件 + 清禁用记录 + 删关联工具包；错误码 `builtin_locked`/`not_installed`，回显 `removed_tools`
- `POST /api/canvas/node-type-pack/{type_id}/disable` — 禁用：**不动文件**，只写 `data/canvas-node-types/.disabled.json`；内置 400 `builtin_locked`，插件类型 400 `plugin_managed`
- `POST /api/canvas/node-type-pack/{type_id}/enable` — 恢复（幂等，未禁用也返回 ok）

**节点类型与资源** `app/routes_canvas.py`
- `GET /api/canvas/node-types`、`GET /api/canvas/node-types/{id}`
- `POST /api/canvas/node-types/validate` — 声明自查
- `GET /api/canvas/resources`、`GET /api/canvas/resources/{class}`
- `POST /api/canvas/resources/resolve`、`/validate`、`/tools`、`/compose`

**工具包** `app/routes_canvas_tools.py`
- `GET /api/canvas/tools`、`POST /api/canvas/tools/install`（zip）、`DELETE /api/canvas/tools/{id}`
- `POST /api/canvas/tools/{id}/disable` / `enable` — 委托节点类型禁用（状态派生，不另存）；404 未安装、400 `no_node`
- `POST /api/canvas/tools/compose` — 工具被禁用时 403 `tool_disabled`（在入口最先判，不依赖素材是否合法）
- `GET /tools/{id}`、`GET /tools/{id}/ui/{rel}` — 410 studio_disabled

**插件** `app/routes_plugins.py` / `routes_plugin_host.py`
- `POST /api/channel-plugins/install`（`confirm=0` 预览）
- `GET /api/channel-plugins`、配置/设置/verify/enable/disable/default/详情/删除
- `GET /plugin/{appid}`、`GET /api/plugin-host/{appid}/bootstrap`
- `GET /plugin/{appid}/assets/{rel}`（带 CSP）、`POST /api/plugin-bridge/{appid}/{method}`

**导入导出**：`POST /api/canvases/import`、`GET /api/canvases/{id}/export`、`GET /api/export/all`、`POST /api/import/package`

## 7. 错误码全集

`bad_type / bad_id / bad_kind / bad_card / bad_caps / bad_field / bad_ports / bad_resource / bad_bind / bad_ui / bad_runtime / bad_outputs / bad_format / spec_missing / builtin_locked / no_type / too_many / all_rejected / not_installed / remove_failed / unsafe_decl / unsafe_import / studio_disabled / no_runtime`
