# -*- coding: utf-8 -*-
"""提示词技能的读写口：列表 / 安装内置 / 导入 SKILL.md。

技能本身存进 `agent_pipelines`（data/agent_pipelines.json），所以这里只做
HTTP 与 SKILL.md 解析的转换；编辑、删除、默认技能都走已有的
`/api/agents/pipelines/*`，不在这一层重复实现。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, File, HTTPException, UploadFile

from . import agent_pipelines, prompt_skills

router = APIRouter(tags=["prompt-skills"])

MAX_UPLOAD = 256 * 1024   # SKILL.md 正文上限足够大，避免有人把整本手册传上来


def _bad(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/api/prompt-skills")
def list_skills():
    """技能清单（含未安装的内置）+ 默认技能 / 字数上限。"""
    data = agent_pipelines.load()
    return {
        "skills": prompt_skills.all_skills(),
        "defaults": data["defaults"],
        "builtin_dir": str(prompt_skills.BUILTIN_DIR),
        "limits": {"prompt": agent_pipelines.MAX_PROMPT,
                   "body": prompt_skills.MAX_BODY},
    }


@router.post("/api/prompt-skills/install")
def install_builtins():
    """把 data/prompt-skills/*.md 装进用户技能库；已存在的 id 不动。"""
    return {"ok": True, **prompt_skills.install_builtins()}


@router.post("/api/prompt-skills/import")
def import_skill(payload: dict = Body(default={})):
    """粘贴 SKILL.md 文本导入。id 省略时用 frontmatter 的 name 生成。"""
    text = str((payload or {}).get("text") or "")
    if len(text.encode("utf-8", "ignore")) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="SKILL.md 太大（上限 256 KB）")
    skill_id = str(payload.get("id") or "").strip()
    try:
        skill = prompt_skills.parse_skill_md(text, skill_id)
        saved = agent_pipelines.upsert_skill(skill)
    except ValueError as exc:
        raise _bad(exc) from exc
    return {"ok": True, "skill": saved, "skills": prompt_skills.all_skills()}


@router.post("/api/prompt-skills/upload")
async def upload_skill(file: UploadFile = File(...)):
    """直接上传 .md / .txt 技能文件。解析规则与粘贴导入完全一致。"""
    name = str(file.filename or "")
    if not name.lower().endswith((".md", ".markdown", ".txt")):
        raise HTTPException(status_code=400, detail="只收 .md / .markdown / .txt 技能文件")
    raw = await file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="SKILL.md 太大（上限 256 KB）")
    text = raw.decode("utf-8-sig", "replace")
    fallback = name.rsplit(".", 1)[0]
    try:
        skill = prompt_skills.parse_skill_md(text, fallback)
        saved = agent_pipelines.upsert_skill(skill)
    except ValueError as exc:
        raise _bad(exc) from exc
    return {"ok": True, "skill": saved, "skills": prompt_skills.all_skills()}
