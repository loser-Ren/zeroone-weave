# -*- coding: utf-8 -*-
"""槽位展开：把素材文件名变成"素材节点 + 连线"，并把节点号从模板里解耦。

契约只声明"哪个变量接到哪个 autogrow 键"（如 ref_video_1 → 136.ref_videos.ref_video_0），
具体插哪个节点、怎么接线由这里决定，见 docs/WORKFLOW-SPEC.md 3.1。

另一半职责是**反查**：给一张已建好的图，说出每个素材节点扮演的是 <Picture N> 还是
<Video N>。快照（app/snapshots.py）靠它判断"这条素材属不属于这一段"。

单独成模块是为了让 workflow_spec 守住 R11 的 400 行上限（拆分前 425 行）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from . import config

SLOT_BASE = {"image": 9000, "video": 9040, "audio": 9060}
# ComfyUI 校验的是整张 prompt：哪怕某个 loader 没被任何节点连上，只要它的文件名
# 不在 input 里，提交就会 400（custom_validation_failed）。inline 工作流最容易留这种残骸。
MEDIA_LOADER_FIELDS = {"LoadImage": "image", "LoadAudio": "audio", "LoadVideo": "file",
                       # 孤海工具箱的 loader 同时吐 IMAGE 与 MASK（alpha 即重绘区），
                       # 文件名不在 input 里同样会让整张 prompt 校验失败。
                       "LoadImageGoohai": "image"}
# 前缀 → 提示词里的角色名（槽位序号 +1 即 <Picture 1> / <Video 1> / <Audio 1>）
SLOT_ROLES = (("ref_images.ref_image_", "Picture"),
              ("ref_videos.ref_video_", "Video"),
              ("ref_audios.ref_audio_", "Audio"))
SLOT_PREFIXES = tuple(prefix for prefix, _role in SLOT_ROLES)


def role_of(key: str) -> str:
    """autogrow 键 → 角色名；不是参考槽就返回空串。"""
    for prefix, role in SLOT_ROLES:
        matched = re.match(re.escape(prefix) + r"(\d+)$", str(key))
        if matched:
            return "%s %d" % (role, int(matched.group(1)) + 1)
    return ""


def role_rank(role: str) -> tuple[int, int]:
    """排序用：先按 Picture / Video / Audio，再按槽位序号；未标注角色的排最后。"""
    text = role or ""
    for order, (_prefix, name) in enumerate(SLOT_ROLES):
        matched = re.match(re.escape(name) + r" (\d+)", text)
        if matched:
            return order, int(matched.group(1))
    return len(SLOT_ROLES), 99


def sources(workflow: dict, ref_id: str) -> list[str]:
    """槽位引用的节点，以及"解码类中间节点"上游的真实素材节点。

    参考视频是两段：槽位指到 GetVideoComponents，文件在它上游的 LoadVideo 上，两个都要认。
    """
    out = [ref_id]
    node = (workflow or {}).get(ref_id) or {}
    if str(node.get("class_type") or "") == "GetVideoComponents":
        upstream = (node.get("inputs") or {}).get("video")
        if isinstance(upstream, list) and upstream:
            out.append(str(upstream[0]))
    return out


def _entry_at(spec: dict, node: str, key: str) -> Optional[dict]:
    for entry in (spec.get("entries") or {}).values():
        if entry["node"] == node and entry["input"] == key:
            return entry
    return None


def _alloc(used: set, base: int) -> str:
    node_id = base
    while str(node_id) in used:
        node_id += 1
    used.add(str(node_id))
    return str(node_id)


def _ref_count(workflow: dict, node_id: str) -> int:
    """这个节点被多少处输入引用（含一层嵌套 dict，如 resize_type.image）。"""
    count = 0
    for body in workflow.values():
        for value in ((body or {}).get("inputs") or {}).values():
            if isinstance(value, list) and len(value) == 2 and str(value[0]) == node_id:
                count += 1
            elif isinstance(value, dict):
                count += sum(1 for sub in value.values()
                             if isinstance(sub, list) and len(sub) == 2 and str(sub[0]) == node_id)
    return count


def _owners_of(workflow: dict, node_id: str) -> list[tuple[str, str]]:
    """哪些 (节点, 输入键) 连着 node_id。嵌套一层 dict 的键写成 `外层.内层`。"""
    out: list[tuple[str, str]] = []
    for nid, body in workflow.items():
        for key, value in ((body or {}).get("inputs") or {}).items():
            if isinstance(value, list) and len(value) == 2 and str(value[0]) == node_id:
                out.append((str(nid), str(key)))
            elif isinstance(value, dict):
                for sub, leaf in value.items():
                    if isinstance(leaf, list) and len(leaf) == 2 and str(leaf[0]) == node_id:
                        out.append((str(nid), f"{key}.{sub}"))
    return out


def _drop_input(workflow: dict, node_id: str, key: str) -> None:
    inputs = (workflow.get(node_id) or {}).get("inputs")
    if not isinstance(inputs, dict):
        return
    if key in inputs:
        inputs.pop(key, None)
        return
    head, _, sub = key.partition(".")
    bucket = inputs.get(head)
    if sub and isinstance(bucket, dict):
        bucket.pop(sub, None)


def _detach_slot_chain(workflow: dict, start_id: str) -> bool:
    """把一个「只在服务某个素材槽」的节点链从图里摘干净，返回是否动过。

    槽位在模板里很少是直连的：Qwen2.1 多图编辑是
    `LoadImage(447) → ImageScaleToTotalPixels(455) → TextEncode.images.image_3`。
    只断开第一层，TextEncode 仍然连着一个被删掉的样图节点，整份图直接校验失败；
    只断不断链，第三张样图又会跟着用户的两张图一起进模型。所以逐层往上走：
    每层只有「唯一使用者」时才继续，碰到汇聚节点（被多处引用）就停在那一层。
    整条链走完后，把已经没人引用的节点删掉。
    """
    chain: list[str] = []
    current = str(start_id)
    touched = False
    while current and current not in chain and len(chain) < 16:
        chain.append(current)
        owners = _owners_of(workflow, current)
        if not owners:
            break
        for nid, key in owners:
            _drop_input(workflow, nid, key)
            touched = True
        if len(owners) != 1:
            break                      # 汇聚节点：别人的支路还在用，不继续拆
        nxt = owners[0][0]
        if _ref_count(workflow, nxt) > 1:
            break                      # 下游还被别的输入引用着（汇聚点），到此为止
        current = nxt
    for node_id in chain:
        if _ref_count(workflow, node_id) == 0:
            workflow.pop(node_id, None)
    return touched


def _reuse_loader(workflow: dict, set_map: dict, node: str, key: str,
                  kind: str, value: str, loader: str = "") -> bool:
    """槽位原本就接在同类素材节点上时，改那个节点的文件，不要再插一个。

    这不是省节点：被替换掉连线的原节点会变成"指向不存在文件的孤儿"，而 ComfyUI 校验的是
    整张图——`WF-08` 里的 `example_first.png`、`MiniMax_H3` 里的 `5 (1).jpg` 都这么炸过。
    节点还被别处引用时不复用（改它会连带改掉另一路输入）。

    还有一类更直接的写法：槽位本身就是 loader（模板把 `LoadVideo` 摆在 900 号，
    `file` 里是占位文件名，链路的其余部分由模板自己接好）。这种只要改文件名，
    绝不能再串一个 loader 进来——`set_map` 会被写成 `[9050, 0]`，等于把一个吃
    文件名的字段接成图像批次，提交后报的错与真正原因完全对不上。
    """
    default_want, field = {"image": ("LoadImage", "image"),
                           "audio": ("LoadAudio", "audio"),
                           "video": ("LoadVideo", "file")}.get(kind, ("", ""))
    want_class = str(loader or default_want)
    if not want_class or not field:
        return False
    if loader and str(loader) != default_want:
        # 模板自定义 loader 的文件字段名由同一常量表给，别拿默认 image 硬套
        field = MEDIA_LOADER_FIELDS.get(str(loader), field)
    own = workflow.get(node) or {}
    if str(own.get("class_type") or "") == want_class and str(key) == field:
        set_map[(node, key)] = value
        return True
    inputs = own.get("inputs") or {}
    target = inputs.get(key)
    if not isinstance(target, list) or not target:
        return False
    source = sources(workflow, str(target[0]))[-1]
    source_node = workflow.get(source) or {}
    if str(source_node.get("class_type") or "") != want_class:
        return False
    # LoadImageGoohai 的 IMAGE 与 MASK 都来自同一张图（alpha=重绘区），改文件名
    # 正好两路一起更新；老规则「被多处引用就不复用」在这里会留下旧占位图当蒙版源。
    same_image_mask = str(want_class) == "LoadImageGoohai"
    if _ref_count(workflow, source) > 1 and not same_image_mask:
        return False
    set_map[(source, field)] = value
    set_map[(node, key)] = list(target)
    return True


def expand(workflow: dict, set_map: dict, spec: dict) -> None:
    """把 slot 型标准变量的素材文件名展开成"素材节点 + 连线引用"。

    这样节点号不再由前端写死：契约说 ref_image_3 接哪，后端就在哪插 LoadImage 并接线。
    能复用模板里现成素材节点的就复用（见 `_reuse_loader`），避免留下无效的孤儿节点。
    video 槽必须两段（LoadVideo → GetVideoComponents），H3 的 ref_videos 吃的是帧。
    """
    used = {str(key) for key in workflow}
    for (node, key), value in list(set_map.items()):
        entry = _entry_at(spec, node, key)
        if not entry or entry.get("kind") != "slot" or not isinstance(value, str):
            continue
        slot_def = entry["def"].get("slot") or {}
        kind = str(slot_def.get("kind") or "image")
        kind = {"ref_image": "image", "ref_video": "video", "ref_audio": "audio"}.get(kind, kind)
        if _reuse_loader(workflow, set_map, node, key, kind, value,
                         str(slot_def.get("loader") or "")):
            continue
        # 按槽位序号编址（9000+i / 9040+i / 9060+i），与 h3-canvas.js 一致；
        # 同一个请求两种通道产出的图应该长得一样，出问题才好对照。
        index = int(slot_def.get("index") or 0)
        loader_id = _alloc(used, SLOT_BASE.get(kind, 9000) + max(0, index))
        title = entry["def"].get("label") or entry["name"]
        if slot_def.get("loader") and kind == "image":
            chosen_loader = str(slot_def["loader"])
            chosen_field = MEDIA_LOADER_FIELDS.get(chosen_loader, "image")
            set_map[(loader_id, None)] = {"class_type": chosen_loader,
                                           "inputs": {chosen_field: value},
                                           "_meta": {"title": title}}
            set_map[(node, key)] = [loader_id, 0]
            continue
        if kind == "video":
            pair_id = _alloc(used, int(loader_id) + 10)
            set_map[(loader_id, None)] = {"class_type": "LoadVideo", "inputs": {"file": value},
                                          "_meta": {"title": f"{title} 源"}}
            set_map[(pair_id, None)] = {"class_type": "GetVideoComponents",
                                        "inputs": {"video": [loader_id, 0]},
                                        "_meta": {"title": f"{title} 帧"}}
            set_map[(node, key)] = [pair_id, 0]
            continue
        loader, field = ("LoadAudio", "audio") if kind == "audio" else ("LoadImage", "image")
        set_map[(loader_id, None)] = {"class_type": loader, "inputs": {field: value},
                                      "_meta": {"title": title}}
        set_map[(node, key)] = [loader_id, 0]


def prune_defaults(workflow: dict, spec: dict) -> list[str]:
    """把"本次没传、仍在用契约占位素材"的槽位从最终图里摘掉。

    模板里的占位文件名（`WF-08` 的 `example_last.png`、`MiniMax_H3` 的 `5 (1).jpg`）通常不在
    ComfyUI 的 input 里，留着会让整张图校验失败；而 H3 的 `first_frame`/`last_frame` 都是
    optional，没传就该不接。只摘"节点值仍等于契约 default"的槽，模板自带的真实素材不受影响。
    """
    dropped: list[str] = []
    for entry in (spec.get("entries") or {}).values():
        if entry.get("kind") != "slot" or entry.get("required"):
            continue
        default = str(entry.get("default") or "")
        inputs = (workflow.get(entry["node"]) or {}).get("inputs") or {}
        target = inputs.get(entry["input"])
        if not default or not isinstance(target, list) or not target:
            continue
        source_id = str(target[0])
        source = workflow.get(source_id) or {}
        kind = str((entry["def"].get("slot") or {}).get("kind") or "image")
        field = {"image": "image", "audio": "audio", "video": "file"}.get(kind, "image")
        if str((source.get("inputs") or {}).get(field) or "") != default:
            continue
        inputs.pop(entry["input"], None)
        if not _ref_count(workflow, source_id):
            workflow.pop(source_id, None)
        dropped.append(f"{entry['name']}={default}")
    return dropped


REF_VAR_PREFIX = ("ref_image_", "ref_video_", "ref_audio_", "input_image", "first_frame",
                  "last_frame", "source_image", "source_video", "source_audio",
                  "drive_audio", "context_video")


def prune_unprovided(workflow: dict, spec: dict, provided: set) -> list[str]:
    """窄接口本次带了参考素材时，把「没传的那些素材槽」也摘掉。

    模板里自带的示例素材（H3-02 的 wukong / dragon / sword / staff）对用户是
    不可见的，留着就会和用户自己传的图一起喂给模型——真实事故：用户传小猫 +
    「小猫跳舞」，出片却是大圣，因为模板默认的 5 张图仍挂在 H3 节点上。
    只在本次确实传了素材时摘；纯 params 的旧格式请求保持模板原样（那是既有契约）。
    """
    dropped: list[str] = []
    for name, entry in (spec.get("entries") or {}).items():
        if entry.get("kind") != "slot" or entry.get("required") or name in provided:
            continue
        if not str(name).startswith(REF_VAR_PREFIX):
            continue
        inputs = (workflow.get(entry["node"]) or {}).get("inputs") or {}
        target = inputs.get(entry["input"])
        if isinstance(target, str) and target:
            # 槽位直接是 LoadImage 的文件名（Qwen2.1 多图编辑的 ref_image_3 → 447.image
            # 就是这种：模板预置 krea2edit_src_src36.png）。文件名没法「置空」，
            # 只能沿着「只服务这个槽」的链一路断开、再把空转的节点摘掉 —— 否则
            # 用户只连两张图，模型会拿到模板自带的那张样图当第三张参考。
            if _detach_slot_chain(workflow, str(entry["node"])):
                dropped.append(name)
            continue
        if not isinstance(target, list) or not target:
            continue
        source_id = str(target[0])
        source = workflow.get(source_id) or {}
        if str(source.get("class_type") or "") not in tuple(MEDIA_LOADER_FIELDS):
            continue
        inputs.pop(entry["input"], None)
        if not _ref_count(workflow, source_id):
            workflow.pop(source_id, None)
        dropped.append(name)
    return dropped


def missing_required(workflow: dict, spec: dict) -> list[str]:
    """必填参数/素材没拿到值 → 返回「变量名（中文名）」清单。

    为什么要有这一步：`prune_defaults` 会把「等于契约默认值、文件又不在 input 里」
    的 loader 摘掉，precisely 是为了避免 ComfyUI 报 file not found。可必填槽被摘掉
    之后，图就变成「LoadAudio 没有 audio」「LoadVideo 没有 file」——ComfyUI 只会甩
    一句执行错误，画布上看不出少填了什么。真实事故：语音克隆不传音频、接续模板
    不传接续源，用户看到的都是一串节点报错。

    所以提交前在这里拦一次，直接说「缺哪一项」。
    """
    out: list[str] = []
    for name, entry in (spec.get("entries") or {}).items():
        if not entry.get("required"):
            continue
        inputs = (workflow.get(str(entry["node"])) or {}).get("inputs") or {}
        value = inputs.get(str(entry["input"]))
        if isinstance(value, str):
            ok = bool(value.strip())
        else:
            ok = bool(value)
        if ok:
            continue
        label = str((entry.get("def") or {}).get("label") or name)
        out.append(label if label == name else f"{label}（{name}）")
    return out


def _refs_node(value, node_id: str) -> bool:
    """这个输入值（含 autogrow 嵌套）有没有引用 node_id。"""
    if isinstance(value, list) and len(value) == 2 and not isinstance(value[0], bool) \
            and isinstance(value[0], (str, int)):
        return str(value[0]) == node_id
    if isinstance(value, dict):
        return any(_refs_node(sub, node_id) for sub in value.values())
    if isinstance(value, list):
        return any(_refs_node(sub, node_id) for sub in value)
    return False


def drop_empty_loaders(workflow: dict) -> list[str]:
    """删掉「没有文件名」的素材节点，并断开所有指向它的输入。

    清槽（`request.clear_refs` 把没传的槽写成 null、契约默认值被摘掉）之后，
    LoadImage / LoadAudio / LoadVideo 会剩一个空壳：它的 image/audio/file 已经没了，
    但节点还在，下游还连着它。ComfyUI 校验的是整张图，空壳会直接 400
    「Required input is missing」，而报错信息不会告诉你是哪一项没传。

    只处理**确认没有文件名**的节点：文件不存在但名字还在的，交给
    `repair_media_loaders` 按「有引用就别瞎猜」的规则处理。
    """
    dropped: list[str] = []
    for node_id, node in list(workflow.items()):
        field = MEDIA_LOADER_FIELDS.get(str((node or {}).get("class_type") or ""))
        if not field:
            continue
        value = (node.get("inputs") or {}).get(field)
        if isinstance(value, list) and value:
            continue                    # 还连着一个上游（少见），不动
        if isinstance(value, str) and value.strip():
            continue                    # 有文件名，交给 repair_media_loaders
        for other_id, other in workflow.items():
            if other_id == node_id or not isinstance(other, dict):
                continue
            inputs = other.get("inputs") or {}
            for key in list(inputs):
                if _refs_node(inputs[key], node_id):
                    inputs.pop(key, None)
        workflow.pop(node_id, None)
        dropped.append(node_id)
    return dropped


def _local_input_dirs() -> list[Path]:
    """只有 ComfyUI 在本机时才能按本地目录判断文件是否存在；远端一律不猜。"""
    url = str(config.COMFY_URL or "").lower()
    if not any(host in url for host in ("127.0.0.1", "localhost", "[::1]")):
        return []
    return [Path(folder) for folder in config.comfy_media_dirs("input")]


def _input_file_exists(name: str, dirs: list[Path]) -> bool:
    rel = str(name or "").replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        return False
    return any((folder / rel).is_file() for folder in dirs)


def repair_media_loaders(workflow: dict) -> list[str]:
    """清掉指向不存在文件的素材节点，返回修复说明（写进快照便于审计）。

    只在文件确实不在 ComfyUI input 时动手，规则保守：

      - 没人引用 → 删（它不可能影响产物，留着只会让整张图 400）；
      - 有人引用且同类「文件存在」的候选恰好只有一个 → 只换文件名，不动连线，
        语义最稳（典型场景：inline 图里残留的 cat_drive_a.wav 换成这次上传的驱动音）；
      - 候选有多个或没有 → 原样留着，让 ComfyUI 报出具体缺哪个文件，不瞎猜。
    """
    dirs = _local_input_dirs()
    if not dirs:
        return []
    bad: dict[str, tuple[str, str, str]] = {}
    good: dict[str, set[str]] = {}
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "")
        field = MEDIA_LOADER_FIELDS.get(class_type)
        if not field:
            continue
        value = (node.get("inputs") or {}).get(field)
        if not isinstance(value, str) or not value:
            continue
        if _input_file_exists(value, dirs):
            good.setdefault(class_type, set()).add(value)
        else:
            bad[str(node_id)] = (class_type, field, value)

    notes: list[str] = []
    for node_id, (class_type, field, value) in bad.items():
        if _ref_count(workflow, node_id) == 0:
            workflow.pop(node_id, None)
            notes.append(f"删除孤儿 {class_type}({node_id}) {value}")
            continue
        candidates = sorted(good.get(class_type) or set())
        if len(candidates) != 1:
            continue
        node = workflow[node_id]
        node["inputs"][field] = candidates[0]
        notes.append(f"{class_type}({node_id}) {value} → {candidates[0]}")
    return notes
