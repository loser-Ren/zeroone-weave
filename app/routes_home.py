# -*- coding: utf-8 -*-
"""数据根：查询与搬家。

位置很特殊——它管的是「后端自己的家在哪」，所以不放 `routes_*` 里的业务分组，
单独一个文件，且**只有两个接口**：

  GET  /api/home           当前数据根、待复制体量、磁盘余量、是不是桌面版
  POST /api/home/relocate  复制到新目录（`migrate=false` 只做预检，不落盘）

**改指针不在这里**：`SIMPLE_HOME` 是壳启动后端时注入的环境变量，运行中改不了；
写 `data-dir.txt` 是桌面壳的事（`desktop_set_home`），重启也由壳做。这个划分让
网页版也能安全调用——网页版调完只会得到「已复制到 X」，数据根仍然由启动命令决定，
不会出现「页面说切了但后端还在写旧目录」这种自相矛盾的状态。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from . import home_move

router = APIRouter()


@router.get("/api/home")
def read_home() -> dict:
    return {"ok": True, **home_move.status()}


@router.post("/api/home/relocate")
def relocate(target: str = Body(..., embed=True), migrate: bool = Body(True, embed=True)) -> dict:
    """把画布 / 素材 / 索引复制到 `target`。

    `migrate=false` 是「先看看会复制多少」：前端选完目录先调一次，把文件数与
    体积摆在用户面前，再决定要不要真的复制。这样大工程不会点一下就开始搬几个 GB。
    """
    try:
        result = home_move.run(home_move.resolve_home(), target, migrate=migrate)
    except home_move.MoveError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    return {"ok": True, **result}
