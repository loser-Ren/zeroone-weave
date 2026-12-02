# -*- coding: utf-8 -*-
"""ComfyUI 客户端：上传、object_info、提交、轮询、下载输出。"""
from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

import httpx

from . import channel_plugins, comfy_result, config, media, workflow_probe

log = logging.getLogger("storyboard.comfy")

_INFO_LOCK = threading.Lock()
# 多端点池下每台机器的 object_info 可能不同（装了不同的模型 / 节点包），
# 所以缓存按 base 分键，不能像单端点时那样全进程共用一份。
_INFO_CACHE: dict[str, Any] = {}
_INFO_TTL = 60.0
# 整份 object_info 是 4000+ 节点 / 9MB 量级，ComfyUI 现场生成要 4-5 秒。它只在
# 「建模型目录时反查 seed 上限 / 下拉候选」被读，而这类信息一天里几乎不变，所以
# 内存过期不该让请求去等网络（先回上一次的快照，网络交给后台线程）。进程重启后
# 内存是空的，此时读磁盘快照（9MB JSON ≈ 60-100ms）—— 那 4-5 秒的「首次打开卡」
# 本质是重启后缓存为空，不是 TTL 太短。
_INFO_DISK_MAX_AGE = 7 * 24 * 3600.0
_INFO_REFRESHING: set[str] = set()

# 单节点声明缓存：只关心一两个节点的场景（可选值校验、参数面板）不必拉全量。
# 键带上 base，多端点池下 A 机有的节点 B 机不一定有。
_CLASS_CACHE: dict[tuple[str, str], dict] = {}
_CLASS_TTL = 30.0

# ---------------------------------------------------------------- 执行端路由
# 多 URL 池下，一次任务的 submit / history / cancel / view 必须打在**同一台**机器上：
# 提交给 A 机却去 B 机查 history，任务会一直查不到结果直到超时。调度只在任务线程
# 入口做一次，选中结果绑到 thread-local；prompt_id → target 的映射给 HTTP 线程里的
# 进度查询 / 取消补一次绑定。没绑定时行为与改造前完全一致（读默认渠道）。
_TARGET_LOCAL = threading.local()
_PROMPT_TARGETS: dict[str, dict] = {}
_PROMPT_TARGET_LOCK = threading.Lock()


def bind_target(target: Optional[dict]) -> None:
    """给当前线程绑定选中的执行端；传 None 等于清掉。"""
    _TARGET_LOCAL.target = target if isinstance(target, dict) and target.get("base") else None


def clear_target() -> None:
    _TARGET_LOCAL.target = None


def current_target() -> Optional[dict]:
    return getattr(_TARGET_LOCAL, "target", None)


def target_of(prompt_id: str) -> Optional[dict]:
    with _PROMPT_TARGET_LOCK:
        return _PROMPT_TARGETS.get(str(prompt_id or ""))


@contextmanager
def _prompt_scope(prompt_id: str):
    """按 prompt_id 恢复执行端；当前线程已绑定时不覆盖。"""
    if current_target() is None:
        hit = target_of(prompt_id)
        if hit:
            bind_target(hit)
            try:
                yield
            finally:
                clear_target()
            return
    yield


@contextmanager
def target_scope(target: Optional[dict]):
    """临时把调用打到指定执行端（手动操作那类「用户点名要某台机器」的场景）。

    与 `_prompt_scope` 的区别：这是**用户显式选的**，所以当前线程已绑定时
    也不让位 —— 用户点名 A 机，就不能因为线程里恰好绑着 B 机而改打 B 机。
    传空（或没有 base）时什么都不做，行为与不包这一层完全一致。
    """
    hit = target if isinstance(target, dict) and target.get("base") else None
    if hit is None:
        yield
        return
    previous = current_target()
    bind_target(hit)
    try:
        yield
    finally:
        bind_target(previous)


def _current_base() -> str:
    target = current_target()
    return target["base"] if target else channel_plugins.resolve()["base"]


def _clean_targets(targets: Optional[list]) -> list[dict]:
    """去重（同 base 只传一次）并丢掉没有 base 的条目。"""
    out: list[dict] = []
    seen: set[str] = set()
    for item in targets or []:
        if not isinstance(item, dict):
            continue
        base = str(item.get("base") or "").strip().rstrip("/")
        if not base or base in seen:
            continue
        seen.add(base)
        out.append({**item, "base": base})
    return out


def current_targets() -> list[dict]:
    """本次「素材上传」要传的机器清单；空表示按默认渠道单端。"""
    return list(getattr(_TARGET_LOCAL, "targets", None) or [])


@contextmanager
def upload_multi_scope(targets: Optional[list]):
    """把**素材上传**分发到全部候选执行端。

    为什么不能只传第一台：执行池选机发生在提交时，上传发生在组请求时，
    两者不是同一时刻，池子完全可能把任务派给没收到素材的另一台——
    单端时看不出来，多端时就是「Invalid image file」。
    上传不像提交，重复传同一份到 N 台是幂等的（同名覆盖），没有副作用。

    与 `target_scope` 的区别：那个是「这一次调用只打这台」，这个是「这几台都要」。
    """
    cleaned = _clean_targets(targets)
    if not cleaned:
        yield
        return
    previous = getattr(_TARGET_LOCAL, "targets", None)
    _TARGET_LOCAL.targets = cleaned
    try:
        yield
    finally:
        _TARGET_LOCAL.targets = previous


def _bound_timeout(key: str, fallback: float) -> float:
    """四档超时（request / poll / interval / download）来自选中端点的执行契约。"""
    target = current_target()
    times = target.get("timeouts") if isinstance(target, dict) else None
    if isinstance(times, dict):
        try:
            return float(times.get(key) or fallback)
        except (TypeError, ValueError):
            pass
    return fallback


class ComfyError(RuntimeError):
    pass


class ComfyValidation(ComfyError):
    """提交被校验拒了，且响应里带着「我这儿有哪些候选」。

    单独一种异常是为了让调用方能**自动修一次**：ComfyUI 的候选清单是它此刻真实
    认得的那一份，比我们缓存的节点表可信。别的失败（缺节点、连线错）改名没用，
    照旧抛 `ComfyError`，不让人误以为重试能解决问题。
    """

    def __init__(self, message: str, body: Optional[dict] = None):
        super().__init__(message)
        self.body = body if isinstance(body, dict) else {}


