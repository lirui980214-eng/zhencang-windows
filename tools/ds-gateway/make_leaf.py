# -*- coding: utf-8 -*-
"""用已有的本地 CA 重新签一张叶证书。

客户端 WebView2 把下面这些域名解析到 127.0.0.1，TLS 在网关这里终止，
所以一张叶证书的 SAN 必须同时覆盖 DeepSeek、椒图（直连）和 GPT 那批（走代理）。

用法：python tools/ds-gateway/make_leaf.py
"""

import datetime
import os
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

HERE = os.path.dirname(os.path.abspath(__file__))
CERTS = os.path.join(HERE, "certs")

# 叶证书要覆盖的全部域名。
# 直连组（国内可直连）：deepseek / 椒图
# 代理组（必须经本机 10808 出去）：chatgpt / openai 登录鉴权
SAN_DNS = [
    "chat.deepseek.com", "*.deepseek.com",
    "jiaotuai.cn", "*.jiaotuai.cn",
    "chatgpt.com", "*.chatgpt.com",
    "openai.com", "*.openai.com",
    "oaistatic.com", "*.oaistatic.com",
    "oaiusercontent.com", "*.oaiusercontent.com",
]


def main():
    ca_crt = os.path.join(CERTS, "ca.crt.pem")
    ca_key = os.path.join(CERTS, "ca.key.pem")
    if not (os.path.exists(ca_crt) and os.path.exists(ca_key)):
        sys.exit("缺少 CA 证书或私钥：%s" % ca_crt)

    with open(ca_crt, "rb") as f:
        ca = x509.load_pem_x509_certificate(f.read())
    with open(ca_key, "rb") as f:
        ca_pk = serialization.load_pem_private_key(f.read(), password=None)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "chat.deepseek.com"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ZhenCang Local Gateway"),
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in SAN_DNS]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, key_encipherment=True, content_commitment=False,
                          data_encipherment=False, key_agreement=False, key_cert_sign=False,
                          crl_sign=False, encipher_only=False, decipher_only=False),
            critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_pk, hashes.SHA256())
    )

    with open(os.path.join(CERTS, "leaf.key.pem"), "wb") as f:
        f.write(key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption()))
    with open(os.path.join(CERTS, "leaf.crt.pem"), "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    # 服务端只发叶证书 + CA，浏览器那边不校链（内核按域名放行），够用
    with open(os.path.join(CERTS, "chain.pem"), "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
        f.write(b"\n")
        f.write(ca.public_bytes(serialization.Encoding.PEM))

    print("叶证书已更新，SAN 共 %d 条，到期 %s" % (len(SAN_DNS), cert.not_valid_after_utc.date()))


if __name__ == "__main__":
    main()
