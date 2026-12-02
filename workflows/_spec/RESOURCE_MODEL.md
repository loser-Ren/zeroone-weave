# 画布资源模型（resource spec v1）

每个节点不是「画布上的一个方块」，是**一个资源**。这份文档定义资源怎么分类、
模式怎么推导、第三方节点怎么接。机器可读版本是 `resource_model.json`，
代码是 `app/resource_spec.py`。

节点类型标准（`NODE_STANDARD.md`）回答「这个节点长什么样」；资源模型回答
「这个节点现在在干什么、产出算什么」。两份合起来才是完整的节点契约。

---

## 1. 为什么要这一层

改造前，一件「图片节点到底在文生图还是编辑」的事，散在四个地方：

| 位置 | 它知道什么 | 它不知道什么 |
| --- | --- | --- |
| `node_types.json` | 卡片长什么样、有哪些字段 | 节点此刻在干什么 |
| `gen_catalog` | 模型能干什么（`mode` / `purpose`） | 画布上的节点挂了谁 |
| `app_schema` | AI 应用的入参出参 | 画布节点 |
| `h3-canvas.js` 的 `runImage` | 真正怎么执行（按 `model.key` 硬分支） | 除了它自己，谁也不知道 |

后果很具体：

- 「编辑」是**模型的属性**（`isEditModel(m) => m.mode === 'edit'`），不是节点的事实。
  选了编辑模型却没连线 → 报错「需要一张底图」；选了文生图模型却连了参考图 →
  参考图只变成提示词里的 `<Picture 1>` 字样，图片并没有真的进模型。
- 节点没有「输入实参」这个概念（只有临时算的 `upstreamMedia`），所以没法在保存时
  说清「这个节点依赖什么」。
- 第三方节点只能占个位：类型描述里没有「怎么调」，装上去也不能跑。

资源模型把这三件事拆开：**类定义槽位 → 实例填值 → 模式由事实推导**。

---

## 2. 三层结构

```
resource（基类）          身份 / 位置 / 参数容器 / 运行态 / 产物 / 来源
├── media                版本池 + 最终版指针
│   ├── image            文生图 / 图片编辑 / 素材
│   ├── video            文生视频 / 图生视频 / 参考生视频 / 对口型
│   ├── audio            文本转语音 / 音色克隆
│   └── custom           ComfyUI / 外部 API / 插件（界面与调法自己声明）
├── text                 提示词手写来源，不触发生成
└── output               汇总容器，不生成
```

**槽位（slot） vs 字段（field）** 是这套东西的核心抽象：

- 类只声明「有哪些槽位」：`versions` / `final` / `prompt` / `refs` / `state`；
- 子类声明「槽位从哪个字段读」：图片的 `versions` 是 `images`，视频的是 `segments`，
  音频的是 `history`。

存量画布的字段名没法统一（改字段等于迁移所有人的数据），所以映射写在
`resource_model.json` 里，调用方只认槽位。加一种媒体类型时，只需要补一行映射。

每个槽位还标了角色，决定它怎么参与推导：

| 角色 | 含义 | 参与模式推导 |
| --- | --- | --- |
| `identity` | id / type / label | 否 |
| `geometry` | x / y / z / 卡片尺寸 | 否 |
| `param` | 用户可调参数 | 是（`params.*`） |
| `input` | 上游连进来的实参 | 是（`refs.*`） |
| `output` | 产物 | 是（`own.versions`） |
| `state` | running / error | 否 |
| `provenance` | 模型、工作流、参数快照 | 否 |

---

## 3. 模式由事实推导，不落盘

用户的原话是「有参考图片就是编辑，没有参考图片就是文生图」。这句话在代码里
必须是**规则**，不是散落的 if：

```json
"modes": [
  { "id": "asset", "label": "素材",     "when": { "model.exists": false } },
  { "id": "edit",  "label": "图片编辑", "when": { "refs.images": { "gte": 1 } },
    "requires": ["refs.ready.images", "params.prompt"] },
  { "id": "t2i",   "label": "文生图",   "when": {} }
]
```