_LIST_DETAILS_RX = re.compile(
    r"([A-Za-z_][\w.\-]*)\s*:\s*(.+?)\s+not in\s+(\[.*\])\s*$", re.S)


def value_repairs(body: Optional[dict]) -> list[dict]:
    """从校验失败响应里挑出「这个名字不在清单内」的条目，连候选清单一起交出来。

    返回 `[{node, class_type, input, value, options}]`。两种响应形态都认：
    新版把结构化字段放在 `extra_info`（`input_name` / `received_value` /
    `input_config`），老版只有一句 python 味的 `details`
    （`vae_name: 'A/b.safetensors' not in ['A\\\\b.safetensors', ...]`）。
    只认这一类错误 —— 别的校验失败改名也修不好。
    """
    found: list[dict] = []
    if not isinstance(body, dict):
        return found
    for node_id, info in (body.get("node_errors") or {}).items():
        info = info if isinstance(info, dict) else {}
        for item in info.get("errors") or []:
            item = item if isinstance(item, dict) else {}
            kind = str(item.get("type") or "")
            message = str(item.get("message") or "")
            if kind != "value_not_in_list" and "not in list" not in message.lower():
                continue
            extra = item.get("extra_info") if isinstance(item.get("extra_info"), dict) else {}
            name = str(extra.get("input_name") or "")
            value = extra.get("received_value")
            options = extra.get("input_config")
            if isinstance(options, list) and options and isinstance(options[0], list):
                options = options[0]
            if not name or not isinstance(value, str) or not isinstance(options, list):
                name, value, options = _repair_from_details(str(item.get("details") or ""))
            if not name or not isinstance(value, str):
                continue
            found.append({
                "node": str(node_id),
                "class_type": str(info.get("class_type") or ""),
                "input": name,
                "value": value,
                "options": [str(one) for one in (options or []) if isinstance(one, str)],
            })
    return found


def _repair_from_details(text: str) -> tuple[str, Any, list]:
    """从 `输入名: '值' not in [...]` 这句里抠出输入名、值和候选清单。"""
    hit = _LIST_DETAILS_RX.search(text or "")
    if not hit:
        return "", "", []
    name, raw = hit.group(1), hit.group(2).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        raw = raw[1:-1]
    options = _loose_list(hit.group(3))
    return (name, raw, options) if options else ("", "", [])


def _loose_list(text: str) -> list:
    """把 `['a', 'b']` 这种清单文本变成字符串列表。

    先用 `ast.literal_eval`：对面按 repr 输出时反斜杠已经转义过，这是正路
    （实测 ComfyUI 的 details 就是 `repr` 形态）。对面要是不转义，literal_eval
    会因为 `\\x` 不是合法转义而炸 —— 那时退回「按逗号切、去引号」，只求把候选名
    原样拿出来。宁可格式糙一点，也别把一条能自动修的错误变成修不了。
    """
    try:
        options = ast.literal_eval(text)
        if isinstance(options, list):
            picked = [one for one in options if isinstance(one, str)]
            if picked:
                return picked
    except (ValueError, SyntaxError):
        pass
    body = str(text or "").strip()
    if body.startswith("[") and body.endswith("]"):
        body = body[1:-1]
    return [part.strip().strip("'\"") for part in body.split(",") if part.strip()]


def clear_info_cache(disk: bool = True) -> None:
    """切换渠道后别把旧主机的 object_info 发给新主机。

    `disk=True` 连磁盘快照一起作废：换端点（或启停插件改变节点集合）之后，旧机器
    的节点表不只是「旧」，而是「错的」，不能靠 TTL 慢慢过期。
    """
    bases: list[str] = []
    with _INFO_LOCK:
        bases = list(_INFO_CACHE)
        _INFO_CACHE.clear()
        _CLASS_CACHE.clear()
    if disk:
        try:
            cache_dir = _info_cache_dir()
            if cache_dir.is_dir():
                for path in cache_dir.glob("object_info-*.json"):
                    path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - 清缓存失败不该让配置写入失败
            pass


def _info_cache_dir() -> Path:
    # 按调用取 config.DATA_DIR（测试会把它换到临时目录），不要在 import 期算成常量。
    return Path(config.DATA_DIR) / "cache"


def _info_snapshot_path(base: str) -> Path:
    key = hashlib.sha1(str(base or "").encode("utf-8")).hexdigest()[:16]
    return _info_cache_dir() / f"object_info-{key}.json"


def _read_info_snapshot(base: str) -> Optional[tuple[dict, float]]:
    """读磁盘快照。读不到 / 版本不对 / 太旧都返回 None，交给调用方走网络。"""
    try:
        with open(_info_snapshot_path(base), "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception:  # noqa: BLE001 - 快照损坏等价于没有快照
        return None
    if not isinstance(raw, dict):
        return None
    data, ts = raw.get("data"), raw.get("ts")
    if not isinstance(data, dict) or not data:
        return None
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return None
    if time.time() - ts > _INFO_DISK_MAX_AGE:
        return None
    return data, ts


def _write_info_snapshot(base: str, data: dict, ts: float) -> None:
    path = _info_snapshot_path(base)
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"ts": ts, "base": base, "data": data}, fh)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 - 快照写不下去只影响下次重启，不影响本次返回
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _fetch_info(base: str) -> dict:
    try:
        with _client(30) as client:
            response = client.get("/object_info")
            response.raise_for_status()
            data = response.json()
    except Exception as exc:  # noqa: BLE001 - 统一成 ComfyError，调用方按同一个契约处理
        raise ComfyError(f"读取 ComfyUI object_info 失败：{exc}") from exc
    if not isinstance(data, dict):
        raise ComfyError("读取 ComfyUI object_info 失败：返回的不是节点表")
    return data


def _store_info(base: str, data: dict) -> None:
    ts = time.time()
    with _INFO_LOCK:
        _INFO_CACHE[base] = {"data": data, "ts": ts}
        if len(_INFO_CACHE) > 16:
            oldest = sorted(_INFO_CACHE, key=lambda k: _INFO_CACHE[k]["ts"])[:-8]
            for key in oldest:
                _INFO_CACHE.pop(key, None)
    _write_info_snapshot(base, data, ts)


