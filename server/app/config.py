"""机理智枢后端配置。

所有配置项都可以通过环境变量或 ``server/.env`` 覆盖（pydantic-settings 自动读取），
变量统一以 ``MECHMIND_`` 为前缀，避免与机器上其它服务冲突。
"""

from __future__ import annotations

import logging
import os
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# server/ 目录（本文件位于 server/app/config.py）
BASE_DIR = Path(__file__).resolve().parent.parent

# 已知的弱/占位密钥，出现即视为"没配"。这些字符串曾出现在源码或示例配置里，
# 任何人拿到源码都能用它们伪造 token。
_WEAK_SECRETS = {
    "dev-only-change-me-0123456789abcdef",
    "dev-local-secret-please-change-32chars-min",
    "change-me",
    "secret",
    "please-change",
    # 2026-11-26 之前 .env.example 自带的占位值：长度足够但完全可猜，必须拒绝。
    "please-change-this-to-a-random-48-char-secret",
}

_SECRET_FILE = BASE_DIR / "data" / ".jwt_secret"


def _read_or_create_secret() -> str:
    """读取落盘的 JWT 密钥；不存在则生成 48 字节随机值并以 0600 写盘。

    为什么落盘而不是每次随机生成：随机生成会让重启后所有令牌失效，
    也会让已加密的 LLM Provider Key 无法解密。落盘到 ``data/``（已 gitignore）
    既保证不可预测，又保证重启后一致。

    多 worker 同时启动时，``O_EXCL`` 保证只有一个进程能创建文件；输家读取
    赢家写好的值，不会出现两个进程各用一份密钥。已有文件权限不是 0600 时
    会被纠正。
    """
    _SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)

    def _existing() -> str:
        try:
            value = _SECRET_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        try:
            os.chmod(_SECRET_FILE, 0o600)
        except OSError:  # pragma: no cover - 某些文件系统不支持
            pass
        return value if len(value) >= 32 else ""

    value = _existing()
    if value:
        return value

    for _ in range(3):
        candidate = secrets.token_urlsafe(48)
        try:
            fd = os.open(
                _SECRET_FILE,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            value = _existing()
            if value:
                return value
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(candidate + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return candidate
    raise RuntimeError(f"无法创建 JWT 密钥文件：{_SECRET_FILE}")


class Settings(BaseSettings):
    """全局配置。相对路径一律相对于 ``server/`` 解析。"""

    model_config = SettingsConfigDict(
        env_prefix="MECHMIND_",
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------- 基础 ----------
    app_name: str = "机理智枢"
    db_path: str = "data/mechmind.db"
    upload_dir: str = "data/uploads"
    # 注意：这里**故意不给默认值**。早期版本写死了
    # "dev-only-change-me-0123456789abcdef"，一旦部署时漏配 .env，
    # 任何人都能凭源码里的这个常量伪造管理员令牌。
    # 现在留空会在启动时自动生成随机密钥并落盘到 data/.jwt_secret（0600），
    # 显式配置时必须是高强度随机串（见 _validate_secret）。
    jwt_secret: str = ""
    access_token_minutes: int = 720
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"
    log_level: str = "INFO"

    # ---------- 种子管理员 ----------
    admin_email: str = "admin@mechmind.edu.cn"
    # 同样不给默认口令。留空时首次初始化会生成一次性随机密码并打印到控制台，
    # 避免"admin12345"这种公开可猜的默认值直接进生产。
    admin_password: str = ""

    # 登录失败限速：同一账号在窗口内的最大失败次数；IP 阈值更高，
    # 避免校园/公司 NAT 下一个人输错密码锁住整片网络。
    login_max_failures: int = 5
    login_ip_max_failures: int = 30
    login_lock_seconds: int = 300

    # 是否允许 LLM base_url 指向私网/回环地址（本机跑 Ollama 时需要开启）
    llm_allow_private_hosts: bool = False

    # ---------- LLM 兜底 ----------
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model_fast: str = ""
    llm_model_standard: str = ""
    llm_model_pro: str = ""
    # 推理模型的思考强度（如 deepseek-v4.1-flash 的 reasoning_effort）。
    # 留空表示不发送该参数；只有上游模型明确支持时才设置，否则可能 400。
    llm_reasoning_effort: str = ""
    # 是否让 httpx 读取系统代理环境变量（HTTP_PROXY/ALL_PROXY 等）。
    # 默认 False：出站 LLM 请求直连；企业代理环境可设为 True 并安装 httpx[socks]。
    llm_trust_env_proxy: bool = False

    # ---------- 本地 Granite 向量编码 ----------
    # 模型目录（相对 server/ 解析；默认指向项目根 models/ 下的 granite 模型）。
    embedding_model_dir: str = "../models/granite-embedding-97m-multilingual-r2"
    # ONNX 推理线程数。服务进程默认 1（单条查询编码约 20ms，多线程无收益且自旋烧 CPU）；
    # 批量建索引是独立进程（scripts/ops/cli.py index-build），用 --threads 单独调高。
    embedding_threads: int = 1
    # 编码批大小。**保持 1**：这份 quint8 ONNX 是逐张量动态量化，同批文本会互相影响
    # CLS 向量（详见 services/knowledge/embedding.py）。三粒度索引与查询共用同一配置。
    embedding_batch_size: int = 1

    # ---------- 多粒度语义检索 ----------
    retrieval_kp_top_k: int = 5
    retrieval_unit_top_k: int = 20
    retrieval_segment_top_k: int = 30
    retrieval_fused_pool: int = 30
    retrieval_final_top_k: int = 5
    # 加权 RRF（按通道排名融合，不直接相加不同分布的原始余弦）
    retrieval_rrf_k: int = 60
    retrieval_kp_weight: float = 0.25
    retrieval_unit_weight: float = 0.60
    retrieval_segment_weight: float = 1.00
    # 同一父内容多个片段：最佳片段计主分，额外片段只给极小的封顶加分，避免重复片段刷排名
    retrieval_multi_segment_bonus: float = 0.03
    retrieval_multi_segment_cap: float = 0.09
    retrieval_max_segments_per_parent: int = 3

    # ---------- 本地 Cross-Encoder 精排 ----------
    reranker_enabled: bool = True
    reranker_model_dir: str = "../models/reranker-mmarco-mMiniLMv2-L12-H384"
    reranker_model_file: str = "model_quint8_avx2.onnx"
    reranker_tokenizer_file: str = "tokenizer.json"
    reranker_max_length: int = 512
    reranker_batch_size: int = 4
    reranker_top_n: int = 20
    reranker_threads: int = 1
    # 模型推理并发上限（内存有限：同一时刻只做一批）
    reranker_concurrency: int = 1
    reranker_timeout_seconds: float = 30.0

    # ---------- Evidence Engine（语义证据评估可按需调用 LLM） ----------
    evidence_llm_enabled: bool = True
    evidence_llm_timeout_seconds: float = 12.0
    # 资源生成默认走确定性证据整理（不额外调用 LLM 判证据），仍标记 UNCERTAIN/不声称 SUFFICIENT
    resource_evidence_llm_enabled: bool = False
    # 无 LLM 审核时，学习助手/资源生成是否把检索结果作为有限资料使用的语义相关地板。
    # 只控制"是否注入资料"，不把 Evidence 状态改成 SUFFICIENT。
    # 精排可用时用 rerank logit 门槛；精排关闭时退回最佳通道余弦门槛。
    evidence_usable_min_score: float = 0.55
    evidence_usable_min_rerank_logit: float = 0.0

    @model_validator(mode="after")
    def _resolve_secrets(self) -> "Settings":
        """处理 JWT 密钥：拒绝弱值；未配置时自动生成并落盘。

        显式配置了占位/弱密钥时**直接拒绝启动**，而不是悄悄替换——
        否则运维以为自己配好了，实际仍在用可猜的常量。
        """
        secret = (self.jwt_secret or "").strip()
        if secret and (secret in _WEAK_SECRETS or len(secret) < 32):
            raise ValueError(
                "MECHMIND_JWT_SECRET 过弱（长度需 ≥ 32 且不能是示例值）。"
                "请改成随机长串，或留空让系统自动生成。"
            )
        if not secret:
            secret = _read_or_create_secret()
            logging.getLogger(__name__).info(
                "未配置 MECHMIND_JWT_SECRET，已使用 %s 中的随机密钥", _SECRET_FILE
            )
        # 浏览器规范禁止 ``Access-Control-Allow-Origin: *`` 与 credentials 同时使用；
        # 配置成通配符时直接拒绝启动，而不是让前端在运行时被浏览器拦下。
        if "*" in self.cors_origin_list:
            raise ValueError(
                "MECHMIND_CORS_ORIGINS 不能包含 '*'：前端使用 Bearer 凭据，"
                "必须显式列出来源域名"
            )
        self.jwt_secret = secret
        return self

    @property
    def db_file(self) -> Path:
        """SQLite 数据库的绝对路径（自动创建父目录）。"""
        path = Path(self.db_path)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def database_url(self) -> str:
        """SQLAlchemy 连接串（SQLite）。"""
        return f"sqlite:///{self.db_file}"

    @property
    def embedding_path(self) -> Path:
        """本地向量模型目录的绝对路径（不创建目录：缺失时要能判出来）。"""
        path = Path(self.embedding_model_dir)
        if not path.is_absolute():
            path = BASE_DIR / path
        return path.resolve()

    @property
    def upload_path(self) -> Path:
        """上传目录的绝对路径（自动创建）。"""
        path = Path(self.upload_dir)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def cors_origin_list(self) -> list[str]:
        """把逗号分隔的 CORS 配置拆成列表。"""
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    """进程内单例，避免重复解析 .env。"""
    return Settings()


settings = get_settings()

__all__ = ["BASE_DIR", "Settings", "get_settings", "settings"]
