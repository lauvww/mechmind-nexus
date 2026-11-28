"""机理智枢：LLM 供应商安全（API Key 加密 + BaseURL 防 SSRF）。

本模块只处理**供应商侧**的安全，与 ``app/core/security.py`` 的用户认证完全分开：

1. API Key 对称加密：主密钥由 ``MECHMIND_JWT_SECRET`` 经 PBKDF2 派生，
   数据库只保存 Fernet 密文，任何读接口都不返回明文；
2. BaseURL 校验：管理员填写的地址会被服务端直接请求，并把解密后的 Key
   放进 ``Authorization`` 头发出去。若不校验，管理员（或被攻破的管理员账号）
   可以让服务器访问内网服务、云元数据地址（169.254.169.254），或把 Key
   外送到任意主机。

BaseURL 规则：
- 只允许 ``http`` / ``https``；
- 默认拒绝回环、私网、链路本地、保留地址；
- 本机跑 Ollama 等场景下，可设置 ``MECHMIND_LLM_ALLOW_PRIVATE_HOSTS=true`` 放行；
- 域名会先解析，按解析结果判断，避免 ``127.0.0.1.evil.com`` 之类绕过。
"""

from __future__ import annotations

import base64
import ipaddress
import socket
from functools import lru_cache
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.config import settings

# ---------------------------------------------------------------------------
# API Key 加密
# ---------------------------------------------------------------------------

# 固定盐值：只用于把 JWT 密钥扩展成 32 字节 Fernet 密钥，不承担口令哈希职责。
_SALT = b"mechmind-llm-provider-key-v1"
_ITERATIONS = 200_000


class SecretDecryptError(RuntimeError):
    """密文无法解密（密钥已轮换或数据损坏）。"""


@lru_cache(maxsize=4)
def _fernet_for(secret: str) -> Fernet:
    """按密钥派生 Fernet 实例（派生一次 20 万轮 PBKDF2，必须缓存）。"""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        iterations=_ITERATIONS,
    )
    key = base64.urlsafe_b64encode(kdf.derive(secret.encode("utf-8")))
    return Fernet(key)


def _fernet() -> Fernet:
    """当前部署密钥对应的 Fernet 实例。"""
    return _fernet_for(settings.jwt_secret)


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


# ---------------------------------------------------------------------------
# BaseURL 校验（防 SSRF）
# ---------------------------------------------------------------------------


class UnsafeBaseURLError(ValueError):
    """base_url 指向不允许的目标。"""


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def validate_base_url(raw: str) -> str:
    """校验并归一化 base_url；不安全时抛 ``UnsafeBaseURLError``。"""
    value = (raw or "").strip().rstrip("/")
    if not value:
        raise UnsafeBaseURLError("base_url 不能为空")

    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeBaseURLError("base_url 只允许 http 或 https")
    host = parsed.hostname
    if not host:
        raise UnsafeBaseURLError("base_url 缺少主机名")
    if parsed.username or parsed.password:
        raise UnsafeBaseURLError("base_url 不能包含用户名或密码")

    allow_private = bool(settings.llm_allow_private_hosts)

    # 先按字面量判断（IP 或 localhost）
    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if _is_blocked_ip(literal) and not allow_private:
            raise UnsafeBaseURLError(f"base_url 不允许指向内网或回环地址：{host}")
        return value

    if host.lower() in {"localhost", "localhost.localdomain"} and not allow_private:
        raise UnsafeBaseURLError("base_url 不允许指向 localhost")

    # 域名：解析后逐个检查，避免 DNS 指向内网
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except OSError as exc:
        raise UnsafeBaseURLError(f"base_url 域名无法解析：{host}") from exc
    for info in infos:
        addr = info[4][0].split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_blocked_ip(ip) and not allow_private:
            raise UnsafeBaseURLError(f"base_url 解析到内网地址，已拒绝：{host} -> {ip}")

    return value


__all__ = [
    "SecretDecryptError",
    "UnsafeBaseURLError",
    "decrypt_secret",
    "encrypt_secret",
    "mask_secret",
    "validate_base_url",
]