def _refresh_info_async(base: str, target: Optional[dict]) -> None:
    """后台刷一次。同一 base 只排一个 —— 首屏几个接口同时发现缓存过期时，
    别把 ComfyUI 打成并发拉 9MB。失败就静默留着旧快照，下次再试。"""
    with _INFO_LOCK:
        if base in _INFO_REFRESHING:
            return
        _INFO_REFRESHING.add(base)

    def run() -> None:
        # 后台线程没有请求上下文，端点跟着快照走；否则多端点池下会去拉默认端点的
        # 节点表，再以 base 的名字写进缓存 —— 张冠李戴比慢严重得多。
        bind_target(target)
        try:
            data = _fetch_info(base)
        except Exception:  # noqa: BLE001 - 后台刷新失败不该冒泡到任何请求
            data = None
        try:
            if data:
                _store_info(base, data)
        finally:
            with _INFO_LOCK:
                _INFO_REFRESHING.discard(base)

    try:
        threading.Thread(target=run, name="comfy-info-refresh", daemon=True).start()
    except Exception:  # noqa: BLE001 - 线程起不来就退回「用旧快照」，不是错误
        with _INFO_LOCK:
            _INFO_REFRESHING.discard(base)


def _client(timeout: Optional[float] = None, channel: str = "",
            target: Optional[dict] = None) -> httpx.Client:
    # trust_env=False：系统里的 HTTP_PROXY 会把 127.0.0.1 也走代理（实测 WinError 10061）。
    # 优先级：显式 target > 线程绑定（任务选中了端点）> 渠道注册表默认执行端。
    bound = target if isinstance(target, dict) and target.get("base") else current_target()
    if bound:
        base = str(bound["base"])
        headers = bound.get("headers") or {}
        default_timeout = float(bound.get("timeout") or config.COMFY_TIMEOUT)
    else:
        resolved = channel_plugins.resolve(channel)
        base, headers = resolved["base"], resolved["headers"] or {}
        default_timeout = float(resolved["timeout"] or config.COMFY_TIMEOUT)
    # follow_redirects 必须关着：httpx 对 301/302/303 会把 POST 降级成 GET 并丢掉
    # 请求体 —— 上传"成功"了但图没落盘，任务运行时才报 Invalid image file。
    # 远程反代（http→https、补尾斜杠）很爱回 3xx，所以由 `_upload_once` 自己识别
    # 并给出「把执行端地址配成最终地址」的明确报错，而不是让跳转悄悄吃掉 body。
    return httpx.Client(base_url=base, timeout=timeout or default_timeout,
                        trust_env=False, headers=headers or None,
                        follow_redirects=False)


def online() -> bool:
    try:
        with _client(3) as client:
            return client.get("/system_stats").status_code == 200
    except Exception:
        return False


def system_stats() -> dict:
    try:
        with _client(5) as client:
            response = client.get("/system_stats")
            response.raise_for_status()
            return response.json()
    except Exception as exc:
        raise ComfyError(f"ComfyUI 不可达：{exc}") from exc


def _upload_once(name: str, source, content_type: str, target: Optional[dict],
                 timeout: float) -> str:
    """把一份素材传到**一台**机器，返回 ComfyUI 侧文件名。

    ``source`` 可以是 bytes（小文件）或已经打开的文件对象（大文件流式）。
    """
    base = str((target or {}).get("base") or "")
    try:
        with _client(timeout, target=target) as client:
            base = str(client.base_url).rstrip("/")
            response = client.post(
                "/upload/image",
                files={"image": (name, source, content_type or "application/octet-stream")},
                data={"overwrite": "true"},
            )
            if 300 <= response.status_code < 400:
                # 不带 body 跟随 301/302 等于把图丢掉（httpx 会把 POST 降级成 GET），
                # 所以这里一次都不跟，直接把「跳去哪」告诉用户去改配置。
                location = response.headers.get("location") or "(未给 Location)"
                raise ComfyError(
                    f"上传到 ComfyUI（{base}）被重定向（{response.status_code} → {location}）："
                    "跳转会丢掉请求体，请把执行端地址直接配成最终地址（含 https / 尾斜杠）")
            if response.status_code != 200:
                raise ComfyError(_error_text(response))
            data = response.json()
    except ComfyError:
        raise
    except OSError as exc:
        raise ComfyError(f"读取素材失败：{exc}") from exc
    except Exception as exc:
        # 带上地址：换过端口 / 多执行端时，光看「连接被拒绝」没法判断打到了哪台
        where = "（%s）" % base if base else ""
        raise ComfyError(f"上传到 ComfyUI{where}失败：{exc}") from exc
    subfolder = str(data.get("subfolder") or "").strip("/")
    uploaded = str(data.get("name") or name)
    return f"{subfolder}/{uploaded}" if subfolder else uploaded


def _upload_dispatch(name: str, opener, content_type: str, timeout: float) -> str:
    """按当前绑定决定传一台还是传一串。

    ``opener()`` 每次调用返回一份可发送的 source：多端时要重开文件句柄，
    同一个句柄第二次发出去是空的（流已读完）。
    """
    targets = current_targets()
    if not targets:
        return _upload_once(name, opener(), content_type, current_target(), timeout)
    done: list[str] = []
    failures: list[str] = []
    for target in targets:
        source = opener()
        try:
            done.append(_upload_once(name, source, content_type, target, timeout))
        except ComfyError as exc:
            failures.append(str(exc))
        finally:
            # httpx 只读不关用户给的文件对象；Windows 下句柄不释放，这个素材
            # 后面就删不掉/覆盖不了（WinError 32）。多端时每台一个句柄，必须自己收。
            close = getattr(source, "close", None)
            if callable(close):
                close()
    if not done:
        raise ComfyError("；".join(failures) or "上传到 ComfyUI 失败")
    if failures:
        # 不把整批判失败：传到的机器能跑，任务大概率会落到它上面。
        # 但要留痕 —— 任务真被派到没图那台时，日志里能对上「这台没收到」。
        log.warning("素材 %s 分发到 %d/%d 台成功，失败：%s",
                    name, len(done), len(targets), "；".join(failures))
    # 各台都用同一个 name + overwrite，返回名一致；这里取任意一个即可
    return done[0]


