# -*- coding: utf-8 -*-
"""导入沙箱：所有「从外部文件进来的数据」在落盘/执行前的统一安全闸门。

为什么需要这一层：
  画布/工具包/节点类型包都是用户互相分享的 zip/json。它们是**不可信输入**——
  一个恶意包可以试图：
    * 用 `../` 或盘符路径写到数据目录之外（路径穿越）；
    * 用极高压缩比把 8MB 的 zip 撑成几 GB（zip 炸弹）；
    * 在 manifest 里塞脚本字段、外链 endpoint、任意 ffmpeg filter（越沙箱执行 / 数据外泄）；
    * 塞超长字段/深层嵌套把前端渲染卡死（DoS）。

  本模块把这些校验集中到一处，导入入口（工具包 install / 节点包 install）在
  「解析之后、落盘之前」调用，执行点在「消费配方之前」调用。原则是：
    入口挡形状（坏路径、坏体积、坏字段），执行点挡行为（外联、注入）。
    全部 Fail-loud：拒绝时给出能照着改的中文原因，不静默降级。

兼容承诺：
  旧格式（字符串 steps、无 x-compose、无 studio）全部照常通过；本模块只**收紧
  恶意输入**，不改变合法包的语义。所有上限都取「远大于正常包」的值。

安全边界（明确不做的事）：
  * 不执行 zip 里的任何脚本 —— 脚本类字段一律拒绝；
  * 不信任 manifest 自带的 endpoint 域名 —— 工具包执行端点强制同源；
  * 不做「文件名看起来安全就放过」—— 路径按归档语义归一化后再判。
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import HTTPException

# ---- 体积/数量上限（远大于正常工具包，只挡恶意） ----
MAX_PACK_BYTES = 8 * 1024 * 1024          # 压缩后 8MB
MAX_UNCOMPRESSED = 64 * 1024 * 1024       # 解压后总量 64MB
MAX_ENTRIES = 256                          # 条目数
MAX_RATIO = 200                            # 单条目压缩比上限
MAX_VALUE_LEN = 4096                       # 单个标量值上限
MAX_DEPTH = 12                             # JSON 嵌套深度上限
MAX_KEYS = 512                             # 单个对象键数上限

# ---- ffmpeg subtitles force_style 安全字符集 ----
# force_style 的值被单引号包裹：subtitles=sub.srt:force_style='STYLE'。
# 真正能越狱的只有单引号（闭合后追加 drawtext=textfile=... 等 source filter 读本机文件）
# 和控制字符。其余字符（含 &H 颜色前缀、逗号分隔多属性）在引号内都是字面量。
# subprocess.run 用列表且无 shell，所以 & ; | 不会触发 shell 命令注入。
STYLE_RE = re.compile(r"^[^\x00-\x1f\x7f']*$")   # 拒绝控制字符与单引号
DANGEROUS_STYLE_CHARS = set("'\"\\")              # 引号与反斜杠一律拒绝

# ---- manifest 里一律拒绝的「可执行/后端脚本」字段（对齐 plugin_v2.BACKEND_KEYS） ----
SCRIPT_KEYS = frozenset({"script", "python", "backend", "entrypoint", "exec", "shell",
                         "onload", "on_install", "hook", "eval", "code"})

# ---- 工具包执行端点：只允许同源相对路径 ----
# 外链 endpoint 会让浏览器把本机素材 URL 与节点参数 POST 到攻击者服务器
# （CORS 只挡读响应，不挡请求发出）。工具包是分享物，强制同源。
ENDPOINT_RE = re.compile(r"^/[A-Za-z0-9._~/-]{1,254}$")

# ---- 配方 op 白名单（与 routes_canvas_tools.STEP_OPS 保持一致） ----
STEP_OPS = frozenset({"normalize", "join", "subtitle", "cover"})
JOIN_MODES = frozenset({"concat", "xfade", "auto"})


def _bad(message: str, code: str = "unsafe_import") -> HTTPException:
    return HTTPException(status_code=400, detail={"code": code, "message": message})


# ---------------------------------------------------------------- zip 解压

def _safe_member(name: str) -> str | None:
    """按 zip 归档语义（正斜杠）归一化路径，拒绝一切可疑段。返回安全相对路径。"""
    raw = str(name or "")
    if not raw or "\x00" in raw:
        return None
    if raw.startswith(("/", "\\")):
        return None
    if re.match(r"^[A-Za-z]:", raw):                 # 盘符 C:  /  UNC \\server
        return None
    cleaned = raw.replace("\\", "/")
    parts: list[str] = []
    for part in cleaned.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    return "/".join(parts) if parts else None


def safe_extract_zip(raw: bytes, dest: Path, *, max_pack: int = MAX_PACK_BYTES,
                     max_uncompressed: int = MAX_UNCOMPRESSED,
                     max_entries: int = MAX_ENTRIES) -> Path:
    """安全解压 zip 到 dest，返回 manifest.json 的落盘路径。

    防：路径穿越、zip 炸弹、符号链接、超大条目、异常压缩比。
    """
    if not raw:
        raise _bad("zip 是空的")
    if len(raw) > max_pack:
        raise HTTPException(status_code=413, detail=f"工具包超过 {max_pack // 1024 // 1024} MB")

    with zipfile.ZipFile(__import__("io").BytesIO(raw)) as zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise _bad(f"zip 条目过多（{len(infos)} > {max_entries}）")
        total = 0
        manifest_member: str | None = None
        for info in infos:
            safe = _safe_member(info.filename)
            if safe is None:
                raise _bad(f"zip 里有非法路径：{info.filename[:80]}")
            if info.is_dir():
                continue
            size = int(info.file_size or 0)
            total += size
            if total > max_uncompressed:
                raise HTTPException(status_code=413, detail="zip 解压后体积过大（疑似压缩炸弹）")
            if size and info.compress_size and (size / max(1, info.compress_size)) > MAX_RATIO \
                    and size > 1024 * 1024:
                raise _bad(f"zip 条目压缩比异常：{safe[:80]}")
            if PurePosixPath(safe).name == "manifest.json" and manifest_member is None:
                manifest_member = info.filename
        if not manifest_member:
            raise _bad("zip 里没有 manifest.json")

        # 逐条目解压并二次校验落点；拒绝符号链接条目（zip external_attr 高位）
        dest.mkdir(parents=True, exist_ok=True)
        root = dest.resolve()
        for info in infos:
            safe = _safe_member(info.filename)
            if safe is None or info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:                       # S_IFLNK
                raise _bad(f"zip 里不允许符号链接：{info.filename[:80]}")
            target = (dest / safe).resolve()
            if not target.is_relative_to(root):
                raise _bad(f"zip 条目落点越界：{info.filename[:80]}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                remaining = min(int(info.file_size or 0), max_uncompressed) + 1
                while remaining > 0:
                    chunk = src.read(64 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
        return dest / _safe_member(manifest_member)


# ---------------------------------------------------------------- 值消毒

def _check_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise _bad("数据嵌套过深")
    if isinstance(value, dict):
        if len(value) > MAX_KEYS:
            raise _bad("对象键数过多")
        for v in value.values():
            _check_depth(v, depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_KEYS:
            raise _bad("数组元素过多")
        for v in value:
            _check_depth(v, depth + 1)
    elif isinstance(value, str) and len(value) > MAX_VALUE_LEN:
        raise _bad("字段内容过长")


def scrub_style(style: Any) -> str:
    """校验 ffmpeg force_style 值，拒绝能闭合引号/注入滤镜的字符。"""
    text = str(style or "")
    if len(text) > 200:
        raise _bad("字幕样式过长")
    if any(ch in DANGEROUS_STYLE_CHARS or ord(ch) < 32 for ch in text):
        raise _bad("字幕样式含危险字符（引号/分隔符/控制字符）")
    if not STYLE_RE.match(text):
        raise _bad("字幕样式含不允许的字符")
    return text


def scrub_endpoint(endpoint: Any) -> str:
    """工具包执行端点强制同源：只收 /api/... 这类相对路径。"""
    text = str(endpoint or "").strip()
    if not text:
        raise _bad("工具包缺执行端点")
    if not ENDPOINT_RE.match(text):
        raise _bad("工具包执行端点必须是以 / 开头的同源路径（不允许外链地址）")
    return text[:254]


def scrub_steps(raw: Any) -> list[dict]:
    """配方 steps 白名单消毒。兼容旧字符串形式，拒绝未知 op。"""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 32:
        raise _bad("配方 steps 必须是数组且不超过 32 步")
    out: list[dict] = []
    for item in raw:
        if isinstance(item, str):
            word = item.strip().lower()
            if word == "normalize":
                out.append({"op": "normalize"})
            elif word == "subtitle":
                out.append({"op": "subtitle"})
            elif word == "cover":
                out.append({"op": "cover"})
            elif word in ("concat", "xfade", "concat|xfade"):
                out.append({"op": "join", "mode": "auto" if word == "concat|xfade" else word})
            else:
                raise _bad(f"未知配方步骤：{word[:40]}")
        elif isinstance(item, dict):
            op = str(item.get("op") or "").strip().lower()
            if op not in STEP_OPS:
                raise _bad(f"未知配方步骤 op：{op[:40]}")
            step = dict(item)
            step["op"] = op
            if op == "join":
                mode = str(step.get("mode") or "auto").strip().lower()
                if mode not in JOIN_MODES:
                    raise _bad(f"未知转场模式：{mode[:40]}")
                step["mode"] = mode
            if op == "subtitle" and "style" in step:
                step["style"] = scrub_style(step["style"])
            out.append(step)
        else:
            raise _bad("配方步骤格式不合法")
    return out


def scrub_manifest(raw: dict) -> dict:
    """工具包 manifest 落地前消毒。就地返回新 dict，不改入参。"""
    _check_depth(raw)
    # 1) 拒绝任何脚本类字段（递归检查键名）
    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                if str(key).lower() in SCRIPT_KEYS:
                    raise _bad(f"工具包含不允许的脚本字段：{key}")
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)
    walk(raw)

    out = dict(raw)
    # 2) 标量字段长度上限
    for key in ("id", "name", "description", "format"):
        if key in out:
            out[key] = str(out[key])[:200]
    # 3) runtime.endpoint 强制同源
    node = out.get("node")
    if isinstance(node, dict):
        rt = node.get("runtime")
        if isinstance(rt, dict):
            driver = str(rt.get("driver") or "").lower()
            if driver == "http" and "endpoint" in rt:
                scrubbed = dict(rt)
                scrubbed["endpoint"] = scrub_endpoint(rt.get("endpoint"))
                node = dict(node)
                node["runtime"] = scrubbed
                out["node"] = node
    # 4) recipe.steps 与 subtitle_style 消毒
    recipe = out.get("recipe")
    if isinstance(recipe, dict):
        rec = dict(recipe)
        if "steps" in rec:
            rec["steps"] = scrub_steps(rec["steps"])
        if "subtitle_style" in rec:
            rec["subtitle_style"] = scrub_style(rec["subtitle_style"])
        out["recipe"] = rec
    # 5) node["x-compose"] 里的 steps / 文案消毒（配方随节点走的那份）
    node = out.get("node")
    if isinstance(node, dict) and "x-compose" in node:
        xc = dict(node["x-compose"])
        if "steps" in xc:
            xc["steps"] = scrub_steps(xc["steps"])
        if isinstance(xc.get("card"), dict):
            card = dict(xc["card"])
            for key in list(card):
                card[key] = str(card[key])[:200]
            xc["card"] = card
        node = dict(node)
        node["x-compose"] = xc
        out["node"] = node
    return out


def scrub_node_decl(decl: dict) -> dict:
    """节点类型声明消毒：x-* 值与 fields[].default 加长度/深度上限。"""
    _check_depth(decl)
    out = dict(decl)
    for key, value in list(out.items()):
        if str(key).startswith("x-"):
            if isinstance(value, (dict, list)):
                _check_depth(value)
            out[key] = value
    fields = out.get("fields")
    if isinstance(fields, list):
        cleaned = []
        for item in fields:
            if not isinstance(item, dict):
                cleaned.append(item)
                continue
            row = dict(item)
            if "default" in row and isinstance(row["default"], str):
                if len(row["default"]) > MAX_VALUE_LEN:
                    raise _bad(f"字段 {row.get('key')} 的默认值过长")
            for key in ("label", "note", "key"):
                if key in row:
                    row[key] = str(row[key])[:200]
            cleaned.append(row)
        out["fields"] = cleaned
    # runtime.endpoint：节点包同样禁止外链（浏览器端数据外泄面）
    rt = out.get("runtime")
    if isinstance(rt, dict) and str(rt.get("driver") or "").lower() == "http" \
            and "endpoint" in rt:
        new_rt = dict(rt)
        new_rt["endpoint"] = scrub_endpoint(rt.get("endpoint"))
        out["runtime"] = new_rt
    return out
