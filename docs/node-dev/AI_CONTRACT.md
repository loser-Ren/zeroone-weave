# AI / Agent 开发契约（机器可消费）

> 这是给 AI 的**单一权威检查表**。AI 接到"开发一个新节点/插件"任务时，先读本文件，再按 SOP 执行。
> 事实来源：`app/node_spec.py`、`app/resource_spec.py`、`app/import_guard.py`、`app/plugin_v2.py`、`app/routes_canvas_tools.py`。
> 人类读者可看 [`INDEX.md`](./INDEX.md) 与 [`NODE_DEV_GUIDE.md`](./NODE_DEV_GUIDE.md)。

```yaml
artifact: node-development-contract
version: 1
audience: ai-agent
authoritative_source: source_code  # 代码与本目录速查表；AGENTS.md 仅作背景
scope: [node-type, canvas-tool, channel-plugin-v2]
hard_rules: R3-no-baseline-change, R18-plugin-sandbox, R19-path-boundary
```

---

## 一、必做检查清单（MUST，逐项打勾才算完成）

任何新节点交付前，AI 必须逐条确认；任一条不满足 → 回退修复，不得交付。

### A. 身份与命名
- [ ] 类型 `id` 匹配 `^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$`，长度 ≤ 64，首字符小写字母
- [ ] 本机扩展类型 id **必须带点**（命名空间），如 `acme.style-transfer`；不带点的是内置保留，会被 `builtin_locked` 拒绝
- [ ] 插件声明的类型 id 以 `<appid>.` 开头
- [ ] 未覆盖任何内置 id（`image/minimax/voice/prompt/output`）
- [ ] `label` ≤ 24 字符、`note` ≤ 200 字符

### B. 声明结构
- [ ] 顶层键只能是白名单：`id,label,kind,card,ports,caps,fields,note,version,since,source,external,resource,ui,runtime,modes,slots,resource_label,resource_chain`，或 `^x-[a-z0-9-]{1,24}$`（如 `x-compose`）。其余键 → `bad_type`
- [ ] `kind` ∈ `{gen, media, asset}`（默认 `gen`）
- [ ] `card` ∈ `{video, image, audio, text, generic}`（默认 `generic`）
- [ ] `ports` 为 `{in:[], out:[]}`，每侧 ≤ 8，元素 ∈ `{image,video,audio,text,any}`
- [ ] `caps` ⊆ `{generate, asset, container, passthrough}`
- [ ] `fields` ≤ 24 项；每项 `key` 匹配 `^[A-Za-z][A-Za-z0-9_]{0,31}$` 且不重复
- [ ] `field.type` ∈ `{text,textarea,number,int,bool,select,media,model,aspect,json}`
- [ ] `select` 类型给了 1–32 个 `options`；`number/int` 的 `min ≤ max`

### C. 运行时（仅"会生成东西"的节点）
- [ ] `runtime.driver` ∈ `{comfyui, http, plugin}`
- [ ] `bind` 键全部以 `params.` 或 `refs.` 开头，条数 ≤ 48
- [ ] `comfyui` 驱动：每个 bind 项都有 `node` + `input`；给了 `workflow` 路径
- [ ] `http` 驱动：每个 bind 项都有 `body` 字段名；`endpoint` 以 `/` 开头（**实际能跑的同源路径**）
- [ ] `plugin` 驱动：给了 `handler`
- [ ] `outputs` 非空，每项 `kind` ∈ `{image,video,audio,text}`
- [ ] 工作流路径用 `imported/<slug>.json`，**不要**用已退役的 `canvas/WF-*.json`

### D. 沙箱与安全（MUST，违反即拒绝安装）
- [ ] 声明中**没有任何脚本字段**：`script/python/backend/entrypoint/exec/shell/onload/on_install/hook/eval/code`
- [ ] 含 runtime 的：endpoint 是以 `/` 开头的同源路径（正则 `^/[A-Za-z0-9._~/-]{1,254}$`），不是 `http(s)://` 外链
- [ ] 单值长度 ≤ 4096、嵌套深度 ≤ 12、对象键数 ≤ 512
- [ ] 字幕样式无引号/反斜杠/控制字符，长度 ≤ 200
- [ ] 配方 steps 全部是白名单 op：`normalize/join/subtitle/cover`；`join.mode` ∈ `concat/xfade/auto`；步数 ≤ 32
- [ ] 插件 v2：`manifest` 无 `script/python/backend/entrypoint`；前端文件全在 `ui/` 下；有 `entry`（`ui/<名>.html`）；`config/` 下至少一份 `.json`
- [ ] 插件 v2：`permissions` ⊆ 10 项白名单；`registration` 里不写密钥明文，只写 `key_env`

### E. 向后兼容
- [ ] 工具包 manifest 的 `version` ∈ `{1, 2}`（1=旧字符串 steps；2=对象 steps + x-compose）
- [ ] 没删/改已有字段的语义；新字段走 `x-` 前缀或新增可选字段
- [ ] 未知字段保持透传（节点描述"只认识、不裁剪"）

### F. 验证与交付
- [ ] `python scripts/node_kit_check.py <manifest>` 全绿
- [ ] `python tests/test_core.py` 全绿（无回归）
- [ ] 走完下方 SOP 的"上架验证"：安装 API 返回 installed、`/api/canvas/node-types` 能读到、画布菜单出现、连线能执行出产物
- [ ] 交付物含：manifest（+ README 用法说明）；插件含 ui/config

---

## 二、决策规则（遇到分支照此选）