def upload(filename: str, content: bytes, content_type: str = "application/octet-stream") -> str:
    """上传素材到 ComfyUI input，返回 ComfyUI 侧文件名。

    绑定了多台执行端时（`upload_multi_scope`）会传遍每一台：上传是幂等的，
    多传一次比「任务被派到没图的那台」便宜得多。
    """
    name = os.path.basename(str(filename or "upload.bin").replace("\\", "/"))
    return _upload_dispatch(name, lambda: content, content_type, 60)


def upload_path(filename: str, path, content_type: str = "application/octet-stream") -> str:
    """把磁盘上的文件流式上传到 ComfyUI input，返回 ComfyUI 侧文件名。

    与 `upload(bytes)` 的区别：不把整个文件读进内存（视频素材动辄几十上百 MB），
    httpx 会按块把文件对象发出去。多端时每台重开一次句柄。
    """
    name = os.path.basename(str(filename or "upload.bin").replace("\\", "/"))
    timeout = _bound_timeout("download", 300)
    if not current_targets():
        # 单端（绝大多数情况）：直接把已打开的句柄交出去，不多开一次
        with open(path, "rb") as handle:
            return _upload_once(name, handle, content_type, current_target(), timeout)
    return _upload_dispatch(name, lambda: open(path, "rb"), content_type, timeout)



def has_input(filename: str, subfolder: str = "", timeout: Optional[float] = None) -> bool:
    """文件是否真的在 ComfyUI **当前在用的** input 目录里（零下载，HEAD 探测）。

    为什么不能直接扫本地盘判断：ComfyUI Desktop 会把 input 重定向到
    `Comfy-Shared/input`（进程参数 --input-directory），而磁盘上别处可能残留
    同名文件。旧版 `/api/upload/ensure` 扫 config.comfy_media_dirs("input") 的
    候选目录，命中一个不在用目录里的同名同大小文件就误判 reused、跳过上传，
    ComfyUI 的 LoadImage 在自己的 input 里找不到 →
    `Custom validation failed（Invalid image file: xxx.png）`。

    直接问 ComfyUI 自己最准：HEAD /view 在文件存在时 200、不存在时 404，
    不下载文件内容。ComfyUI 离线时返回 False（调用方会走真上传，让错误自然暴露）。

    多端分发时（``upload_multi_scope``）要**每一台都有**才算「已经有了」：
    只问其中一台会让另一台缺图，正是这条接口要防的那类错。
    """
    clean = comfy_result.clean_file({"filename": filename, "type": "input",
                                     "subfolder": subfolder})
    if not clean:
        return False
    targets = current_targets() or [current_target()]
    for target in targets:
        if not _has_input_at(clean, target, timeout):
            return False
    return True


def _has_input_at(clean: dict, target: Optional[dict],
                  timeout: Optional[float] = None) -> bool:
    """单台：这个文件在它的 input 里吗（HEAD /view，零下载）。"""
    try:
        with _client(_bound_timeout("download", timeout or 8), target=target) as client:
            response = client.head("/view", params={
                "filename": clean["filename"], "type": clean["type"],
                "subfolder": clean["subfolder"],
            })
            return response.status_code == 200
    except Exception:
        return False


def view(filename: str, file_type: str = "input", subfolder: str = "") -> Optional[tuple[bytes, str]]:
    """取 ComfyUI 里的一个文件。

    这是唯一把远端字符串拼进查询串的地方，所以必须先过 `comfy_result.clean_file`：
    filename / subfolder 都是服务端（或自定义节点）给的，`..` 段、绝对路径、
    盘符放进去等于让远端点哪我们取哪。
    """
    clean = comfy_result.clean_file({"filename": filename, "type": file_type,
                                     "subfolder": subfolder})
    if not clean:
        return None
    try:
        with _client(_bound_timeout("download", 20)) as client:
            response = client.get("/view", params={
                "filename": clean["filename"], "type": clean["type"],
                "subfolder": clean["subfolder"],
            })
            if response.status_code != 200:
                return None
            return response.content, response.headers.get("content-type", "application/octet-stream")
    except Exception:
        return None


def object_info(force: bool = False) -> dict:
    """整份节点表。缓存顺序：内存新鲜 → 内存过期/磁盘快照（先回，后台刷新）。

    只有「真的什么都还没有」（第一次跑、快照超过 _INFO_DISK_MAX_AGE、显式 force）
    才会让调用方等这一趟网络。这条语义对调用方不可见：拿到的永远是最近一次成功
    读到的完整节点表，只是可能不是刚刚生成的。
    """
    base = _current_base()
    target = current_target()
    now = time.time()
    with _INFO_LOCK:
        hit = _INFO_CACHE.get(base)
    if not force and hit:
        if now - float(hit["ts"] or 0) < _INFO_TTL:
            return hit["data"]
        _refresh_info_async(base, target)
        return hit["data"]
    # 内存是空的（进程刚起 / 刚清过缓存）：磁盘快照能顶上就不用等网络。
    snapshot = None if force else _read_info_snapshot(base)
    if snapshot is not None:
        data, ts = snapshot
        with _INFO_LOCK:
            hit = _INFO_CACHE.setdefault(base, {"data": data, "ts": ts})
        if now - float(hit["ts"] or 0) < _INFO_TTL:
            return hit["data"]
        _refresh_info_async(base, target)
        return hit["data"]
    data = _fetch_info(base)
    _store_info(base, data)
    return data


def object_info_class(class_type: str, force: bool = False) -> dict:
    """只查一个节点的声明（`/object_info/{class}`），不拉整份表。

    什么时候用：只关心一两个节点的 combo 可选值 / min-max 时。装了上百个节点包的
    ComfyUI 整份 object_info 是几 MB、几百毫秒，而单节点查询只回那一段。

    查不到（节点不存在、老服务没有这个路由）抛 ComfyError，由调用方决定跳过还是报错
    —— 「问不到」和「问了发现不能用」是两件事，不能在这里合并。
    """
    name = str(class_type or "").strip()
    if not name:
        raise ComfyError("没给节点类型")
    base = _current_base()
    key = (base, name)
    with _INFO_LOCK:
        hit = _CLASS_CACHE.get(key)
        if not force and hit and time.time() - float(hit["ts"] or 0) < _CLASS_TTL:
            return hit["data"]
    try:
        with _client(15) as client:
            response = client.get(f"/object_info/{urllib.parse.quote(name)}")
            if response.status_code == 404:
                raise ComfyError(f"ComfyUI 上没有 {name} 这个节点")
            response.raise_for_status()
            data = response.json()
    except ComfyError:
        raise
    except Exception as exc:
        raise ComfyError(f"读取 ComfyUI 节点声明失败：{exc}") from exc
    payload = data if isinstance(data, dict) else {}
    with _INFO_LOCK:
        _CLASS_CACHE[key] = {"data": payload, "ts": time.time()}
        if len(_CLASS_CACHE) > 64:
            oldest = sorted(_CLASS_CACHE, key=lambda k: _CLASS_CACHE[k]["ts"])[:-32]
            for item in oldest:
                _CLASS_CACHE.pop(item, None)
    return payload


