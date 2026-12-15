-- MechMind Nexus Rust backend schema (fresh database only).

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('student', 'teacher', 'admin')),
    is_active INTEGER NOT NULL DEFAULT 1,
    token_version INTEGER NOT NULL DEFAULT 0,
    avatar TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY,
    course_uuid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'archived')),
    owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_courses_status ON courses(status);

CREATE TABLE IF NOT EXISTS knowledge_points (
    id INTEGER PRIMARY KEY,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    title TEXT NOT NULL,
    chapter_no INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    group_label TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('draft', 'published', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (course_id, code)
);
CREATE INDEX IF NOT EXISTS idx_points_course_sort ON knowledge_points(course_id, sort_order, id);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL DEFAULT 'text',
    quality_status TEXT NOT NULL DEFAULT 'approved',
    status TEXT NOT NULL DEFAULT 'published',
    token_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_status ON knowledge_chunks(status, quality_status);

CREATE TABLE IF NOT EXISTS chunk_knowledge_points (
    id INTEGER PRIMARY KEY,
    chunk_id INTEGER NOT NULL REFERENCES knowledge_chunks(id) ON DELETE CASCADE,
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL DEFAULT 'core' CHECK (relation_type IN ('core', 'supplementary', 'reference')),
    review_status TEXT NOT NULL DEFAULT 'approved',
    order_index INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (chunk_id, kp_id)
);
CREATE INDEX IF NOT EXISTS idx_ckp_kp ON chunk_knowledge_points(kp_id, relation_type, order_index);

CREATE TABLE IF NOT EXISTS knowledge_point_relations (
    id INTEGER PRIMARY KEY,
    source_kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    target_kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('prerequisite', 'related', 'extension')),
    weight REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    UNIQUE (source_kp_id, target_kp_id, relation_type),
    CHECK (source_kp_id <> target_kp_id)
);
CREATE INDEX IF NOT EXISTS idx_kpr_source ON knowledge_point_relations(source_kp_id, relation_type);

-- Vector indexes (derived data; rebuilt from canonical chunks).
CREATE TABLE IF NOT EXISTS chunk_vectors (
    chunk_id INTEGER PRIMARY KEY REFERENCES knowledge_chunks(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    model_version TEXT NOT NULL,
    encoding_version TEXT NOT NULL,
    content_version TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS semantic_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chunk_id INTEGER NOT NULL REFERENCES knowledge_chunks(id) ON DELETE CASCADE,
    segment_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    original_content TEXT NOT NULL,
    heading_path TEXT NOT NULL DEFAULT '',
    context_json TEXT NOT NULL DEFAULT '{}',
    content_hash TEXT NOT NULL,
    char_count INTEGER NOT NULL DEFAULT 0,
    token_count INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL,
    model_version TEXT NOT NULL,
    encoding_version TEXT NOT NULL,
    content_version TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    updated_at TEXT NOT NULL,
    UNIQUE (chunk_id, segment_index)
);
CREATE INDEX IF NOT EXISTS idx_segments_chunk ON semantic_segments(chunk_id);

CREATE TABLE IF NOT EXISTS knowledge_point_vectors (
    kp_id INTEGER PRIMARY KEY REFERENCES knowledge_points(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    model_version TEXT NOT NULL,
    encoding_version TEXT NOT NULL,
    content_version TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vector BLOB NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS index_state (
    granularity TEXT PRIMARY KEY,
    index_version TEXT NOT NULL,
    content_signature TEXT NOT NULL,
    status TEXT NOT NULL,
    total_count INTEGER NOT NULL DEFAULT 0,
    built_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

-- Files and references.
CREATE TABLE IF NOT EXISTS media_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_uuid TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    stored_name TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL DEFAULT '',
    uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);

-- Three-dimensional assets.
CREATE TABLE IF NOT EXISTS asset_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    parent_id INTEGER REFERENCES asset_categories(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE (parent_id, name)
);

CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    course_id INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    category_id INTEGER REFERENCES asset_categories(id) ON DELETE SET NULL,
    glb_path TEXT NOT NULL DEFAULT '',
    manifest_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'archived')),
    owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assets_course ON assets(course_id);

CREATE TABLE IF NOT EXISTS asset_teaching_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    display_role TEXT NOT NULL DEFAULT 'supplementary' CHECK (display_role IN ('primary', 'supplementary', 'reference')),
    display_order INTEGER NOT NULL DEFAULT 0,
    focus_nodes_json TEXT NOT NULL DEFAULT '[]',
    node_notes_json TEXT NOT NULL DEFAULT '{}',
    learning_note TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (kp_id, asset_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_link_primary ON asset_teaching_links(kp_id) WHERE display_role = 'primary';

-- Virtual experiments.
CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    experiment_type TEXT NOT NULL CHECK (experiment_type IN ('kinematics', 'transmission')),
    difficulty TEXT NOT NULL DEFAULT 'basic',
    config_version INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'offline')),
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS experiment_knowledge_points (
    experiment_id INTEGER NOT NULL REFERENCES experiments(id) ON DELETE CASCADE,
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    display_order INTEGER NOT NULL DEFAULT 0,
    learning_note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (experiment_id, kp_id)
);

