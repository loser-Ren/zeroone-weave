# 画布外部接入桥续接文档

更新日期：2026-11-14  
当前版本：`scripts/listening_bridge.py` `0.3.0`

这份文档面向下一次接手的人或 Agent。它只描述已经实现的契约、必须守住的红线、如何验证，
以及下一轮可以继续做什么；产品能力和运行方式仍以 `README.md` 为准。

## 1. 当前结论

接入桥由两个 Python 模块组成：

- `scripts/listening_bridge.py`：CLI、REST 调用、13 个工具表、handler 与 Skill 安装 / 打包；
- `scripts/listening_mcp.py`：官方 MCP Python SDK `1.30.x` 的 stdio 适配层。

MCP 传输、初始化、通知、JSON-RPC、stdio framing 与工具输入 schema 校验由官方 SDK 负责。
没有 npm 或前端构建链；`mcp` 是新增运行时依赖，许可与锁定版本见 `NOTICE` 和
`requirements-lock.txt`。

`listening_bridge.py` 的 `TOOLS` 是 13 个 **REST / 磁盘工具**（下表）；MCP 对外实际是 **32 个** ——
启动时会把 `app/live_spec.py` 的 19 个实况工具并进来（同名去重，REST 优先）。
实况工具的完整参数、返回值与场景配方见仓库 `docs/MCP-TOOLS.md`。

当前 REST 工具共 13 个：

| 工具 | 类型 | 对应 REST | 说明 |
| --- | --- | --- | --- |
| `listening_status` | 只读 | `/api/status`、`/api/edition`、`/api/comfy-status` | 服务、版本与执行端状态 |
| `canvases_list` | 只读 | `GET /api/canvases` | 列表、过滤与关键字搜索 |
| `canvas_get` | 只读 | `GET /api/canvases/{id}` | 读取完整画布 JSON |
| `canvas_create` | 写 | `POST /api/canvases` | 新建画布 |
| `node_add` | 写 | `POST /api/canvases/{id}/nodes` | 追加一个节点 |
| `node_connect` | 写 | `POST /api/canvases/{id}/connections` | 补一条连线，服务端幂等 |
| `node_patch` | 写 | `GET + PUT /api/canvases/{id}` | 白名单字段小范围更新，带乐观锁 |
| `assets_search` | 只读 | `GET /api/assets` | 搜索手动收录资产 |
| `models_list` | 只读 | `GET /api/gen/models` | 查统一模型目录 |
| `generation_submit` | 写 | `POST /api/gen/tasks` | 提交统一生成任务 |
| `task_get` | 只读 | `GET /api/gen/tasks/{task_id}` | 查单个任务 |
| `task_list` | 只读 | `GET /api/gen/tasks` | 查最近任务，可按模型过滤 |
| `task_cancel` | 写 | `POST /api/gen/tasks/{task_id}/cancel` | 请求取消任务 |

## 2. 调用链与真相来源

```text
外部 Agent / CLI
  -> official MCP Python SDK / stdio
  -> scripts/listening_mcp.py
  -> scripts/listening_bridge.py
  -> 本机 REST API
  -> canvas_store / gen_api / tasks
  -> data/ 下的画布、任务和快照
```

桥接层不复制存储逻辑：

- 画布写入最终由 `app/canvas_store.py` 完成，保留备份、原子写与 `updated_at`。
- 生成提交最终由 `app/gen_api.py` 校验模型与参数，再交给 `app/tasks.py`。
- 桥接层只做参数收口、工具描述与错误汇总；协议转换和 schema 校验交给官方 SDK。

画布 JSON 仍是唯一真相。`node_patch` 会先读整台画布、只改目标节点的白名单字段，
再用读到的 `updated_at` 作为 `base_updated_at` 整体保存。这样复用了现有 409 冲突保护，
但工具本身没有“整份替换画布 JSON”的入口。

## 3. 写操作约束

### 3.1 节点字段白名单

`node_patch` 当前允许：

`title`、`name`、`text`、`prompt`、`negative_prompt`、`model`、`workflow`、
`customModel`、`src`、`url`、`audio`、`voice`、`seed`、`metadata`、`x`、`y`、`w`、`h`、
`nodeKind`、`imageModel`、`aspectRatio`、`duration`、`minimaxEngine`、`episode`、
`images`、`history`、`segments`、`materials`、`inputs`。

白名单之外的字段直接报错。新增字段时必须同时改：

1. `scripts/listening_bridge.py` 的 `PATCH_FIELDS` 与 `PATCH_SCHEMA`；
2. `tests/test_core.py` 的 MCP 契约用例；
3. 本文工具说明。

### 3.2 冲突与重试

两个 Agent 同时改一台画布时，后写者会收到 `HTTP 409`，不会静默覆盖。
Agent 应重新调用 `canvas_get`，确认目标节点和用户意图后，再发新的 `node_patch`。
不要通过绕过 `base_updated_at` 解决冲突。

### 3.3 生成任务

`generation_submit` 是异步提交。成功响应里的 `task_id` 代表已入队，不代表已出片。
标准流程是 `generation_submit -> task_get 轮询 -> 展示结果`。
`task_cancel` 只是发出取消请求，执行端可能处于不可中断阶段。

生成产物不会自动进入资产库。用户明确要求“保存到我的资产”时，走画布现有资产捕获通道，
不要在 MCP 层另造一套自动入库逻辑。

## 4. 安全边界

