# ComfyUI 执行端（示例渠道插件）

这个目录是**解包后的插件源码**，随仓库分发；二进制 zip 不入库，需要时用打包脚本现打。

## 打包

```bat
python scripts\pack_plugin.py examples\plugins\comfyui-local
```

默认把 zip 写到系统临时目录，也可以用 `--out` 指定别处。打包脚本会调用服务端
`app/plugin_spec.py` 的 `inspect_zip()` 做一次预检，manifest 写错当场报错，
不会把坏包交到手上。

## 接入

打开 `/plugins`（侧栏「配置」→「插件管理」），把生成的 zip 拖进导入区：

1. 先出**预览**（名称 / 协议 / 能力 / 文件数 / SHA-256），确认后才落盘，装好是「待验证」；
2. 「打开插件设置」：`接口地址` 留空就会自动跟随 `SIMPLE_COMFY_URL`，
   填成云端 ComfyUI 地址即可换执行位置；`Token 环境变量名` 只写变量名（值放 `.env`）；
3. 「检查连接配置」会请求该地址的 `/system_stats`；
4. 「启用插件」，再在详情里点「设为默认执行端」。

设为默认后，`app/comfy.py` 的上传、提交、轮询、产物下载全部走这个地址，
`object_info` 缓存按地址分键，不会把旧主机的节点定义发给新主机。
生成链路、画布 JSON 与 URL 契约都不变——这正是「和当前效果类似」的意思：
变的只是执行端从哪儿来，不是怎么生成。

## 与内置执行端的区别

| | 内置 `builtin.comfyui` | 本插件 `official.comfyui-local` |
| --- | --- | --- |
| 来源 | 代码里的内置 manifest | zip 导入，带版本与 SHA-256 |
| 可否停用 / 卸载 | 不可（兜底） | 可以 |
| 地址 | `SIMPLE_COMFY_URL` | 可改成任意 http(s) ComfyUI |
| 生成能力 | 完全一致 | 完全一致 |

即使插件被停用或删掉，默认渠道会自动回落到内置执行端，不会让画布失去生成能力。

## 照着做新渠道

复制这个目录，改 `id` / `name` / `description`，按需调整 `settings` 与 `checks`。
用 `rest` 协议时可以在 `models[]` 里声明模型映射（字段与 `app/external_api.py`
的登记契约一致），并把 `inject.models` 设为 `true`，启用后模型会自动进入
`/api/gen/models`。包里不允许放可执行脚本。
