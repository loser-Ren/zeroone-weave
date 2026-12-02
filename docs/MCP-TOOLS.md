# MCP 工具字典

本项目对外提供 **34 个 MCP 工具**，分两类。这份文档给 AI 和人共读：AI 拿它决定「该调哪个、参数怎么填」，人拿它核对「这个工具到底做了什么」。

> 概念与接入方式见 [`MCP.md`](MCP.md)；HTTP 接口见 [`API.md`](API.md)。工具表的唯一来源是 `scripts/listening_bridge.py`（REST 部分）与 `app/live_spec.py`（实况部分），本文档与代码不一致时以代码为准。

---

## 一、先分清两类工具

这是最容易搞错的地方 —— 两类工具改的不是同一份数据。

| | **磁盘工具**（13 个） | **实况工具**（21 个） |
| --- | --- | --- |
| 改什么 | 磁盘上的画布 JSON 文件 | 用户**正开着的那一屏**画布（内存 state） |
| 需要页面在场 | 不需要 | **需要**，没有页面就明确报错 |
| 看得见未保存改动 | 看不见 | 看得见 |
| 改完屏幕会动 | 不会（刷新后才见） | 会，立刻看见 |
| 典型用途 | 后台批处理、离线建画布、查任务 | 与用户协作、当场改当场看 |

**选择原则**

- 用户正开着画布 → 优先用实况工具（`canvas_state` / `node_update` / `link_nodes` / `node_generate`）。
- 用户没开页面，或要批量生成几十个画布 → 用磁盘工具（`canvas_create` / `node_add` / `node_patch`）。
- **两边都可用时不要混着改同一张画布**：磁盘工具会整份写盘，把页面里未保存的改动覆盖掉。

---

## 二、连接与鉴权

### HTTP（推荐）

```json
{
  "mcpServers": {
    "listening": {
      "type": "http",
      "url": "http://127.0.0.1:3200/api/mcp",
      "headers": { "Authorization": "Bearer mcp-xxxxxxxx" }
    }
  }
}
```

- 令牌在「设置 → 常规 → MCP 服务」里复制，也可 `POST /api/mcp/rotate` 换新（旧的立刻失效）。
- 令牌三种传法都收：`Authorization: Bearer`、`X-MCP-Token`、`?token=`。
- 端点默认**已开启**；关掉后回 **404**（MCP 规范允许服务器随时不存在）。
- 默认**只听回环**，非本机来源一律 403；要局域网访问得显式开 `allow_lan`，令牌照样要。
- 默认**允许写**。`read_only=true` 是可选的兜底：打开后写工具连 `tools/list` 都不出现（不是列出来再拒绝）。

### stdio

```json
{
  "mcpServers": {
    "listening": {
      "command": "python",
      "args": ["scripts/listening_bridge.py", "mcp"]
    }
  }
}
```

不需要打开服务端开关，共用同一份工具表。适合只支持 stdio 的客户端。

### 只读模式下会被摘掉的写工具（19 个）

`canvas_create` `node_add` `node_patch` `node_connect` `generation_submit` `task_cancel`
`node_create` `node_create_many` `node_update` `node_move` `node_resize` `node_delete`
`link_nodes` `node_select` `node_focus` `viewport_set` `node_generate` `flow_create`
`canvas_agent_tool`（能把任意写动作透传到画布，所以按写类算）

（名单由 `mcp_server.WRITE_TOOLS` 与 `live_spec.WRITE_NAMES` 取并集，不靠名字猜 —— `task_cancel` 不含 add/patch 字样但它是写。）

---

## 三、磁盘工具（13 个）

### 3.1 `listening_status` — 服务状态

读服务版本、端口、ComfyUI 执行端在线状态。**任何操作前先调它**，确认服务活着。

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| — | — | — | 无参数 |

```json
{ "version": "0.1.0", "port": 3200, "comfy_online": true, "canvas_count": 12 }
```

---

### 3.2 `canvases_list` — 列出画布

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `query` | string | | 关键字，匹配标题 |
| `kind` | string | | 画布类型（如 `h3`） |
| `project` | string | | 项目分组名 |
| `limit` | integer | | 1–200，默认 20 |