def vram(target: Optional[dict] = None) -> dict:
    """读一次显存占用（只读，无副作用，可以随便轮询）。

    返回 `{ok, device, total_mb, free_mb, used_mb}`；读不到就 `{ok: False, reason}`。
    `/system_stats` 在某些版本 / 云端镜像上会省掉 `devices`，缺字段时给 0 而不是抛错 ——
    调用方（前端）要的是「能不能显示」，不是「一定要精确」。
    """
    try:
        with target_scope(target):
            with _client(5) as client:
                response = client.get("/system_stats")
                if response.status_code != 200:
                    return {"ok": False, "reason": _error_text(response)[:200]}
                data = response.json()
    except Exception as exc:  # noqa: BLE001 - 读显存失败不该让页面报错
        return {"ok": False, "reason": f"读取显存失败：{exc}"[:200]}
    devices = data.get("devices") if isinstance(data, dict) else None
    device = (devices or [{}])[0] if isinstance(devices, list) and devices else {}
    total = int(device.get("vram_total") or 0)
    free = int(device.get("vram_free") or 0)
    return {"ok": True, "device": str(device.get("name") or ""),
            "total_mb": round(total / 1048576), "free_mb": round(free / 1048576),
            "used_mb": round(max(0, total - free) / 1048576)}


def free_memory(unload_models: bool = True, free_cache: bool = False,
                wait_idle: bool = True, target: Optional[dict] = None) -> dict:
    """让 ComfyUI 释放显存。返回 `{ok, skipped, reason, queue, before, after}`。

    `target` 指定打哪台机器（多端点池下必须能点名）：不传就打默认执行端，
    行为与改造前一致。`before` / `after` 是释放前后的显存读数，读不到时为空。只读
    采样是顺手做的，不影响「释放是否成功」这个结论。

    两个开关语义不同，别糊成一个：
      - `unload_models=True` 卸载模型权重，下次生成要重新加载（慢一点，但腾地方）；
      - `free_cache=True` 连执行缓存一起清，占得最少，下次几乎全量重载。

    **`free_cache` 默认 False**，这是硬规矩不是偏好：它是不可逆的（缓存没了就是没了），
    默认 True 的话任何一次误调用（自动化脚本、冒烟测试、前端手滑）都会让用户下一次
    生成白白多等几分钟。要清缓存必须由调用方显式指名。
    （写这一行的人真的踩过：冒烟脚本顺手 POST 了一下，把本机在跑的 ComfyUI
    模型卸载了。数据没坏，但这不是「测试」该有的副作用。）

    `wait_idle` 默认开：这是**整台服务级**操作，队列里还有别人的任务时清缓存会把它
    直接搞失败。所以先看 `/queue`，有运行中或排队中的就跳过并如实说明原因 ——
    静默跳过等于骗人，用户会以为已经释放了。
    """
    result = {"ok": False, "skipped": False, "reason": "", "queue": 0,
              "before": {}, "after": {}}
    with target_scope(target):
        result["before"] = vram()
        if wait_idle:
            snapshot = queue_snapshot()
            pending = len(snapshot.get("queue_pending") or [])
            running = len(snapshot.get("queue_running") or [])
            result["queue"] = pending + running
            if result["queue"]:
                result["skipped"] = True
                result["reason"] = f"ComfyUI 队列里还有 {result['queue']} 个任务，跳过释放"
                return result
        body = {"unload_models": bool(unload_models), "free_memory": bool(free_cache)}
        try:
            with _client(15) as client:
                response = client.post("/free", json=body)
                if response.status_code != 200:
                    result["reason"] = _error_text(response)
                    return result
        except Exception as exc:  # noqa: BLE001 - 释放失败不该抛给调用方
            result["reason"] = f"释放请求失败：{exc}"[:200]
            return result
        result["ok"] = True
        # 释放是异步生效的（ComfyUI 要等这一轮 idle），立刻读往往还是旧值。
        # 这里只读取一次、不做「等它降下来」的轮询：等多久算降？没有准确答案，
        # 与其猜一个秒数，不如把读数标成「释放后即读」，让用户再点一次看。
        result["after"] = vram()
    return result


def _spec_options(spec: Any) -> list[str]:
    """一段输入声明 → 下拉候选。不是枚举声明就返回空。"""
    if not isinstance(spec, (list, tuple)) or not spec:
        return []
    candidates = spec[0]
    if isinstance(candidates, list):
        return [str(item) for item in candidates]
    if isinstance(candidates, str):
        # LoadAudio 这类节点是 COMBO 声明：真正的文件下拉在 spec[1]["options"] 里，
        # 只返回 "COMBO" 会让 /api/comfy-options 看起来像"一个文件都没有"。
        if candidates.upper() == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
            return [str(item) for item in spec[1].get("options") or []]
        return [candidates]
    return []


def options_in(info: Optional[dict], class_type: str, input_name: str) -> list[str]:
    """从**给定的一份** object_info 里取某节点某输入的下拉候选（纯函数，不走网络）。

    提交前按「这个节点的这个输入」核对模型名时用：整份节点表的文件名并集
    （`file_options`）里混着别的节点的写法 —— 同一个文件，原生节点按反斜杠列、
    某个自定义节点按正斜杠列，并集里「认」不等于这个节点认。
    """
    node = (info or {}).get(class_type)
    node = node if isinstance(node, dict) else {}
    inputs = node.get("input") if isinstance(node.get("input"), dict) else {}
    spec = (inputs.get("required") or {}).get(input_name)
    if spec is None:
        spec = (inputs.get("optional") or {}).get(input_name)
    return _spec_options(spec)


