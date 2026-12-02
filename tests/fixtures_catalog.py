# -*- coding: utf-8 -*-
"""目录夹具（test_core / test_e2e 共用）。

仓库一条内置模板都不留之后，生成目录完全由「上传」构成 —— 测试不能再依赖
随代码分发的条目，得自己造。这里用真实 `import_workflow` 路径（含 request
声明反推）导入五条合成工作流：

  fx/image   文生图（UNET/CLIP，带 base_lora 声明）
  fx/image2  同底座的第二条文生图（给「切默认」当备选项）
  fx/edit    图片编辑（input_image 槽 → mode=edit，source 必填）
  fx/video   多参考视频（2 个参考图槽 + 时长/画幅 + c_ 自定义参数）
  fx/audio   克隆语音（参考音色槽 + 常量步数）

工作流文件必须能被 `workflows.path_of` 读到（scan / registry 尺寸标签都按
WORKFLOW_DIR 解析），所以落仓库 `workflows/imported/`，进程退出时清掉；
目录条目落在当前进程的 DATA_DIR/gen_catalog.json（测试进程指向临时目录，
不会碰用户的真实目录）。幂等：目录被别的用例清掉后重新调用即可恢复。
"""
from __future__ import annotations

import atexit
import hashlib
import json
from pathlib import Path

_FIXTURE_CREATED: dict[Path, str] = {}

FX_IMAGE = "custom/fx-image"
FX_IMAGE2 = "custom/fx-image2"
FX_EDIT = "custom/fx-edit"
FX_VIDEO = "custom/fx-video"
FX_AUDIO = "custom/fx-audio"


def _image_wf() -> dict:
    return {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": "fake.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": "fake.safetensors", "type": "stable_diffusion"}},
        "2v": {"class_type": "VAELoader", "inputs": {"vae_name": "fake.safetensors"}},
        "20": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a cat"}},
        "3": {"class_type": "EmptyLatentImage",
              "inputs": {"width": 512, "height": 288, "batch_size": 1}},
        "5": {"class_type": "CLIPTextEncode",
              "inputs": {"clip": ["2", 0], "text": ["20", 0]}},
        "4": {"class_type": "KSampler",
              "inputs": {"seed": 7, "steps": 8, "cfg": 6.5, "sampler_name": "euler",
                         "scheduler": "normal", "denoise": 1.0, "model": ["1", 0],
                         "positive": ["5", 0], "negative": ["5", 1],
                         "latent_image": ["3", 0]}},
        "6": {"class_type": "VAEDecode",
              "inputs": {"samples": ["4", 0], "vae": ["2v", 0]}},
        "9": {"class_type": "SaveImage",
              "inputs": {"images": ["6", 0], "filename_prefix": "fx"}},
    }


