# MCP / CLI / Skill

仓库自带接入桥 `scripts/listening_bridge.py`：把画布能力交给本地 Agent（Claude Desktop、Cursor、WorkBuddy 等）。MCP 走官方 Python SDK 承载 stdio，业务调用仍走现有 REST；不需要 npm 或前端构建链。

---

**MCP 是一个开关，不是一张登记表。** 在「设置 → 常规 → MCP 服务」打开后，本项目自己就是
一台 MCP 服务器，外面的 AI 直接连进来操作画布。设置是浮层：顶栏滑块按钮、侧栏「设置」、
或 `Ctrl + ,` 都能在任何页面叫出来，改完按 `Esc` 回到原来那页：

| 接法 | 怎么配 | 适合 |
|---|---|---|
| **HTTP（推荐）** | 地址 `http://127.0.0.1:3200/api/mcp` + 请求头 `Authorization: Bearer <令牌>`；设置里（常规 → MCP 服务）有现成 JSON 可复制 | Claude Desktop / Cursor 等支持 http 的客户端 |
| **stdio** | 客户端自己起 `python scripts\listening_bridge.py mcp`，不需要打开开关 | 只支持 stdio 的客户端 |

HTTP 方式的四条默认值，都在设置页可改：**默认开启**（关掉后回 404）、**默认允许写**
（`read_only` 是可选的兜底，打开后写工具连 `tools/list` 都不出现）、**令牌必填**
（可一键换新，旧的立刻失效）、**只听本机**（要局域网访问得显式打开）。开关改动不需要重启服务。
两种接法共用同一份 **34 个工具**（13 个磁盘工具 + 21 个实况工具），不存在「http 能做的事 stdio 做不了」。
每个工具的参数、返回值、调用示例与场景配方见 [`MCP-TOOLS.md`](MCP-TOOLS.md)。

若本机 pip 镜像尚未同步 `mcp`，可显式从 PyPI 安装：

```bat
python -m pip install -r requirements.txt --index-url https://pypi.org/simple
```

```bat
python scripts\listening_bridge.py status
python scripts\listening_bridge.py config
python scripts\listening_bridge.py mcp
python scripts\listening_bridge.py canvas list --query "分镜" --limit 20
python scripts\listening_bridge.py assets --query "人物"
python scripts\listening_bridge.py models --kind video --purpose image-to-video
python scripts\listening_bridge.py task list --limit 20
python scripts\listening_bridge.py skills-install --force
python scripts\listening_bridge.py skills-pack --output "%TEMP%\canvas-ops.zip" --force
```

`config` 输出通用 `mcpServers` JSON；`mcp` 是官方受控 stdio server。
13 个**磁盘工具**覆盖：服务状态、画布列表 / 读取 / 新建、追加节点、连线、节点小范围更新、
资产搜索、模型目录、统一生成任务提交、任务查询 / 列表 / 取消。它们改的是磁盘上的画布文件，
不需要页面在场；每个工具的参数与返回见 [`MCP-TOOLS.md`](MCP-TOOLS.md) 第三节。

默认只允许 `LISTENING_API_URL=http://127.0.0.1:3200`。要指向其它地址必须显式设置
`LISTENING_ALLOW_REMOTE=1`；不要把本机服务直接暴露公网，对外时先开「设置 → 常规 → 访问鉴权」
（HTTP Basic；`/api/mcp` 本身仍走 MCP 自己的 Bearer 令牌）。
可选 `LISTENING_API_TOKEN` 只作为请求头传递，不落盘；`LISTENING_TIMEOUT` 默认 20 秒。
REST 调用不跟随重定向。内置 Skill 在 `examples/skills/canvas-ops/`，安装后教 Agent
先读状态、再小范围改节点。工具映射、冲突处理、验证矩阵和后续路线见
`examples/skills/canvas-ops/CONTINUATION.md`。

### 实况桥：让 AI 直接编排你眼前这一屏

上面那 13 个工具改的是**磁盘上的画布 JSON**：看不见你还没保存的改动、看不见选区，
改完页面也不会动。**实况桥**补的是另一条路——外部 AI 的调用被推给正开着的那一屏画布，
在内存 state 上执行，改完立刻在屏幕上看见：

