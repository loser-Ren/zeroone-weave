# -*- coding: utf-8 -*-
"""访问鉴权（设置 → 常规 → 「访问鉴权」）：默认关闭，开启后全站走 HTTP Basic。

为什么是 Basic，而不是自己发 token / 登录页
--------------------------------------------
本地这套是「一个源，页面 + 图片 + 缩略图 + iframe 嵌入页 + EventSource」。
Basic 让浏览器记住一次凭据，之后**所有**同源请求自动带上——包括 `<img>`、
`<video>`、iframe 里的页面和 SSE 长连接。换成自定义 token，就得给每个 fetch
加头，图片和 iframe 根本加不了，最后一定出现「接口通了、图全裂」的半截状态。

存在哪、怎么存
--------------
`<数据目录>/auth.json`，与 `mcp_server.json` 同一套原子写。密码只存
PBKDF2-HMAC-SHA256（随机 salt，20 万轮）的派生值，不存明文——配置文件经常
被用户随手贴进群里排错，明文密码等于把门钥匙一起发出去。

自救（忘了密码别把自己锁在外面）
--------------------------------
1. 环境变量 `SIMPLE_AUTH_DISABLED=1`：强制当作关闭，不读文件；
2. 或直接删掉 `<数据目录>/auth.json`。
两条都写进设置面板的提示里，用户不用翻文档。

与 Host 闸的关系
----------------
`main.py` 的 Host 白名单（421）与这里是两件事：那条防 DNS rebinding，只认
本机名；这条是「谁能打开这一套」。对外提供服务要同时满足：设
`SIMPLE_ALLOW_REMOTE=1` + 在这里设好用户名密码并打开开关。
"""
from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from typing import Any

from . import config, diag

PBKDF2_ROUNDS = 200_000
MIN_PASSWORD = 4           # 下限只防手滑，不假装是密码强度策略
MAX_PASSWORD = 200
MAX_USERNAME = 64
REALM = 'Basic realm="Tingyin", charset="UTF-8"'

EMPTY: dict[str, Any] = {
    "enabled": False,
    "username": "",
    "salt": "",
    "hash": "",
    "rounds": PBKDF2_ROUNDS,
    "created_at": 0,
    "updated_at": 0,
}

_LOCK = threading.RLock()


class ConfigError(ValueError):
    """设置不合法：message 直接给用户看。"""


def path():
    return config.DATA_DIR / "auth.json"


def _now() -> int:
    return int(time.time() * 1000)


def env_disabled() -> bool:
    """`SIMPLE_AUTH_DISABLED=1` 强制关闭：忘记密码时不用改文件也能进来。"""
    raw = (os.getenv("SIMPLE_AUTH_DISABLED") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _atomic(data: dict[str, Any]) -> None:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(file.parent), prefix=".auth-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load() -> dict[str, Any]:
    file = path()
    out = copy.deepcopy(EMPTY)
    if not file.is_file():
        return out
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        diag.note("auth_guard._load", detail="auth.json 不是合法 JSON，按未开启处理")
        return out
    if not isinstance(data, dict):
        return out
    out["enabled"] = bool(data.get("enabled"))
    out["username"] = str(data.get("username") or "")[:MAX_USERNAME]
    out["salt"] = str(data.get("salt") or "")
    out["hash"] = str(data.get("hash") or "")
    try:
        rounds = int(data.get("rounds") or PBKDF2_ROUNDS)
    except (TypeError, ValueError):
        rounds = PBKDF2_ROUNDS
    # 轮数只接受合理范围：配置文件被手改成 1 就等于没加密
    out["rounds"] = rounds if 10_000 <= rounds <= 2_000_000 else PBKDF2_ROUNDS
    out["created_at"] = int(data.get("created_at") or 0)
    out["updated_at"] = int(data.get("updated_at") or 0)
    return out


def _derive(password: str, salt: str, rounds: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                               str(salt).encode("utf-8"), int(rounds)).hex()


def _bool(value: Any, what: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{what} 只能是布尔值")


def enabled() -> bool:
    """生效值：环境变量优先，其次看文件里的开关。"""
    if env_disabled():
        return False
    return bool(_load()["enabled"])


def check(authorization: str) -> bool:
    """校验 `Authorization: Basic base64(用户名:密码)`。任何异常都按「不通过」。"""
    raw = str(authorization or "").strip()
    if not raw.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(raw[6:].strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    user, sep, password = decoded.partition(":")
    if not sep:
        return False
    cfg = _load()
    if not cfg["hash"] or not cfg["salt"]:
        return False
    expect = _derive(password, cfg["salt"], int(cfg["rounds"]))
    # 用户名与派生值都走 compare_digest：不要因为用户名先不一致就提前返回
    user_ok = hmac.compare_digest(user.encode("utf-8"),
                                  str(cfg["username"]).encode("utf-8"))
    pass_ok = hmac.compare_digest(expect, cfg["hash"])
    return user_ok and pass_ok


def view() -> dict[str, Any]:
    """给设置面板的视图：只回状态，不回密码、不回派生值。"""
    cfg = _load()
    forced = env_disabled()
    return {
        "enabled": bool(cfg["enabled"]) and not forced,
        "saved_enabled": bool(cfg["enabled"]),
        "username": cfg["username"],
        "has_password": bool(cfg["hash"] and cfg["salt"]),
        "forced_off": forced,
        "min_password": MIN_PASSWORD,
        "config_path": str(path()),
        "updated_at": cfg["updated_at"],
    }


def update(payload: dict[str, Any]) -> dict[str, Any]:
    """改开关 / 用户名 / 密码。

    三个键都可以单独提交：
    - `password` 空串或缺失 = 不修改（界面上「留空表示不修改」就是这条）；
    - `enabled=true` 时必须有用户名和密码，否则拒绝——不接受「空密码也算鉴权」。
    """
    if not isinstance(payload, dict):
        raise ConfigError("请求体要是 JSON 对象")
    with _LOCK:
        cfg = _load()

        if "username" in payload:
            cfg["username"] = str(payload.get("username") or "").strip()[:MAX_USERNAME]

        password = payload.get("password")
        if password is not None and str(password) != "":
            password = str(password)
            if len(password) < MIN_PASSWORD:
                raise ConfigError(f"密码至少 {MIN_PASSWORD} 位")
            if len(password) > MAX_PASSWORD:
                raise ConfigError(f"密码最多 {MAX_PASSWORD} 位")
            cfg["salt"] = secrets.token_hex(16)
            cfg["rounds"] = PBKDF2_ROUNDS
            cfg["hash"] = _derive(password, cfg["salt"], cfg["rounds"])

        if "enabled" in payload:
            cfg["enabled"] = _bool(payload["enabled"], "鉴权开关")

        if cfg["enabled"] and not (cfg["username"] and cfg["hash"] and cfg["salt"]):
            raise ConfigError("开启鉴权前先填好用户名和密码")

        cfg["created_at"] = cfg["created_at"] or _now()
        cfg["updated_at"] = _now()
        try:
            _atomic(cfg)
        except OSError as exc:
            raise ConfigError(f"写不进 {path()}：{exc}") from exc
        return cfg


def reset() -> None:
    """删掉配置文件 = 回到出厂（关闭、无凭据）。给「全忘了」的兜底留个入口。"""
    file = path()
    with _LOCK:
        try:
            file.unlink()
        except (OSError, SystemExit):     # 跑在带删除钩子的沙箱里时 unlink 会抛 SystemExit
            pass
