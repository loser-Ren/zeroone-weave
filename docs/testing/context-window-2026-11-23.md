# 上下文预算跟模型官方窗口对齐

- 日期：2026-11-23
- 起因：附件正文写死「合计 16000 字 / 单文档 14000 字」，助手预算写死 24000 字。
  128K 窗口的模型（deepseek / qwen / gpt-4o）传两份稿子就开始截断，而文案还在教用户
  去调一个界面上没有的字段。
- 做法：照 CodeBuddy / WorkBuddy 的口径——窗口来自**模型元数据**（上游目录 →
  模型接入里填的 → 内置型号表 → 保守默认），预算 = 窗口 − 输出预留，
  字符换算按正文自身的语种比例。

## 改了什么

| 位置 | 之前 | 现在 |
| --- | --- | --- |
| 预算来源 | `DEFAULT_CONTEXT_CHARS = 24000`（常量） | `agent_context.budget()`：窗口 − 输出预留 |
| 窗口来源 | 无（不查） | 目录里的 `context_length` / `max_model_len` / `top_provider.context_length`… → 模型行 `context_window` → 内置型号表 → 32000 |
| 字数换算 | 固定按字符比较 | 按正文语种算「字符/token」（中文≈1.1，英文≈3.6） |
| 附件正文上限 | 合计 16000 字、单文档 14000 字 | 按预算的 55% 读（128K 模型约 26 万字），发送前再按真实比例裁 |
| 附件个数 | 最多 4 个 | 不按个数拍上限（只有 24 个的防呆值），按预算分配 |
| 顶穿窗口 | 直接报 `context_length_exceeded` | 识别出这类 400/413 后把预算减半重发（最多 2 次），并在正文里说明 |
| 手填上限 | 只能调大 | 只能更小（比窗口还大＝一次必然的 400） |

新增文件：`app/agent_context.py`。改到：`app/agent_providers/openai_http.py`、
`app/agent_files.py`、`app/routes_agent.py`、`app/provider_store.py`、
`app/model_protocol.py`、`app/routes_provider.py`、`app/agent_store.py`、
`static/pipelines.html`、`static/js/pipelines.js`、`static/js/model-providers.js`。

## 界面

- 设置 → 模型接入 → 模型表单：新增「上下文窗口（token）」「单次输出上限（token）」，
  留空＝自动识别；模型卡上多一个「上下文 128K」标签。
- 设置 → AI 助手：预算输入框改为「0＝跟随模型窗口」，占位符显示自动算出来的字数，
  下面那行说明补一句「窗口 128K token（DeepSeek 官方 128K）→ 本轮可读约 19 万字」。

## 现场核对（桩上游，端口 3499，不入库）

| 场景 | 结果 |
| --- | --- |
| deepseek-v3（128K）窗口解析 | 128000 token → 预算 191692 字，来源「按模型名对官方文档」 |
| 认不出的模型 `tiny-8k` | 32000 token → 38400 字，并提示「到模型接入填窗口」 |
| 128K + 3 万字稿子 | 请求里 user 正文 30012 字，**一个字没裁** |
| 128K + 40 万字稿子 | 压到 146475 字（预算内），末尾提问「请按这份稿子排三镜」仍在 |
| 上游连报两次 `maximum context length` | 共 3 次请求，最后一次 35533 字（60013 → 35533），提问不丢 |

## 单测（`tests/test_core.py::AgentContextBudgetTests`）

11 项，覆盖：模型行优先 / 官方表 / 认不出时如实说明 / 手填只能更小 /
文档预算随窗口变 / 输出预留不吞窗口 / 语种比例换算 / 超限识别只认上下文报错 /
各家目录字段解析 / 窗口落库（含非法值收敛）/ 两份剧本在 128K 下整份进上下文。

原有 `AgentAttachmentTests` 里「按个数上限」「按常量截断」两条改成按预算的口径。

## 门禁

```
unittest tests.test_core            695 项 OK
tests/test_e2e.py                   241/241
scripts/hardcode_audit.py --check   没有增加
scripts/open_source_check.py        P0 0 / P1 0
node --check static/js/*.js         通过
```

## 还差什么

- 桩上游只能证明「材料与预算」，不能证明「真模型读完两份稿子能排好分镜」；
  要验证语义理解，得接一个真实 Key 跑一轮。
- 内置型号表只收了对得上官方文档的型号；查不到的走 32000 保守值并在界面提示，
  用户填一次「上下文窗口」即可对齐。
- 正在用的是字符估算，不是厂商 tokenizer：偏保守（宁少发不多发），真顶穿了还有
  自动收缩兜底；要做精确计数得引 tokenizer 依赖，暂不做。
