# 测试规范

> 配套工具：`scripts/node_kit_check.py`（一键静态自检）、`tests/test_node_kit.py`（可复制的测试模板）、`tests/test_core.py`（回归门禁）。
> 三层测试：**静态自检**（不启服务）→ **契约单测**（复制改断言）→ **端到端**（真装真跑）。

## 1. 三层测试法

### 第一层：一键静态自检（每次改 manifest 后先跑）

```bash
python scripts/node_kit_check.py examples/node-kit/minimal-display/manifest.json
```

六组检查：身份命名 / 声明结构 / 运行时 / 沙箱安全 / 向后兼容 / 最小实例。
输出每项 PASS/FAIL + 具体修法；全绿才进下一层。不依赖服务、不联网、不改文件。

也支持检查目录里的所有 manifest：

```bash
python scripts/node_kit_check.py examples/node-kit/
```

### 第二层：契约单测（复制模板改断言）

`tests/test_node_kit.py` 演示了标准测法：

- `NodeKitValidationTests` —— 用 `node_spec.validate` / `resource_spec.validate_runtime` 测声明合法性、错误码、x- 透传、命名边界
- `NodeKitSandboxTests` —— 用 `import_guard.scrub_manifest` / `scrub_node_decl` / `safe_extract_zip` 测恶意字段拒绝、路径穿越、zip 炸弹
- `NodeKitCompatTests` —— 测新旧 steps 互转、未知字段透传、版本白名单

给新节点写测试：复制对应类，把 `GOOD_DECL` 换成你的声明，加 1–2 条"你的节点特有"的断言（比如配方 steps 顺序、字段默认值）。

跑法：`python tests/test_node_kit.py`（独立）或 `python tests/test_core.py`（全量门禁的一部分）。

### 第三层：端到端（上架前必须）

真装真跑，确认"开发→打包→上传→上架→使用"闭环：

```bash
# 1. 安装
curl -s -X POST http://127.0.0.1:3200/api/canvas/node-type-pack/install \
  -H "Content-Type: application/json" --data-binary @<manifest.json>

# 2. 类型目录可见
curl -s http://127.0.0.1:3200/api/canvas/node-types | grep '<id>'

# 3. 工具包：装 zip 后真合成一次
curl -s -X POST http://127.0.0.1:3200/api/canvas/tools/install \
  -F "file=@<tool.zip>"
curl -s -X POST http://127.0.0.1:3200/api/canvas/tools/compose \
  -H "Content-Type: application/json" -d '{"clips":["/assets/output/xxx.mp4"],"tool":"<id>","cover":true}'

# 4. 画布实测：打开画布→添加节点→连线→执行→有产物→导出再导入不丢
```

## 2. 全量门禁命令（AGENTS 6）

```bash
python tests/test_e2e.py
python tests/test_core.py
python -m compileall -q app
for f in static/js/*.js; do node --check "$f" || exit 1; done
python scripts/cache_bust_check.py
python scripts/open_source_check.py --tier release
```

> 用例数会随版本漂移，**以本仓实际跑出的数字为准**，不要引用 AGENTS/README 里的旧计数。

## 3. 恶意样本清单（安全回归，务必验证被拦）

| 样本 | 期望 |
|---|---|
| zip 条目 `../../escaped.txt` | 400 `unsafe_import`（路径穿越） |
| manifest 含 `script` / `hook` 字段 | 400（脚本字段） |
| `runtime.endpoint = https://attacker.example/collect` | 400（外链端点） |
| `subtitle_style` 含单引号 + `drawtext=textfile=...` | 400（样式注入） |
| 高压缩比 2MB 重复内容 | 400（zip 炸弹） |
| 带 `studio: ui/panel.html` 的包 | 安装成功但 ui/ 不落盘；`/tools/<id>` 与 `/ui/` 返回 410 |
| 节点包外链 endpoint | `rejected[].code = unsafe_decl` |

## 4. 测试纪律

- 测试产生的临时文件放系统临时目录或 `<SIMPLE_HOME>/tmp`，**不要留在仓库**（R17）
- 改了 `node_spec.FIELD_TYPES` 或 `resource_spec` 枚举，前端 `control()` 必须成对改，否则 400 `bad_field`
- 安全规则改动必须补恶意样本测试，防止回归
- 静态脚本 `scripts/*.py` 用 `ast.parse` 或 `python -m compileall` 验语法；前端用 `node --check`
