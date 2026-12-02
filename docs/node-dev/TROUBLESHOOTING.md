# 排错速查（症状 → 原因 → 修法）

## 安装/上架阶段

| 症状 | 原因 | 修法 |
|---|---|---|
| `400 bad_id` | id 正则不符、首字符非小写、连续分隔符 | 改成 `^[a-z][a-z0-9]*([._-][a-z0-9]+)*$` |
| `400 builtin_locked` | 用了内置 id（image/minimax/voice/prompt/output） | 加命名空间前缀，如 `acme.xxx` |
| `400 bad_type` | 顶层出现白名单外的键 | 删掉，或改成 `x-` 前缀（≤24 位小写/数字/连字符） |
| `400 bad_card` / `bad_kind` / `bad_caps` | 枚举值拼错 | 见 `SCHEMA_REFERENCE.md` 枚举表 |
| `400 bad_field` | field.key 非法/重复、type 不在白名单、select 没 options、min>max | 逐项核对字段表 |
| `400 bad_ports` | ports 不是 `{in:[],out:[]}`、每侧 >8、类型非法 | 修 ports 结构 |
| `400 all_rejected` | 节点包全部声明被拒 | 看返回 `rejected[].reason` 逐条修 |
| `400 unsafe_import` | 脚本字段 / 路径穿越 / zip 炸弹 / 样式注入 | 删危险字段，见沙箱阈值表 |
| `413 工具包超过 8 MB` / `解压后体积过大` | zip 体积/压缩比超限 | 精简包，去掉无关文件 |
| 节点菜单里看不到 | 声明没落盘 / 没刷新画布 | 确认 `/api/canvas/node-types` 能读到，刷新画布 |
| `400 format 必须是 storyboard-canvas-tool` | 工具包 format 写错 | 改 format；节点类型包用 `storyboard-node-types` |

## 执行阶段

| 症状 | 原因 | 修法 |
|---|---|---|
| `缺少参数：refs.videos` | 上游视频没收集到（视频在 `segments[].result.url` 等非标准位置） | 用 `x-compose.clipSources` 声明来源形态，或确认连的是含视频的节点 |
| `缺少参数：params.X` | field key 与 bind 的 `params.X` 对不上 | 统一 key；空值允许则加 `optional:true` |
| `节点执行端点不是同源路径` | endpoint 写了 `http(s)://` 外链 | 改成 `/api/...` 同源路径 |
| `bad_runtime` / `bad_bind` | driver 必填字段缺失 | comfyui 补 `node`+`input`+`workflow`；http 补 `body`+`endpoint` |
| `任务成功但没有产物` | outputs 声明与实际产物 kind 不匹配 | 检查后端返回结构，修 `outputs[].kind` |
| `片段无法处理` / `视频拼接失败` | 素材不是本机文件 / ffmpeg 处理失败 | 用 `/assets/...` 本机路径；查服务日志 |
| `字幕样式含危险字符` | style 含引号/反斜杠/控制字符 | 去掉引号；颜色用 `&H00FFFFFF` 格式 |
| `410 studio_disabled` | 访问已禁用的工作台路由 | 预期行为，用画布节点代替 |
| 节点卡住了不出结果 | runtime 走了 plugin 驱动但插件页没接管 | plugin 驱动需要插件页实现 handler 执行 |

## 导出/导入阶段

| 症状 | 原因 | 修法 |
|---|---|---|
| 导出再导入后节点变 generic | 类型声明没随包带走 | 确认走「导出全部」或在画布 `nodeTypes` 段内嵌声明 |
| 导入后字段丢失 | 类型描述"认识但不裁剪"，但前端渲染只认已声明字段 | 字段写进 `fields`，未知字段虽保留但不渲染 |
| 老版本画布在新代码打开报错 | 版本/格式不匹配 | 检查 `format`/`version` 白名单；工具包版本用 1 或 2 |

## 通用排查顺序

1. **静态自检**：`python scripts/node_kit_check.py <manifest>` —— 先排除声明本身的问题
2. **声明校验**：`POST /api/canvas/node-types/validate` —— 看具体错误码
3. **运行时校验**：`POST /api/canvas/resources/validate` —— 验证 runtime
4. **看日志**：`logs/` 下服务日志、`app/diag.py` 记的 `canvas_tools.*` 事件
5. **最小化复现**：用 `examples/node-kit/minimal-display` 确认环境正常，再逐步加字段定位

## 已知边界（不要在此浪费时间）

- workflowInline 任意 ComfyUI 图执行的安全加固（LoadImage 路径穿越、未知 class_type）是既有机制，审计列高危但本次未改 —— 如果节点因此被拦，属于预期边界，需单独加固而非改你的声明。
- 全局 CSP 未启用（项目大量 inline script，加了会破坏功能）；安全靠入口+执行点校验实现。