返回每项含 `id / title / node_count / project / updated_at / pinned`。

---

### 3.3 `canvas_get` — 读取画布完整 JSON

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `canvas_id` | string | ✅ | 画布 id |

返回 `{id, title, nodes[], connections[], settings, updated_at}`。**读大画布时注意上下文开销**：只想看结构就用实况的 `node_list`，要看某几个节点用 `node_patch` 前先 `canvas_get` 确认 id。

---

### 3.4 `canvas_create` — 新建画布

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `title` | string | | 画布名，默认「未命名画布」 |
| `project` | string | | 归到哪个项目 |
| `kind` | string | | 画布类型，默认 `h3` |
| `icon` | string | | 图标 |
| `board_x` / `board_y` | number | | 在画布管理页的位置 |

返回新建的 `id`。

---

### 3.5 `node_add` — 追加节点

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `canvas_id` | string | ✅ | 目标画布 |
| `type` | string | ✅ | `prompt` / `image` / `video` / `audio` |
| `id` | string | | 自定义节点 id，不填自动生成 |
| `text` | string | | 提示词 / 正文 |
| `name` | string | | 节点标题 |
| `x` / `y` | number | | 坐标 |

返回 `{node_id, ...}`。节点类型决定后续能做什么：`prompt` 不生成，`image`/`video`/`audio` 才是生成节点。

---

### 3.6 `node_connect` — 连线（写文件）

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `canvas_id` | string | ✅ | 目标画布 |
| `from` | string | ✅ | 上游节点 id（参考素材） |
| `to` | string | ✅ | 下游节点 id（消费它） |
| `id` | string | | 连线 id |

⚠️ **画布页开着时改用实况 `link_nodes`** —— 这个工具写磁盘，会覆盖用户未保存的改动。返回里有同样的提醒。

---

### 3.7 `node_patch` — 小范围更新节点

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `canvas_id` | string | ✅ | 目标画布 |
| `node_id` | string | ✅ | 节点 id |
| `patch` | object | ✅ | 要改的字段，至少 1 个 |

`patch` 可写字段：`text` `name` `x` `y` `w` `h` `model` `seed` `prompt` 等。**只改传进来的键，其它节点原样保留** —— 这是它和「整份覆盖」的区别。

---

### 3.8 `assets_search` — 搜索资产

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `q` | string | | 名称 / 标签 / 提示词关键字 |
| `kind` | string | | `image` / `video` / `audio` |
| `tag` / `category` / `source` / `model` | string | | 分面过滤 |
| `prompt` | boolean | | 只要带提示词的 |
| `favorite` | boolean | | 只要收藏的 |
| `limit` / `offset` | integer | | 分页，limit 1–500 |

返回资产列表，每项含 `id / name / url / kind / tags / prompt`。

---

### 3.9 `models_list` — 统一模型目录

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `kind` | string | | `image` / `video` / `audio` |
| `provider` | string | | 厂商 |
| `capability` | string | | 能力分类 |
| `source_kind` | string | | `builtin` / `local` / `cloud` / `external` / `imported` |
| `billing` | string | | `free` / `credits` / `unknown` |
| `purpose` | string | | 视频用途：`t2v` / `i2v` / `r2v` / `lipsync` / `anchor` / `general` |
| `tag` | string | | 标签 |
| `detail` | boolean | | 要完整字段（含参数声明与素材槽） |

**提交生成前用它确认 `model_id` 和它认哪些参数/槽位。**

---

### 3.10 `generation_submit` — 提交生成任务

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model_id` | string | 二选一 | 目录里的模型 id |
| `workflow_json` | object \| string | 二选一 | 完整工作流（自定义流程时用） |
| `prompt` | string | | 主提示词（顶层，不要塞进 params） |
| `params` | object | | 参数，键必须是模型声明过的 |
| `vars` | object | | 变量 |
| `refs` | object | | 参考素材 `{images:[url], videos:[], audios:[]}` |
| `snapshot` | object | | 快照信息 |
| `client_id` | string | | 调用方标识 |
| `type` | string | | 任务类型 |

返回 `{task_id, status:"queued"}`。用 `task_get` 轮询。

**两条硬规则**：主提示词走顶层 `prompt`（不要写成 `params.prompt`）；参数名不在模型契约里直接 400 并列出可用项，不会猜节点号。

---

### 3.11 `task_get` — 查任务

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `task_id` | string | ✅ | 任务 id |

返回 `{status, progress, outputs[], error, usage}`。`status` ∈ `queued / running / success / failed`。

---

### 3.12 `task_list` — 列最近任务

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model_id` | string | | 按模型过滤 |
| `limit` | integer | | 1–200 |

