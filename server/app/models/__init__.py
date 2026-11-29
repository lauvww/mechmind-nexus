"""机理智枢数据模型包。

集中导入全部模型，保证 ``SQLModel.metadata.create_all()`` 能看到所有表。
新增模型文件后必须在这里 import 一次，否则 ``init_db`` 不会建表。
"""

from app.models.asset_category import AssetCategory
from app.models.content import BlockType, ContentBlock, MediaFile
from app.models.course import Course, CourseStatus, KnowledgePoint, PointStatus, new_uuid
from app.models.knowledge import (
    CHUNK_STATUSES,
    CONTENT_TYPES,
    INDEX_STATUSES,
    INDEX_TYPES,
    POINT_RELATION_TYPES,
    QUALITY_STATUSES,
    RELATION_TYPES,
    UNDIRECTED_POINT_RELATIONS,
    ChunkKnowledgePoint,
    KnowledgeChunk,
    KnowledgeIndex,
    KnowledgePointRelation,
    content_hash,
)
from app.models.profile import PROFILE_DIMENSIONS, LearningProfile
from app.models.progress import (
    KnowledgePointProgress,
    ProgressStatus,
)
from app.models.resources import (
    RESOURCE_TYPES,
    Asset3D,
    LearningPath,
    LearningPathStep,
    LearningResource,
    MasteryRecord,
    QuizAttempt,
    QuizItem,
)
from app.models.runs import AgentRun, LLMProvider, TokenUsage
from app.models.user import User, UserRole, utcnow
from app.models.vector import ChunkVector, EmbeddingMeta

__all__ = [
    # 用户 / 课程 / 内容
    "User",
    "UserRole",
    "Course",
    "CourseStatus",
    "KnowledgePoint",
    "PointStatus",
    "new_uuid",
    "ContentBlock",
    "BlockType",
    "MediaFile",
    # 知识库
    "KnowledgeChunk",
    "ChunkKnowledgePoint",
    "KnowledgePointRelation",
    "KnowledgeIndex",
    "CONTENT_TYPES",
    "QUALITY_STATUSES",
    "CHUNK_STATUSES",
    "RELATION_TYPES",
    "POINT_RELATION_TYPES",
    "UNDIRECTED_POINT_RELATIONS",
    "INDEX_TYPES",
    "INDEX_STATUSES",
    "content_hash",
    "ChunkVector",
    "EmbeddingMeta",
    # 画像
    "LearningProfile",
    "PROFILE_DIMENSIONS",
    # 章节学习进度
    "KnowledgePointProgress",
    "ProgressStatus",
    # 运行与 LLM
    "AgentRun",
    "TokenUsage",
    "LLMProvider",
    # 资源 / 路径 / 测评 / 3D
    "LearningResource",
    "LearningPath",
    "LearningPathStep",
    "QuizItem",
    "QuizAttempt",
    "MasteryRecord",
    "Asset3D",
    "AssetCategory",
    "RESOURCE_TYPES",
    "utcnow",
]
