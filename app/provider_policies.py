# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 这张表本身是数据（接线策略），不是业务逻辑
"""厂商接线策略表：把「每家不一样的那几处」收成一张表。

为什么不写成 `if provider == "xxx"`：改造前要接一家新中转站，得同时改地址校验、
凭据解析、目录初始值、菜单分组、上传形态、测试连接端点六处；每加一家就多一条分支，
分支之间还会互相污染（典型事故：给 A 家加的「换 Key 保留旧目录」被 B 家误用，
用户看到一堆自己没权限的模型）。收成表之后，加一家 = 表里多一行。

字段含义（都用字符串枚举，落盘后前端能直接展示）：

  catalog.source          目录从哪来：remote（问厂商要）/ manifest（本地清单）/ static（写死候选）
  catalog.initial         新建连接时先给什么：empty（空，等人填）/ describe（先试一次拉目录）
  catalog.refresh_merge   刷新时怎么合并：replace（整份替换）/ merge（保留用户手填的）
  catalog.on_failure      拉失败怎么办：keep_last（留上次成功的结果）/ static_unverified（给静态候选
                          并明确标「未验证权限」）/ deny_all（一个都不列）
  menu.group              在模型菜单里归到哪一组
  upload.impl             参考图怎么发：multipart / b64 / url_only / none
  key_change.invalidate   换 Key 后是否作废旧目录（涉及权限的必须 true）
  probe.*                 「测试连接」打哪个端点、用什么方法
  chat.supported          这个策略能不能进对话（只有声明流式文本的才允许）
  protocol.default        新模型默认套哪份协议草稿

红线只有一条：**on_failure 永远不许是「当作拉取成功」**。静态清单必须能自证来源，
否则用户分不清「列出来的型号」和「你有权限的型号」。
"""
from __future__ import annotations

from typing import Any

DEFAULT_POLICY = "generic-rest"

POLICIES: dict[str, dict[str, Any]] = {
    # OpenAI 兼容：绝大多数中转站、DeepSeek / 通义 / 智谱 / Kimi / Ollama 都在这
    "openai-compatible": {
        "label": "OpenAI 兼容（/chat/completions）",
        "catalog": {"source": "remote", "initial": "describe", "refresh_merge": "replace",
                    "on_failure": "keep_last"},
        "menu": {"group": "对话"},
        "upload": {"impl": "b64"},
        "key_change": {"invalidate": True},
        "probe": {"method": "POST", "path": "/chat/completions",
                  "body": {"messages": [{"role": "user", "content": "ping"}],
                           "max_tokens": 8, "stream": False}},
        "chat": {"supported": True, "stream_format": "openai-sse"},
        "protocol": {"default": "openai-chat"},
    },
    # 通用 REST 生图 / 生视频：声明式协议自己写 submit/poll，平台不猜
    "media-async": {
        "label": "通用 REST 媒体（提交 + 轮询）",
        "catalog": {"source": "static", "initial": "empty", "refresh_merge": "merge",
                    "on_failure": "static_unverified"},
        "menu": {"group": "生成"},
        "upload": {"impl": "url_only"},
        "key_change": {"invalidate": True},
        "probe": {"method": "GET", "path": "/", "body": {}},
        "chat": {"supported": False, "stream_format": ""},
        "protocol": {"default": "rest-async"},
    },
    # 只做同步返回的轻量接口：图省事接一下，仍然走同一条执行器
    "media-sync": {
        "label": "通用 REST 同步返回",
        "catalog": {"source": "static", "initial": "empty", "refresh_merge": "merge",
                    "on_failure": "static_unverified"},
        "menu": {"group": "生成"},
        "upload": {"impl": "url_only"},
        "key_change": {"invalidate": False},
        "probe": {"method": "GET", "path": "/", "body": {}},
        "chat": {"supported": False, "stream_format": ""},
        "protocol": {"default": "rest-sync"},
    },
    # 本地跑的服务（Ollama / LM Studio / 自建反代）：没有目录接口，也不该走代理
    "local-openai": {
        "label": "本地 OpenAI 兼容服务",
        "catalog": {"source": "remote", "initial": "describe", "refresh_merge": "replace",
                    "on_failure": "keep_last"},
        "menu": {"group": "本地"},
        "upload": {"impl": "b64"},
        "key_change": {"invalidate": False},
        "probe": {"method": "POST", "path": "/chat/completions",
                  "body": {"messages": [{"role": "user", "content": "ping"}],
                           "max_tokens": 8, "stream": False}},
        "chat": {"supported": True, "stream_format": "openai-sse"},
        "protocol": {"default": "openai-chat"},
    },
    # 兜底：除了地址什么都没有。字段全填保守值，宁可少做也不猜
    "generic-rest": {
        "label": "未分类外部 REST",
        "catalog": {"source": "static", "initial": "empty", "refresh_merge": "merge",
                    "on_failure": "static_unverified"},
        "menu": {"group": "其它"},
        "upload": {"impl": "url_only"},
        "key_change": {"invalidate": True},
        "probe": {"method": "GET", "path": "/", "body": {}},
        "chat": {"supported": False, "stream_format": ""},
        "protocol": {"default": "rest-async"},
    },
}


def ids() -> list[str]:
    return list(POLICIES)


def get(policy_id: str) -> dict[str, Any]:
    """取策略；未知 id 落回兜底，绝不抛错（老配置里的 policy_id 可能已下线）。"""
    hit = POLICIES.get(str(policy_id or "").strip())
    if hit is not None:
        return dict(hit)
    return dict(POLICIES[DEFAULT_POLICY])


def catalog_rule(policy_id: str) -> dict[str, Any]:
    return dict(get(policy_id).get("catalog") or {})


def chat_allowed(policy_id: str) -> bool:
    """只有声明了流式文本格式的策略才允许进对话/Agent。

    这条是「能力边界显式化」：自定义同步 JSON 协议被拿去聊天时必须**明确报错**，
    不能静默降级成「假装不支持工具调用」的回答——那会让用户以为模型笨，
    实际是我们发错了端点。
    """
    chat = get(policy_id).get("chat") or {}
    return bool(chat.get("supported")) and bool(chat.get("stream_format"))


def stream_format(policy_id: str) -> str:
    return str((get(policy_id).get("chat") or {}).get("stream_format") or "")


def summarizes() -> list[dict[str, Any]]:
    """给前端下拉用：id + 人话标签 + 两条最常被问的策略值。"""
    out = []
    for pid, row in POLICIES.items():
        out.append({
            "id": pid,
            "label": row["label"],
            "catalog_source": (row.get("catalog") or {}).get("source", ""),
            "chat": chat_allowed(pid),
            "upload": (row.get("upload") or {}).get("impl", ""),
        })
    return out