---

### 3.13 `task_cancel` — 取消任务

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `task_id` | string | ✅ | 任务 id |

本地任务会通知 ComfyUI 删除队列项；**云端/外部只停本地等待，平台侧仍会计费**。

---

## 四、实况工具（21 个）

需要页面的工具，参数里都可以带可选 `client_id` 指定哪一屏；不传则用当前唯一在线那屏。**传了不在线的 id 会直接报错并列出可选屏**，绝不静默换目标。

### 4.1 读

| 工具 | 参数 | 返回 | 要点 |
| --- | --- | --- | --- |
| `canvas_state` | `limit`(1–200) | 节点、连线、选区、视口 | 提示词截断到 200 字。**改之前先读一次** |
| `canvas_selection` | — | 当前选中节点 | 用户说「这个」时用它，别猜 id |
| `node_list` | `query` / `type` / `limit` | id、名称、坐标、提示词摘要 | `type` ∈ `prompt/image/video/audio` |
| `node_get` | `node_id`(可空取选中) | 单节点完整字段 | 含素材、历史、生成参数 |
| `generation_status` | `task_id` / `model_id` / `node_id` / `canvas_id` / `limit` | 任务账 | **服务端本地工具**，不需要页面。刚点完生成只知道节点 id 时用 `node_id` 过滤 |

`canvas_state` 与 `node_list` 每个节点都带 `images`（最多 3 个地址）与 `imageCount` —— AI 判断「到底出没出片」靠这两个字段，不用猜任务状态。

### 4.2 写：建节点

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `node_create` | `node_type`(prompt/image/video/audio)、`type_id`、`text`、`name`、`x`、`y`、`connect_from`、`materials[]` | `type_id` 优先于 `node_type`；`connect_from` 传上游 id 会自动连线；`materials` 只对 image 节点生效 |
| `node_create_many` | `items[]`(必填，每项 `text` 必填，可带 `name/x/y`)、`x`、`y`、`gap`(0–400)、`direction`(row/column) | 批量建**提示词节点**，用于大纲、分镜表、头脑风暴。默认向右排，间距 40–80px |
| `flow_create` | `prompt`(必填)、`mode`(image/video)、`name`、`x`、`y`、`reference_ids[]`、`params{}`、`prompt_card`、`auto_run` | **一次建好一条能跑的链**。提示词写在生成节点自己身上（生成只读这一份）；`params` 建完立刻套参数（`model`/`aspectRatio`/`megapixels`/`duration`/`seed`）；`auto_run=true` 立刻触发生成并回 `task_id` |

### 4.3 写：改节点

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `node_update` | `node_id`(可空取选中)、`text`、`name`、`patch{}` | 只改传入字段，不整份覆盖。`patch` 里的生成参数（`model` / `aspectRatio` / `aspect_ratio` / `duration` / `seed` / `megapixels`）走 `node.set_params`，节点与分段一起写 —— 只写 `n.duration` 是死字段 |
| `node_move` | `items[]`(必填，每项 `id` 或 `node_id`，配 `x/y` 或 `dx/dy`) | 支持绝对坐标与相对偏移；排版时用它，别让节点重叠 |
| `node_resize` | `node_id`、`w`、`h` | 改卡片尺寸，不改画面比例 |
| `node_delete` | `node_ids[]`(必填) | 删节点及其连线。**删前向用户交代清楚删了哪几个** |
| `node_select` | `ids[]` | 基线单选，传多个只有第一个生效（返回的 `selected` 会如实说选中了谁） |

