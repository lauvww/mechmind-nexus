"""数据库引擎、会话依赖与建表/种子逻辑。

SQLite 特性处理：
- ``check_same_thread=False``：FastAPI 的线程池会跨线程使用连接；
- 开启 ``PRAGMA foreign_keys=ON``：SQLite 默认不强制外键，必须显式打开，
  否则 ``ondelete=CASCADE`` 形同虚设；
- ``PRAGMA journal_mode=WAL``：读写并发更好，单机部署足够。
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Generator

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.models import User, UserRole  # noqa: F401  (导入即注册全部模型)

logger = logging.getLogger(__name__)

engine = create_engine(
    settings.database_url,
    echo=False,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection, connection_record) -> None:  # noqa: ANN001
    """每条新连接都打开外键并启用 WAL。"""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def get_session() -> Generator[Session, None, None]:
    """FastAPI 依赖：每个请求一个会话，请求结束自动关闭。"""
    with Session(engine) as session:
        yield session


def hash_password(plain: str) -> str:
    """密码哈希（延迟导入，避免 db 模块在测试里被 passlib 环境问题拖累）。"""
    from app.core.security import hash_password as _hash

    return _hash(plain)


def _apply_light_migrations() -> None:
    """SQLite 轻量迁移：给已有库补新增列。

    SQLModel 的 ``create_all`` 只建表、不会给已存在的表加列。项目没有引入
    Alembic（保持零额外依赖），因此这里只处理"新增可空列"这一种安全场景。
    字段默认值必须由 SQL 提供，否则已有行会违反 NOT NULL。
    """
    migrations = [
        ("mm_user", "token_version", "INTEGER NOT NULL DEFAULT 0"),
        ("mm_learning_path_step", "reason", "VARCHAR(500) NOT NULL DEFAULT ''"),
        ("mm_asset3d", "category_id", "INTEGER"),
        ("mm_asset3d", "owner_id", "INTEGER"),
        ("mm_learning_profile", "revision", "INTEGER NOT NULL DEFAULT 0"),
        ("mm_learning_profile", "last_evidence_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("mm_course", "category", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("mm_course", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
        ("mm_knowledge_point", "chapter_no", "INTEGER NOT NULL DEFAULT 0"),
        ("mm_knowledge_point", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
        ("mm_knowledge_point", "status", "VARCHAR(16) NOT NULL DEFAULT 'published'"),
        ("mm_knowledge_chunk", "content_hash", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("mm_knowledge_chunk", "content_type", "VARCHAR(16) NOT NULL DEFAULT 'text'"),
        ("mm_knowledge_chunk", "quality_status", "VARCHAR(16) NOT NULL DEFAULT 'approved'"),
        ("mm_knowledge_chunk", "status", "VARCHAR(16) NOT NULL DEFAULT 'published'"),
        ("mm_knowledge_chunk", "token_count", "INTEGER NOT NULL DEFAULT 0"),
        ("mm_knowledge_chunk", "updated_at", "DATETIME NOT NULL DEFAULT '1970-01-01 00:00:00'"),
        ("mm_content_block", "kp_id", "INTEGER"),
    ]
    with engine.begin() as conn:
        for table, column, ddl in migrations:
            exists = conn.exec_driver_sql(
                f"PRAGMA table_info({table})"  # noqa: S608 - 表名/列名为常量
            ).fetchall()
            if not exists:
                continue
            names = {row[1] for row in exists}
            if column not in names:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")  # noqa: S608
                logger.info("已补充列 %s.%s", table, column)
        # 用户名是登录标识，唯一性不能只靠“先查后插”；旧库也要补索引。
        # 用 lower() 保证大小写不敏感；已有重复数据会在这里直接暴露，避免带病运行。
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_mm_user_username_lower "
            "ON mm_user(lower(username))"
        )


def init_db(seed_admin: bool = True) -> None:
    """建表（幂等）并创建种子管理员。

    首次启动时用户表为空 → 用 ``MECHMIND_ADMIN_EMAIL/PASSWORD`` 建管理员；
    之后启动不再触碰密码，避免覆盖运维改过的口令。

    若未配置 ``MECHMIND_ADMIN_PASSWORD``，则生成一次性随机密码并打印到控制台。
    早期版本默认 ``admin12345``，任何人都能直接登录，已移除。
    """
    SQLModel.metadata.create_all(engine)
    _apply_light_migrations()
    logger.info("SQLite 数据表已就绪：%s", settings.db_file)

    # 3D 资源目录：空表时按 assets3d/models 的结构播种（幂等）。
    # 目录是数据不是常量——用户会先建目录、之后再把模型放进去。
    from app.services.asset_catalog import seed_categories

    with Session(engine) as session:
        created = seed_categories(session)
    if created:
        logger.info("已创建 %d 个 3D 资源目录", created)

    if not seed_admin:
        return

    with Session(engine) as session:
        existing = session.exec(select(User).limit(1)).first()
        if existing is not None:
            logger.info("用户表非空，跳过种子管理员创建")
            return

        password = (settings.admin_password or "").strip()
        generated = False
        if not password:
            password = secrets.token_urlsafe(12)
            generated = True

        admin = User(
            email=settings.admin_email.strip().lower(),
            username="管理员",
            password_hash=hash_password(password),
            role=UserRole.ADMIN,
            is_active=True,
        )
        session.add(admin)
        session.commit()
        logger.info("已创建种子管理员：%s", admin.email)
        if generated:
            # 只在这里打印一次；之后无法再取回，需要重置请用 upsert_admin 或管理端。
            logger.warning(
                "未配置 MECHMIND_ADMIN_PASSWORD，已生成一次性密码：%s （请立即登录后修改）",
                password,
            )


def upsert_admin(email: str, password: str, username: str = "管理员") -> User:
    """创建或更新一个管理员账号（CLI/测试使用）。"""
    with Session(engine) as session:
        user = session.exec(select(User).where(User.email == email.strip().lower())).first()
        if user is None:
            user = User(
                email=email.strip().lower(),
                username=username,
                password_hash=hash_password(password),
                role=UserRole.ADMIN,
            )
            session.add(user)
        else:
            user.password_hash = hash_password(password)
            user.role = UserRole.ADMIN
            user.is_active = True
            session.add(user)
        session.commit()
        session.refresh(user)
        return user


__all__ = ["engine", "get_session", "init_db", "upsert_admin"]
