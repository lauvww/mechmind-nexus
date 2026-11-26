"""机理智枢：LLM 供应商 API Key 的对称加密工具。

约束：不新增环境变量。加密主密钥由 ``MECHMIND_JWT_SECRET`` 经 PBKDF2 派生，
因此密钥轮换与现有部署的 JWT 轮换保持一致；数据库里只保存 Fernet 密文，
任何读接口都不会返回明文。
"""

from __future__ import annotations

import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.config import settings

# 固定盐值：只用于把 JWT 密钥扩展成 32 字节 Fernet 密钥，不承担口令哈希职责。
_SALT = b"mechmind-llm-provider-key-v1"
_ITERATIONS = 200_000


class SecretDecryptError(RuntimeError):
    """密文无法解密（密钥已轮换或数据损坏）。"""


def _fernet() -> Fernet:
    """由当前部署的 JWT 密钥派生 Fernet 实例。"""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        iterations=_ITERATIONS,
    )
    key = base64.urlsafe_b64encode(kdf.derive(settings.jwt_secret.encode("utf-8")))
    return Fernet(key)


def encrypt_secret(plaintext: str) -> str:
    """加密 API Key；空字符串保持为空，表示"未配置"。"""
    if not plaintext:
        return ""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """解密 API Key；密文为空时返回空字符串。"""
    if not ciphertext:
        return ""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:  # pragma: no cover - 依赖密钥轮换
        raise SecretDecryptError("无法解密供应商 API Key，请重新录入") from exc


def mask_secret(ciphertext: str) -> str:
    """返回可安全展示的掩码（永不暴露完整 key）。"""
    return "••••••••" if ciphertext else ""


__all__ = ["SecretDecryptError", "decrypt_secret", "encrypt_secret", "mask_secret"]