### 4.4 写：连线与视口

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `link_nodes` | `connections[]`(必填，每项 `from`/`to`) | 在当前页批量连线。**页面开着时用这个而不是 `node_connect`**；方向错了生成就拿不到参考素材 |
| `node_focus` | `node_id`(必填) | 视口对准该节点并选中（用户说「让我看看这个」） |
| `viewport_set` | `x`、`y`、`s`(0.1–4) | 一般用 `node_focus` / `viewport_fit` 就够 |
| `viewport_fit` | — | 缩放到刚好装下整屏 |

### 4.5 写：触发生成

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `node_generate` | `node_id`(可空取选中)、`prompt`、`model`、`aspect_ratio`、`megapixels`、`duration`、`seed` | 等同用户点卡片上的生成按钮，**画幅/清晰度/时长/种子可以一次给全**（等价于在参数面板改完再点）。返回 `task_id` 与提交时实际生效的 `params`；进度用 `generation_status{task_id}` 查 |

### 4.6 服务端本地工具

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `canvas_open` | `canvas_id`(可空) | 在系统浏览器打开指定画布并自动接上实况桥。用户说「打开画布 / 回到画布」先用它 |

### 4.7 通用编排（兜住其余界面能力）

上面 19 个专用工具覆盖的是常用动作。画布页上还能做的编排（复制节点、编组、批量生成、批量建镜头、存资产、提示词机检、流水线……）走这两个工具。执行器与内置助手**同一份**（`canvas-agent.js` 的 `runTool`），规则只有一处实现。

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `canvas_tools` | — | 列出画布编排动作：`name` / `label` / `write`。先看清单再决定调哪个 |
| `canvas_agent_tool` | `name`(必填)、`args{}` | 透传执行一个动作。动作名与参数见下表 |

`canvas_agent_tool` 支持的动作（`write=true` 的会在只读模式下不下发）：

| 动作 | 写 | 主要参数 |
| --- | --- | --- |
| `canvas.stats` | — | — |
| `node.list` / `node.get` | — | `query` / `type` / `node_id` |
| `asset.search` | — | `q` / `kind` / `tag` / `limit` |
| `prompt.set` / `prompt.append` | ✓ | `node_id` / `text` |
| `node.create` | ✓ | `type` / `text` / `name` / `x` / `y` |
| `node.move` / `node.rename` | ✓ | `node_ids` / `x` / `y` / `name` |
| `node.connect` | ✓ | `from` / `to` |
| `node.focus` | ✓ | `node_id` |
| `node.generate` | ✓ | `node_id`、`wait`(秒，0=不等) |
| `node.generate_many` | ✓ | `node_ids[]` / `wait` |
| `node.set_params` | ✓ | `node_ids[]` / `params{model, aspectRatio, megapixels, duration, seed}` |
| `node.copy` | ✓ | `node_ids[]` / `count` / `dx` / `dy` |
| `node.group` | ✓ | `node_ids[]` / `name` |
| `node.delete` | ✓ | `node_id` |
| `assets.save` | ✓ | `node_ids[]` / `tags[]`（产物入库；还没出片的节点会被跳过并说明） |
| `flow.batch` | ✓ | `shots[]`（一条镜头一批节点） |
| `media.op` | ✓ | `node_id`(可空取选中)、`op`(必填：`rot-l` / `rot-r` / `flip-h` / `flip-v`)。仅图片节点；产物落新节点，原图不动 |
| `media.crop` | ✓ | `node_id`、`rect{}`(必填：`x` / `y` / `w` / `h`，原图像素坐标)。仅图片节点；产物落新节点 |
| `media.frame` | ✓ | `node_id`、`at`(`first` / `last` / `time`，缺省首帧)、`seconds`(`at=time` 必填)。仅视频节点；产物是一张新图片节点 |
| `media.interpolate` | ✓ | `node_id`、`multiplier`(2 或 3，越界落 2)。仅视频节点；返回 `task_id`，进度用 `generation_status` 查 |
| `media.upscale` | ✓ | `node_id`(仅图片节点)、`scale`(2 或 3，越界落 2)。目标长边 = 原图长边 × scale（按 64 取整，夹 1024–8192）；返回 `task_id`，出片后新节点自动落画布。**视频放大暂无工具，会对视频节点如实报错** |
| `sys.check` / `h3.lint` | — | — |
| `pipeline.start` | ✓ | `pipeline_id`(必填)、`only_step`、`stop_after`、`source` |
| `pipeline.status` | — | `run_id`（留空列本画布最近的执行） |
| `pipeline.confirm` | ✓ | `run_id` / `step_id`(必填)、`action`(approve/keep/rerun)、`edits{}` |