三条规则读起来就是一句话：没绑模型是素材位；连了图就是编辑；其余是文生图。
数组**有序**，第一个命中的就是当前模式；最后一条 `when: {}` 兜底。

`when` 的语法是受控的，只支持字面量相等和 `{gte|lte|eq|in|exists}`。**故意不支持
表达式**：规则要在前后端各求一次值（后端出结果，前端只画），表达式迟早漂。

### 3.1 连线意图 ≠ 就绪产物

`refs.images` 数的是**连线**（用户连了就是想要它参与），`refs.ready.images` 数的是
**已有产物**的连线。分开是因为：

- 连了一个还没出图的节点 → 模式应该显示「编辑 · 等底图」，而不是退回「文生图」；
- 但真正提交前必须知道底图在不在 —— `requires` 用 `ready`。

所以 `resolve` 的输出同时给 `refs`、`missing`（缺哪些前置）、`conflicts`（冲突）。
缺参数只报缺口，**不降级换模式**：用户连了两张图却看到「文生图」比看到
「编辑 · 缺底图」更让人困惑。

### 3.2 模式不写进画布

同一份画布换个模型、删一条线，模式就该跟着变。存下来的 mode 迟早与事实不符。
`mode` 是 `resolve()` 的返回值，不是节点字段 —— 这一点和「导出只带非内置类型」
是同一个理由：别把今天的判断钉死进历史文件。

### 3.3 冲突

规则命中但前提不成立，就产出冲突，而不是静默继续：

| code | 级别 | 触发 |
| --- | --- | --- |
| `refs_ignored` | warn | 连了素材，但当前模式（文生图/文生视频）不吃素材 |
| `refs_required` | error | 编辑模式缺底图 |
| `refs_pending` | warn | 上游素材还没出结果 |
| `tool_mode_unsupported` | error | 绑的工具不支持当前模式（详见第 4 节） |
| `lipsync_needs_audio` | warn | 选了对口型模型但没接音频 |

`error` 是「现在点了也跑不了」，`warn` 是「能跑，但结果可能不是你想要的」。
前端角标按级别换颜色，画布扫一眼就知道哪些节点在等条件。

---

## 4. 工具绑定：这个节点拿什么跑

资源说「我是图片」，模式说「我在编辑」，真正干活的是**工具**（模型 / 工作流 /
云端接口）。绑定关系写在资源类里，一类型一条：

```json
"tools": {
  "field": "imageModel",
  "alternate": ["customModel"],
  "label": "图片模型",
  "catalog": "gen",
  "kinds": ["image"]
}
```

| 类 | 主字段 | 备选字段 | 候选来源 |
| --- | --- | --- | --- |
| `image` | `imageModel` | `customModel` | 生成目录 `kind=image` |
| `video` | `workflow` | `customModel` | `kind=video-h3` / `video-generic` |
| `audio` | `voiceModel` | `workflow` / `customModel` | `kind=audio` |
| `custom` | `tool` | `customModel` | 不查目录，由 `runtime.driver` 决定 |

主字段是「我用什么跑」，备选是「插件 / AI 应用接管」。同一个节点两个都写了，
**主字段优先**，另一个进 `tool.alternates` 如实报出来，不替执行器裁决。

### 4.1 三种键都能认出来

画布上同一个工具可能以三种形态存在，解析顺序固定：

| 存的形态 | 例子 | 命中方式 |
| --- | --- | --- |
| 短名（前端下拉的 key） | `imageModel: "krea2"` | `aliases` → `img/krea2-t2i` |
| 目录 id | `customModel: {"id": "h3/wf13-lossless"}` | `id` |
| 工作流文件名 | `workflow: "canvas/WF-13-h3-lossless-canvas.json"` | 反查条目的 `workflow` |

以前两套名字各走各的：画布存 `krea2`，目录 id 是 `img/krea2-t2i`，资源层查模型
永远是 `None`，能力校验全是空转。别名表就是为了让这一句对得上，新增模型时
**要么用目录 id，要么补一条 `aliases`**，别指望前端硬编码的 key 自己能匹配。

### 4.2 工具能力从事实推，不另抄一份

`tool_modes(tool)` 按优先级：