CREATE TABLE IF NOT EXISTS experiment_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id) ON DELETE RESTRICT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    teaching_task_id INTEGER,
    experiment_version INTEGER NOT NULL,
    config_snapshot_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'submitted')),
    score REAL,
    score_detail_json TEXT,
    parameter_values_json TEXT NOT NULL DEFAULT '{}',
    prediction_answers_json TEXT NOT NULL DEFAULT '{}',
    observation_data_json TEXT NOT NULL DEFAULT '{"entries":[]}',
    analysis_answers_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    submitted_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attempts_user ON experiment_attempts(user_id, experiment_id);

CREATE TABLE IF NOT EXISTS kp_experiment_links (
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id) ON DELETE CASCADE,
    display_order INTEGER NOT NULL DEFAULT 0,
    learning_note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (kp_id, experiment_id)
);

-- Learning: progress, mastery, profile, paths, assessment, wrong questions.
CREATE TABLE IF NOT EXISTS chapter_progress (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'completed')),
    last_accessed_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (user_id, kp_id)
);

CREATE TABLE IF NOT EXISTS mastery_records (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    mastery REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_score REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, kp_id)
);

CREATE TABLE IF NOT EXISTS learning_profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    dimensions_json TEXT NOT NULL DEFAULT '{}',
    confidence_json TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learning_paths (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    goal TEXT NOT NULL DEFAULT '',
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'archived')),
    degraded INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learning_path_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path_id INTEGER NOT NULL REFERENCES learning_paths(id) ON DELETE CASCADE,
    order_index INTEGER NOT NULL,
    kp_id INTEGER NOT NULL REFERENCES knowledge_points(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('learn', 'practice', 'review', 'assess')),
    est_minutes INTEGER NOT NULL DEFAULT 20,
    resource_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed')),
    completed_at TEXT,
    reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS quiz_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    kp_id INTEGER REFERENCES knowledge_points(id) ON DELETE SET NULL,
    resource_id INTEGER,
    question_type TEXT NOT NULL CHECK (question_type IN ('single_choice', 'multi_choice', 'true_false', 'short_answer')),
    stem TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    answer TEXT NOT NULL,
    explanation TEXT NOT NULL DEFAULT '',
    difficulty TEXT NOT NULL DEFAULT 'basic',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quiz_items_course ON quiz_items(course_id, kp_id);

CREATE TABLE IF NOT EXISTS assessment_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    kp_id INTEGER REFERENCES knowledge_points(id) ON DELETE SET NULL,
    resource_id INTEGER,
    score REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    detail_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'practice',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wrong_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    quiz_item_id INTEGER NOT NULL REFERENCES quiz_items(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'reviewing', 'mastered')),
    error_count INTEGER NOT NULL DEFAULT 1,
    correct_streak INTEGER NOT NULL DEFAULT 0,
    last_wrong_at TEXT NOT NULL,
    last_practiced_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, quiz_item_id)
);

CREATE TABLE IF NOT EXISTS wrong_question_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wrong_id INTEGER NOT NULL REFERENCES wrong_questions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    answer TEXT NOT NULL,
    correct INTEGER NOT NULL,
    score REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- Learning resources.
CREATE TABLE IF NOT EXISTS resources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    kp_id INTEGER REFERENCES knowledge_points(id) ON DELETE SET NULL,
    owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    resource_type TEXT NOT NULL CHECK (resource_type IN ('doc', 'mindmap', 'quiz', 'reading', 'animation')),
    title TEXT NOT NULL,
    content_json TEXT NOT NULL DEFAULT '{}',
    citations_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'rejected')),
    degraded INTEGER NOT NULL DEFAULT 0,
    validation_error TEXT,
    reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    review_note TEXT,
    reviewed_at TEXT,
    agent_run_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resources_course ON resources(course_id, resource_type, status);

