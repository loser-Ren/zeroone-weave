# -*- coding: utf-8 -*-
"""ComfyUI 任务结果的判定与清洗。

为什么要单独一个模块：判定「这条 history 到底算不算跑完了」原来散在 `tasks.py`
两处，两份写法还不一样 —— 轮询循环只看 `status_str` 就 break，僵尸恢复看
`outputs` 为空就 `return None`。两条规则都不完整，各自漏一种情况：

  ① 轮询循环：`/history` 在任务收尾前就可能已经有条目（部分节点先写结果），
     只要看到条目就 break，收产物时拿到的是半截输出。正确判据是
     `status.completed`，明确 `False` 时必须继续等。
  ② 僵尸恢复：明确成功但没有文件输出的工作流（纯 WebSocket 推图、忘接
     SaveImage / SaveVideo），`outputs` 为空 → 返回 None → 任务永远停在
     running，用户看着一个转不完的圈。这不是失败，是「跑完了但没有可交付物」。

判定收拢到 `judge()`，两处调同一个函数，规则只有一份。`clean_file()` 管另一半：
服务端返回的 filename / subfolder 会原样拼进 `/view` 查询串，`..`、绝对路径、
控制字符进去就等于让远端决定我们往哪取件。
"""
from __future__ import annotations

import posixpath
import re
from typing import Any, Optional

# judge() 的五种结论
PENDING = "pending"          # 还没跑完，继续等
SUCCEEDED = "succeeded"      # 跑完了，且有可交付的文件
FAILED = "failed"            # 明确报错
CANCELLED = "cancelled"      # 明确被取消
UNAVAILABLE = "unavailable"  # 跑完了，但没有任何文件输出

# ComfyUI 只在这三种目录里放文件。认不出来一律按 output（正式产物）。
FILE_TYPES = ("output", "temp", "input")

# 文件描述里出现这些一律丢弃：控制字符会污染日志与查询串，
# 换行/回车能让一条 /view 查询变成两条。
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_NAME_LIMIT = 512

# 图片/音频节点里这些键是文本，不是文件
_TEXT_KEYS = {"text", "texts", "prompt", "prompts", "string", "strings",
              "caption", "captions"}


def _status_of(entry: dict) -> dict:
    status = (entry or {}).get("status")
    return status if isinstance(status, dict) else {}


def _has_files(entry: dict) -> bool:
    outputs = (entry or {}).get("outputs")
    if not isinstance(outputs, dict):
        return False
    for node_output in outputs.values():
        if not isinstance(node_output, dict):
            continue
        for key, value in node_output.items():
            if key in _TEXT_KEYS:
                continue
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, dict) and clean_file(item):
                    return True
    return False


def judge(entry: Optional[dict]) -> dict:
    """给一条 `/history/{promptId}` 的条目定性。

    返回 `{"state": ..., "reason": ""}`。判定顺序是有讲究的，不能调换：

    1. 没有条目 → pending（连历史都还没写）
    2. `status_str` 是 error / cancelled → 直接定性，不看 outputs
       （失败任务也可能留半截输出，先判失败才不会把它当成功交付）
    3. `status.completed is False` → pending
       **这一条必须在 outputs 之前**：多节点工作流跑到一半时 outputs 里已经有
       前面节点写进去的文件，先判 outputs 会把半成品当成品。
    4. 有文件 → succeeded
    5. 明确完成（completed=true 或 status_str=success）但没文件 → unavailable
    6. 老版本 ComfyUI 没有 `status` 字段：有 outputs 就算完成，没有就继续等
    """
    if not isinstance(entry, dict) or not entry:
        return {"state": PENDING, "reason": ""}
    status = _status_of(entry)
    status_str = str(status.get("status_str") or "").strip().lower()

    if status_str in ("error", "failed"):
        return {"state": FAILED, "reason": failure_reason(status)}
    if status_str in ("cancelled", "canceled"):
        return {"state": CANCELLED, "reason": "ComfyUI 执行被取消"}

    completed = status.get("completed")
    if completed is False:
        return {"state": PENDING, "reason": ""}

    if _has_files(entry):
        return {"state": SUCCEEDED, "reason": ""}

    if completed is True or status_str == "success":
        # 明确成功但没有文件：不是执行失败，是这个工作流没有文件输出节点。
        # 单独一种状态，前端能给出「检查输出节点」这种可操作提示，
        # 而不是一句「执行失败」让人去翻 ComfyUI 日志。
        return {
            "state": UNAVAILABLE,
            "reason": "ComfyUI 执行完成，但没有可交付的文件输出"
                      "（工作流缺少 SaveImage / SaveVideo 这类文件输出节点，"
                      "或结果只通过 WebSocket 推给了页面）",
        }

    # 没有任何 status 信息的老服务：退回「有输出就算完成」
    if status:
        return {"state": PENDING, "reason": ""}
    return {"state": PENDING, "reason": ""}