def input_options(class_type: str, input_name: str) -> list[str]:
    """从 object_info 提取某节点某输入的下拉候选。"""
    return options_in(object_info(), class_type, input_name)


def input_decl(class_type: str, input_name: str) -> dict:
    """从 object_info 提取某节点某输入的声明段（spec[1]，含 min/max/options）。

    没有（或不是 dict）就返回空 dict；调用方自行兜底。
    """
    info = object_info()
    node = info.get(class_type) or {}
    spec = ((node.get("input") or {}).get("required") or {}).get(input_name)
    if spec is None:
        spec = ((node.get("input") or {}).get("optional") or {}).get(input_name)
    if isinstance(spec, (list, tuple)) and len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1]
    return {}


# 模型文件的后缀：只用来判断「这个字符串是不是一个模型文件名」，不做别的语义
MODEL_EXTS = (".safetensors", ".pth", ".pt", ".ckpt", ".bin", ".gguf", ".onnx", ".sft")


def cached_info() -> dict:
    """内存里**已经有的**当前执行端节点表；没有就返回空，绝不走网络。

    给「刚刚才经 `file_options()` 拉过一次」的调用方做二次查询用（按节点按输入
    核对模型名）：那一步已经把表放进缓存了，这里再调 `object_info()` 除了多一次
    锁什么也得不到；而测试里 `file_options` 常被替换掉，这里要是自己去拉，
    一跑单测就去连真 ComfyUI。
    """
    with _INFO_LOCK:
        hit = _INFO_CACHE.get(_current_base())
    return dict(hit["data"]) if hit and isinstance(hit.get("data"), dict) else {}


def file_options() -> set[str]:
    """ComfyUI 现在认得的模型文件名（object_info 里所有文件型枚举的并集）。

    不预设「哪个文件该进哪个节点」——那本身就是配置要回答的问题；这里只回答
    「这个名字 ComfyUI 认不认」。拉不到 object_info 时抛 ComfyError，调用方自己决定
    跳过还是报错（提交前校验选择跳过：查不了不代表配置错了）。
    """
    info = object_info()
    pool: set[str] = set()
    for meta in info.values():
        if not isinstance(meta, dict):
            continue
        for section in ("required", "optional"):
            inputs = ((meta.get("input") or {}).get(section) or {})
            if not isinstance(inputs, dict):
                continue
            for spec in inputs.values():
                if not isinstance(spec, (list, tuple)) or not spec:
                    continue
                head = spec[0]
                options = None
                if isinstance(head, list):
                    options = head
                elif isinstance(head, str) and head.upper() == "COMBO" \
                        and len(spec) > 1 and isinstance(spec[1], dict):
                    options = spec[1].get("options")
                if not isinstance(options, list):
                    continue
                for item in options:
                    if isinstance(item, str) and item.lower().endswith(MODEL_EXTS):
                        pool.add(item)
    return pool


def _node_error_text(node_errors: dict) -> str:
    """把 ComfyUI 的 `node_errors` 翻成一句人话（没有错就返回空串）。"""
    details = []
    for node_id, info in (node_errors or {}).items():
        info = info if isinstance(info, dict) else {}
        for item in info.get("errors") or []:
            item = item if isinstance(item, dict) else {}
            message = str(item.get("message") or "")
            extra = str(item.get("details") or "")
            # custom_validation_failed 的 message 只是 "Custom validation failed for node"，
            # 真正有用的（如 "audio - Invalid audio file: cat_drive_a.wav"）在 details 里。
            # 以前只取 message，用户看到的永远是一句没有文件名的话。
            text = f"{message}（{extra}）" if extra and extra not in message else (
                message or extra or str(item))
            details.append(f"{info.get('class_type') or node_id}: {text}")
    if not details:
        return ""
    return "ComfyUI 校验失败：" + "；".join(details)[:600]


def _json_or_empty(response: httpx.Response) -> dict:
    """响应体当 JSON 读；读不出来就当空字典（校验失败不因解析再炸一次）。"""
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 的 502 页面也要能报出原文
        return {}
    return body if isinstance(body, dict) else {}


def _error_text(response: httpx.Response) -> str:
    try:
        body = response.json()
    except Exception:
        body = (response.text or "").strip()
    if isinstance(body, dict):
        text = _node_error_text(body.get("node_errors") or {})
        if text:
            return text
        body = body.get("error") or body.get("message") or json.dumps(body, ensure_ascii=False)
    return f"ComfyUI 返回 {response.status_code}：{str(body)[:600]}"


# 真正会把文件写进 output/ 的节点。提交时用它钉住「这张图要交付什么」。
# 为什么必须显式钉：ComfyUI 的 validate_prompt 把 object_info 里所有
# `output_node: true` 的节点都当成输出，而 ComfyUI-Easy-Use 这类包把
# `easy imageSizeByLongerSide` / `easy globalSeed` 也标成了 OUTPUT_NODE。
# 08 号放大模板（VOSR2+SeedVR2）就踩了这个：图里 2 号是尺寸计算节点、17 号才是
# SaveImage，服务端却只把 2 号当输出 —— 3 秒「成功」、零产物，采样器压根没跑。
# 实测 2026-11-28：带 partial_execution_targets=["17"] 后 356 秒正常出 4096 图。
SAVE_NODE_TYPES = frozenset({
    "SaveImage", "SaveImageAdvanced", "SaveImageWithAlpha", "SaveImageKJ",
    "SaveImageJPG_GH", "SaveAnimatedPNG", "SaveAnimatedWEBP",
    "SaveAudio", "SaveAudioMP3", "SaveAudioOpus", "SaveAudioAdvanced",
    "SaveVideo", "SaveWEBM", "VHS_VideoCombine", "DecodeAndSaveVideo",
    "easy imageSave",
})


def save_nodes(workflow: dict) -> list[str]:
    """图里的落盘节点号；一个都没有就返回空（调用方据此不干预，退回原样提交）。"""
    found = []
    for node_id, node in (workflow or {}).items():
        if isinstance(node, dict) and node.get("class_type") in SAVE_NODE_TYPES:
            found.append(str(node_id))
    return found


