# 开发与验证

本地怎么跑测试、改了界面怎么验、示例数据在哪。

---

## 验证

```bat
python tests\test_e2e.py                      :: 140 项，真实服务 + 假 ComfyUI + MCP SDK
python tests\test_core.py                     :: 148 项，需要 httpx（TestClient）
python -c "import compileall; print(compileall.compile_dir('app', quiet=1))"
node --check static\js\canvas-list.js
node --check static\js\edition-simple.js
node --check static\js\asset-manager.js
for %f in (static\js\canvas-*.js) do node --check %f
node --check static\js\model-app.js
node --check static\js\workflow-exchange.js
python scripts\open_source_check.py            :: 开源红线自检（发布前加 --tier release）
curl http://127.0.0.1:3200/api/status
:: 改了界面时另跑（UI_SHOT_PY 指向装了 playwright 的解释器，见 4.5 / skill）
"%UI_SHOT_PY%" tests\ui_shot.py --url http://127.0.0.1:3200/<页面> --check --out out.png
```

`test_e2e.py` 用临时 `SIMPLE_HOME` + 随机端口拉一个真实 uvicorn，覆盖页面、CRUD、
409、回收站、版本、导入导出、上传与 Range、导入任务、剪贴板、421 准入与安全响应头，
资产库的手动入库 / 去重 / 编辑筛选 / 回收站 / 引用保护，
以及生成通道的目录、两条提交契约、任务轮询、取消、快照与重跑（走 `tests/fake_comfy.py`，
**不需要本机真的装 ComfyUI**）。复现环境用 `pip install -r requirements-lock.txt`。

手工过一遍：新建画布 → 拖两个节点、连线、写提示词 → Ctrl+S → 刷新 → 导出 JSON → 导入 → 删除进回收站 → 恢复。
资产库：右键节点「保存到我的资产」→ 打开资产管理 → 改分类/标签/提示词 → 回收站 → 恢复 → 插入画布。

`examples/demo-canvas.json` 是一块虚构的示例分镜（4 节点 3 连线），首页「导入 → 画布 JSON」直接选它即可；
它带 `settings.h3Tidy = true`，所以首开不会自动重排手写坐标。

最近一次全量验收（含导出侧规范化可选参数与真实 ComfyUI 产物核验）记录在 `tests/功能测试报告.md`。
