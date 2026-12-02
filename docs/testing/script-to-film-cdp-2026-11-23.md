# AI 助手 · 剧本转分镜 → 资产 → 生图生视频（CDP 全流程）

日期：2026-11-23（11:19–11:32 最终一轮）
脚本：`scripts/cdp_script_flow.py`
截图与对话留档：`logs/cdp-script-flow-20261123-112821/`
测试画布：`c213429c79f342b1b2d530f529d72810`

## 结论

**全流程通了**：把剧本 docx 拖进 AI 助手 → 助手自己读稿、在画布上建 4 个分镜节点并写提示词 →
批量生图 4 张 → 用镜头 1 的成图做首帧建视频节点、连线、设 1 秒 → 真出片（149 s）→ 产物存进资产库。
服务端断言（节点、连线、产物、资产库条数）与界面截图两边都对上。

过程中挖出 4 个真问题（都会让用户「点了没反应」或「看着跑通了其实内容缺一半」），已修 3 个、
定位 1 个数据问题；另有 1 个模型侧问题（v4-pro 空回复）待确认。

## 环境

| 项 | 值 |
| --- | --- |
| 后端 | 源码起服务 `run.py --port 3302`（非打包版，含本轮改动） |
| 版本 | 0.2.22，asset 戳 2026.11.23.1100 |
| 助手模型 | DeepSeek `deepseek-chat`（agent-a4eefd，真实 Key） |
| 生图 | 画布默认 `builtin/qwen21-turbo-t2i`（本地 ComfyUI 0.44.0） |
| 生视频 | 画布默认 `builtin/h3-lossless`（WF-13，图生视频走连线） |
| 剧本 | 90秒CG玄幻打戏·第一段 docx，拆包后 7600 字 |
| 浏览器 | Chrome headless + CDP（`scripts/cdp.py`） |

## 阶段与耗时（最终一轮）

| 阶段 | 用户说什么 | 助手做了什么 | 耗时 | 工具步数 |
| --- | --- | --- | --- | --- |
| 1 剧本→分镜 | 读剧本，先摘「锁定」再拆 4 镜，建 4 个生图节点并写提示词 | `node.create`×4 + `prompt.set`×4，报回 4 个 id | 18 s | 12 |
| 2 批量生图 | 逐个生图，等出片 | `node.generate_many` wait | 29 s | 13 |
| 3a 搭视频节点 | 读镜头1 → 建视频节点 → 写词 → 连线 → 设 1 秒（不许改模型） | `node.get` / `node.create` / `prompt.set` / `node.connect` / `node.set_params` | 8 s | 18 |
| 3b 出片 | 生成这个视频，等出片 | `node.generate` wait:true | 150 s | 19 |
| 4 存资产 | 把成图和视频存进资产库 | `assets.save` | 5 s | 20 |

断言（全部通过）：

- 4 个生图节点、节点名「镜头N · 时间段」、x=120/560/1000/1440、y=300；
- 每个节点都有提示词，且都不是空的（最终 853–895 字/条，含【锁定】+【本镜】）；
- **剧本专名命中 6/6**：女剑修、男剑客、浮空、云海、樱花、飞檐；
- 4 个节点都有产物（png，1024×576）；
- 视频节点存在、与镜头 1 有 1 条连线、时长 1 秒、成片 mp4 落在 `segments[0].result.url`；
- 资产库新增画布来源素材（截图里 4 条：2 视频 + 2 图）。

## 截图

| 文件 | 看什么 |
| --- | --- |
| `00-画布与助手.png` | 空画布 + 助手面板，剧本 docx 已挂成附件 |
| `01-分镜节点.png` | 4 个空白生图节点，「替换提示词」步骤卡 ×4，助手报节点 id |
| `02-生图结果.png` | 4 张成图：红白女剑修 vs 黑衣男剑客，浮空仙山 + 樱花 + 蓝色法阵 |
| `03-视频结果.png` | 上方 4 镜，下方视频节点（720p · 1s）由镜头 1 连过去，画面与首帧一致 |
| `04-资产库.png` | 「程序保存」的 2 条视频 + 2 张图进库 |

## 修掉的 4 个问题

### 1. 分镜跑偏成「通用武侠」（不是 bug，是用法/模板问题）

第一版只要求「按剧本拆镜、写焦段运镜」，结果四条提示词全是「青年剑客 / 断崖石台 / 黄昏逆光」，
剧本专名 **0 命中**——模型根本没在用稿子。把指令改成**先摘「画风/场景/角色锁定」再逐镜复用**
之后，同一份稿子、同一个模型，专名 6/6 命中，出图也能认出是那两个人物、那片平台。

