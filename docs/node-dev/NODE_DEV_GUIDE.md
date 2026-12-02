# 节点与插件开发指南（端到端主线）

> 从零到上架的完整路径。字段/错误码速查见 [`SCHEMA_REFERENCE.md`](./SCHEMA_REFERENCE.md)，AI 用 [`AI_CONTRACT.md`](./AI_CONTRACT.md)。
> 权威源码：`app/node_spec.py`（类型校验）、`app/resource_spec.py`（运行时）、`app/import_guard.py`（沙箱）、`app/plugin_v2.py`（插件）。

## 目录

1. [心智模型：一个节点是什么](#1-心智模型一个节点是什么)
2. [开发前准备](#2-开发前准备)
3. [路径 A：纯展示节点（不生成东西）](#3-路径-a纯展示节点不生成东西)
4. [路径 B：自定义生成节点](#4-路径-b自定义生成节点)
5. [路径 C：配方工具包（workflowInline 思路）](#5-路径-c配方工具包workflowinline-思路)
6. [路径 D：渠道插件 v2（带界面）](#6-路径-d渠道插件-v2带界面)
7. [bind 实操：参数怎么映射到执行端](#7-bind-实操参数怎么映射到执行端)
8. [打包、安装与上架](#8-打包安装与上架)
9. [使用说明（终端用户视角）](#9-使用说明终端用户视角)
10. [兼容与版本](#10-兼容与版本)
11. [沙箱与红线](#11-沙箱与红线)
12. [排错](#12-排错)

---

## 1. 心智模型：一个节点是什么

一个画布节点 = **一段纯数据描述**，说清四件事：

| 部分 | 作用 | 类比 |
|---|---|---|
| `id / label / kind / card` | 谁、叫什么、长什么样 | 身份 |
| `ports` | 能接什么、能吐什么（连线语义） | 接口 |
| `fields` | 卡片上有哪些可调字段 | 表单 |
| `runtime`（可选） | 点执行时调用什么、参数怎么映射、产物算什么 | 行为 |

**关键不变量**（来自 `node_spec.py:19-20`）：类型描述只用来"认识"节点，不用来"裁剪"节点。未声明字段原样保留，未知类型兜底成 generic —— 所以导出导入不会丢数据。

**四种扩展形态**（选错路会事倍功半）：

| 形态 | 有无 runtime | 有无界面 | 适合 |
|---|---|---|---|
| 纯展示节点 | 无 | 卡片即界面 | 笔记、说明、占位 |
| 自定义节点 | comfyui/http/plugin | 卡片 + 字段面板 | 生成图/视频/音频 |
| 配方工具包 | http（配方驱动） | 卡片 + 可选增强 | 换配方不动主程序 |
| 渠道插件 v2 | 独立 iframe 应用 | 自带完整 UI | 小工具、配置面板、数据应用 |

---

## 2. 开发前准备

```bash
# 服务（非 reload 模式，改 .py 后必须重启；静态 js/css 实时生效）
./.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 3200

# 一键自测工具（本手册配套，见 TESTING.md）
python scripts/node_kit_check.py <manifest.json>

# 权威校验接口（不装也能验声明）
curl -X POST http://127.0.0.1:3200/api/canvas/node-types/validate \
  -H "Content-Type: application/json" --data-binary @<节点声明.json>
```

**命名规约**（违反直接拒）：
- id 首字符小写字母，可含 `.` `_` `-` 分段，≤64；本机扩展**必须带点**（`acme.xxx`）
- 插件声明的类型用 `<appid>.` 前缀
- 扩展字段用 `x-` 前缀（如 `x-compose`，≤24 位小写字母/数字/连字符），会原样透传到前端

---

## 3. 路径 A：纯展示节点（不生成东西）

**模板**：`examples/node-kit/minimal-display/manifest.json`（可直接复制改 id）。

最小声明（无 `runtime`，靠 `x-` 告诉前端怎么画）：

```json
{
  "format": "storyboard-node-types",
  "version": 1,
  "types": [{
    "id": "acme.note",
    "label": "我的笔记",
    "kind": "asset",
    "card": "generic",
    "ports": {"in": ["text"], "out": ["text"]},
    "caps": [],
    "fields": [
      {"key": "prompt", "type": "textarea", "label": "正文"},
      {"key": "title", "type": "text", "label": "标题"}
    ],
    "x-render": "markdown",
    "x-icon": "note",
    "x-size": [380, 260],
    "x-sample": "# 初始正文\n双击卡片编辑"
  }]
}
```

要点：
- 没有 `runtime` → 不进执行链，纯展示
- `x-render`/`x-icon`/`x-size`/`x-sample` 是前端渲染约定，**不是脚本**（见 `SCHEMA_REFERENCE.md` 的 x- 键表）
- 正文放 `prompt` 字段，随画布导出导入自动跟随

**上架**：把文件放到 `<SIMPLE_HOME>/data/canvas-node-types/`，刷新画布即可；或走 §8 的安装 API。

---

## 4. 路径 B：自定义生成节点

会生成资源的节点必须写 `runtime`（`app/resource_spec.py:validate_runtime`）：`driver` + `bind` + `outputs`。

### 4.1 三种 driver 怎么选

| driver | 执行端 | 必填 | 前端行为 |
|---|---|---|---|
| `comfyui` | 本机/远程 ComfyUI 工作流 | `workflow`（路径）、bind 项带 `node`+`input` | POST `/api/canvas-comfy-tasks`，等待任务 |
| `http` | 同源 HTTP 端点 | `endpoint` 以 `/` 开头、bind 项带 `body` | `fetch(endpoint)`，等返回写回 |
| `plugin` | 插件页 | `handler` | 前端仅 toast，**由插件页接管执行** |

> ⚠️ 端点口径不一致（务必注意）：`resource_spec` 校验时允许 `http(s)://` 完整地址，但**导入沙箱和前端执行只接受 `/` 开头的同源路径**。要真能跑，就写 `/api/...`。

### 4.2 路径 B：自定义生成节点

**comfyui 驱动示例**（完整字段见 `examples/custom-node.json`）：

```json
"runtime": {
  "driver": "comfyui",
  "workflow": "imported/my-workflow.json",
  "bind": {
    "params.prompt":  {"node": "6", "input": "text", "upload": true},
    "refs.images[0]": {"node": "12", "input": "image"}
  },
  "outputs": [{"kind": "image", "slot": "versions"}]
}
```

**http 驱动示例**（模板 `examples/node-kit/http-tool/`）：

```json
"runtime": {
  "driver": "http",
  "endpoint": "/api/canvas/tools/compose",
  "bind": {
    "refs.videos":    {"body": "clips"},
    "params.subtitle":{"body": "subtitle", "optional": true}
  },
  "outputs": [{"kind": "video"}, {"kind": "image"}]
}
```

### 4.3 outputs 产物写回规则

`canvas-custom-node.js:writeBack()` 按 `kind` 从执行结果取产物：
- `image` → 追加到 `n.images` 与 `n.history`，更新 `finalUrl`
- `video` → `n.url = videos[0]`
- `audio` → 仅当 `n.url` 为空时写
- 产物数为 0 → 报"任务成功但没有产物（检查 runtime.outputs 的声明）"

---

## 5. 路径 C：配方工具包（workflowInline 思路）

**适用场景**：想让"做什么"随节点/zip 走，换配方不改主程序。这是你旧版 `storyboard-canvas-lite` 的 `workflowInline` 思路在画布工具包上的落地。

**三段式**：
1. **配方随节点走**：配方写进 `node["x-compose"]`，借 `node_spec` 的 `x-` 透传到前端节点声明
2. **前端通用驱动**：`canvas-compose-card.js` 读配方识别/驱动，不写死 tool id / endpoint / 文案 / steps
3. **后端解释执行**：`api_compose` 按 `body.steps` 白名单 op 顺序执行

**配方放在两个位置**（都消毒后透传）：
- `node["x-compose"]` —— 前端卡片识别与 UI 文案、`steps`、`toolId`、`videoExts`
- `recipe` —— 后端执行器读取 `steps`、`subtitle_style`

**steps op 白名单**（`app/import_guard.py` / `routes_canvas_tools.py`）：

| op | 参数 | 默认 | 行为 |
|---|---|---|---|
| `normalize` | （读 body 的 resolution/fps） | keep / 24 | 逐片缩放/补边/统一帧率 |
| `join` | `mode`: `concat`/`xfade`/`auto`；`duration` | auto / 0.5 | 拼接或交叉淡化 |
| `subtitle` | `text`、`style` | 读 body/配方 | 字幕按片长均分烧录 |
| `cover` | `at` | 0.5 | 抽一帧做封面图 |

字符串写法兼容旧包：`normalize` / `concat` / `xfade` / `concat|xfade` / `subtitle` / `cover`。对象写法支持带参数：`{"op":"join","mode":"xfade","duration":0.8}`。非法步会被丢弃并记日志，全书无有效步则回落默认流程。

**版本**：工具包 `version` 支持 `1`（旧字符串 steps、无 x-compose）和 `2`（对象 steps + x-compose）。`'version': 2` 才能用完整配方解耦。

完整范例：`dist/canvas-tool-video-compose/manifest.json`（视频合成台，相对发布根目录）。

---

## 6. 路径 D：渠道插件 v2（带界面）

**何时用**：要做完整交互界面、要读写本机数据/配置、要提交生成任务、要做设置面板 —— 用插件，不要把逻辑塞进节点字段。

**契约要点**（`app/plugin_v2.py`）：
- manifest `version: 2`、`appid` 唯一（冲突需显式覆盖）
- `entry`: `ui/<名>.html`（前端文件全在 `ui/` 下）
- `config/` 下至少一份 `.json` 默认配置
- `permissions` ⊆ 10 项白名单：`data.read/write`、`config.read/write`、`gen.models.read`、`gen.tasks.submit/read`、`apps.import/list/revoke`
- `registration` 只写 `key_env`（环境变量名），**不写密钥明文**
- 禁止 `script/python/backend/entrypoint`（`BACKEND_KEYS`）——插件只带纯前端

**沙箱**：iframe `sandbox="allow-scripts allow-forms"`（无 allow-same-origin → opaque origin），资源带 CSP `connect-src 'none'`，只能经 postMessage 桥访问授权方法。插件页面**不能**直接 fetch 外网或直接读主站数据。

**模板**：`examples/node-kit/plugin-node/`；完整可跑范例 `examples/plugins/comfyui-console/`（含 ui/config）。

**打包**：`python scripts/pack_plugin.py examples/plugins/<id>` —— 会自动调 `plugin_spec.inspect_zip()` 自检。

---

## 7. bind 实操：参数怎么映射到执行端

`bind` 把"节点上的东西"映射到"执行端的入参"。键必须以 `params.`（卡片字段）或 `refs.`（连线素材）开头。

### 7.1 取值来源（`resource_spec.py:_bind_value`）

| 键写法 | 来源 |
|---|---|
| `params.<field_key>` | 节点的 `params[field_key]`，找不到再退到 `node[field_key]` |
| `refs.images` / `refs.videos` / `refs.audios` | 连线上游该类型素材的 URL 列表 |
| `refs.images[0]` | 其中第 0 个（下标从 0 起） |

上游素材由 `canvas-custom-node.js:collectRefs()` 从 `H.upstreamMedia(n.id)` 收集，按 video/audio/其他 分三桶。

### 7.2 落点（按 driver 不同）

| driver | 落点字段 | 结果 |
|---|---|---|
| `comfyui` | `node` + `input` | `params[node][input] = value`，写进工作流 JSON |
| `http` | `body` | `json[body] = value`，放进 fetch 的 JSON body |

### 7.3 常用修饰键

| 键 | 用在哪 | 作用 |
|---|---|---|
| `optional: true` | bind 目标 | 空值不算缺失，不阻塞执行 |
| `upload: true` | refs 项（comfyui） | 把 refs URL 先上传成 ComfyUI 文件名再填入 |
| `clear_refs` | 工作流模板参数 | 先把指定槽位写 null，避免上次的参考素材混入 |
| `direct` / `via` / `drive` | 工作流模板参数 | 素材直接写槽位 / 经中转节点 / 指定专用槽位（详见 `RESOURCE_MODEL.md`） |

**排错**："缺少参数：refs.videos" 说明上游没收到视频。自定义节点用 `collectRefs` 的标准分桶；配方卡片可用 `x-compose.clipSources` 声明从 `segments[].result` / `url` / `images[]` 等多形态里抽视频。

---

## 8. 打包、安装与上架

### 8.1 三条安装路径（按形态选）

| 形态 | 安装方式 | 落点 |
|---|---|---|
| 节点类型声明 | ① 画布「添加节点 → 上传节点类型」；② 复制到 `<SIMPLE_HOME>/data/canvas-node-types/`；③ `POST /api/canvas/node-type-pack/install` | 扩展目录 |
| 工具包 zip | `POST /api/canvas/tools/install`（multipart `file`） | `<SIMPLE_HOME>/data/canvas-tools/<id>/` |
| 渠道插件 zip | `POST /api/channel-plugins/install`（可先 `confirm=0` 预览） | 插件数据目录 |

### 8.2 上架验证清单（装完必做）

```bash
# 1) 安装 API 返回 ok + installed，且 rejected 为空
curl -s -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/install \
  -H "Content-Type: application/json" --data-binary @manifest.json

# 2) 节点类型目录能读到
curl -s http://127.0.0.1:3200/api/canvas/node-types | grep '<你的 id>'

# 3) 打包插件（插件形态）
python scripts/pack_plugin.py examples/plugins/<id>

# 4) 回归测试
python tests/test_core.py
```

然后打开画布：添加节点菜单出现 → 新建节点 → 连线 → 执行 → 有产物。导出画布再导入，节点数据与类型定义都在 → 上架完成。

### 8.3 分享给别人

给对方节点声明文件/zip 即可。整机搬迁用「导出全部」，扩展类型定义会一起带上。不存在"提交到市场审核"这一步。

### 8.4 下架：禁用与卸载（开发期最常用）

调试新节点时，「禁用」比卸载顺手得多 —— 它不动文件，改一次声明再恢复就能看到效果。

```bash
# 禁用：从菜单收起，已有节点不再被接管（不执行），文件保留
curl -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/<type_id>/disable
# 恢复
curl -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/<type_id>/enable
# 卸载：删类型文件 + 清禁用记录 + 连带删关联工具包配方
curl -X DELETE http://127.0.0.1:3200/api/canvas/node-type-pack/<type_id>
```

界面入口在「添加节点」菜单里：每个自定义节点右侧 `⊘`（禁用）和 `×`（卸载），禁用过的收在「已禁用」分组里，点条目即恢复。

三条容易踩的坑：

1. **禁用不等于删文件**，`data/canvas-node-types/<id>.json` 一直在。别看到文件还在就以为没生效 —— 状态在 `.disabled.json` 里。
2. **禁用后导出画布仍带完整声明**。这是刻意设计：禁用是「我这台先不上架」，不是「这个类型不存在」。换台机器装上照常用。
3. **插件声明的类型不能用这个接口禁用**（400 `plugin_managed`），请到插件管理里停用插件 —— 两套开关并存分不清哪个生效。

> 详细对照表（含已有节点表现、数据是否丢失、恢复方式）见 [`INDEX.md` 的下架一节](./INDEX.md#下架禁用还是卸载别删错东西)。

---

## 9. 使用说明（终端用户视角）

- **添加**：画布工具栏「添加节点」→ 选类型 / 上传声明文件
- **连线**：拖动节点端口连线；有 `ports.in` 的节点只接受对应类型素材
- **调参**：选中节点，右侧面板按 `fields` 生成控件（文本/数字/开关/下拉等）
- **执行**：有 runtime 的节点点执行按钮；配方节点（如视频合成台）连线后自动生成
- **产物**：图片进 `n.images` 与历史，视频进 `n.url`；可在节点上查看/继续连接
- **导出**：单画布导出或全部导出，节点数据随画布走

---

## 10. 兼容与版本

- 节点类型格式 `format=storyboard-node-types`、`version=1`，长期稳定
- 工具包 `format=storyboard-canvas-tool`，`version∈{1,2}`（白名单，不是 `!=VERSION`），新旧互装
- 旧字符串 steps 与新对象 steps 都可执行；`concat` / `xfade` / `concat|xfade` 自动映射到 `join` 的 mode
- 未知字段一律透传（"认识但不裁剪"），所以新代码读旧画布、旧代码不认识新字段都不会崩
- ⚠️ 不要引用已退役的 `canvas/WF-*.json` 工作流路径；上传的工作流在 `workflows/imported/`，声明写 `imported/<slug>.json`

---

## 11. 沙箱与红线

导入的东西默认**不可信**。`app/import_guard.py` 是统一安全闸门：

| 攻击面 | 防护 |
|---|---|
| 路径穿越 / 盘符 / UNC / NUL | 归档语义归一化 + resolve 二次校验 |
| zip 炸弹 | 压缩 8MB / 解压 64MB / 256 项 / 压缩比 200 |
| 脚本字段 | 递归拒 10 个脚本键（`script/backend/hook/...`） |
| 外链 endpoint | 强制 `/` 开头同源路径（前端也拦一道） |
| 字幕样式注入 ffmpeg | 拒引号/反斜杠/控制字符 |
| 超长/深嵌套 | 深度 12、单值 4096、键数 512 |
| 工作台页面同源挂载 | 已禁用：`/tools/<id>` 与 `/ui/` 恒 410 |

**红线**（违反即拒或另需授权）：R3 不改基线代码适配节点；R18 插件必须 iframe、不给 allow-same-origin、只走 postMessage、不带后端代码/CDN；R19 路径越界校验、密钥只存环境变量名与哈希。

> 已知边界：workflowInline 任意 ComfyUI 图执行（如 `LoadImage` 路径穿越、未知 `class_type`）属既有机制，审计列为高危但未改；若要做需单独加固（class_type 白名单 + 关闭整节点注入）。

---

## 12. 排错

常见错误码与症状见 [`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md) 与 [`AI_CONTRACT.md` 第三节](./AI_CONTRACT.md#三错误码--修法ai-自愈表)。

最快定位法：

```bash
# 声明层校验（会告诉你是 bad_id / bad_field / bad_bind ...）
curl -X POST http://127.0.0.1:3200/api/canvas/node-types/validate \
  -H "Content-Type: application/json" --data-binary @<声明.json>

# 运行时层校验
curl -X POST http://127.0.0.1:3200/api/canvas/resources/validate \
  -H "Content-Type: application/json" -d '{"runtime":{...}}'

# 一键全检（本手册配套）
python scripts/node_kit_check.py <manifest.json>
```

诊断日志：`app/diag.py` 记 `canvas_tools.steps_dropped` 等事件；服务日志在 `logs/`。