1. 工具声明了 `modes` → 用它，标 `modes_source: "declared"`；
2. 否则从 `endpoint`（`text-to-video` / `image-to-video`）与 `inputs`
   （吃不吃参考图 / 音频）推，标 `derived`；
3. 都推不出来 → 空列表，**不拦**（宁可不判，也别误伤）。

为什么不只手写：云端条目的 endpoint 本来就写着干什么，本地条目的 `inputs`
本来就写着吃不吃素材 —— 这些是执行器真正依赖的事实。只有特化工作流才需要
显式声明，因为「吃音频」推不出「只会对口型」（`wf14-lipsync` 就是这种）。

### 4.3 错配是 error，不是建议

| code | 级别 | 触发 |
| --- | --- | --- |
| `tool_unknown` | error | 主字段绑了目录里没有的工具 —— 点了必失败 |
| `tool_unknown` | warn | 备选字段找不到：交给插件 / AI 应用的，找不到还能跑 |
| `tool_mode_unsupported` | error | 工具不支持当前模式 |
| `tool_missing` | warn | 模式需要工具但没绑，会按默认项跑 |
| `tool_needs_config` | warn | 云端工具的 key 没配 |

「连了参考图 + 文生图模型」以前是**静默丢参考图**（只写进提示词 `<Picture 1>`，
图根本没进模型），现在画布上直接红角标 + `tool_mode_unsupported`。

### 4.4 候选清单

`POST /api/canvas/resources/tools` 返回按当前模式排好序的候选：可用的在前，
不可用的也列出来（`compatible: false` + `reason`）。每条带 `key`（画布字段里
存的短名）、`modes`、`needs_source`、`runnable`。

**换工具只读这一份清单。** 画布启动时把 `class=image` 的候选同步进 `IMAGE_MODELS`
（**没有本地副本**：拉不到就报错，不再退回一份迟早会过期的内置列表），dock 的
模型列表、右键菜单、参数面板都读同一份。加一个图片工具 = 目录加一条 + 声明
`request`，前端不用改。

`runnable` 是「画布能不能直接跑」：只有声明了 `request` 才组装得出请求体。
已接入的云端工作流（`custom/*`）走 `/api/gen/tasks` 那条通道，`runnable: false`，
不进画布的下拉。

### 4.5 参数落点（request）—— 工具自己知道怎么被调用

`modes` 说的是「能干什么」，`request` 说的是「怎么调」：

```json
"request": {
  "type": "krea2",
  "ops": ["base_lora"],
  "params": {
    "prompt": "1.text",
    "width":  "3.width",
    "height": "3.height",
    "seed":   "4.seed",
    "steps":  { "at": "4.steps", "const": 8 }
  }
}
```

`request.params` 的键就是调用方要递的值，值有三种写法：

| 写法 | 含义 |
| --- | --- |
| `"1.text"` | 取同名入参（`prompt` / `width` / `height` / `seed` / `source`），落到节点 1 的 `text` |
| `{ "at": "4.steps", "const": 8 }` | 常量：这个工作流的步数是工具属性，不是用户旋钮 |
| `{ "at": "203.scale_by", "from": "hqUpscale", "default": 1.5 }` | 取节点字段，没填用声明里的默认值 |

`params` 里出现 `source` 就表示这个工具要一张底图（编辑类），前端据此决定
「先上传再生成」。声明写错（落点不是 `节点号.输入名`、同时给 `from` 与 `const`、
没有 `workflow`）时 `gen_catalog` 加载就摘掉这份 `request` 并记一条 diag ——
目录还能用，这个工具会在组装时报 `tool_no_request`，而不是把参数丢进一个
不存在的节点号。

组装在服务端完成：`POST /api/canvas/resources/compose` 收
`{class, tool, node, values, refs}`，回 `{body, filled, missing, refs_used, tool}`。
`missing` 非空就是缺必填值，前端必须报出来，不许按默认值静默跑。

### 4.6 参考素材、基座与放大：同一个 request 出口

视频 / 音频 / 放大的参数落点同样在目录里，只是多了两类东西：**参考素材**和
**基座替换**。它们都是 `request` 的字段，不是执行器里的 if/else。

