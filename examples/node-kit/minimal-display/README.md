# 模板：纯展示节点（不生成东西）

## 用途

一张可编辑的 Markdown 笔记卡，用来在画布上写字、做分镜说明、临时占位。**没有 runtime，不调用任何执行端**，所以最安全、最容易上架。

## 怎么用这个模板

1. 复制整个目录：
   ```bash
   cp -r examples/node-kit/minimal-display  <SIMPLE_HOME>/data/canvas-node-types/acme.note
   ```
2. 改 `manifest.json`：
   - `id`：`acme.note` → 你的命名空间（**必须带点**，如 `studio.my-note`）
   - `label`：卡片显示名
   - `x-icon` / `x-size` / `x-sample`：图标、初始尺寸、初始正文
   - `fields`：要加几个输入框就加几项（key 字母开头，≤32 位）
3. 自检：`python scripts/node_kit_check.py <改后的 manifest.json>`
4. 刷新画布 →「添加节点」找到它。

## 三种安装方式

| 方式 | 操作 |
|---|---|
| 画布上传 | 工具栏「添加节点 → 上传节点类型…」选 manifest.json |
| 放目录 | 复制到 `<SIMPLE_HOME>/data/canvas-node-types/`，刷新 |
| API | `POST /api/canvas/node-type-pack/install`，Body 为 manifest 内容 |

## 关键字段

| 字段 | 说明 |
|---|---|
| `x-render: markdown` | 卡片正文按 Markdown 渲染（先转义再套标签，链接只放行 http(s)） |
| `x-icon` | 卡片图标名 |
| `x-size: [宽, 高]` | 新建时的卡片尺寸 |
| `x-sample` | 新建时的初始正文 |
| `fields[].key` | 面板上生成的输入框；正文约定用 `prompt` |
| 无 `runtime` | 不进执行链，纯展示 |

## x- 键不是脚本

`x-` 前缀字段只是"给实现方看的说明数据"，前端读取后决定怎么画卡片，**不会被执行**。所有 `x-` 键都会原样透传到前端节点声明（`node_spec.py` 的 `EXT_PREFIX_RE`），这也是配方节点（x-compose）能工作的原理。
