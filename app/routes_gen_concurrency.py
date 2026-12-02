# -*- coding: utf-8 -*-
"""生成并发的 HTTP 门面：模式 + 并发数量，改完即生效。

只做三件事：读现状、写入、回默认。真正的闸门在 ``app/gen_concurrency.py``，
这里不重复任何校验逻辑——校验只有一份，接口和页面才不会各说一套。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from . import gen_concurrency

router = APIRouter()


def _bad(exc: Exception) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/gen-concurrency")
def read_concurrency():
    """当前模式、并发上限，以及实时在跑 / 在等的条数。"""
    return gen_concurrency.public()


@router.put("/api/gen-concurrency")
def write_concurrency(payload: dict = Body(default={})):
    """改模式或数量。``serial`` 时 limit 收敛成 1，``last_parallel_limit`` 记住原数字。"""
    try:
        return gen_concurrency.save(payload)
    except gen_concurrency.ConcurrencyError as exc:
        _bad(exc)


@router.post("/api/gen-concurrency/reset")
def reset_concurrency():
    """回到部署默认（.env 的 COMFY_CONCURRENCY）。"""
    return gen_concurrency.reset()