| 环境变量 | 默认值 | 作用 |
| --- | --- | --- |
| `LISTENING_API_URL` | `http://127.0.0.1:3200` | 画布 REST 地址 |
| `LISTENING_ALLOW_REMOTE` | 空 | 非回环地址必须显式设为 `1` |
| `LISTENING_API_TOKEN` | 空 | 可选 Bearer Token，只进请求头 |
| `LISTENING_TIMEOUT` | `20` | 单次 HTTP 超时秒数，运行时限制为 1–300 |

桥接层默认拒绝非回环地址，REST 调用不跟随 HTTP 重定向，避免把可选 Token 带到另一台主机。
远程模式仍要求调用者自行提供 TLS 与网络隔离；本机的「设置 → 常规 → 访问鉴权」默认关闭，
对外前先让用户打开它（HTTP Basic）。

Skill 安装也做了覆盖保护：

- 拒绝安装到仓库根、当前目录、用户主目录、文件系统根或内置 Skill 源目录。
- `--force` 只允许覆盖已有 `SKILL.md` 的 Skill 目录，不删除目录里的其它文件。
- `skills-pack` 默认不覆盖已有 zip；需要覆盖时显式加 `--force`。

## 5. CLI 与客户端配置

```bat
python scripts\listening_bridge.py status
python scripts\listening_bridge.py canvas list --query "分镜" --limit 20
python scripts\listening_bridge.py canvas get <canvas_id>
python scripts\listening_bridge.py assets --query "人物"
python scripts\listening_bridge.py models --kind video --purpose image-to-video
python scripts\listening_bridge.py task list --limit 20
python scripts\listening_bridge.py task get <task_id>
python scripts\listening_bridge.py task cancel <task_id>
python scripts\listening_bridge.py config
```

`config` 输出使用当前 Python 解释器和脚本绝对路径的通用 `mcpServers` 配置。
客户端需要自定义端口、Token 或超时时，在自己的 MCP `env` 中设置上表变量。

如果本机 pip 镜像尚未同步 `mcp`，安装时显式指定 PyPI：

```bat
python -m pip install -r requirements.txt --index-url https://pypi.org/simple
```

官方 SDK 负责 stdio 生命周期：客户端必须先 `initialize`，再发
`notifications/initialized`，之后才能调用 `tools/list` / `tools/call`。
stdout 只允许 SDK 输出协议消息；业务调试日志只能去 stderr。

## 6. 验证矩阵

### 6.1 自动化

```bat
python tests\test_core.py
python tests\test_e2e.py
python -m compileall app scripts
python scripts\open_source_check.py
python scripts\open_source_check.py --tier release
```

现有测试锁住：

- 13 个工具名唯一，每个 `inputSchema` 都是封闭对象，且都有 handler；
- `canvases_list.limit` 是可选参数，不再被 MCP 客户端强制要求；
- `node_patch.patch` 明确允许 `x` / `y`，但仍拒绝白名单外字段；
- stdio `initialize -> initialized -> tools/list -> canvases_list -> node_add -> node_patch -> task_list`；
- `node_patch` 写回的标题、提示词和坐标能通过 REST 再读到；
- SDK 在 handler 前拒绝白名单外字段；未知工具返回 `isError`；
- `scripts/listening_mcp.py` 使用官方 `Server` / `stdio_server`，没有手写 JSON-RPC 循环。

### 6.2 手工烟测

服务运行时：

```bat
python scripts\listening_bridge.py status
python scripts\listening_bridge.py canvas list --limit 5
python scripts\listening_bridge.py task list --limit 5
```

再按 Skill 的推荐流程，在一台临时画布上完成：

`canvas_create -> node_add -> node_patch -> node_connect -> canvas_get`

不要拿用户正在编辑的画布做破坏性烟测。

## 7. 已知限制

- MCP 写入以节点级工具为主，没有批量排列、批量改多个节点或自动避让。
- 没有画布视口读写工具；MCP 不控制当前浏览器页面。
- 任务状态靠轮询，没有 MCP 推送或事件订阅。
- `node_add` 只创建基础节点结构；复杂视频段、参考素材和多段编排仍应由画布前端生成。
- 访问鉴权默认关闭是本机部署的设计前提；远程使用应先在「设置 → 常规 → 访问鉴权」里开 Basic，
  再考虑 `SIMPLE_ALLOW_REMOTE`，或走外部网关。
- 当前只使用 stdio tools 能力；resources、prompts、sampling 与 MCP 推送尚未接入。

## 8. 下一轮建议与验收口径

按价值排序：

1. **批量节点布局**：新增 `nodes_layout`，支持 `grid` / `row` / `column`、间距和只移动指定节点。
   验收：一次保存完成、不改变其它字段、目标坐标可预测、冲突仍返回 409。
2. **生成流程编排**：新增 `workflow_run`，输入画布、起始节点和停止条件，串联上游素材与下游生成。
   验收：每一步都有 `task_id`、失败可定位、不会重复提交同一节点。
3. **任务事件**：在 MCP 侧提供可选通知或 `task_watch`，减少轮询。
   验收：断线可恢复、重复事件可去重、stdout 不混入普通日志。
4. **视口控制**：增加 `canvas_viewport_get` / `canvas_viewport_set`，但只改画布 JSON 的
   `viewport` 字段，不直接控制浏览器。
5. **远程鉴权模板**：给出反向代理与 Token 的最小部署示例，不把鉴权逻辑塞进桥接脚本。

每次扩展都要保持：不改画布格式、不绕过官方 SDK 生命周期或现有 REST 校验、
不额外引入未登记依赖、不把 Token 写入仓库或日志，补自动化用例后再更新本文件。