| 情况 | 选择 | 依据 |
|---|---|---|
| 节点不产出任何资源 | 不写 `runtime`，用 `x-render` 展示 | 无 runtime 不进执行链 |
| 要用已有 ComfyUI 工作流 | `driver=comfyui` + `runtime.workflow=imported/<slug>.json` | AGENTS R5 + RESOURCE_MODEL |
| 要调用本机自定义 Python 逻辑 | 做成 `driver=http` 工具包，端点 `/api/...` 同源 | 后端通用执行器 + 沙箱同源约束 |
| 要自带完整交互界面 | 插件 v2（iframe 沙箱），不要塞进节点字段 | R18：插件必须 iframe、无 same-origin |
| 想换配方不改主程序 | 配方写进 `x-<name>` 扩展键（如 `x-compose`），前端读声明驱动 | 旧版 workflowInline 思路 |
| endpoint 想写外链 | **不允许**，改为同源 `/api/...` 代理 | 防数据外泄（CORS 挡读不挡发） |
| id 与内置冲突 | 改名加命名空间前缀 | `builtin_locked` |
| 不确定字段能否加 | 用 `x-` 前缀（≤24 小写字母/数字/连字符） | 顶层白名单 + x- 透传 |

---

## 三、错误码 → 修法（AI 自愈表）

| 错误码 / 症状 | 触发原因 | 立即修法 |
|---|---|---|
| `bad_id` | id 正则不符 / 内置 id 带扩展 | 改小写字母开头、带点命名空间 |
| `builtin_locked` | 覆盖内置类型 | 换 id |
| `bad_type` | 顶层出现未知键 | 删掉，或改成 `x-` 前缀 |
| `bad_kind` / `bad_card` / `bad_caps` | 枚举值错 | 对照 B 段白名单改 |
| `bad_ports` | 端口结构/数量/类型错 | `{in:[],out:[]}`，元素用枚举 |
| `bad_field` | key 非法/重复/type 不在白名单/select 无 options | 对照 B 段改 |
| `bad_bind` | bind 键无 `params.`/`refs.` 前缀，或 comfyui 缺 node/input、http 缺 body | 补前缀 + 必填子键 |
| `bad_outputs` | outputs 空或 kind 非法 | 至少一项，kind 用四枚举 |
| `bad_runtime` | driver 非法 / comfyui 缺 workflow / http 端点格式错 | 对照 C 段改；端点改 `/` 开头 |
| `all_rejected` | 节点包全部声明被拒 | 看 `rejected[].reason` 逐条修 |
| `unsafe_import` | 脚本字段/路径穿越/zip 炸弹/样式注入 | 删危险字段，见 D 段 |
| `studio_disabled` (410) | 访问已禁用的工具包工作台路由 | 正常防护，无需修；用画布节点代替 |
| `缺少参数：refs.videos` | 上游视频收集不到 | 用 `x-compose.clipSources` 声明视频来源形态，或确认连线来自含视频的节点 |
| `任务成功但没有产物` | outputs 声明与实际产物不匹配 | 检查 outputs[].kind 与后端返回 |
| `节点执行端点不是同源路径` | endpoint 写了 http(s) 外链 | 改成 `/api/...` |

---

## 四、SOP（标准作业流程，AI 照做）

1. **识别意图**：用户要"不生成的东西"还是"会生成的东西"？要不要界面？→ 用第二节决策规则选定路径。
2. **找模板**：从 `examples/node-kit/` 复制最接近的模板到目标目录；不要从空文件开始。
3. **写声明**：按模板填 `id/label/kind/card/ports/fields`；会生成的再填 `runtime`（bind + outputs）；要解耦的填 `x-<name>`。
4. **静态自检**：跑 `python scripts/node_kit_check.py <manifest路径>`；读到 FAIL 就查第三节错误表修复，循环到全绿。
5. **测试**：按 [`TESTING.md`](./TESTING.md) 复制对应测试类，改断言；跑 `python tests/test_core.py`。
6. **安装上架**：走安装 API 或放目录；确认返回 `installed`，`/api/canvas/node-types` 能读到。
7. **画布验证**：打开画布 → 添加节点 → 连线 → 执行；确认节点出现产物、数据能导出再导入跟随。
8. **交付**：输出 manifest + README（含用法与字段说明）；插件附 ui/config；报告测试结果与上架状态。
9. **迭代时的下架**：改声明重装会被覆盖，不用先卸载。要"先别出现在菜单里"用 `POST /api/canvas/node-type-pack/{id}/disable`（不动文件，改完再 `enable`）；确认不要了才 `DELETE`（删文件 + 清禁用记录 + 连带删工具包配方）。**禁用后导出画布仍带完整声明**，这不算 bug。

> 禁止事项：不得改基线代码来"适配"你的节点（R3）；不得为图省事在 manifest 里塞脚本字段；不得用外链 endpoint；不得引用已退役的 `canvas/WF-*.json` 路径；**不得靠删除 `.disabled.json` 之外的任何文件来"停用"一个类型**（那是卸载，会丢导出内嵌定义）。

---

## 五、完成定义（Definition of Done）

交付前同时满足才算"完成"：

1. `node_kit_check.py` 六项检查全 PASS（身份/结构/运行时/沙箱/兼容/实例）
2. `tests/test_core.py` 全绿
3. 安装 API 返回 `installed ≥ 1` 且无 `rejected`
4. 画布「添加节点」菜单可见、可新建、连线执行有产物
5. 导出画布再导入，节点数据与类型定义不丢
6. 有 README 说明用途、字段、安装、用法
