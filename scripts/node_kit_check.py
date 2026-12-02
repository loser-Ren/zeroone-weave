# -*- coding: utf-8 -*-
"""节点/插件 manifest 一键静态自检（不启服务、不联网、不改文件）。

用法：
    python scripts/node_kit_check.py <manifest.json 或目录>

识别三种清单：storyboard-node-types / storyboard-canvas-tool / storyboard-channel-plugin，
调用真实校验函数（node_spec / resource_spec / import_guard / plugin_spec）逐项检查，
输出 PASS/FAIL + 可操作的修法提示。全绿才进实测（见 docs/node-dev/TESTING.md）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []

    def add(self, group: str, ok: bool, msg: str = "") -> None:
        self.rows.append((group, bool(ok), msg))

    def render(self, name: str) -> int:
        print(f"\n=== {name} ===")
        failed = 0
        for group, ok, msg in self.rows:
            mark = "PASS" if ok else "FAIL"
            print(f"  [{mark}] {group}" + (f" — {msg}" if msg else ""))
            if not ok:
                failed += 1
        print(f"  ---- {len(self.rows) - failed}/{len(self.rows)} 通过"
              + ("；全绿，可进实测" if not failed else "；有 FAIL，按提示修复后重跑"))
        return failed


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return None, f"读不了 JSON：{exc}"


def check_common(rep: Report, raw: dict) -> None:
    rep.add("身份：是对象", isinstance(raw, dict), "" if isinstance(raw, dict) else "顶层必须是 JSON 对象")
    if not isinstance(raw, dict):
        return
    fmt = str(raw.get("format") or "")
    rep.add("身份：format 已知", fmt in {
        "storyboard-node-types", "storyboard-canvas-tool", "storyboard-channel-plugin"},
        f"format={fmt or '(空)'}")


def check_sandbox(rep: Report, raw: dict) -> None:
    from app import import_guard
    # 脚本字段（递归）
    script_keys = set()
    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if str(k).lower() in {
                    "script", "python", "backend", "entrypoint", "exec", "shell",
                    "onload", "on_install", "hook", "eval", "code"}:
                    script_keys.add(str(k))
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)
    walk(raw)
    rep.add("沙箱：无脚本字段", not script_keys,
            "发现 " + ", ".join(sorted(script_keys)) if script_keys else "")
    # 用真实消毒函数验一遍（不抛异常即合规）
    try:
        if str(raw.get("format")) == "storyboard-canvas-tool":
            import_guard.scrub_manifest(raw)
        elif str(raw.get("format")) == "storyboard-channel-plugin":
            pass  # 插件走 plugin_spec.validate
        else:
            for decl in raw.get("types", []) or []:
                import_guard.scrub_node_decl(decl)
        rep.add("沙箱：消毒通过", True)
    except Exception as exc:  # noqa: BLE001
        detail = getattr(exc, "detail", str(exc))
        rep.add("沙箱：消毒通过", False, str(detail)[:120])
    # 深度 / 长度
    try:
        import_guard._check_depth(raw)
        rep.add("沙箱：深度与长度", True)
    except Exception as exc:  # noqa: BLE001
        rep.add("沙箱：深度与长度", False, str(getattr(exc, "detail", exc))[:120])


def check_node_types(rep: Report, raw: dict) -> None:
    from app import node_spec, resource_spec
    decls = raw.get("types")
    rep.add("结构：types 是数组", isinstance(decls, list),
            "" if isinstance(decls, list) else "节点类型清单需要 types:[...]")
    if not isinstance(decls, list) or not decls:
        return
    all_ok = True
    first_err = ""
    for i, decl in enumerate(decls):
        try:
            item = node_spec.validate(decl)
            # 若带 runtime，再验运行时契约
            if item.get("runtime"):
                resource_spec.validate_runtime(decl["runtime"])
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            code = getattr(exc, "code", "")
            first_err = first_err or f"types[{i}]: {code or ''} {getattr(exc, 'message', exc)}"
    rep.add("契约：node_spec.validate", all_ok, first_err[:140])
    # 命名空间：扩展 id 必须带点
    ns_ok = all("." in str(d.get("id") or "") for d in decls)
    rep.add("命名：id 带命名空间点", ns_ok,
            "扩展类型 id 必须形如 acme.xxx" if not ns_ok else "")
    # x- 透传与 runtime 存在性提示
    has_x = any(any(str(k).startswith("x-") for k in d) for d in decls)
    rep.add("结构：x- 键合法（若有）", True,
            "含 x- 扩展键（透传，非脚本）" if has_x else "无 x- 键（纯展示节点正常）")


def check_canvas_tool(rep: Report, raw: dict) -> None:
    from app import node_spec, resource_spec
    rep.add("版本：format 正确", str(raw.get("format")) == "storyboard-canvas-tool")
    ver = raw.get("version")
    rep.add("兼容：version ∈ {1,2}", ver in (1, 2), f"version={ver}")
    node = raw.get("node")
    rep.add("结构：node 节点声明", isinstance(node, dict),
            "" if isinstance(node, dict) else "工具包需要 node 节点声明")
    if isinstance(node, dict):
        try:
            item = node_spec.validate(node)
            if item.get("runtime"):
                resource_spec.validate_runtime(node["runtime"])
            rep.add("契约：node 声明通过", True)
        except Exception as exc:  # noqa: BLE001
            rep.add("契约：node 声明通过", False,
                    f"{getattr(exc, 'code', '')} {getattr(exc, 'message', exc)}"[:140])
        # 端点必须同源
        endpoint = str(((node.get("runtime") or {}).get("endpoint")) or "")
        rep.add("安全：endpoint 同源", endpoint.startswith("/") and not endpoint.startswith("//"),
                endpoint or "(空)")
        # 三处 id 一致（若有 x-compose.toolId）
        xc = node.get("x-compose") or {}
        if xc:
            ids = {str(raw.get("id")), str(node.get("id")), str(xc.get("toolId", ""))}
            rep.add("配方：三处 id 一致", len(ids) == 1 and "" not in ids,
                    "顶层 id / node.id / x-compose.toolId 必须一致：" + ", ".join(sorted(ids)))
    recipe = raw.get("recipe") or {}
    steps = recipe.get("steps") if isinstance(recipe, dict) else None
    allowed = {"normalize", "join", "subtitle", "cover"}
    if steps is not None:
        ops = []
        for s in steps:
            ops.append(str(s.get("op")) if isinstance(s, dict) else str(s).split("|")[0])
        rep.add("配方：steps op 白名单", all(o in allowed for o in ops),
                "出现非法 op：" + ",".join(o for o in ops if o not in allowed)
                if not all(o in allowed for o in ops) else f"{len(ops)} 步")
        rep.add("配方：步数 ≤32", len(steps) <= 32, f"{len(steps)} 步")


def check_plugin(rep: Report, raw: dict) -> None:
    from app import plugin_spec, plugin_v2
    try:
        mf = plugin_spec.validate_manifest(raw)
        rep.add("契约：plugin_spec.validate_manifest", True)
    except Exception as exc:  # noqa: BLE001
        rep.add("契约：plugin_spec.validate_manifest", False, str(exc)[:140])
        return
    ver = int(raw.get("version") or 0)
    if ver == 2:
        rep.add("结构：entry 是 ui/*.html", bool(getattr(plugin_v2.ENTRY_RE, "match", lambda _: None)(
            str(raw.get("entry") or ""))), str(raw.get("entry") or ""))
        perms = set(raw.get("permissions") or [])
        rep.add("权限：10 项白名单", perms <= set(plugin_v2.PERMISSIONS),
                "越权：" + ",".join(perms - set(plugin_v2.PERMISSIONS))
                if perms - set(plugin_v2.PERMISSIONS) else "")
        reg = raw.get("registration") or {}
        rep.add("安全：registration 无密钥值",
                not any(k in reg for k in ("key", "secret", "token", "value")))


def check_one(path: Path) -> int:
    raw = _read(path)
    if isinstance(raw, tuple):  # 读取失败
        rep = Report()
        rep.add("读取 manifest", False, raw[1])
        return rep.render(path.name)
    rep = Report()
    check_common(rep, raw)
    check_sandbox(rep, raw)
    fmt = str(raw.get("format") or "")
    if fmt == "storyboard-node-types":
        check_node_types(rep, raw)
    elif fmt == "storyboard-canvas-tool":
        check_canvas_tool(rep, raw)
    elif fmt == "storyboard-channel-plugin":
        check_plugin(rep, raw)
    else:
        rep.add("格式分支", False, "无法识别 format，跳过专项检查")
    return rep.render(path.name)


def main() -> int:
    if len(sys.argv) < 2:
        # 无参数：自检所有内置模板
        target = ROOT / "examples" / "node-kit"
        print(f"无参数，自检内置模板目录：{target}")
    else:
        target = Path(sys.argv[1]).resolve()
    if target.is_dir():
        files = sorted(target.rglob("manifest.json"))
        if not files:
            print(f"目录里没有 manifest.json：{target}")
            return 2
        total = 0
        for f in files:
            total += check_one(f)
        print(f"\n===== 合计 {len(files)} 个清单，{total} 项 FAIL =====")
        return 1 if total else 0
    if not target.is_file():
        print(f"路径不存在：{target}")
        return 2
    return 1 if check_one(target) else 0


if __name__ == "__main__":
    raise SystemExit(main())
