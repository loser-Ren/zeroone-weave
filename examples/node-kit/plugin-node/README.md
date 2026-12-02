# 模板：渠道插件 v2（带界面 + 声明节点）

## 用途

一个能"自带界面、读写自己数据/配置"的小应用形态。和自定义节点的区别：插件有**独立 iframe 页面**（自己的完整 UI），节点只是它在画布上的入口。适合配置面板、数据看板、工具应用。

## 目录结构（v2 强制）

```
plugin-node/
├── manifest.json          # v2 清单（本例含 nodes 段声明一个自定义节点）
├── ui/index.html          # entry 入口页（所有前端文件必须在 ui/ 下）
└── config/defaults.json   # 至少一份默认配置（config/ 下）
```

## 关键契约（`app/plugin_v2.py`）

| 项 | 要求 |
|---|---|
| `format` / `version` | `storyboard-channel-plugin` / `2` |
| `appid` | 全局唯一，不能用 `builtin.` 开头；冲突需显式覆盖 |
| `entry` | `ui/<名>.html`（正则 `^ui/[a-z0-9][a-z0-9._-]{0,63}\.html$`） |
| `config/` | 至少一份 `.json` 默认配置 |
| `permissions` | 只能从 10 项白名单取：`data.read/write`、`config.read/write`、`gen.models.read`、`gen.tasks.submit/read`、`apps.import/list/revoke` |
| `registration` | 只写 `key_env`（环境变量名），**不写密钥明文** |
| 禁字段 | manifest 不能有 `script/python/backend/entrypoint`（插件只带纯前端） |
| `nodes`（可选） | 插件声明的自定义节点，id 必须以 `<appid>.` 开头 |

## 沙箱（R18，不可绕过）

- iframe：`sandbox="allow-scripts allow-forms"`，**没有 allow-same-origin** → opaque origin，拿不到主站身份
- 资源响应带 CSP：`connect-src 'none'`（禁止插件页直接外联）
- 所有数据访问走 postMessage 桥：`POST /api/plugin-bridge/{appid}/{method}`，携带短期 token（TTL 3600s）
- 方法名必须在 `permissions` 里声明，否则 403

## 桥协议（ui/index.html 里的写法）

发：`{__libtv:1, appid, channel_id, type:'call', method, payload:{token, channel_id, payload}}`
收：`type:'bootstrap'`（拿 appid/token/channel_id）、`type:'result'`（调用结果）
启动：发 `{__libtv:1, type:'ready'}`

## 打包与安装

```bash
python scripts/pack_plugin.py examples/node-kit/plugin-node
# 预览
curl -X POST http://127.0.0.1:3200/api/channel-plugins/install -F "file=@<zip>" -F "confirm=0"
# 确认
curl -X POST http://127.0.0.1:3200/api/channel-plugins/install -F "file=@<zip>" -F "confirm=1"
```

`pack_plugin.py` 会调 `plugin_spec.inspect_zip()` 自检（扩展名白名单、≤64 项、解压≤16MB、无脚本键等）。

## 改成你自己的插件

1. 改 `id`/`appid`（两处一致）、`name`、`vendor`
2. 改 `permissions` 到你真正需要的（最小权限原则）
3. 改 `ui/index.html` 做你的界面（记住：只能走桥，不能直连外网）
4. 改 `config/defaults.json` 放你的默认配置
5. 若要声明节点，改 `nodes[].id` 前缀为 `<appid>.`，并按节点契约填 fields/runtime
6. 自检 → 打包 → 预览安装 → 确认安装 → 画布验证

## 更完整的范例

`examples/plugins/comfyui-console/` —— 带完整界面、工作流引入、任务提交与结果查看，含 README 讲握手协议与桥方法表。真要做复杂插件时以它为参考。