def submit(workflow: dict, client_id: str = "libtvs") -> str:
    payload = {"prompt": workflow, "client_id": client_id}
    # 只在认得出落盘节点时才指定：认不出（用户导入的模板用了没登记的保存节点）
    # 就退回 ComfyUI 自己的判定，行为与以前一致，不会比现在更糟。
    targets = save_nodes(workflow)
    if targets:
        payload["partial_execution_targets"] = targets
    try:
        with _client(_bound_timeout("request", 30)) as client:
            response = client.post("/prompt", json=payload)
            if response.status_code != 200:
                body = _json_or_empty(response)
                # 带着候选清单来的（Value not in list）交给调用方自动修一次；
                # 别的 4xx/5xx 就是 ComfyError，重试改名没用。
                if value_repairs(body):
                    raise ComfyValidation(_error_text(response), body)
                raise ComfyError(_error_text(response))
            data = response.json()
    except ComfyError:
        raise
    except Exception as exc:
        raise ComfyError(f"提交 ComfyUI 任务失败：{exc}") from exc
    # ComfyUI 有「部分节点校验失败也回 200」的行为：此时 prompt 照样入队，只是坏掉的
    # 那一支不执行 —— 我们这边只会看到「没有可交付的文件输出」，真因（哪个节点、哪个
    # 输入）全被吞掉。2026-11-21 真机就是这么被坑了一轮：LoadImage 的 image 被写成
    # 连线，校验报 'NoneType' has no attribute 'endswith'，界面上却是「没有文件输出」。
    errors = data.get("node_errors") or {}
    bad = _node_error_text(errors)
    if bad:
        if value_repairs({"node_errors": errors}):
            raise ComfyValidation(bad, {"node_errors": errors})
        raise ComfyError(bad)
    prompt_id = str(data.get("prompt_id") or "")
    if not prompt_id:
        raise ComfyError(f"ComfyUI 未返回 prompt_id：{data}")
    return prompt_id


def history(prompt_id: str) -> Optional[dict]:
    with _prompt_scope(prompt_id):
        try:
            with _client(_bound_timeout("request", 10)) as client:
                response = client.get(f"/history/{urllib.parse.quote(prompt_id)}")
                if response.status_code != 200:
                    return None
                data = response.json()
        except Exception:
            return None
        return data.get(prompt_id)


def queue_snapshot() -> dict:
    try:
        with _client(5) as client:
            response = client.get("/queue")
            if response.status_code != 200:
                return {}
            return response.json()
    except Exception:
        return {}


def queue_position(prompt_id: str) -> Optional[dict]:
    data = queue_snapshot()
    if not data:
        return None
    running = data.get("queue_running") or []
    pending = data.get("queue_pending") or []
    total = len(running) + len(pending)
    for index, item in enumerate(pending):
        if len(item) > 1 and str(item[1]) == prompt_id:
            return {"state": "queued", "queue_position": index + 1, "queue_total": total}
    for item in running:
        if len(item) > 1 and str(item[1]) == prompt_id:
            return {"state": "running", "queue_position": 0, "queue_total": total}
    return None


def queue_state(prompt_id: str) -> str:
    """这个任务在 ComfyUI 眼里的下落：`queued` / `running` / `missing` / `unknown`。

    `unknown` 是「队列读不到」，**不能**当成 `missing`：ComfyUI 一忙、正在重启、
    或者只是这一秒没应答，正在跑的任务就会被误判成丢了。要判死只能靠 `missing`。
    """
    data = queue_snapshot()
    if not data:
        return "unknown"
    for state, key in (("running", "queue_running"), ("queued", "queue_pending")):
        for item in data.get(key) or []:
            if len(item) > 1 and str(item[1]) == prompt_id:
                return state
    return "missing"


def cancel_prompt(prompt_id: str) -> dict:
    """让 ComfyUI 别再把这条 prompt 跑下去。

    两条路径必须分开，顺序也不能反：
      - 还在排队 → `POST /queue {"delete": [id]}` 直接摘掉，最干净，不碰别人；
      - 已经开始执行 → 只能 `POST /interrupt`，而它的语义是"中断当前正在跑的那个"，
        所以要**先删再查一次队列**确认它确实在执行，才敢发。

    反过来（先查后删）会漏判：查的那一刻它还在 pending，delete 与真正开始执行之间
    那道缝里它溜进 running，两边都不管，任务就卡死在那儿——正是这次要解决的问题。
    """
    result = {"deleted": False, "interrupted": False, "running": False, "detail": ""}
    if not prompt_id:
        result["detail"] = "任务还没有 prompt_id（还没提交到 ComfyUI）"
        return result
    # 取消常来自 HTTP 请求线程（没绑 target）；按 prompt_id 找回提交时那台机器，
    # 否则会去默认执行端删一个根本不存在的任务。
    with _prompt_scope(prompt_id):
        try:
            with _client(10) as client:
                response = client.post("/queue", json={"delete": [prompt_id]})
                result["deleted"] = response.status_code == 200
                probe = client.get("/queue")
                data = probe.json() if probe.status_code == 200 else {}
                running = [str(item[1]) for item in (data.get("queue_running") or []) if len(item) > 1]
                result["running"] = prompt_id in running
                if result["running"]:
                    # 带 prompt_id 的新版只会中断这一条；老版忽略参数，但此时正在跑的就是它，同样安全
                    hit = client.post("/interrupt", json={"prompt_id": prompt_id})
                    result["interrupted"] = hit.status_code == 200
        except Exception as exc:  # noqa: BLE001 - 取消失败不该拖住调用方
            result["detail"] = str(exc)[:200]
    return result


def progress(prompt_id: str) -> dict:
    # 进度查询来自 /api/gen/tasks/{id} 的 HTTP 线程，必须临时恢复提交时的执行端，
    # 否则多端点池下 queue_snapshot / history 都打到默认机器，永远显示 offline。
    with _prompt_scope(prompt_id):
        started = _PROMPT_STARTED.get(prompt_id, 0)
        elapsed = int(time.time() - started) if started else 0
        snapshot = queue_snapshot()
        if not snapshot:
            return {"state": "offline", "prompt_id": prompt_id, "elapsed": elapsed}
        state = queue_position(prompt_id)
        if state:
            state["prompt_id"] = prompt_id
            state["elapsed"] = elapsed
            return _merge_hub(state, prompt_id)
        # 队列里没有不代表完了：可能刚跑完、也可能在收尾。判定交给 judge()，
        # 原来「history 有条目就算 finished」会把执行失败的任务显示成已完成。
        verdict = comfy_result.judge(history(prompt_id))
        if verdict["state"] != comfy_result.PENDING:
            return {"state": "finished", "prompt_id": prompt_id, "elapsed": elapsed,
                    "outcome": verdict["state"], "reason": verdict["reason"]}
        total = len(snapshot.get("queue_running") or []) + len(snapshot.get("queue_pending") or [])
        return _merge_hub({"state": "running", "queue_position": 0, "queue_total": total,
                           "prompt_id": prompt_id, "elapsed": elapsed}, prompt_id)


