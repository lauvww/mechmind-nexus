"""机理智枢后端测试夹具。

隔离策略：
- 在导入 ``app`` 之前把数据库指向临时文件，绝不触碰开发库 ``data/mechmind.db``；
- 每个测试函数用独立的临时目录（function 级 fixture），建表后跑真实 SQL；
- 认证用真实 JWT：通过 ``/api/auth/login`` 拿 token，
  而不是伪造依赖，这样权限相关的断言才有意义。

知识库结构（2026-11-27 重构后）：课程 → 章级知识点 → 规范知识内容
（多对多关联）。夹具里的 ``add_document`` 保留原名以减小测试改动面，
但它现在写入的是一条/多条规范知识内容，而不是"资料"。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# 必须在 import app 之前设置：app.db 在模块加载时就用 settings 建 engine
_TEST_DIR = Path(tempfile.mkdtemp(prefix="mechmind-test-"))
os.environ["MECHMIND_DB_PATH"] = str(_TEST_DIR / "test.db")
os.environ["MECHMIND_UPLOAD_DIR"] = str(_TEST_DIR / "uploads")
os.environ["MECHMIND_JWT_SECRET"] = "test-secret-key-for-pytest-only-32chars"
os.environ["MECHMIND_ADMIN_EMAIL"] = "admin@test.edu.cn"
os.environ["MECHMIND_ADMIN_PASSWORD"] = "admin12345"
# 测试环境不要读到开发机的 .env
# 测试里有大量 127.0.0.1 上的 mock LLM 服务，需要放行私网地址；
# 生产默认 False（见 app/services/llm/security.py）。
os.environ["MECHMIND_LLM_ALLOW_PRIVATE_HOSTS"] = "true"
os.environ["MECHMIND_LLM_BASE_URL"] = ""
os.environ["MECHMIND_LLM_API_KEY"] = ""
# 测试进程默认开启本地 Granite + 本地 Cross-Encoder；模型文件缺失时依赖模型的
# 用例会自行跳过。测试不依赖远程 LLM：gateway 无供应商时 Evidence 状态为 UNCERTAIN。

from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import Session, SQLModel, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Course,
    CourseStatus,
    KnowledgeChunk,
    KnowledgePoint,
    User,
    UserRole,
)
from app.services.knowledge import ingestion  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _cleanup_dir() -> Iterator[None]:
    """整个测试会话结束后删除临时目录。"""
    yield
    shutil.rmtree(_TEST_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _fresh_db() -> Iterator[None]:
    """每个测试前重建所有表并写入种子管理员。

    数据库是同一个临时文件，但表结构/数据逐测试重置——否则上一个用例写入的
    内容会被下一个用例检索到，造成假失败（已实测踩到）。
    """
    from app.services.knowledge import cache as knowledge_cache

    # 每个用例前重建全部表；向量索引表也在 SQLModel 元数据中，随 drop_all 清理。
    SQLModel.metadata.drop_all(engine)
    init_db()
    knowledge_cache.invalidate_retrieval()
    yield
    knowledge_cache.invalidate_retrieval()


@pytest.fixture(autouse=True)
def _clear_login_failures() -> Iterator[None]:
    """登录失败计数是进程级模块变量，不随数据库重置。

    跨测试累积会让后面的用例莫名其妙拿到 429/401（已实测偶发）。
    """
    from app.api import auth as auth_module

    auth_module._login_failures.clear()
    yield
    auth_module._login_failures.clear()


@pytest.fixture(autouse=True)
def _clear_index_cache() -> Iterator[None]:
    """每个测试前后清空范围可见集合、召回计划与向量矩阵缓存，避免跨测试串味。"""
    from app.services.knowledge import scope, vector_index
    from app.services.knowledge import retrieval, cache as knowledge_cache

    def _clear() -> None:
        scope.clear_scope_cache()
        vector_index.invalidate_cache()
        retrieval.clear_plan_cache()

    _clear()
    yield
    _clear()


@pytest.fixture
def client() -> Iterator[TestClient]:
    """FastAPI 测试客户端（真实 ASGI，不走网络）。"""
    with TestClient(app) as c:
        yield c


@pytest.fixture
def session() -> Iterator[Session]:
    """直接操作数据库的会话，用于构造夹具数据。"""
    with Session(engine) as s:
        yield s


def _login(client: TestClient, email: str, password: str) -> str:
    response = client.post("/api/auth/login", json={"identifier": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


@pytest.fixture
def admin_token(client: TestClient) -> str:
    """种子管理员令牌。"""
    return _login(client, settings.admin_email, settings.admin_password)


@pytest.fixture
def admin_headers(admin_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_token}"}


def make_user(session: Session, email: str, role: str, password: str = "pass12345") -> User:
    """创建用户（若已存在则复用）。"""
    from app.core.security import hash_password

    existing = session.exec(select(User).where(User.email == email)).first()
    if existing is not None:
        return existing
    user = User(
        email=email,
        username=email.split("@")[0],
        password_hash=hash_password(password),
        role=role,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


@pytest.fixture
def teacher(session: Session) -> User:
    """教师账号（用于课程编辑权限测试）。"""
    return make_user(session, "teacher@test.edu.cn", UserRole.TEACHER)


@pytest.fixture
def student(session: Session) -> User:
    """学生账号。"""
    return make_user(session, "student@test.edu.cn", UserRole.STUDENT)


@pytest.fixture
def teacher_headers(client: TestClient, teacher: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {_login(client, teacher.email, 'pass12345')}"}


@pytest.fixture
def student_headers(client: TestClient, student: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {_login(client, student.email, 'pass12345')}"}


@pytest.fixture
def course(session: Session, teacher: User) -> Course:
    """一门已发布、属于教师账号的课程。"""
    existing = session.exec(select(Course).where(Course.name == "测试课程")).first()
    if existing is not None:
        return existing
    course = Course(
        name="测试课程",
        category="机械基础与设计",
        description="用于自动化测试的课程",
        sort_order=10,
        status=CourseStatus.PUBLISHED,
        owner_id=teacher.id,
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    return course


@pytest.fixture
def other_course(session: Session, admin_headers: dict[str, str]) -> Course:
    """另一门课（属于管理员），用于跨课程/越权测试。"""
    existing = session.exec(select(Course).where(Course.name == "他人课程")).first()
    if existing is not None:
        return existing
    course = Course(
        name="他人课程",
        category="机械基础与设计",
        description="不属于教师",
        sort_order=20,
        status=CourseStatus.PUBLISHED,
        owner_id=1,
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    return course


def make_point(
    session: Session,
    course: Course,
    *,
    code: str = "1.1",
    title: str = "机械臂的组成",
    description: str = "基座、连杆、关节与末端执行器",
    chapter_no: int = 1,
    sort_order: int = 10,
) -> KnowledgePoint:
    """创建章级知识点（重复 code 时复用）。"""
    existing = session.exec(
        select(KnowledgePoint).where(
            KnowledgePoint.course_id == course.id, KnowledgePoint.code == code
        )
    ).first()
    if existing is not None:
        return existing
    point = KnowledgePoint(
        course_id=int(course.id),
        code=code,
        title=title,
        description=description,
        chapter_no=chapter_no,
        sort_order=sort_order,
    )
    session.add(point)
    session.commit()
    session.refresh(point)
    return point


@pytest.fixture
def point(session: Session, course: Course) -> KnowledgePoint:
    return make_point(session, course)


@pytest.fixture
def second_point(session: Session, course: Course) -> KnowledgePoint:
    return make_point(
        session,
        course,
        code="2.1",
        title="伺服电机驱动",
        description="关节由伺服电机与减速器驱动",
        chapter_no=2,
        sort_order=20,
    )


CORPUS_TEXT = (
    "机械臂由基座、连杆、关节和末端执行器四部分组成。"
    "基座固定在地面或移动平台上，提供支撑与整体回转自由度。"
    "连杆连接各关节，决定机械臂的工作空间大小。"
)

DRIVE_TEXT = (
    "关节通常由伺服电机驱动，配合减速器提升输出扭矩。"
    "编码器实时反馈关节角度，控制器据此完成闭环位置控制。"
)


def add_document(
    session: Session,
    course: Course,
    *,
    title: str,
    text: str,
    kp_id: int | None = None,
    license: str = "",
    content_type: str = "text",
) -> KnowledgeChunk:
    """写入一段规范知识内容并关联到知识点（保留旧函数名以减小测试改动面）。

    ``kp_id`` 缺省时挂到该课程的第一个知识点；课程还没有知识点时自动建一个，
    保证"写完就能检索到"。
    """
    from app.models import ChunkKnowledgePoint

    point_id = kp_id
    if point_id is None:
        point = session.exec(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_id == course.id)
            .order_by(KnowledgePoint.sort_order.asc())  # type: ignore[attr-defined]
        ).first()
        if point is None:
            point = make_point(session, course, code="01", title="测试知识点")
        point_id = int(point.id)

    pieces = ingestion.split_text(text) or [text]
    chunk: KnowledgeChunk | None = None
    for index, piece in enumerate(pieces, start=1):
        chunk, _created = ingestion.create_chunk(
            session,
            title=title if len(pieces) == 1 else f"{title} {index}",
            content=piece,
            kp_ids=[point_id],
            content_type=content_type,
            commit=False,
        )
        if len(pieces) > 1:
            session.commit()
            session.refresh(chunk)
    assert chunk is not None
    session.commit()
    session.refresh(chunk)
    # 测试夹具：写入后同步构建三粒度语义索引，使后续检索/证据测试使用真实向量。
    # 需要测试“未建索引/过期”时用 ingestion.create_chunk 或直接写表，不走此夹具。
    from app.services.knowledge import vector_index as _vector_index
    from app.services.knowledge.cache import invalidate_retrieval as _invalidate

    _vector_index.build_all_indexes(session)
    _invalidate([course.course_uuid], affects_global=True, vectors_changed=True)
    return chunk


def link_points(session: Session, source: KnowledgePoint, target: KnowledgePoint, relation_type: str = "related") -> None:
    """建立知识点关联（测试辅助）。"""
    from app.models import KnowledgePointRelation

    a, b = int(source.id), int(target.id)
    if relation_type in ("related", "extension"):
        a, b = min(a, b), max(a, b)
    existing = session.exec(
        select(KnowledgePointRelation).where(
            KnowledgePointRelation.source_kp_id == a,
            KnowledgePointRelation.target_kp_id == b,
            KnowledgePointRelation.relation_type == relation_type,
        )
    ).first()
    if existing is None:
        session.add(
            KnowledgePointRelation(
                source_kp_id=a, target_kp_id=b, relation_type=relation_type
            )
        )
        session.commit()


@pytest.fixture
def corpus(session: Session, course: Course, point: KnowledgePoint) -> dict:
    """两段真实知识文本（已入库）。"""
    chunk1 = add_document(session, course, title="机械臂结构讲义", text=CORPUS_TEXT, kp_id=point.id)
    chunk2 = add_document(session, course, title="关节驱动说明", text=DRIVE_TEXT, kp_id=point.id)
    return {"course": course, "point": point, "documents": [chunk1, chunk2]}


def chunk_of(session: Session, chunk_id: int) -> KnowledgeChunk | None:
    """按 id 取知识内容（测试辅助）。"""
    return session.get(KnowledgeChunk, chunk_id)


def point_links(session: Session, chunk_id: int) -> set[int]:
    """一条内容关联的全部知识点 id。"""
    from app.models import ChunkKnowledgePoint

    return {
        int(row.kp_id)
        for row in session.exec(
            select(ChunkKnowledgePoint).where(ChunkKnowledgePoint.chunk_id == chunk_id)
        ).all()
    }