```json
"request": {
  "type": "minimax-h3",
  "params": {
    "prompt": "138.value",
    "duration": { "at": "132.value", "from": "duration", "default": 5 },
    "seed": "129.noise_seed",
    "aspect_ratio": "115.aspect_ratio",
    "megapixels": { "at": "115.megapixels", "from": "megapixels", "default": 0.7 }
  },
  "refs": {
    "images": {
      "slot": "136.ref_images.ref_image_{i}", "max": 9,
      "loader": { "class_type": "LoadImage", "input": "image", "id_base": 9000, "title": "参考图 {n}" }
    },
    "videos": {
      "slot": "136.ref_videos.ref_video_{i}", "max": 3,
      "loader": { "class_type": "LoadVideo", "input": "file", "id_base": 9040 },
      "via":    { "class_type": "GetVideoComponents", "input": "video", "id_base": 9050 }
    },
    "audios": {
      "slot": "136.ref_audios.ref_audio_{i}", "max": 3,
      "loader": { "class_type": "LoadAudio", "input": "audio", "id_base": 9060 }
    }
  },
  "clear_refs": ["images", "videos", "audios"]
}
```

| 键 | 作用 |
| --- | --- |
| `refs.<name>.slot` | 链接写进哪个槽位，`{i}` 是第几份素材 |
| `loader` | 每份素材新建一个加载节点，编号从 `id_base` 顺延 |
| `via` | 视频要先拆帧：加载节点再串一个 `GetVideoComponents` |
| `direct: true` | 不新建节点，直接把文件名写进模板里已有的节点（接续源视频 `900.file` 就是这种） |
| `drive` | 第 N 份音频改走别的槽位并顺带改参数：口型模板的 `drive_audio` + `audio_mode=lock_source` |
| `clear_refs` | 每次先把这些槽位的 `max` 个位置写成 `null` —— 模板里预置的素材文件名必须被顶掉 |

基座 / LoRA：

```json
"request": {
  "ops": ["base_lora"],
  "base_lora": { "unet": "8", "clip": "9", "lora": "13", "samplers": ["4"],
                 "match": { "unet": "krea2", "lora": "krea2|hina" } }
}
```

服务端按 `base_lora` 写到对应节点，并把采样器的 `model` 改接到新插的 `LoraLoader`
—— 只换 `unet_name` 不改采样器，LoRA 加了也不生效。`match` 决定「这个工具的基座
列表里该出现哪些权重」，前端不再按短名前缀猜模型族。

调用方只递值（和已上传的素材文件名）：

```json
POST /api/canvas/resources/compose
{ "class": "video", "tool": "canvas/WF-13-h3-lossless-canvas.json",
  "node": {...}, "values": { "prompt": "...", "aspect_ratio": "16:9 (Widescreen)",
                             "duration": 5, "megapixels": 0.7, "seed": 42 },
  "refs": { "images": ["ref-a.png"], "audios": ["voice.wav"] } }
```

`type`（`minimax-h3` / `longcat-voice` / `vosr2-image` / `seedvr2`）也由目录给，
前端不再写 `type: isVideo ? 'vosr2-video' : 'vosr2-image'` 这种分支。

### 4.7 面板档位是数据，不是代码

`GET /api/canvas/resources/ui` 一份返回面板需要的所有形态数据：

| 字段 | 来源 |
| --- | --- |
| `aspects` / `image_aspects` | 默认视频工具的 `params.aspect_ratio.options`（契约枚举全文）+ 按比例算的图标 |
| `megapixels` / `duration` / `image_long_edges` / `image_counts` | `workflows/_spec/canvas_ui.json` |
| `refs` | 默认视频工具的 `capabilities.ref_slots` |
| `seed_max` | 目录里视频 / 音频工具的 `params.seed.max` |
| `node_categories` / `layout_presets` | `canvas_ui.json` |
| `defaults` | 目录的默认视频工具、默认音频工具、默认图片工具、接续模板（含源视频落点） |

前端启动时 `await loadUiSpec()`（首帧之前），失败就 toast 报错 —— **没有本地副本**。
加一档清晰度、改一个默认模板、加一个素材分类，改 `canvas_ui.json` 或目录即可。