def _merge_hub(state: dict, prompt_id: str) -> dict:
    """把 WS 采样进度（progress_hub）合进队列位置状态。

    队列位置只知道「在跑」，采样百分比才知道「跑到哪」。两者互补：
    hub 说 done 不代表任务成功——那是 judge() 按 history 判定的事，
    这里只透传百分比，不透传结论。
    """
    from . import progress_hub  # 延迟导入：保持 comfy 的 import 依赖图不变

    snap = progress_hub.snapshot(prompt_id)
    if not snap:
        return state
    for key in ("percent", "step", "total"):
        value = snap.get(key)
        if value:
            state[key] = value
    # 采样预览帧（preview_frames 落的盘）：只有帧号，URL 由任务行拼
    if snap.get("preview"):
        state["preview"] = snap["preview"]
    return state


_PROMPT_STARTED: dict[str, float] = {}


def mark_submitted(prompt_id: str, target: Optional[dict] = None) -> None:
    _PROMPT_STARTED[prompt_id] = time.time()
    bound = target if isinstance(target, dict) and target.get("base") else current_target()
    if bound:
        with _PROMPT_TARGET_LOCK:
            _PROMPT_TARGETS[prompt_id] = dict(bound)
    if len(_PROMPT_STARTED) > 500:
        for key in list(_PROMPT_STARTED)[:-200]:
            _PROMPT_STARTED.pop(key, None)
            with _PROMPT_TARGET_LOCK:
                _PROMPT_TARGETS.pop(key, None)


def _class_type_of(workflow: dict, node_id: str) -> str:
    node = workflow.get(str(node_id)) or {}
    return str(node.get("class_type") or "") if isinstance(node, dict) else ""


def _is_preview(class_type: str) -> bool:
    text = str(class_type or "").lower()
    return any(hint in text for hint in ("previewimage", "comparer", "imagecompare"))


def _file_items(node_output: dict) -> list[tuple[str, dict]]:
    """history 某个节点的输出里，哪些算"这条任务的产物"。

    `type: "input"` 要摘掉：loader 类节点（LoadVideo / LoadImage / LoadAudio）也会往
    history 里写一条 UI 结果，指向的是**我们上传进去的素材**，不是新生成的东西。
    留着它会让 `outputs_of` 把素材排在产物前面——画布拿 `videos[0]` 当这一段的成片，
    结果新出的片只在历史里、卡面上还是上一段（H3 锚点模板的 `900 LoadVideo` 正好踩这个）。
    """
    items = []
    for key, value in (node_output or {}).items():
        if key in {"text", "texts", "prompt", "prompts", "string", "strings", "caption", "captions"}:
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, dict) or not item.get("filename"):
                continue
            if str(item.get("type") or "").lower() == "input":
                continue
            items.append((key, item))
    return items


def download(item: dict, prefix: str = "comfy_") -> Optional[tuple[str, str]]:
    """下载 ComfyUI 输出到 assets/output，返回 (filename, url)。

    文件名先过清洗：本地文件名由我们自己生成（只留扩展名），但 `/view` 的
    查询串用的仍是服务端给的那几个字段，脏数据在这里就该断掉。
    """
    clean = comfy_result.clean_file(item)
    if not clean:
        return None
    ext = os.path.splitext(clean["filename"])[1].lower() or ".bin"
    local_name = f"{prefix}{uuid.uuid4().hex[:10]}{ext}"
    data = view(clean["filename"], clean["type"], clean["subfolder"])
    if not data:
        return None
    content, _ctype = data
    target = media.media_path_for_save(local_name, "output")
    with open(target, "wb") as handle:
        handle.write(content)
    return local_name, media.output_url(local_name, "output")


def outputs_of(workflow: dict, entry: dict) -> list[dict]:
    """把 history entry 的 outputs 整理成统一 items（跳过冗余预览图）。

    顺序按「链路深度」降序：双输出模板里，二次精修的成片一定排在底模直出前面。
    前端拿 `images[0]` 当封面、画布拿第一张当这一段的结果，顺序错了就是半成品。
    """
    candidates: list[dict] = []
    routes = {str(row["node"]): row for row in workflow_probe.output_routes(workflow)}
    # 同一个物理文件会被同一个节点在多个输出键里各列一遍：
    # TE_image_pro_save_image_with_output 同时返回 images 与 te_saved_preview_images，
    # 指向同一个 output 文件名。不按文件身份去重，一次出图就会变成两张，画布以为
    # 模型吐了两个结果（Krea2 人物资产流实测 1 张变 2 张）。
    seen_files: set[tuple[str, str, str, str]] = set()
    for node_id, node_output in (entry.get("outputs") or {}).items():
        class_type = _class_type_of(workflow, node_id)
        for output_key, item in _file_items(node_output or {}):
            identity = (str(node_id), str(item.get("type") or ""),
                        str(item.get("subfolder") or ""), str(item.get("filename") or ""))
            if identity in seen_files:
                continue
            seen_files.add(identity)
            kind = config.kind_of(item.get("filename") or "")
            route = routes.get(str(node_id)) or {}
            candidates.append({
                "node_id": str(node_id),
                "class_type": class_type,
                "output_key": output_key,
                "item": item,
                "kind": kind,
                "preview": _is_preview(class_type),
                "depth": workflow_probe.upstream_size(workflow, str(node_id)),
                # 双输出模板要能分清哪张是「一采直出」、哪张是「二采精修」
                "label": route.get("label") or "",
                "route": route.get("role") or "",
            })
    has_primary_image = any(c["kind"] == "image" and not c["preview"] for c in candidates)
    kept = []
    for candidate in candidates:
        if candidate["kind"] == "image" and has_primary_image and candidate["preview"]:
            continue
        kept.append(candidate)
    kept.sort(key=lambda c: -c["depth"])
    return kept