> 建议把这条写进「AI 助手 · 流程配置」里的转分镜模板（先锁定、后分镜），别让用户自己摸索。

### 2. 输出被 `max_tokens` 截断，却把半句提示词写进节点（已修）

助手配置里 `max_tokens=2048`。一次写 4 条 600 字的提示词，输出直接顶到上限：
第二轮的提示词分别断在「男剑客右手反手抽出」「女剑修借格」「85」——节点上有字，
看不出缺了什么，要到出片跑偏才发现。

修法（`app/agent_providers/openai_http.py`）：

- 记录流里的 `finish_reason`；为 `length` 时**在正文里明说**被截断了、当前的输出上限是多少、怎么改；
- 若这一轮还带着 tool_call，**不执行**（参数很可能是半截 JSON），直接结束这一轮，让人拆小重来；
- 顺手把测试机器的助手 `max_tokens` 从 2048 改成 `0`（跟随模型），复测提示词完整（853–895 字/条）。

### 3. `node.set_params` 只认全 id，模型写短名就被拒（已修）

模型说 `h3-flf2v`，目录里是 `custom/h3-flf2v` → 抛「视频模型目录里没有『h3-flf2v』」。
在「一条消息里五个动作」的场景下，这一拒就把后面的连线、生成全吞掉。

修法（`static/js/canvas-agent.js`）：按 `id.split('/').pop()` 回退匹配，命中后写回全 id。
现场复测：`node.set_params {model:'h3-lossless'}` → `builtin/h3-lossless`，workflow 同步改成 WF-13。

### 4. 工具抛一次错，整条工具链永远「进行中」（已修，最严重）

`execCanvasTool` 只挂了 `.then`，而 `runTool` 是 `async`——里面 `throw` 变成**被拒绝的 Promise**，
外层 `try/catch` 抓不到，`.then` 不执行，promise 链断在半路，步骤卡永远是「进行中」，
既没有报错也没有后续。现场两次复现：助手把新节点 id 写成占位符 `<新节点id>`，
`node.connect` 抛「不是画布上的节点」，界面随即挂死 10 分钟（只能靠脚本超时收场）。

修法：

- `static/js/global-agent.js`：`.then(...).catch(...)`，失败变成 `{ok:false, summary}` 继续回喂；
- `static/js/canvas-agent.js`：`node.connect` / `findNodeIn` 的报错带上**最近新建的节点 id**，
  让模型下一轮自己改对，不用用户替它翻 id。

## 还没修的 2 个问题

1. **`custom/h3-flf2v` 在画布目录里 `runnable=false`**（catalog 条目缺 `request`），
   但 `/api/gen/tasks` 用它提交是成功的——同一模型两条通道可用性不一致。
   现场表现：把视频节点换到它就报 `tool_no_request`。默认模型 `builtin/h3-lossless` 不受影响。
2. **`deepseek-v4-pro` 对「长附件 + tools」直接空回复**（前端只显示「上游返回了空回复」），
   `deepseek-chat` / `deepseek-flash` 同输入正常。可能是 streaming 里 reasoning 字段没解析，
   也可能是该型号对 tools 支持有问题，需要单独查。

## 门禁

```
test_core        696 项 OK（新增 AgentCanvasToolsTests.test_output_cut_is_reported_not_silently_stored）
test_e2e         241/241
hardcode_audit   没有增加
open_source      P0 0 / P1 0
node --check     canvas-agent.js / global-agent.js / pipelines.js 均通过
```

## 复现

```bash
unset PYTHONPATH
SIMPLE_PORT=3302 ./.venv/Scripts/python.exe run.py --port 3302

./.venv/Scripts/python.exe scripts/cdp_script_flow.py \
  --script "C:/.../90秒CG玄幻打戏_第一段.docx"
# 复用画布 / 从某阶段续跑 / 看有头浏览器：
#   --canvas <id> --from-phase 3 --headed
```

跑完会打印每阶段耗时、工具步数、剧本专名命中，并在 `logs/cdp-script-flow-<时间戳>/`
留下 5 张截图与 `transcript.log`（每轮真实对话）。任何一步不满足断言就非 0 退出。

## 限制

- 只拆了前 4 段（0–10 秒），视频只出 1 条 1 秒；整段 30 秒 27 镜的多镜视频没跑（一条 1 秒要 150 s，
  4 镜视频≈10 分钟，属于算力问题不是链路问题）。
- 分镜质量受模型影响：`deepseek-chat` 在「先锁定」的指令下能稳定用稿，但仍会自己润色镜头语言
  （比如把 0-2 秒的「低身俯冲」写成「缓慢推轨」）——这是创作自由度，是否要收紧需要在模板里定。