### 4.8 门禁

`python scripts/hardcode_audit.py` 按类别扫「本该是数据、却写成了代码」的地方：
`workflow`（工作流文件名字面量）、`node_id`（`'136': {...}` 这种节点号落表）、
`model_list`（模型/工具/档位清单）、`endpoint`（写死的本地地址/绝对路径）。
`--check` 是门禁（基线只减不增），`tests/test_core.py::HardcodeGateTests` 已把它
接进单测。

整份文件是数据层或纯界面形态的，用头注释声明豁免，理由写在注释里：

```
# hardcode-audit: data-layer —— 本文件就是那份数据（目录/档位/绑定表）
/* hardcode-audit: ui-form —— 主题/形状/按钮档是渲染细节 */
```

---

## 5. 自定义节点：只声明怎么调，不带代码

第三方节点（ComfyUI 工作流、外部 API、插件）继承 `custom`，语义上仍是媒体资源
（有版本池、有最终版）。要额外声明两样东西：

### 5.1 ui —— 界面怎么排

```json
"ui": {
  "sections": [
    { "title": "输入", "fields": ["prompt", "acme.strength"] },
    { "title": "参考", "fields": ["refs"] }
  ]
}
```

`sections` 只决定**分组与顺序**，控件类型来自字段的 `type`
（text / textarea / number / int / bool / select / media / model / aspect / json）。
不允许带 HTML 或 JS —— 这是安全边界，也是可导出的前提（一段脚本没法塞进 JSON 契约）。

确实需要任意界面时，用 `ui.frame = "plugin://<appid>/<page>"`，由插件宿主用 iframe
加载，画布这边只留占位卡片。**节点卡片本身永远由基线渲染**（R3）。

### 5.2 runtime —— 怎么调

```json
"runtime": {
  "driver": "comfyui",
  "workflow": "canvas/WF-02-edit-single.json",
  "bind": {
    "params.prompt":   { "node": "10", "input": "prompt" },
    "params.strength": { "node": "13", "input": "denoise" },
    "refs.images[0]":  { "node": "1",  "input": "image", "upload": true }
  },
  "outputs": [ { "node": "15", "kind": "image", "slot": "versions" } ]
}
```

`workflow` 是**相对 `workflows/` 的路径**（和 `canvas-comfy-tasks` 的
`workflow_json` 同一个口径），写的是子目录下那段相对路径：上传条目在
`workflows/imported/` 下，声明里就写成 `imported/<slug>.json` 这一段
（`canvas/` 层已随内置模板退役）。

三种驱动：

| driver | bind 指向 | 执行 |
| --- | --- | --- |
| `comfyui` | 工作流节点号 + 输入名 | 组装成 `canvas-comfy-tasks` 请求体，前端复用基线的提交/轮询/回写 |
| `http` | 请求体字段名 | 前端直接打 `endpoint`，响应按 `outputs[].json` 取 |
| `plugin` | 插件处理函数 | 只回 `handler`，由插件宿主页执行；服务端与画布都不跑别人的代码 |

`bind` 的键必须以 `params.` 或 `refs.` 开头：这样「参数从哪来」永远可追溯，
也不会有人把绑定键写成一句表达式。键不存在、缺 `node`/`input`、`outputs` 为空，
校验时就拒 —— 而不是等到用户点生成才报错。

`refs.images[0]` 这类带 `upload: true` 的绑定，执行前会先把素材传进 ComfyUI，
把 URL 换成文件名再填 —— 这一步是执行细节，不写进声明。

**安装/导入只校验契约，不解析、不执行 workflow 内容。** 工作流的可执行性是执行器
的事；节点契约只负责说清楚「拿什么参数、填到哪、结果算谁的」。

执行侧的落点：

- 后端 `resource_spec.build_runtime_request()` 只做映射（参数 + 参考素材 → 请求体），
  由 `POST /api/canvas/resources/compose` 暴露；
- 前端 `static/js/canvas-custom-node.js` 按 `ui.sections` 渲染参数区、接管生成按钮，
  `comfyui` 驱动复用基线的 `waitTask / pickOutputs / uploadToComfy` 通道；