def _contracts() -> dict:
    image_wf = _image_wf()
    image_contract = {
        "title": "夹具·文生图",
        "outputs": {"primary": {"node": "9", "kind": "image"},
                    "all": [{"node": "9", "kind": "image"}]},
        "standard": [
            {"var": "prompt", "node": "20", "input": "value"},
            {"var": "seed", "node": "4", "input": "seed"},
            {"var": "width", "node": "3", "input": "width"},
            {"var": "height", "node": "3", "input": "height"},
        ],
        "locked": [{"node": "4", "input": "steps", "value": 8, "reason": "夹具固定"}],
        "base_lora": {"unet": "1", "clip": "2", "lora": "14", "samplers": ["4"]},
    }

    edit_wf = dict(image_wf)
    edit_wf["30"] = {"class_type": "LoadImage", "inputs": {"image": ""}}
    edit_contract = dict(image_contract)
    edit_contract["title"] = "夹具·图片编辑"
    edit_contract["standard"] = [
        {"var": "prompt", "node": "20", "input": "value"},
        {"var": "seed", "node": "4", "input": "seed"},
        {"var": "input_image", "node": "30", "input": "image", "kind": "slot"},
    ]

    image2_contract = dict(image_contract)
    image2_contract["title"] = "夹具·文生图备用"

    video_wf = {
        "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "a cat runs"}},
        "10": {"class_type": "LoadImages", "inputs": {"ref_image_0": "", "ref_image_1": ""}},
        "11": {"class_type": "LoraLoader",
               "inputs": {"lora_name": "fake.safetensors", "strength_model": 0.8,
                          "strength_clip": 0.8, "model": ["1", 0], "clip": ["1", 1]}},
        "4": {"class_type": "KSampler",
              "inputs": {"seed": 7, "steps": 12, "cfg": 6.0, "sampler_name": "euler",
                         "scheduler": "normal", "denoise": 1.0, "model": ["11", 0],
                         "positive": ["5", 0], "negative": ["5", 1],
                         "latent_image": ["3", 0]}},
        "3": {"class_type": "EmptyH3Video", "inputs": {"width": 768, "height": 432,
                                                       "length": 120, "batch_size": 1,
                                                       "aspect_ratio": "16:9 (Widescreen)"}},
        "5": {"class_type": "CLIPTextEncode",
              "inputs": {"clip": ["11", 1], "text": ["2", 0]}},
        "8": {"class_type": "VAEDecode",
              "inputs": {"samples": ["4", 0], "vae": ["1", 2]}},
        "9": {"class_type": "SaveAnimatedWEBP",
              "inputs": {"images": ["8", 0], "filename_prefix": "fxv", "fps": 24.0,
                         "lossless": False, "quality": 90, "method": "default"}},
    }
    video_contract = {
        "title": "夹具·多参考视频",
        "outputs": {"primary": {"node": "9", "kind": "video"},
                    "all": [{"node": "9", "kind": "video"}]},
        "standard": [
            {"var": "prompt", "node": "2", "input": "value"},
            {"var": "seed", "node": "4", "input": "seed"},
            {"var": "duration_seconds", "node": "3", "input": "length"},
            {"var": "aspect_ratio", "node": "3", "input": "aspect_ratio"},
            {"var": "ref_image_1", "node": "10", "input": "ref_image_0", "kind": "slot"},
            {"var": "ref_image_2", "node": "10", "input": "ref_image_1", "kind": "slot"},
        ],
        "custom": [{"id": "c_strength", "node": "11", "input": "strength_model",
                    "label": "LoRA 强度", "default": 0.8,
                    "reason": "夹具自定义参数：验证 c_ 落点透传"},
                   {"id": "c_steps", "node": "4", "input": "steps",
                    "label": "步数", "default": 12,
                    "reason": "夹具常量参数：不填也按默认值落点"}],
    }

    audio_wf = {
        "1": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "你好"}},
        "2": {"class_type": "LoadAudio", "inputs": {"audio": ""}},
        "4": {"class_type": "KSampler",
              "inputs": {"seed": 7, "steps": 16, "cfg": 4.0, "sampler_name": "euler",
                         "scheduler": "normal", "denoise": 1.0, "model": ["3", 0],
                         "positive": ["5", 0], "negative": ["5", 1],
                         "latent_image": ["6", 0]}},
        "3": {"class_type": "AudioModelLoader", "inputs": {"model_name": "fake.safetensors"}},
        "5": {"class_type": "AudioTextEncode",
              "inputs": {"model": ["3", 0], "text": ["1", 0],
                         "ref_audio": ["2", 0]}},
        "6": {"class_type": "EmptyAudioLatent", "inputs": {"seconds": 6.0, "batch_size": 1}},
        "9": {"class_type": "SaveAudio", "inputs": {"audio": ["7", 0],
                                                    "filename_prefix": "fxa"}},
        "7": {"class_type": "AudioDecode", "inputs": {"samples": ["4", 0]}},
    }
    audio_contract = {
        "title": "夹具·克隆语音",
        "outputs": {"primary": {"node": "9", "kind": "audio"},
                    "all": [{"node": "9", "kind": "audio"}]},
        "standard": [
            {"var": "prompt", "node": "1", "input": "value"},
            {"var": "seed", "node": "4", "input": "seed"},
            {"var": "ref_audio_1", "node": "2", "input": "audio", "kind": "slot"},
        ],
        "custom": [{"id": "c_steps", "node": "4", "input": "steps",
                    "label": "步数", "default": 16,
                    "reason": "夹具常量：模板固定步数写成默认值"}],
    }

    return [
        ("fx-image", image_wf, image_contract, FX_IMAGE),
        ("fx-image2", image_wf, image2_contract, FX_IMAGE2),
        ("fx-edit", edit_wf, edit_contract, FX_EDIT),
        ("fx-video", video_wf, video_contract, FX_VIDEO),
        ("fx-audio", audio_wf, audio_contract, FX_AUDIO),
    ]


def _sha(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _claim(path: Path) -> None:
    _FIXTURE_CREATED[path] = _sha(path)


def _cleanup() -> None:
    """只删「还是我们写的那份」。

    多个测试进程交替起停时，后起的进程会重建同名夹具；前一个进程退出时按路径无脑
    删，就把新进程的夹具也删了 —— 表现是 `imported/fx-*.json` 404、契约字段缺失，
    而且每次挂的用例还不一样（AGENTS 26（原 4.4） 里记过这个「夹具竞态」）。记下写入时的
    摘要，内容变了（别人重建 / 用户改过）就不动。
    """
    for path, digest in list(_FIXTURE_CREATED.items()):
        try:
            if digest and _sha(path) != digest:
                continue
            path.unlink(missing_ok=True)
        except (OSError, SystemExit):
            # 沙箱/安全钩子可能拦删除（批量删要确认）；清理是尽力而为，别让它改退出码
            pass


def bootstrap() -> dict:
    """导入五条夹具（幂等）。返回 {FX_*: 目录条目}。"""
    from app import workflow_import as wi

    if not _FIXTURE_CREATED:
        atexit.register(_cleanup)

    out = {}
    contracts = _contracts()
    fixture_titles = {row[2]["title"] for row in contracts}
    for slug, wf, contract, mid in sorted(contracts, key=lambda row: row[3]):
        # 逐文件认领：工作流按内容全等、契约按本模块 title 判定，绝不覆盖用户真实条目。
        # 进程被强杀 / 中途打断时 atexit 不会执行，夹具文件会留在仓库里，而且可能只留
        # 一半（.json 在、.config.json 已被清掉）——所以**每次调用都复核**，不靠
        # 「本进程认领过」这个记忆：目录被别的用例清掉后，记忆还在，文件却已经没了。
        for suffix in (".json", ".config.json"):
            target = wi.IMPORT_DIR / f"{slug}{suffix}"
            if not target.exists():
                continue
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = None
            if suffix == ".json":
                own = isinstance(existing, dict) and existing == wf
            else:
                own = isinstance(existing, dict) and existing.get("title") in fixture_titles
            if not own:
                raise RuntimeError(f"夹具文件与仓库现有文件撞名：{target}")
        # 无条件重放一次导入：overwrite 时它只是把工作流 / 契约 / 目录条目写成夹具版本，
        # 幂等；缺失的那一半也顺带补回来。
        out[mid] = wi.import_workflow(wf, model_id=mid, title=contract["title"],
                                      name=slug, contract=contract, overwrite=True)["model"]
        for suffix in (".json", ".config.json"):
            _claim(wi.IMPORT_DIR / f"{slug}{suffix}")
    return out
