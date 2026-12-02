---
name: canvas-ops
description: Operate a local storyboard canvas service through its CLI or MCP tools. Use for canvas inspection, node edits, connections, assets, model lookup, and generation tasks.
---

# 画布接入 Skill

## 什么时候用

用户需要查看或修改本机画布服务里的内容：列出画布、读取节点、追加节点、连线、改提示词、搜资产、查模型、提交生成任务。

## 前置检查

```bat
python scripts\listening_bridge.py status
```

确认两件事：

1. 本机画布服务在线；
2. ComfyUI 执行端在线（**只有提交生成时才必需**）。

## MCP 接入

两种接法，工具完全一样（13 个磁盘工具 + 19 个实况工具 = 32 个）。

**HTTP（推荐）**

「设置 → 常规 → MCP 服务」里复制现成 JSON（任一页面 `Ctrl + ,` 叫出设置）。地址 `http://127.0.0.1:3200/api/mcp`，带 `Authorization: Bearer <令牌>`。

| 默认值 | 说明 |
| --- | --- |
| **开启** | 关掉后端点回 404 |
| **允许写** | `read_only` 是可选兜底，打开后写工具连 `tools/list` 都不出现 |
| **令牌必填** | 可一键换新，旧的立刻失效 |
| **只听本机** | 要局域网访问得显式开 `allow_lan` |

**stdio**

```bat
python scripts\listening_bridge.py config
```

不需要打开服务端开关。输出的配置用当前 Python 解释器起 `scripts/listening_bridge.py mcp`。stdio 模式下 stdout 属于协议通道，不要拿来打日志。首次使用先装 `requirements.txt`。

## 先分清两套工具

| 场景 | 用哪套 | 改的是什么 |
| --- | --- | --- |
| 用户画布页开着 | 实况工具（`canvas_state` / `node_update` / `link_nodes` / `node_generate`…） | 页面内存 state，用户立刻看见 |
| 用户没开页面 | 磁盘工具（`canvas_get` / `node_add` / `node_patch` / `node_connect`） | 磁盘上的画布 JSON |

实况工具在没页面时会明确报「当前没有已连接的画布页面」——这时**先 `canvas_open`**，不要退回磁盘工具硬写（会覆盖用户未保存的改动）。

## 磁盘工具（13 个）

**读**：`listening_status`、`canvases_list`、`canvas_get`、`assets_search`、`models_list`、`task_get`、`task_list`

**写**：`canvas_create`、`node_add`、`node_connect`、`node_patch`、`generation_submit`、`task_cancel`

完整参数见仓库 `docs/MCP-TOOLS.md` 第三节。

## CLI 快捷操作

```bat
python scripts\listening_bridge.py canvas list
python scripts\listening_bridge.py canvas get <canvas_id>
python scripts\listening_bridge.py assets --query "人物" --limit 10
python scripts\listening_bridge.py models --kind image
python scripts\listening_bridge.py task list --limit 20
python scripts\listening_bridge.py task get <task_id>
```

## 安全规则

1. 默认只访问 `127.0.0.1:3200`；不要建议用户把服务暴露到公网。要指其它地址必须显式设 `LISTENING_ALLOW_REMOTE=1`，且调用方自己加鉴权。
2. 读取类操作可直接执行。
3. 新建 / 修改 / 连线 / 生成前，先向用户说明将改哪台画布、提交哪个模型。
4. 改节点只用 `node_patch`，**不要整份覆盖画布 JSON**。
5. API Key / 令牌不写入 Skill、仓库或对话记录。
6. `node_patch` 只接受白名单字段；收到 409 时重新 `canvas_get`，基于新版本再改。
7. `task_cancel` 是**请求**取消，不代表执行端已立即停止；云端/外部任务取消后平台侧仍会计费。

## 推荐流程

1. `canvases_list` 找画布 → `canvas_get` 读节点与连线；
2. `node_patch` 改提示词，或 `node_add` / `node_connect` 补流程；
3. 提交前用 `models_list` 确认 `model_id` 与它认的参数/槽位；
4. `generation_submit` 后**不要假设立即完成**，用 `task_get` 轮询或 `task_list` 找最近任务；
5. 需要停止时先说明原因，再 `task_cancel`。

## 常见错误

| 报错 | 真因 | 处理 |
| --- | --- | --- |
| `参数 X 不存在` | 该模型契约没开放这个参数 | 从 `models_list` 的 `params` 里选，别猜键名 |
| 参考数量超限 | 超过 `inputs.*.max` | 减少引用或换模型 |
| 404 | 画布 id 错 / 在回收站 | `canvases_list` 重新拿 id |
| `当前没有已连接的画布页面` | 用了实况工具但没页面 | 先 `canvas_open` |

维护口径与后续路线见同目录 `CONTINUATION.md`。