```text
WorkBuddy / MCP / CLI ──POST /api/live/tool（带令牌）──▶ 服务器
                                                       │  挑一屏在线页面
                                                       ▼
                                         SSE event: tool_call
                                                       │
                                       页面 canvas-live-bridge.js
                                       （改节点 / 连线 / 点生成，用 __h3 / __ab）
                                                       │
                        POST /api/live/result ◀────────┘  结果原样回给调用方
```

| 端点 | 谁在用 | 说明 |
|---|---|---|
| `GET /api/live/events` | 画布页 | SSE 长连接，下行 `hello` / `tool_call` / `ping`；断开即回收该页挂起的调用 |
| `POST /api/live/state` | 画布页 | 上报节点 / 连线 / 选区 / 视口（变化时 + 3 秒节流） |
| `POST /api/live/ping` | 画布页 | 回心跳。页面被强杀时 TCP 可能几分钟不报错，只有心跳能及时判死 |
| `POST /api/live/result` | 画布页 | 回传一次工具调用结果 |
| `POST /api/live/tool` | AI 客户端 | 执行一个实况工具，**必须带 `X-Live-Token`**（`data/live_bridge.json`） |
| `GET /api/live/status` | 两边 | 连了几屏（`clients` / `live_clients`）、当前目标是哪一屏、有哪些工具 |

- **21 个实况工具**：`canvas_state` / `canvas_selection` / `node_list` / `node_get` /
  `node_create` / `node_create_many` / `flow_create` / `node_update` / `node_move` /
  `node_resize` / `node_delete` / `link_nodes` / `node_select` / `node_focus` /
  `viewport_set` / `viewport_fit` / `node_generate` / `generation_status` / `canvas_open`。
  工具表唯一来源是 `app/live_spec.py`，页面执行器是 `static/js/canvas-live-bridge.js`。
  每个工具的参数与返回见 [`MCP-TOOLS.md`](MCP-TOOLS.md) 第四节。
- **读得到产物**：`canvas_state` / `node_list` 每个节点都带 `images`（最多 3 个地址）和
  `imageCount`。AI 建完流、点了生成之后，靠这两个字段判断「到底出没出片」，
  不用去猜任务状态。
- **界面上的媒体操作 MCP 也能调**（2026-11-25）：旋转 / 翻转 / 裁剪 / 截帧 / 插帧 /
  放大六类操作经 `canvas_agent_tool` 透传（`media.op` / `media.crop` / `media.frame` /
  `media.interpolate` / `media.upscale`），与页面右键菜单共用同一份实现（`__mt` 与
  h3-canvas 的 VOSR2 通道），产物一律落新节点、原素材不动。放大只支持图片
  （目标长边 = 原长边 × scale）；视频放大暂无工具，会对视频节点如实报错。
  参数见 [`MCP-TOOLS.md`](MCP-TOOLS.md) §4.7。
- **没有页面就明说**：没连页面时报「当前没有已连接的画布页面」；页面掉了（45 秒没心跳）
  报「已经掉线」；等了 30 秒一次心跳都没有就当场清掉死连接，下一次调用立刻失败，
  不会每次都白等半分钟。都不会退回去改文件假装成功。
- **失败要如实说**：页面自己拦下的情况（提示词空、引用素材对不上）会带着页面原话返回；
  如果只是「点了按钮但任务没起来」而页面上正好飘过别的任务的提示，就只说没起来，
  不把别人的提示当成这次的原因。
- **多屏能指定，且不会改错屏**：需要页面的工具都接受可选 `client_id`，返回值里也带着
  自己是哪一屏。传了一个不在线的 id 会**直接报错并列出可选屏**，绝不退回去改别的屏——
  静默换目标就是「看起来成功、其实建到用户另一张画布上」。只开一屏时留空即可。
- **服务要常驻**：桥住在画布服务里，服务一停就是「连不上画布服务」。用
  `python scripts\service.py` 管：`install` 装登录自启、`run` 后台起、`stop` 停、
  `status` 看端口 / 进程 / 自启项。也可以用 `start-service.bat` 手动起。

接进 WorkBuddy 一条命令（写 `~/.workbuddy/mcp.json`，已有条目不动，自动备份）：

```bat
python scripts\install_workbuddy_connector.py
python scripts\live_tools.py status        :: 自检：桥连了几屏
```

连接器包（市场元信息 / 图标 / Skill 说明）在 `connectors/workbuddy/`。
机制为页面连 SSE、服务端推 `tool_call`、页面执行后回传；桥并进 FastAPI 进程，
不单起 Node 服务，少一条跨进程连接和一套跨域令牌。
