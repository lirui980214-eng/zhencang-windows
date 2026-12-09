import base64
import hashlib

from cryptography import x509
from cryptography.hazmat.primitives import serialization

PEM = r"E:\视觉参考资产库\tools\ds-gateway\certs\leaf.crt.pem"

with open(PEM, "rb") as f:
    cert = x509.load_pem_x509_certificate(f.read())

spki = cert.public_key().public_bytes(
    encoding=serialization.Encoding.DER,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
)
print(base64.b64encode(hashlib.sha256(spki).digest()).decode())
