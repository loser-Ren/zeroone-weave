# -*- coding: utf-8 -*-
"""厂商 / 模型目录 / 协议试跑的命令行入口。

为什么先做 CLI 而不是页面：三张表和协议执行器的价值在「配一家厂商到底要几步」，
命令行把这件事压到 4 条：

    python scripts/provider_cli.py add demo https://api.demo.com --policy openai-compatible
    python scripts/provider_cli.py key demo          # 交互输入，不进 shell 历史
    python scripts/provider_cli.py model demo t2i --capability image --preset rest-async
    python scripts/provider_cli.py preview demo/t2i --prompt "一只猫"

`preview` 不发任何网络请求，只跑生产同一套渲染，Key 显示成掩码——先看清楚
要发什么，再决定要不要真跑。确认无误后：

    python scripts/provider_cli.py run demo/t2i --prompt "一只猫"

用法
----
    python scripts/provider_cli.py list
    python scripts/provider_cli.py migrate        # 导入老 external_models.json
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import (config, model_protocol, provider_policies, provider_store,  # noqa: E402
                 secrets_store)


def _dump(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def cmd_list(_args) -> int:
    data = provider_store.summary()
    for row in data["providers"]:
        mark = "Key✓" if row.get("has_key") else "Key✗"
        print(f"{row['id']:<16} {row['base']:<34} {row['policy_id']:<20} "
              f"{mark} 模型 {row['model_count']}")
        catalog = row.get("catalog") or {}
        if catalog:
            print(f"{'':<16} 目录 {catalog.get('source')} "
                  f"{catalog.get('warning') or ''}".rstrip())
    print(f"共 {data['counts']['providers']} 个连接 / {data['counts']['models']} 个模型")
    return 0


def cmd_add(args) -> int:
    row = provider_store.upsert_provider({
        "id": args.provider_id, "label": args.label or args.provider_id,
        "base": args.base, "policy_id": args.policy})
    print(f"已建连接 {row['id']}（{row['policy_id']}）")
    if args.key:
        provider_store.set_key(row["id"], args.key)
        print("Key 已写入密钥文件")
    return 0


def cmd_key(args) -> int:
    # 走 getpass：不让 Key 出现在 shell 历史与进程列表里
    value = sys.stdin.readline().strip() if args.stdin else getpass.getpass("粘贴 Key（不回显）：")
    if not value:
        print("没有输入，未修改")
        return 1
    row = provider_store.set_key(args.provider_id, value)
    print(f"已写入（{row.get('key_hint')}）")
    return 0


def cmd_model(args) -> int:
    protocol = {}
    if args.preset:
        presets = model_protocol.presets()
        if args.preset not in presets:
            print(f"没有这个协议草稿：{args.preset}；可选 {', '.join(presets)}")
            return 1
        protocol = presets[args.preset]
    row = provider_store.upsert_model({
        "provider": args.provider_id, "name": args.name,
        "label": args.label or args.name, "capability": args.capability,
        "protocol": protocol})
    print(f"已登记模型 {row['id']}")
    return 0


def cmd_preview(args) -> int:
    model = provider_store.model_of(args.model_id)
    if model is None:
        print(f"找不到模型 {args.model_id}")
        return 1
    provider = provider_store.provider_of(str(model.get("provider") or "")) or {}
    context = {"prompt": args.prompt, "params": json.loads(args.params or "{}")}
    result = model_protocol.preview(provider, model, context)
    if not result.get("ok"):
        print(f"协议有问题：{result.get('reason')}")
        return 1
    print("── 将要发出的请求（未联网）")
    print(f"{result['request']['method']} {result['request']['url']}")
    for name, value in result["request"]["headers"].items():
        print(f"  {name}: {value}")
    print(json.dumps(result["request"]["json"], ensure_ascii=False, indent=2))
    for note in result.get("notes") or []:
        print(f"· {note}")
    return 0


def cmd_run(args) -> int:
    model = provider_store.model_of(args.model_id)
    if model is None:
        print(f"找不到模型 {args.model_id}")
        return 1
    provider = provider_store.provider_of(str(model.get("provider") or "")) or {}
    key = provider_store.key_of(provider)
    context = {"prompt": args.prompt, "params": json.loads(args.params or "{}")}

    def progress(event: dict) -> None:
        print(f"  {event.get('text') or event.get('state')}")

    try:
        result = model_protocol.run(provider, model, context, key=key,
                                    on_progress=progress)
    except model_protocol.ProtocolError as exc:
        print(f"失败：{exc}")
        return 1
    _dump({k: v for k, v in result.items() if k != "protocol"})
    return 0 if result.get("state") in ("finished", "sync", "text") else 1


def cmd_migrate(_args) -> int:
    _dump(provider_store.migrate_legacy())
    return 0


def cmd_balance(args) -> int:
    """余额查询：失败显示「未查到」而不是 0（0 是有效余额）。"""
    provider = provider_store.provider_of(args.provider_id)
    if provider is None:
        print(f"找不到连接 {args.provider_id}")
        return 1
    result = model_protocol.probe(provider, args.path, "GET", provider_store.key_of(provider))
    if not result.get("ok"):
        print(f"查询失败：{result.get('reason')}（不要当成余额 0）")
        return 1
    from app import http_guard
    value = http_guard.balance_of(result.get("raw"), args.field)
    if not value["verified"]:
        print(f"未查到余额：{value['reason']}")
        return 1
    print(f"余额 {value['value']}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="厂商 / 模型目录 / 协议试跑")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="列出连接与模型")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("add", help="新建连接")
    p.add_argument("provider_id")
    p.add_argument("base")
    p.add_argument("--label", default="")
    p.add_argument("--policy", default=provider_policies.DEFAULT_POLICY,
                   choices=provider_policies.ids())
    p.add_argument("--key", default="", help="不推荐：会进 shell 历史，优先用 key 子命令")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("key", help="写入/更新 Key（交互输入，不回显）")
    p.add_argument("provider_id")
    p.add_argument("--stdin", action="store_true", help="从标准输入读（给管道用）")
    p.set_defaults(func=cmd_key)

    p = sub.add_parser("model", help="登记模型")
    p.add_argument("provider_id")
    p.add_argument("name")
    p.add_argument("--label", default="")
    p.add_argument("--capability", default="image",
                   choices=provider_store.VALID_CAPABILITIES)
    p.add_argument("--preset", default="", help="套用协议草稿：openai-chat / rest-async / rest-sync")
    p.set_defaults(func=cmd_model)

    p = sub.add_parser("preview", help="本地预览要发的请求（不联网）")
    p.add_argument("model_id")
    p.add_argument("--prompt", default="一只猫")
    p.add_argument("--params", default="{}", help='JSON，如 {"width":1024,"height":768}')
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("run", help="真实执行（提交 + 轮询 + 产物地址）")
    p.add_argument("model_id")
    p.add_argument("--prompt", default="一只猫")
    p.add_argument("--params", default="{}")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("balance", help="查余额（失败不显示 0）")
    p.add_argument("provider_id")
    p.add_argument("--path", default="/user/balance")
    p.add_argument("--field", default="data.balance")
    p.set_defaults(func=cmd_balance)

    p = sub.add_parser("migrate", help="导入老 external_models.json")
    p.set_defaults(func=cmd_migrate)

    args = parser.parse_args(argv)
    config.ensure_dirs()
    try:
        return args.func(args)
    except (provider_store.StoreError, secrets_store.SecretError) as exc:
        print(f"配置不合法：{exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
