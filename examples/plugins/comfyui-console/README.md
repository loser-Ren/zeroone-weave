# 执行端控制台（示例 v2 插件）

这个目录是**解包后的插件源码**，随仓库分发；二进制 zip 不入库。它演示插件 v2 的完整体验：
主程序只负责导入、注册与沙箱挂载，界面、出厂配置、运行时数据读写，
「包内工作流 → 封装成 AI 应用 → 提交生成 → 查结果」的闭环都在插件这一侧。

## 打包与导入

```bat
python scripts\pack_plugin.py examples\plugins\comfyui-console
```

zip 默认写到系统临时目录，打完会调 `app/plugin_spec.py` 的 `inspect_zip()` 自检。
打开 `/plugins`（侧栏「配置」→「插件管理」），把 zip 拖进导入区：

1. 预览里能看到 `appid`、`entry`、权限清单、两个默认目录与 SHA-256；
2. 确认时可填 **数据存储路径** / **配置存储路径**，留空用默认；
   默认落在 `<SIMPLE_HOME>/data/plugin-data/official.comfyui-console/` 下的 `data` 与 `user-config`；
3. 装好后插件详情里点「打开插件界面」，进入 `/plugin/official.comfyui-console/`。

## 包里都带了什么

- `ui/`：完整的前端交互（配置、数据、应用列表、参数控件、生成结果），主程序不提供任何编辑器。
- `config/defaults.json`：出厂配置，只读；用户改动写自己的 `config_dir`。
- `config/workflows/sample-t2i.json`：一份可直接引入的 ComfyUI API 格式工作流。
- `config/apps/t2i.json`：这份工作流对外封装成 **AI 应用**时的出入参契约。

`config/apps/t2i.json` 声明了文生图需要的正 / 反提示词、横版 / 竖版、画面比例、
分辨率、种子、参考图，以及应用自带的 LoRA 风格与采样步数 / 提示词权重。
契约由 `app/app_schema.py` 归一化：可直接渲染的控件进模型目录的 `params`，
提示词输入框、分辨率下拉与素材槽仍由主程序既有机制负责，不重复声明。
视频应用还可用 `duration_seconds` / `fps`，音频应用可用 `ref_audio`。

## 界面能做什么

入口页跑在无同源放行的 sandbox iframe 里，包内资源带 CSP（`connect-src 'none'`），
所以界面**不能**直接请求任何接口，只能经 postMessage 桥：

| 界面区域 | 桥方法 | 落点 |
| --- | --- | --- |
| 出厂配置 | `config.read` | 先读自己的 `config_dir`，没有则回退到包内出厂配置 |
| 我的配置 | `config.read` / `config.write` | 自己的 `user.json` |
| 我的数据 | `data.read` / `data.write` | 自己的 `notes.json` |
| 项目模型目录 | `gen.models.read` | 只读，主程序统一模型目录 |
| 包内工作流 → AI 应用 | `apps.import`（带 `rel` + `app`）→ `apps.list` / `apps.revoke` | 工作流与契约都从 zip 包读，应用落在本插件命名空间 |
| 引入工作流 → 生成 | `apps.import` → `gen.tasks.submit` → `gen.tasks.read` | 粘贴的工作流自动反推参数，提交时随 `vars` 一起送，每 2.5 秒查一次状态 |

「包内工作流 → AI 应用」卡片点一次「封装成 AI 应用」，就把包内的工作流和契约一起
注册成 `custom/plugin-official-comfyui-console-t2i`。此后画布、AI 应用库都按这个
应用的出入参调用，**停用或卸载本插件，应用会从模型目录一起消失**；重新启用或
重装又回来。卡片下方能列出本插件的所有应用并逐个「撤下」（只下架登记，不删文件）。

「引入工作流 → 生成」卡片是另一种手动玩法：粘贴 ComfyUI **API 格式**工作流 JSON，
填 1–32 位小写应用名，参数契约由主程序自动反推并渲染成可编辑输入框。
**别绕过参数区只传提示词**：工作流会按契约默认的大尺寸跑放大节点，
真机实测 211 秒仍 `running`；把宽高改小后同一工作流 89 秒即可出图。
提交后自动轮询状态，终态停轮询；桥会把 `model_id` 锁成本插件引入的那一份，
想提交内置模型或别的插件的应用会被 403 挡下。

插件侧不接受封面 / 标签 / 外部 URL 素材。每个插件最多引入 20 个工作流，
生成任务每 60 秒最多提交 12 个。

`ui/app.js` 的握手协议（宿主页实现见 `static/js/plugin-host.js`）：

1. 插件先 `parent.postMessage({__libtv: 1, type: 'ready'}, '*')`；
2. 宿主页回 `{__libtv: 1, type: 'hello', appid, channel_id, permissions}`；
3. 插件发 `{__libtv: 1, type: 'call', id, appid, channel_id, method, payload}`，
   宿主页代发 `POST /api/plugin-bridge/<appid>/<method>` 并回
   `{__libtv: 1, type: 'result', id, ok, data, error}`。

插件前端拿不到注册密钥，也拿不到会话凭证；凭证由宿主页持有，服务端每次独立校验
签名、通道、权限白名单与路径命名空间。未声明的方法 / 跨命名空间的模型与任务返回 403，
越界路径、内联工作流、外链素材与超长参数返回 400，提交太频繁返回 429。

## 照着做自己的插件

复制这个目录，改 `manifest.json` 里的 `id` / `appid` / `name`（`appid` 全局唯一），
按需要增删 `permissions`（新方法名就是权限名），把界面写在 `ui/` 下、
工作流写在 `config/workflows/` 下、应用出入参契约写在 `config/apps/` 下即可。
包内不许放后端可执行代码，不许外联 CDN；前端文件只能在 `ui/` 下，
`config/` 至少要有一份 JSON。完整契约见 `AGENTS.md` 4.6。
