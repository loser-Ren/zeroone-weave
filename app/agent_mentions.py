"""聊天框 `@` 引用（画布节点 / 素材）→ 模型能读的清单。

为什么要有这一层：用户在输入框里打 `@首帧参考图`，正文里只剩一个名字；模型要
调 node.get / prompt.set / node.generate 时必须给 node_id，凭名字猜就会猜错对象
（画布上同名节点很常见，`图 1`、`节点 3` 这种自动名更是一片）。所以前端把选中
对象的 id 一起发上来，这里拼成清单塞进本轮输入 —— 只进这一轮、不进会话正文，
用户翻记录时看不到机器话。

两份文案要一致：本轮输入由服务端写（前端可能是不受控的第三方），历史正文由
浏览器写（刷新后要能续上）。前端那一份是 `static/js/global-agent.js` 的
`mentionSummary()`，两边各有一条测试钉住同一段样例，改一处就得改另一处。
"""

from typing import Any

MAX_REFS = 12
MAX_NAME = 60
MAX_PROMPT = 160
MAX_URL = 200

HEADER = "【用户 @ 点名的对象】（工具参数里的 node_id / asset_id 直接用这里的 id，不要猜）"


def _text(value: Any, limit: int) -> str:
    """压掉换行与连续空白：清单里一行一个对象，混进换行会把后面的行顶出结构。"""
    return " ".join(str(value or "").split())[:limit]


def _node_line(item: dict[str, Any]) -> str:
    ident = _text(item.get("id"), 80)
    kind = _text(item.get("type"), 20) or "?"
    bits = [f"- 节点 {ident} [{kind}]「{_text(item.get('name'), MAX_NAME)}」"]
    xy = _text(item.get("xy"), 24)
    if xy:
        bits.append(f"坐标({xy})")
    prompt = _text(item.get("prompt"), MAX_PROMPT)
    if prompt:
        bits.append(f"提示词：{prompt}")
    return " ".join(bits)


def _asset_line(item: dict[str, Any]) -> str:
    ident = _text(item.get("id"), 80)
    kind = _text(item.get("assetKind") or item.get("type"), 20) or "file"
    bits = [f"- 素材 {ident}（{kind}）{_text(item.get('name'), MAX_NAME)}"]
    url = _text(item.get("url"), MAX_URL)
    if url:
        bits.append(f"地址：{url}")
    return " ".join(bits)


def digest(mentions: Any) -> str:
    """结构化 mentions → 一段清单；空/脏数据返回空串（不占 token）。"""
    if not isinstance(mentions, list) or not mentions:
        return ""
    seen: set[str] = set()
    lines: list[str] = []
    for item in mentions[: MAX_REFS * 3]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        ident = _text(item.get("id"), 80)
        if kind not in ("node", "asset") or not ident:
            continue
        key = f"{kind}:{ident}"
        if key in seen:
            continue
        seen.add(key)
        lines.append(_node_line(item) if kind == "node" else _asset_line(item))
        if len(lines) >= MAX_REFS:
            break
    if not lines:
        return ""
    return HEADER + "\n" + "\n".join(lines)
