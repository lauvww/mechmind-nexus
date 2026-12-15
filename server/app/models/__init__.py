"""机理智枢数据模型包。

集中导入全部模型，保证 ``SQLModel.metadata.create_all()`` 能看到所有表。
新增模型文件后必须在这里 import 一次，否则 ``init_db`` 不会建表。
"""

from app.models.academic_term import TERM_STATUSES, AcademicTerm
from app.models.asset_category import AssetCategory
from app.models.cohort import (
    COHORT_MEMBER_STATUSES,
    COHORT_STATUSES,
    CohortMember,
    StudentCohort,
)
from app.models.content import MediaFile
from app.models.course import Course, CourseStatus, KnowledgePoint, PointStatus, new_uuid
from app.models.experiment import (
    ATTEMPT_STATUSES,
    EXPERIMENT_STATUSES,
    EXPERIMENT_TYPES,
    Experiment,
    ExperimentAttempt,
    ExperimentKnowledgePoint,
)
from app.models.course_offering import (
    ENROLLMENT_SOURCES,
    OFFERING_MEMBER_STATUSES,
    OFFERING_STATUSES,
    TEACHING_ROLES,
    CourseOffering,
    CourseOfferingCohort,
    CourseOfferingMember,
    CourseOfferingTeacher,
)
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
from app.models.teaching_task import (
    GRADING_STATUSES,
    PARTICIPATION_STATUSES,
    TASK_STATUSES,
    TASK_TYPES,
    TeachingTask,
    TeachingTaskParticipation,
    TeachingTaskQuestion,
    TeachingTaskSubmission,
)
from app.models.teaching_resources import (
    TEACHING_DISPLAY_ROLES,
    KnowledgePointAsset3D,
)
from app.models.user import User, UserRole, utcnow
from app.models.vector import (
    ChunkVector,
    EmbeddingMeta,
    KnowledgePointVector,
    SemanticSegment,
)
from app.models.wrong_question import WRONG_REVIEW_STATUSES, WrongQuestion

__all__ = [
    # 用户 / 课程 / 内容
    "User",
    "UserRole",
    "Course",
    "CourseStatus",
    "KnowledgePoint",
    "PointStatus",
    "new_uuid",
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
    "KnowledgePointVector",
    "SemanticSegment",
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
    # 教学组织：学期 / 行政班 / 教学班
    "AcademicTerm",
    "TERM_STATUSES",
    "StudentCohort",
    "CohortMember",
    "COHORT_STATUSES",
    "COHORT_MEMBER_STATUSES",
    "CourseOffering",
    "CourseOfferingCohort",
    "CourseOfferingTeacher",
    "CourseOfferingMember",
    "OFFERING_STATUSES",
    "TEACHING_ROLES",
    "ENROLLMENT_SOURCES",
    "OFFERING_MEMBER_STATUSES",
    # 虚拟实验中心
    "Experiment",
    "ExperimentKnowledgePoint",
    "ExperimentAttempt",
    "EXPERIMENT_TYPES",
    "EXPERIMENT_STATUSES",
    "ATTEMPT_STATUSES",
    # 知识点 ↔ 三维教学资源（多对多）
    "KnowledgePointAsset3D",
    "TEACHING_DISPLAY_ROLES",
    # 教学任务
    "TeachingTask",
    "TeachingTaskQuestion",
    "TeachingTaskParticipation",
    "TeachingTaskSubmission",
    "TASK_TYPES",
    "TASK_STATUSES",
    "PARTICIPATION_STATUSES",
    "GRADING_STATUSES",
    # 错题本
    "WrongQuestion",
    "WRONG_REVIEW_STATUSES",
]