- 卡片本身仍由基线画（R3），补丁只加参数区与执行入口。

所以「自定义节点能不能跑」不取决于前端认识它，而取决于声明全不全：`ui` 决定
用户能填什么，`runtime.bind` 决定填的东西去哪，`outputs` 决定产物算谁的。

### 5.3 modes —— 自定义节点自己的模式（可选）

资源类给的是这一类资源的默认模式链（`custom` 只有 `invoke` 兜底）。一个 ComfyUI
节点往往自己就分「文生 / 吃参考图」两种用法，这时在类型声明里写 `modes`，
写法与类里的完全一致，**整段替换**类的模式链（不是追加）：

```json
"modes": [
  { "id": "transfer", "label": "风格迁移", "when": { "refs.images": { "gte": 1 } },
    "requires": ["refs.ready.images", "params.prompt"], "produces": ["image"] },
  { "id": "t2i", "label": "纯文生", "when": {}, "requires": ["params.prompt"] }
]
```

校验会拒绝两件事：`when` 里用了不支持的比较符，以及**最后一项不是无条件兜底**
（没有兜底就等于有些时候算不出模式，宁可写错时立刻报）。

完整可跑的示例在 `examples/custom-node.json`：复制到
`<SIMPLE_HOME>/data/canvas-node-types/` 就出现在类型目录里。

---

## 6. 接口

```
GET  /api/canvas/resources                 类目录（继承已展开，含槽位、工具绑定与规则）
GET  /api/canvas/resources/<class>         单个类；未知类给 404 + 可用列表
POST /api/canvas/resources/resolve         整张画布试算：{canvas_id} 或 {nodes, connections}
GET  /api/canvas/resources/ui              面板形态数据：画幅/清晰度档/尺寸档/分类/
                                           布局/默认工具/槽位上限（前端启动拉一次）
POST /api/canvas/resources/tools           某节点可换的工具：{node_id, canvas_id|nodes}，
                                           或只给 {class, mode} 按类型查
POST /api/canvas/resources/compose         组装一次调用的请求体：
                                           {class, tool, node, values}（生成目录）
                                           或 {class: "custom", type_id, node, refs}（自定义节点）
POST /api/canvas/resources/validate        自定义节点自查：{ui, runtime}
```

`resolve` 是纯函数，不改任何数据。前端拿它画角标；执行器拿它做生成前体检；
第三方拿它验自己的节点声明。

节点类型目录（`/api/canvas/node-types`）现在每项都带 `resource`、`resource_chain`、
`slots`，所以「这是哪种资源、槽位从哪读」不用再查第二份文档。

---

## 7. 加一种资源，走哪条路

| 场景 | 做法 |
| --- | --- |
| 现有类型的字段改名 | 只改 `resource_model.json` 的槽位映射；调用方不动 |
| 新加一种媒体类型（如 3D） | 加一个类继承 `media`，声明 `produces` 与槽位映射，再在 `node_types.json` 里挂上 |
| 第三方 ComfyUI 节点 | 类型声明里写 `resource: "custom"` + `ui` + `runtime`，用 `/resources/validate` 自查 |
| 想让节点有多种模式 | 在类或类型里加 `modes` 规则；**规则写在数据里，不写进前端** |
| 新增一个可选工具（模型 / 工作流） | 进生成目录并补 `aliases`（画布短名）；特化能力就写 `modes` |

---

## 8. 红线

- **`mode` 不落盘**：它是推导结果，不是配置。
- **槽位映射写在数据里**：不许在 Python / JS 里再写一份 `if type == 'video'` 的字段名判断。
- **自定义节点不带可执行代码**：脚本要么在 ComfyUI 工作流里，要么在插件宿主里。
- **不因为资源模型改基线渲染**（R3）：角标走伪元素；真要自定义卡片，等基线开渲染钩子。
- **冲突不静默**：宁可多一条 warn，也不要让用户以为参考图生效了其实没生效。
- **工具名字只有一份真相**：画布存的短名必须能在目录里解析出来（`id` / `aliases` /
  `workflow` 三选一），前端不许再维护第二份清单。
