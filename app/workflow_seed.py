# -*- coding: utf-8 -*-
"""冻结版的工作流落点：内置模板随包只读，用户模板写在数据根。

打包后 `ROOT` 是安装目录里的 `_internal`，若继续沿用 `ROOT/workflows`，用户导入的
模板与 `.libapp` 解出来的工作流就写进了安装目录 —— 覆盖安装或卸载时一起消失，
而同一批用户的画布、素材、日志因为在 `SIMPLE_HOME` 下反而安然无恙。
两批数据命运相反，只因为落在了两个目录。

所以冻结版把整棵树放到 `SIMPLE_HOME/workflows`：

  `_spec/`                 内置契约：按内容指纹比对，包里有新版就逐文件覆写
  `canvas/`                内置模板：只铺 `builtin_apps.json` 里 `ship: true` 的那批

为什么 canvas 要按标记筛：源码仓库里躺着作者的全部实验模板（私有节点、内部项目、
未公开的模型），安装包只该带开箱即用的默认模板。整目录铺的后果是用户装完看到一堆
点进去就报缺模型的条目 —— 而 `workflow_builtin` 对缺席模板是静默跳过，界面上
只会表现为「应用库少了几个」，没人知道为什么。
  `imported/` `custom/` …  用户：**只补不改**，永不删除

覆写只针对「包内也有的文件」，目标里多出来的文件一律留着 —— `_spec/custom_params.json`
就是用户自定义参数，被整目录替换掉等于让人重配一遍。同理，内置模板若被用户改过，
升级会覆盖回去，这是产品的模板、不是用户的模板，属于可接受的代价。

指纹取自包内文件的「相对路径 + 大小 + mtime」，只要构建产物变了就刷新；
用户的目录不在指纹范围内，所以刷新多少次都碰不到它们。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Optional

# 随包分发的子目录：升级时允许覆写其中同名文件。
INTERNAL_DIRS = ("_spec", "canvas")

# 用户目录：只从旧的安装目录往里补，绝不删除、绝不覆盖已有文件。
USER_DIRS = ("imported", "custom", "ui", "comfyui")

# 指纹落在数据根顶层，不放进 workflows/ —— 免得被当成工作流扫出来。
MARKER = ".workflow-seed.json"

# 内置清单里控制「这条进不进安装包」的字段。
SPEC_NAME = "builtin_apps.json"
SHIP_FIELD = "ship"


def resolve(root: Path, home: Path, frozen: bool) -> Path:
    """返回 WORKFLOW_DIR。源码运行时就是 `ROOT/workflows`，打包后是数据根下那份。"""
    source = Path(root) / "workflows"
    if not frozen:
        return source

    target = Path(home) / "workflows"
    try:
        if target.resolve() == source.resolve():
            return source
        _sync(target, source, Path(home))
    except OSError:
        # 数据根写不进去（只读盘、权限策略）时宁可退回安装目录：能用比正确更要紧，
        # 代价只是回到「升级会丢用户模板」的老行为。
        return source
    return target


def _sync(target: Path, source: Path, home: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    # 老版本的安装目录里可能还留着用户模板（直接替换后端目录升级时会遇到），
    # 先补进去再谈内置刷新，否则刷新过程中出错就两头都没了。
    _adopt_user_dirs(target, source)

    stamp = _stamp(source)
    marker = home / MARKER
    try:
        seen = json.loads(marker.read_text(encoding="utf-8")).get("stamp")
    except (OSError, ValueError, AttributeError):
        seen = None
    if seen == stamp:
        return

    for name in INTERNAL_DIRS:
        # canvas/ 只铺清单标了 ship 的那批：安装包里的模板要能开箱即用，作者本地的
        # 实验模板不跟着发给用户。_spec 全铺 —— 它是契约数据，缺一个都会让功能退化。
        _overlay(source / name, target / name, shipped(source) if name == "canvas" else None)

    try:
        marker.write_text(json.dumps({"stamp": stamp, "source": str(source)}, ensure_ascii=False),
                          encoding="utf-8")
    except OSError:
        # 写不了指纹只影响「下次要不要再比一遍」，不影响模板本身。
        pass


def _adopt_user_dirs(target: Path, source: Path) -> None:
    for name in USER_DIRS:
        old = source / name
        if not old.is_dir():
            continue
        new = target / name
        for item in old.iterdir():
            if not item.is_file():
                continue
            dest = new / item.name
            if dest.exists():
                continue  # 数据根里的优先，别拿安装目录的旧副本盖掉
            new.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(item, dest)
            except OSError:
                continue


def shipped(source: Path) -> Optional[set[str]]:
    """清单里标了 `ship` 的模板文件名（含同名 `.config.json` 契约）。

    返回 `None` 表示「清单缺失、读不出来、或整份都没有这个字段」，调用方应按
    整目录铺处理。**这个兜底是有意的**：本函数在启动路径上，一次文件损坏不该
    演变成「所有内置模板消失」；而缺这个字段的老清单本来就该照旧全铺。

    只认文件名不认相对路径：`canvas/` 是扁平的，重名模板本来就不该存在，而拿
    完整路径去比对会让清单里写 `canvas/./x.json` 这种小差异变成静默漏发。
    """
    path = Path(source) / "_spec" / SPEC_NAME
    try:
        apps = json.loads(path.read_text(encoding="utf-8")).get("apps") or []
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(apps, list):
        return None
    rows = [row for row in apps if isinstance(row, dict)]
    if not any(SHIP_FIELD in row for row in rows):
        return None

    names: set[str] = set()
    for row in rows:
        if not row.get(SHIP_FIELD):
            continue
        rel = str(row.get("workflow") or "").replace("\\", "/").strip()
        if not rel:
            continue
        name = rel.rsplit("/", 1)[-1]
        names.add(name)
        if name.endswith(".json"):
            names.add(name[:-5] + ".config.json")
    return names


def _overlay(source: Path, target: Path, only: Optional[set[str]] = None) -> None:
    """把 source 的文件逐个铺到 target：同名覆写，目标独有的留着。

    `only` 非空时只铺名单内的文件。**注意目标侧不做删除**：老版本装过的模板
    留在数据根里，升级后依旧可用（用户可能已经在用、甚至已经准备好了模型），
    这与「升级不该让用户的东西消失」是同一条原则。
    """
    if not source.is_dir():
        return
    for item in source.rglob("*"):
        if not item.is_file():
            continue
        if only is not None and item.name not in only:
            continue
        dest = target / item.relative_to(source)
        try:
            if dest.is_file() and dest.stat().st_size == item.stat().st_size:
                if dest.read_bytes() == item.read_bytes():
                    continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)
        except OSError:
            continue


def _stamp(source: Path) -> str:
    digest = hashlib.sha1()
    for name in INTERNAL_DIRS:
        base = source / name
        if not base.is_dir():
            continue
        for item in sorted(base.rglob("*")):
            if not item.is_file():
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            digest.update(f"{item.relative_to(source)}|{stat.st_size}|{stat.st_mtime_ns}\n"
                          .encode("utf-8", "replace"))
    return digest.hexdigest()


def frozen() -> bool:
    """PyInstaller 打包后为 True；`run.py` 直跑时始终 False。"""
    return bool(getattr(sys, "frozen", False))
