# -*- coding: utf-8 -*-
"""卡密签发工具（只在你自己这边跑，绝不打包进安装包）。

用法
----
    python keygen.py init                      # 首次：生成密钥对，打印公钥
    python keygen.py issue --days 365          # 签一年
    python keygen.py issue --until 2027-01-31  # 签到指定日期
    python keygen.py issue --forever           # 永久
    python keygen.py issue --days 30 --machine ABCD1234EF567890   # 卖客户：绑客户机器码（推荐）
    python keygen.py issue --days 365 --note "张三 微信支付 98"
    python keygen.py issue --days 365 --bind      # 显式绑本机（等同默认，可省略）
    python keygen.py issue --days 365 --unbound   # 明确不绑机（换电脑也能用，慎用）

默认行为：不带 --machine 也不带 --unbound 时，绑「本机」。
卖客户请务必传 --machine，客户在激活页能看到自己的机器码。

台账落在 tools/keys.csv，一行一张，方便你以后查"谁什么时候到期"。
"""
import argparse
import base64
import csv
import datetime
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PRIV = os.path.join(HERE, "license_private.pem")
LEDGER = os.path.join(HERE, "keys.csv")
EPOCH = 1735689600

sys.path.insert(0, os.path.dirname(HERE))
from license import _b32e, machine_id, machine_tag  # noqa: E402  复用同一套编码


def _load_priv():
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    with open(PRIV, "rb") as f:
        return load_pem_private_key(f.read(), password=None)


def cmd_init(_):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if os.path.exists(PRIV):
        print("私钥已存在，不覆盖：", PRIV)
        k = _load_priv()
    else:
        k = Ed25519PrivateKey.generate()
        pem = k.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())
        with open(PRIV, "wb") as f:
            f.write(pem)
        print("私钥已生成：", PRIV)
    pub = k.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    pub_b64 = base64.b64encode(pub).decode()
    print("\n把下面这行填进 app 目录的 license.py：")
    print('PUB_B64 = "%s"' % pub_b64)


def _tag_from_hex(h: str) -> int:
    """跟 license.machine_tag() 保持同一套算法：sha256(机器码字符串) 的前 4 字节。"""
    import hashlib
    clean = h.strip().upper()
    return struct.unpack(">I", hashlib.sha256(clean.encode()).digest()[:4])[0]


def cmd_issue(a):
    if not os.path.exists(PRIV):
        print("还没有私钥，先跑： python keygen.py init")
        return 2
    priv = _load_priv()

    today = datetime.date.today()
    if a.forever:
        exp_days = 0
        until_text = "永久"
    elif a.until:
        d = datetime.datetime.strptime(a.until, "%Y-%m-%d").date()
        exp_days = (d - datetime.date(1970, 1, 1)).days - EPOCH // 86400
        until_text = d.isoformat()
        if exp_days <= 0:
            print("到期日必须晚于 2025-01-01")
            return 2
    else:
        days = a.days or 365
        d = today + datetime.timedelta(days=days)
        exp_days = (d - datetime.date(1970, 1, 1)).days - EPOCH // 86400
        until_text = "%s（%d 天）" % (d.isoformat(), days)

    if a.machine:
        clean = a.machine.strip().upper()
        if len(clean) != 16 or any(c not in "0123456789ABCDEF" for c in clean):
            print("机器码看着不对：应为 16 位十六进制（如 9233674C308C69B3），请让客户在激活页复制。")
            return 2
        tag = _tag_from_hex(clean)
        mach_text = clean + "（客户机）"
    elif a.unbound:
        tag = 0
        mach_text = "不绑机（--unbound 强制）"
    else:
        tag = machine_tag()
        mach_text = machine_id() + "（本机）"

    payload = struct.pack("<B I I B", 1, exp_days, tag, 0)
    sig = priv.sign(payload)
    key = _b32e(payload) + "-" + _b32e(sig)

    print("\n==== 卡密 ====")
    print(key)
    print("==== 信息 ====")
    print("到期：", until_text)
    print("绑定：", mach_text)
    if mach_text.endswith("（本机）"):
        print("提示：这张卡绑的是你这台机器。卖给客户请改用 --machine 客户机器码，否则对方激活会失败。")
    print("签发：", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    out = a.out or os.path.join(HERE, "key_%s_%s.key" %
                                (datetime.datetime.now().strftime("%Y%m%d%H%M%S"),
                                 "forever" if a.forever else until_text.split("（")[0]))
    with open(out, "w", encoding="utf-8") as f:
        f.write(key + "\n")
    print("卡密文件：", out)

    new = not os.path.exists(LEDGER)
    with open(LEDGER, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["签发时间", "到期", "绑定机器", "备注", "卡密", "文件"])
        w.writerow([datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    until_text, mach_text, a.note or "", key, out])
    print("台账：", LEDGER)
    return 0


def cmd_show_machine(_):
    print("本机机器码：", machine_id())
    return 0


def main():
    p = argparse.ArgumentParser(description="视觉资产库 · 卡密签发")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("init", help="生成密钥对并打印公钥").set_defaults(fn=cmd_init)
    sub.add_parser("machine", help="查看本机机器码").set_defaults(fn=cmd_show_machine)

    q = sub.add_parser("issue", help="签发一张卡密")
    q.add_argument("--days", type=int, default=0)
    q.add_argument("--until", type=str, default="")
    q.add_argument("--forever", action="store_true")
    q.add_argument("--bind", action="store_true", help="显式绑本机（默认就是这样，参数保留兼容）")
    q.add_argument("--unbound", action="store_true", help="明确不绑机：客户换电脑也能用，慎用")
    q.add_argument("--machine", type=str, default="", help="绑客户机器码（16 位十六进制）")
    q.add_argument("--note", type=str, default="")
    q.add_argument("--out", type=str, default="")
    q.set_defaults(fn=cmd_issue)

    a = p.parse_args()
    if not getattr(a, "fn", None):
        p.print_help()
        return 1
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