一次调用不要同时塞多个动作：`args` 是那一个动作的参数对象，混用只会收到参数校验失败。

---

## 五、场景配方

### 配方 1：写一条「参考图 → 视频」并跑起来

```text
1. canvas_state                         # 先看清现状
2. canvas_selection                     # 用户说「这张图」，拿到参考图节点 id
3. flow_create {
     prompt: "镜头缓慢推近，人物抬头看向镜头",
     mode: "video",
     reference_ids: ["<参考图节点id>"],
     auto_run: true
   }
4. generation_status { limit: 3 }        # 每 10–20 秒查一次，别死循环
```

### 配方 2：批量铺分镜，再逐个改提示词

```text
1. node_create_many {
     items: [{text:"镜1：…"},{text:"镜2：…"},{text:"镜3：…"}],
     direction: "row", gap: 60
   }
2. node_update { node_id: "…", text: "改好的镜1提示词" }   # 逐个精修
```

### 配方 3：改一个镜头重新生成（不动别的）

```text
1. node_get { node_id }                  # 确认当前提示词与模型
2. node_update { node_id, text: "新提示词" }
3. node_generate { node_id }
4. generation_status { task_id }
```

### 配方 4：离线批量建画布（没开页面）

```text
1. listening_status                      # 确认服务活着
2. canvas_create { title: "普法剧 S2 分镜", project: "普法剧第二季" }
3. node_add { canvas_id, type: "prompt", text: "…", x: 80, y: 80 }
4. node_connect { canvas_id, from: "<素材节点>", to: "<视频节点>" }
5. generation_submit { model_id: "…", prompt: "…", refs: {images:["…"]} }
```

### 配方 5：查一批任务的结果

```text
1. task_list { limit: 20 }
2. task_get { task_id }                  # 成功的带 outputs[] 地址
3. task_cancel { task_id }               # 只要还没跑完
```

---

## 六、错误语义

| 现象 | 含义 | 怎么办 |
| --- | --- | --- |
| `当前没有已连接的画布页面` | 实况工具需要页面，但没人开着 | 先 `canvas_open`，或改用磁盘工具 |
| `已经掉线`（45 秒没心跳） | 页面被关了/崩了 | 重新打开画布 |
| `未知的画布实况工具：X；可用：…` | 工具名写错 | 按返回的可用列表改 |
| 画布 id 不存在 → 404 | id 错了或画布在回收站 | `canvases_list` 重新拿 id |
| 「要不要改用本机模板重新执行？」 | 渠道不可用，提交失败 | 如实转述给用户，不要自动重跑 |
| 参数名报错列出可用项 | 该模型没声明这个参数 | 从 `models_list` 的 `params` 里选，别猜 |
| 参考数量超限 | 模型槽位上限 | 减少引用或换模型；上限见 `models_list` 的 `inputs.*.max` |
| `这条任务没留下可复现的入参` | 重跑缺快照与参数 | 回画布重新生成 |

---

## 七、工具速查

**我要…**

| 想做的事 | 用哪个 |
| --- | --- |
| 确认服务在不在 | `listening_status` |
| 找到某张画布 | `canvases_list` → `canvas_get` |
| 看用户眼前这一屏 | `canvas_state` / `canvas_selection` |
| 新建一条能跑的生成链 | `flow_create` |
| 批量铺文本节点 | `node_create_many` |
| 改提示词 | `node_update` |
| 连线 | `link_nodes`（有页面）/ `node_connect`（无页面） |
| 跑一次生成 | `node_generate`（按节点）/ `generation_submit`（按模型） |
| 看生成结果 | `generation_status`（页面账）/ `task_get`（任务账） |
| 整理排版 | `node_move` + `viewport_fit` |
| 交付前确认出片 | `canvas_state` 的 `imageCount` / `images` |
