# 模板：http 驱动 + x-compose 配方工具包

## 用途

展示"配方随节点走、执行器通用"的完整形态（对齐旧版 workflowInline）：
- 片段连到节点 → 前端卡片自动串播预览 + 时间线
- 后端按 `recipe.steps` / `x-compose.steps` 的顺序用本机 ffmpeg 自动出片
- **换处理流程只改 manifest 的 steps，不动主程序一行代码**

## 与 video-compose 的关系

这是 `dist/canvas-tool-video-compose`（视频合成台）的**通用化模板**，字段更少、更适合照着改。两者用同一个执行端点 `/api/canvas/tools/compose` 和同一套 op 白名单。

## 三段式解耦原理

| 段 | 位置 | 作用 |
|---|---|---|
| 配方随节点走 | `node["x-compose"]` | 前端卡片靠 `capability` 识别节点、读 UI 文案/steps/toolId，不写死工具 id |
| 前端通用驱动 | 主程序 `canvas-compose-card.js` | 读配方 → 注入 `steps`+`tool`+`node_id` 进请求 |
| 后端解释执行 | `POST /api/canvas/tools/compose` | 按 body.steps 的白名单 op 顺序分派执行 |

## 怎么改成你自己的工具

1. **改 id**：三处保持一致 —— 顶层 `id`、`node.id`、`x-compose.toolId`（如都改成 `studio.my-tool`）
2. **改执行端**：`runtime.endpoint` 指向你的 `/api/...`（**必须 `/` 开头同源**，不能外链）
3. **改字段**：`fields` + `runtime.bind` 的 `body` 映射要一一对应（每项的 key 和 body 名对齐）
4. **改配方**：`recipe.steps` 和 `x-compose.steps` 用同一组 op；白名单只有 `normalize / join / subtitle / cover`
5. **改文案**：`x-compose.card` 里的标题/提示/防抖毫秒
6. 自检 → 打包 zip → `POST /api/canvas/tools/install` → 画布连线验证

## steps 速查

| op | 参数 | 默认 | 行为 |
|---|---|---|---|
| `normalize` | —（读 body 的 resolution/fps） | keep / 24 | 统一尺寸/帧率 |
| `join` | `mode`: concat/xfade/auto，`duration` | auto / 0.5 | 拼接或转场 |
| `subtitle` | `text`/`style`（读 body/配方） | — | 烧字幕 |
| `cover` | `at` | 0.5 | 抽封面帧 |

字符串简写（旧包兼容）：`normalize / concat / xfade / concat|xfade / subtitle / cover`。

## 打包与安装

```bash
# 打包（只放 manifest + README，不放 ui/ ——工作台路由已禁用）
python -c "import zipfile,os; z=zipfile.ZipFile('acme.ffmpeg-tool.zip','w',zipfile.ZIP_DEFLATED); [z.write('examples/node-kit/http-tool/'+n,'acme.ffmpeg-tool/'+n) for n in ['manifest.json','README.md']]; z.close()"

# 安装
curl -X POST http://127.0.0.1:3200/api/canvas/tools/install \
  -F "file=@acme.ffmpeg-tool.zip"
```

## 安全红线

- 端点必须 `/` 开头同源路径（外链会被导入沙箱和前端双重拒绝）
- steps 只能用白名单 op；不要塞 `script/backend/exec` 等脚本字段
- 字幕样式不能含引号/反斜杠/控制字符
- 包 ≤8MB；配方步数 ≤32；单值 ≤4096
