# 节点开发工具包（node-kit）

三个可直接复制的脚手架，覆盖三种扩展形态。先看 [`docs/node-dev/INDEX.md`](../../docs/node-dev/INDEX.md) 的 30 秒决策表选对路。

| 模板 | 形态 | 适合 | 关键特征 |
|---|---|---|---|
| [`minimal-display/`](./minimal-display/) | 纯展示节点 | 笔记、说明、占位 | 无 runtime，`x-render` 渲染 |
| [`http-tool/`](./http-tool/) | 配方工具包 | 本机处理（合成/转码等） | `driver=http` + `x-compose` + steps |
| [`plugin-node/`](./plugin-node/) | 渠道插件 v2 | 带界面、读写数据的小应用 | iframe 沙箱 + postMessage 桥 + nodes 声明 |

## 复制即开工

```bash
# 选一个模板，复制到目标位置
cp -r examples/node-kit/minimal-display  <SIMPLE_HOME>/data/canvas-node-types/my-node

# 改 manifest.json 的 id/label/字段（id 必须带命名空间前缀，如 studio.my-node）

# 一键自检
python scripts/node_kit_check.py <SIMPLE_HOME>/data/canvas-node-types/my-node/manifest.json

# 刷新画布 → 添加节点 → 找到它
```

## 自检工具

`scripts/node_kit_check.py` 不启服务、不联网、不改文件，纯静态检查 manifest：

```bash
python scripts/node_kit_check.py <单个 manifest.json 或目录>
```

六组检查：身份命名 / 声明结构 / 运行时 / 沙箱安全 / 向后兼容 / 最小实例。全绿才进实测。

## 配套文档

- 主线手册：`docs/node-dev/NODE_DEV_GUIDE.md`
- AI 契约：`docs/node-dev/AI_CONTRACT.md`
- 字段速查：`docs/node-dev/SCHEMA_REFERENCE.md`
- 测试规范：`docs/node-dev/TESTING.md`
- 排错：`docs/node-dev/TROUBLESHOOTING.md`

## 完整可跑范例（非模板）

- `examples/custom-node.json` —— comfyui 驱动的自定义节点
- `examples/plugins/comfyui-console/` —— 完整 v2 插件（带界面/工作流/任务）
- `dist/canvas-tool-video-compose/`（WorkBuddy 工作区）—— 视频合成工具包成品
