# 画布接入 Skill

这是随仓库分发的 Agent Skill 源码，用于教 MCP / CLI 客户端安全操作本机画布服务。

## 安装

```bat
python scripts\listening_bridge.py skills-install --force
```

默认安装到 `%USERPROFILE%\.codex\skills\canvas-ops`。其它客户端可用 `--target` 指定目录。

## 打包

```bat
python scripts\listening_bridge.py skills-pack --output "%TEMP%\canvas-ops.zip" --force
```

## MCP 配置

```bat
python scripts\listening_bridge.py config
```

输出的 JSON 可放入支持 stdio MCP 的客户端。MCP 传输使用官方 Python SDK；
首次使用先执行 `pip install -r requirements.txt`。

工具契约、REST 映射、安全边界、排错与后续路线见 `CONTINUATION.md`。
