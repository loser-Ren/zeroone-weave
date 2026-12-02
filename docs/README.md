# 文档导航

按「你是谁、想干什么」找，不用从头读。

---

## 第一次用

| 顺序 | 文档 | 看完能做什么 |
| --- | --- | --- |
| 1 | [QUICKSTART.md](QUICKSTART.md) | 15 分钟装好、配好、出第一张图 |
| 2 | [CANVAS.md](CANVAS.md) | 熟练操作画布：建节点、连线、分组、版本、导出 |
| 3 | [GENERATION.md](GENERATION.md) | 搞懂模型选择、参数、排队、任务中心 |
| 4 | [FAQ.md](FAQ.md) | 卡住时先查这里 |

---

## 日常使用

| 我想… | 看这篇 |
| --- | --- |
| 学会画布的全部手势与快捷键 | [CANVAS.md](CANVAS.md) |
| 搞清楚「为什么这个模型参数少」「怎么复现上次结果」 | [GENERATION.md](GENERATION.md) |
| 改图、放大、插帧、截帧、对比、切音频 | [MEDIA-TOOLS.md](MEDIA-TOOLS.md) |
| 用资产库、灵感市集、提示词模板 | [ASSETS.md](ASSETS.md) |
| 看 13 套默认模板各要什么素材 | [default-templates.md](default-templates.md) |
| 写提示词有什么技巧 | [提示词技能.md](提示词技能.md) |

---

## 接自己的东西

| 我想… | 看这篇 |
| --- | --- |
| 让默认模板真的能出片（权重、节点包、占位符） | [DEPENDENCIES.md](DEPENDENCIES.md) |
| 加一个缺失模型并一键下载 | [DEPENDENCIES.md](DEPENDENCIES.md) 第 5 节 |
| 导入自己的 ComfyUI 工作流 | [MODELS.md](MODELS.md) 第 2 节 |
| 接一家云端 API 厂商 | [MODELS.md](MODELS.md) 第 3 节 |
| 装渠道插件 / 多执行端 | [CHANNELS.md](CHANNELS.md) |
| 打包一个应用发给别人 | [APPS.md](APPS.md) |

---

## 让 AI 用

| 我想… | 看这篇 |
| --- | --- |
| 把画布交给 Claude Desktop / Cursor / WorkBuddy | [MCP.md](MCP.md) |
| 查某个工具的参数、返回值、报错含义 | [MCP-TOOLS.md](MCP-TOOLS.md) |
| 让 AI 按套路干活（建链、批量分镜、改词重跑） | [MCP-TOOLS.md](MCP-TOOLS.md) 第五节 |
| 装现成的 Skill | [../examples/skills/canvas-ops/](../examples/skills/canvas-ops/) |
| 让 AI 一次性读完全部关键信息 | [../llms.txt](../llms.txt) |

---

## 改代码 / 发版

| 我想… | 看这篇 |
| --- | --- |
| 跑测试、验证改动 | [DEVELOPMENT.md](DEVELOPMENT.md) |
| 了解目录、节点标准、资源模型 | [INTERNALS.md](INTERNALS.md) |
| 打安装包、走发布门禁 | [RELEASE.md](RELEASE.md) |
| **动代码前必读**（约定与红线） | [../AGENTS.md](../AGENTS.md) |
| 开源合规现状 | [open-source-readiness.md](open-source-readiness.md) |
| **查「这条规矩什么时候定的、当时踩了什么」** | 作者本机的私有日志 `docs/history/`，不随仓库分发；AGENTS.md §26 有旧编号对照 |
| 写插件 / 自定义节点 | [node-dev/](node-dev/) · [../examples/node-kit/](../examples/node-kit/) |

---

## 全部文档一览

| 文档 | 讲什么 | 读者 |
| --- | --- | --- |
| [QUICKSTART.md](QUICKSTART.md) | 15 分钟上手 | 新用户 |
| [CANVAS.md](CANVAS.md) | 画布操作、快捷键、版本、导入导出 | 用户 |
| [GENERATION.md](GENERATION.md) | 选模型、参数、提交链路、任务中心、应用库 | 用户 |
| [MEDIA-TOOLS.md](MEDIA-TOOLS.md) | 图像/视频/音频工具 | 用户 |
| [ASSETS.md](ASSETS.md) | 资产库与灵感市集 | 用户 |
| [FAQ.md](FAQ.md) | 常见问题与排障 | 用户 |
| [DEPENDENCIES.md](DEPENDENCIES.md) | 运行依赖、ComfyUI、权重、占位符、依赖检查与下载 | 部署者 |
| [MODELS.md](MODELS.md) | 四条模型接入路线、凭据、渠道、注册表 | 部署者 |
| [CHANNELS.md](CHANNELS.md) | 渠道、插件、执行端、任务记录 | 进阶用户 |
| [APPS.md](APPS.md) | 应用库、外部 API 接入、`.libapp` 打包 | 进阶用户 |
| [DESKTOP.md](DESKTOP.md) | Windows 桌面版安装、升级、数据位置 | 用户 |
| [default-templates.md](default-templates.md) | 13 套默认模板的素材与参数落点 | 用户 |
| [提示词技能.md](提示词技能.md) | 提示词写法与技巧 | 用户 |
| [MCP.md](MCP.md) | MCP / CLI / 实况桥概念与接入 | AI 用户 |
| [MCP-TOOLS.md](MCP-TOOLS.md) | 32 个工具的完整字典与配方 | AI / 开发者 |
| [API.md](API.md) | HTTP 接口一览 | 开发者 |
| [CONFIG.md](CONFIG.md) | 环境变量清单 | 部署者 |
| [INTERNALS.md](INTERNALS.md) | 目录结构、节点标准、资源模型 | 贡献者 |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 测试与验证 | 贡献者 |
| [RELEASE.md](RELEASE.md) | 打包、CI、发布门禁 | 维护者 |
| [open-source-readiness.md](open-source-readiness.md) | 开源合规检查项 | 维护者 |
| [../AGENTS.md](../AGENTS.md) | 项目契约与红线 | 贡献者（必读） |
| [../llms.txt](../llms.txt) | 给 AI 的极简索引 | AI |

> 在线接口文档：启动服务后打开 `http://127.0.0.1:3200/docs`（OpenAPI，自动生成）。

---

## 读文档的小约定

- **带 📌 的章节是契约**（比如 [AGENTS.md](../AGENTS.md) 里的红线、`DEPENDENCIES.md` 的占位符表），不能随手改。
- 文档里说的「界面文案」都是从代码里抄的原文，可以直接在界面上搜。
- 文档与代码不一致时**以代码为准**。工具表看 `scripts/listening_bridge.py` 与 `app/live_spec.py`，配置看 `.env.example`。
