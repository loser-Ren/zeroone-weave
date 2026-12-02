# -*- coding: utf-8 -*-
"""版本更新检查：只回答「有没有新版本」，不下载、不安装、不改任何文件。

刻意做得很小，因为它是启动路径上的外部网络请求，做多了就是负担。四条边界：

  1. **只读**。整个模块不下载安装包、不写版本号、不做替换。用户看到提示后自己去
     Release 页面取 —— 自动更新的风险（半装、签名、杀不掉旧进程）远大于收益。
  2. **查询要能区分「确认最新」和「没查成」**。这两个在 UI 上是两句话：
     前者可以说「已是最新版本」，后者只能说「暂时无法检查」。把超时/404/限流
     都说成「已是最新」，等于让用户以为自己在用最新版。
  3. **失败也要缓存一小会儿**。不缓存的话，网络不通时每点一次「检查更新」都要
     再等满一次超时；缓存 5 分钟，用户点得再勤也只疼一次。
  4. **版本比较不能用字符串**。`"1.10.0" < "1.9.0"` 在字符串序里成立，会让已经
     升级的人被反复提示「有新版本」。

清单支持两种形状（都不含任何私密信息）：
  - GitHub Releases API：`{"tag_name": "v0.2.0", "body": "...", "html_url": "..."}`
  - 自建清单：`{"version": "0.2.0", "notes": "...", "url": "..."}`
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Optional

import httpx

from . import __version__, config

# 查询结果的四种定性。ok 之外都不是「已是最新」，只是「这次没得到答案」。
OK = "ok"
NO_RELEASE = "no_release"     # 仓库还没发布过版本（404），属于正常状态
UNREACHABLE = "unreachable"   # 连不上 / 超时
ERROR = "error"               # 响应来了但不能用（限流、5xx、格式不对）

# 单飞锁：几个入口（状态栏、设置页、手动点）同时问，只让一个真的发请求。
# 后进来的会在锁上等，等到了直接命中刚写好的缓存。
_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"at": 0.0, "data": None}
_FAIL_TTL = 300

# 只取「数字段」：v1.2.3 / 1.2.3-beta.1 / 2026.11.15 都能吃
_VERSION_RE = re.compile(r"(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.\-]+))?")


def parse_version(text: str) -> Optional[tuple[tuple[int, ...], str]]:
    """把版本串拆成（数字段元组, prerelease 后缀）。

    解析不出来返回 None —— 宁可认为「不知道谁新」，也不猜。
    """
    raw = str(text or "").strip().lstrip("vV")
    if not raw:
        return None
    hit = _VERSION_RE.search(raw)
    if not hit:
        return None
    numbers = tuple(int(part) for part in hit.group(1).split(".") if part != "")
    if not numbers:
        return None
    return numbers, str(hit.group(2) or "")


def compare(left: str, right: str) -> int:
    """比较两个版本号：left 新于 right 返回 1，相同 0，旧 -1。

    段数不等时短的一侧补 0（"1.2" 等于 "1.2.0"）。
    prerelease 更低：1.0.0-beta < 1.0.0，这是语义化版本的规定，
    不按字典序比（否则 "beta" > "" 会得出相反结论）。
    """
    a = parse_version(left)
    b = parse_version(right)
    if a is None or b is None:
        return 0
    left_nums, right_nums = a[0], b[0]
    width = max(len(left_nums), len(right_nums))
    for index in range(width):
        x = left_nums[index] if index < len(left_nums) else 0
        y = right_nums[index] if index < len(right_nums) else 0
        if x != y:
            return 1 if x > y else -1
    left_pre, right_pre = a[1], b[1]
    if left_pre and not right_pre:
        return -1
    if right_pre and not left_pre:
        return 1
    if left_pre != right_pre:
        return 1 if left_pre > right_pre else -1
    return 0


def normalize(payload: Any) -> Optional[dict]:
    """把两种清单形状归一成 `{version, notes, url}`；缺版本号返回 None。"""
    if not isinstance(payload, dict):
        return None
    version = str(payload.get("version") or payload.get("tag_name") or "").strip()
    if not version:
        return None
    notes = str(payload.get("notes") or payload.get("body") or "").strip()
    url = str(payload.get("url") or payload.get("html_url") or "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        # 清单里的 url 直接给用户点，只放行 http(s)：javascript: 之类的
        # 一旦进了前端 href 就是一个可点的脚注。
        url = ""
    return {"version": version, "notes": notes[:2000], "url": url}


def _fetch(url: str, timeout: float) -> tuple[str, Any]:
    """发一次查询，返回 `(state, payload_or_reason)`。不抛异常给上层。"""
    headers = {
        # GitHub API 不接受没有 UA 的请求（回 403），自建清单也普遍需要它
        "User-Agent": f"libtvs-simple/{__version__}",
        "Accept": "application/vnd.github+json, application/json",
    }
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=True) as client:
            response = client.get(url, headers=headers)
    except Exception as exc:  # noqa: BLE001 - 网络问题一律归到「没查成」
        return UNREACHABLE, f"连不上更新服务（{type(exc).__name__}）"
    if response.status_code == 404:
        return NO_RELEASE, "这个仓库还没有发布过版本"
    if response.status_code in (403, 429):
        # GitHub 未登录限流是 403（不是 429），两者都按「稍后再试」处理，
        # 不能让用户以为项目没了新版本。
        return ERROR, "更新服务暂时拒绝访问（可能触发了频率限制），稍后再试"
    if response.status_code >= 400:
        return ERROR, f"更新服务返回 HTTP {response.status_code}"
    try:
        return OK, response.json()
    except (ValueError, json.JSONDecodeError):
        return ERROR, "更新服务的响应不是合法 JSON"


def _payload(url: str = "", timeout: float = 0.0, current: str = "") -> dict:
    """真正做一次查询并组装结果（不含缓存）。"""
    url = url or config.UPDATE_URL
    current = current or __version__
    base = {
        "current": current,
        "latest": "",
        "available": False,
        "notes": "",
        "url": "",
        "checked_at": 0.0,
        "message": "",
    }
    if not url:
        base.update(state=ERROR, message="没有配置更新清单地址")
        return base

    state, payload = _fetch(url, timeout or config.UPDATE_TIMEOUT)
    if state != OK:
        # 这里的消息不能出现「已是最新」：没查成就是没查成
        base.update(state=state, message=payload)
        return base

    info = normalize(payload)
    if not info:
        base.update(state=ERROR, message="更新清单里没有版本号")
        return base

    base["latest"] = info["version"]
    base["notes"] = info["notes"]
    base["url"] = info["url"]
    base["state"] = OK
    delta = compare(info["version"], current)
    if delta > 0:
        base["available"] = True
        base["message"] = f"有新版本 {info['version']}（当前 {current}）"
    elif delta == 0:
        base["message"] = f"已是最新版本（{current}）"
    else:
        # 本地版本比线上还新：多半是开发中（或用户自己改了版本号）。
        # 不提示更新，也不说「已是最新」—— 那句话在这里是错的。
        base["message"] = f"当前版本 {current} 高于线上最新 {info['version']}"
    return base


def status(force: bool = False) -> dict:
    """返回更新检查结果。命中缓存时不再发请求。

    `force=True` 用于用户手动点「检查更新」：跳过缓存，但仍然串行（单飞）。
    """
    if not config.UPDATE_CHECK:
        return {
            "current": __version__, "latest": "", "available": False,
            "notes": "", "url": "", "checked_at": 0.0, "enabled": False,
            "state": "disabled",
            "message": "更新检查已关闭（SIMPLE_UPDATE_CHECK=off）",
        }
    with _LOCK:
        cached = _CACHE.get("data")
        age = time.time() - float(_CACHE.get("at") or 0)
        ttl = config.UPDATE_TTL if (cached and cached.get("state") == OK) else _FAIL_TTL
        if cached and not force and age < ttl:
            return dict(cached, enabled=True, cached=True)
        data = _payload()
        data["checked_at"] = time.time()
        _CACHE["data"] = data
        _CACHE["at"] = time.time()
        return dict(data, enabled=True, cached=False)


def reset() -> None:
    """清空缓存（测试与「切换更新源」后使用）。"""
    with _LOCK:
        _CACHE["data"] = None
        _CACHE["at"] = 0.0
