"""LLM 供应商地址校验（防 SSRF）。

管理员填写的 ``base_url`` 会被服务端直接请求，并把解密后的 API Key
放进 ``Authorization`` 头发出去。若不校验，管理员（或被攻破的管理员账号）
可以让服务器访问内网服务、云元数据地址（169.254.169.254），或把 Key
外送到任意主机。

规则：
- 只允许 ``http`` / ``https``；
- 默认拒绝回环、私网、链路本地、保留地址；
- 本机跑 Ollama 等场景下，可设置 ``MECHMIND_LLM_ALLOW_PRIVATE_HOSTS=true`` 放行；
- 域名会先解析，按解析结果判断，避免 ``127.0.0.1.evil.com`` 之类绕过。
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from app.config import settings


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


__all__ = ["UnsafeBaseURLError", "validate_base_url"]