-- Teaching organization and tasks.
CREATE TABLE IF NOT EXISTS academic_terms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cohorts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    cohort_code TEXT NOT NULL UNIQUE,
    major TEXT NOT NULL DEFAULT '',
    grade TEXT NOT NULL DEFAULT '',
    enrollment_year INTEGER,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cohort_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cohort_id INTEGER NOT NULL REFERENCES cohorts(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'graduated', 'removed')),
    joined_at TEXT NOT NULL,
    left_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_cohort_active_member ON cohort_members(student_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS offerings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    term_id INTEGER NOT NULL REFERENCES academic_terms(id) ON DELETE RESTRICT,
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    enrollment_code TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS offering_teachers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE CASCADE,
    teacher_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    teaching_role TEXT NOT NULL CHECK (teaching_role IN ('lead', 'instructor', 'assistant')),
    is_active INTEGER NOT NULL DEFAULT 1,
    assigned_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_offering_teachers ON offering_teachers(offering_id, teacher_id, is_active);

CREATE TABLE IF NOT EXISTS offering_cohorts (
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE CASCADE,
    cohort_id INTEGER NOT NULL REFERENCES cohorts(id) ON DELETE CASCADE,
    PRIMARY KEY (offering_id, cohort_id)
);
CREATE TABLE IF NOT EXISTS offering_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed')),
    joined_at TEXT NOT NULL,
    left_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_offering_members ON offering_members(offering_id, student_id, status);

CREATE TABLE IF NOT EXISTS teaching_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offering_id INTEGER NOT NULL REFERENCES offerings(id) ON DELETE CASCADE,
    task_type TEXT NOT NULL CHECK (task_type IN ('chapter', 'quiz', 'assignment', 'experiment')),
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    chapter_kp_id INTEGER REFERENCES knowledge_points(id) ON DELETE SET NULL,
    quiz_resource_id INTEGER REFERENCES resources(id) ON DELETE SET NULL,
    assignment_instructions TEXT NOT NULL DEFAULT '',
    max_attempts INTEGER NOT NULL DEFAULT 1,
    start_at TEXT,
    due_at TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'closed', 'archived')),
    experiment_id INTEGER REFERENCES experiments(id) ON DELETE SET NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_quiz_items (
    task_id INTEGER NOT NULL REFERENCES teaching_tasks(id) ON DELETE CASCADE,
    quiz_item_id INTEGER NOT NULL REFERENCES quiz_items(id) ON DELETE CASCADE,
    order_index INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (task_id, quiz_item_id)
);

CREATE TABLE IF NOT EXISTS task_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES teaching_tasks(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress', 'submitted', 'graded')),
    attempt_no INTEGER NOT NULL DEFAULT 1,
    content_text TEXT NOT NULL DEFAULT '',
    answer_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    submitted_at TEXT,
    score REAL,
    max_score REAL,
    teacher_score REAL,
    teacher_feedback TEXT NOT NULL DEFAULT '',
    graded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    graded_at TEXT,
    ai_suggest_json TEXT,
    experiment_attempt_id INTEGER REFERENCES experiment_attempts(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_submissions_task ON task_submissions(task_id, student_id);

CREATE TABLE IF NOT EXISTS submission_attachments (
    submission_id INTEGER NOT NULL REFERENCES task_submissions(id) ON DELETE CASCADE,
    media_id INTEGER NOT NULL REFERENCES media_files(id) ON DELETE RESTRICT,
    PRIMARY KEY (submission_id, media_id)
);
CREATE INDEX IF NOT EXISTS idx_submission_attachments_media ON submission_attachments(media_id);

-- LLM providers (non-secret configuration only; API key comes from restricted env var).
CREATE TABLE IF NOT EXISTS llm_providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    key_env TEXT NOT NULL,
    model_standard TEXT NOT NULL,
    model_pro TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    input_price_per_million REAL NOT NULL DEFAULT 0,
    output_price_per_million REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_llm_default ON llm_providers(is_default) WHERE is_default = 1;

-- Runs, token usage, assistant history.
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    run_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    question TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    citations_json TEXT NOT NULL DEFAULT '[]',
    error TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider_id INTEGER,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS token_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    agent_run_id INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
    provider_id INTEGER,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
