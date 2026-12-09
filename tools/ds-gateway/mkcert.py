# -*- coding: utf-8 -*-
"""生成本机 CA 与真域名叶证书（客户端内部使用，不装进系统证书库）。

产物（同目录 certs/）：ca.crt.pem、ca.key.pem、leaf.crt.pem、leaf.key.pem、chain.pem
用法：
  python mkcert.py            首次生成（已有则跳过）
  python mkcert.py --leaf-only 复用现有 CA，只重签叶证书（加域名时用）
  python mkcert.py --force     全部重来（CA 指纹会变）
"""
import datetime as dt
import os

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

HERE = os.path.dirname(os.path.abspath(__file__))
CERT_DIR = os.path.join(HERE, "certs")

# 客户端内核里要走真域名的站点名。影视/动漫板块不在其中，保持原样。
LEAF_HOSTS = [
    "chat.deepseek.com", "*.deepseek.com",
    "jiaotuai.cn", "*.jiaotuai.cn",
]


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def _leaf(ca_cert, ca_key):
    now = dt.datetime.now(dt.timezone.utc)
    leaf_key = _key()
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(_name(LEAF_HOSTS[0]))
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=730))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=True,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(h) for h in LEAF_HOSTS]), critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    _write(os.path.join(CERT_DIR, "leaf.crt.pem"), leaf_cert.public_bytes(serialization.Encoding.PEM))
    _write(
        os.path.join(CERT_DIR, "leaf.key.pem"),
        leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    # 服务器给浏览器的链：叶证书 + 根证书
    _write(
        os.path.join(CERT_DIR, "chain.pem"),
        leaf_cert.public_bytes(serialization.Encoding.PEM)
        + ca_cert.public_bytes(serialization.Encoding.PEM),
    )
    print("叶证书已签发，覆盖域名：", ", ".join(LEAF_HOSTS))
    print("到期：", (now + dt.timedelta(days=730)).date())


def build_ca():
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = _key()
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("ZhenCang Local CA"))
        .issuer_name(_name("ZhenCang Local CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _write(os.path.join(CERT_DIR, "ca.crt.pem"), ca_cert.public_bytes(serialization.Encoding.PEM))
    _write(
        os.path.join(CERT_DIR, "ca.key.pem"),
        ca_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    print("CA 指纹 SHA1：", ca_cert.fingerprint(hashes.SHA1()).hex().upper())
    return ca_cert, ca_key


def main(force=False, leaf_only=False):
    os.makedirs(CERT_DIR, exist_ok=True)
    ca_crt = os.path.join(CERT_DIR, "ca.crt.pem")
    ca_key_p = os.path.join(CERT_DIR, "ca.key.pem")
    if not force and os.path.exists(ca_crt) and os.path.exists(ca_key_p):
        ca_cert = x509.load_pem_x509_certificate(open(ca_crt, "rb").read())
        ca_key = serialization.load_pem_private_key(open(ca_key_p, "rb").read(), password=None)
        print("复用现有 CA")
    else:
        ca_cert, ca_key = build_ca()
    _leaf(ca_cert, ca_key)
    print("输出目录：", CERT_DIR)


if __name__ == "__main__":
    import sys
    main(force="--force" in sys.argv, leaf_only="--leaf-only" in sys.argv)