def failure_reason(status: dict, prefix: str = "ComfyUI 执行出错") -> str:
    """从 `status.messages` 里取一条能读懂的原因。

    ComfyUI 的 messages 是 `[["execution_start", {...}], ["execution_error", {...}]]`
    这种 `[事件名, 数据]` 序列，直接 `str()` 给用户看到是一坨 Python 字典。
    真正有用的只有 `execution_error` 里的 `exception_message`
    （例如 "CUDA out of memory. Tried to allocate ..."）。

    倒着找：出错事件永远在末尾，正着扫会先命中 start 事件的空 message。
    两种形状都认 —— 官方是列表对，部分网关/自定义节点会包成
    `{"event": ..., "data": ...}` 或裸 dict。
    """
    messages = (status or {}).get("messages")
    rows: list[Any] = []
    if isinstance(messages, list):
        rows = messages
    elif isinstance(messages, dict):
        rows = [messages]
    for row in reversed(rows):
        payload: Any = row
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            # ["execution_error", {...}]；事件名本身也算一条可读线索
            payload = row[1]
        elif isinstance(row, dict) and isinstance(row.get("data"), dict):
            payload = row["data"]
        if not isinstance(payload, dict):
            continue
        for key in ("exception_message", "error", "message"):
            text = str(payload.get(key) or "").strip()
            if text:
                return f"{prefix}：{text[:400]}"
    return prefix


def clean_file(item: Any) -> Optional[dict]:
    """清洗 history outputs 里的一个文件描述；不合规返回 None（丢弃，不报错）。

    丢弃而不是抛错：一个节点给了坏路径，不该让整条任务的产物全丢。调用方
    逐个 drop 后照常交付剩下的。
    """
    if not isinstance(item, dict):
        return None
    filename = str(item.get("filename") or "").strip()
    if not filename:
        return None
    filename = _safe_relpath(filename)
    if not filename:
        return None
    subfolder = str(item.get("subfolder") or "").strip()
    subfolder = _safe_relpath(subfolder) or ""
    # 自定义节点常把相对目录写进 filename 而 subfolder 留空（ComfyUI_frontend#12437）。
    # 显式 subfolder 优先，空的时候才拆 —— 反过来会重复拼接目录。
    if not subfolder and "/" in filename:
        head, tail = filename.rsplit("/", 1)
        if tail:
            filename, subfolder = tail, head
    file_type = str(item.get("type") or "").strip().lower()
    if file_type not in FILE_TYPES:
        file_type = "output"
    return {"filename": filename, "subfolder": subfolder, "type": file_type}


def _safe_relpath(value: str) -> str:
    """把一个服务端给的路径收敛成安全的相对路径；不安全返回空串。

    拒绝的每一类都有具体后果：绝对路径和盘符能让我们去取任意本地文件，
    `..` 段能穿出 ComfyUI 的输出目录，控制字符能把一条查询拆成两条。
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > _NAME_LIMIT:
        return ""
    if _CONTROL_RE.search(text):
        return ""
    text = text.replace("\\", "/")
    if text.startswith("/") or _DRIVE_RE.match(text):
        return ""
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return ""
    if not parts:
        return ""
    joined = posixpath.join(*parts)
    return joined if len(joined) <= _NAME_LIMIT else ""


def view_query(item: dict) -> Optional[str]:
    """把清洗后的文件描述拼成 `/view` 的查询串；脏数据返回 None。"""
    clean = clean_file(item)
    if not clean:
        return None
    from urllib.parse import urlencode
    return urlencode({"filename": clean["filename"], "type": clean["type"],
                      "subfolder": clean["subfolder"]})


def has_deliverable(result: dict) -> bool:
    """产物结构里到底有没有东西能给用户。

    `task_outputs.collect()` 即使一条都没取到也会返回一个完整骨架（各桶为空），
    所以不能用「result 非空」判断。视频任务只出了图的情况在这里算有交付
    （图能看），但 `videos` 会是空 —— 上层若严格要求视频，自己再查桶。
    """
    if not isinstance(result, dict):
        return False
    items = result.get("items")
    if isinstance(items, list) and items:
        return True
    for key in ("images", "videos", "audios", "texts", "files", "outputs"):
        value = result.get(key)
        if isinstance(value, list) and value:
            return True
    return False
