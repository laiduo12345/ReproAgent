-- Timestamps are UTC Unix milliseconds. Version snapshot JSON uses the domain models.
CREATE TABLE tasks (
    task_id TEXT NOT NULL PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'CREATED' CHECK (
        status IN ('CREATED', 'WAITING_USER', 'RESEARCHING', 'EXECUTING', 'PAUSED',
                   'CANCELLING', 'CANCELLED', 'COMPLETED', 'FAILED')
    ),
    waiting_reason TEXT CHECK (
        waiting_reason IN ('confirm_goal', 'confirm_package', 'budget_exhausted',
                           'plan_change', 'recovery_uncertain')
    ),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    goal_id TEXT,
    goal_version INTEGER,
    package_id TEXT,
    package_version INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    CHECK ((status = 'WAITING_USER') = (waiting_reason IS NOT NULL)),
    CHECK ((goal_id IS NULL) = (goal_version IS NULL)),
    CHECK ((package_id IS NULL) = (package_version IS NULL)),
    FOREIGN KEY (task_id, goal_id, goal_version)
        REFERENCES goal_versions (task_id, goal_id, version),
    FOREIGN KEY (task_id, package_id, package_version)
        REFERENCES package_versions (task_id, package_id, version)
) STRICT;

CREATE TABLE messages (
    seq INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    attachments_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(attachments_json) AND json_type(attachments_json) = 'array'),
    created_at INTEGER NOT NULL
) STRICT;

CREATE INDEX messages_task_seq ON messages (task_id, seq);

CREATE TABLE goal_versions (
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    goal_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (task_id, goal_id, version),
    UNIQUE (task_id, goal_id, version, content_hash)
) STRICT;

CREATE TABLE package_versions (
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    package_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    goal_id TEXT NOT NULL,
    goal_version INTEGER NOT NULL,
    goal_content_hash TEXT NOT NULL,
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (task_id, package_id, version),
    UNIQUE (task_id, package_id, version, content_hash),
    FOREIGN KEY (task_id, goal_id, goal_version, goal_content_hash)
        REFERENCES goal_versions (task_id, goal_id, version, content_hash)
) STRICT;

CREATE TABLE confirmations (
    confirmation_id TEXT NOT NULL PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    target_kind TEXT NOT NULL,
    goal_id TEXT,
    package_id TEXT,
    target_version INTEGER NOT NULL,
    target_content_hash TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('button', 'conversation')),
    confirmed_at INTEGER NOT NULL,
    CHECK (
        (target_kind = 'goal' AND goal_id IS NOT NULL AND package_id IS NULL)
        OR (target_kind = 'package' AND package_id IS NOT NULL AND goal_id IS NULL)
    ),
    FOREIGN KEY (task_id, goal_id, target_version, target_content_hash)
        REFERENCES goal_versions (task_id, goal_id, version, content_hash),
    FOREIGN KEY (task_id, package_id, target_version, target_content_hash)
        REFERENCES package_versions (task_id, package_id, version, content_hash)
) STRICT;

CREATE INDEX confirmations_task_time ON confirmations (task_id, confirmed_at);

CREATE TABLE runs (
    run_id TEXT NOT NULL PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED' CHECK (
        status IN ('QUEUED', 'PROVISIONING', 'RUNNING', 'FINISHED', 'FAILED', 'CANCELLED')
    ),
    package_id TEXT,
    package_version INTEGER,
    verification_verdict TEXT CHECK (
        verification_verdict IN ('VERIFIED_CONDITIONAL', 'REPRODUCED_UNRESOLVED',
                                 'NOT_REPRODUCED', 'INCONCLUSIVE', 'ENVIRONMENT_UNSUPPORTED')
    ),
    result_json TEXT CHECK (result_json IS NULL OR json_valid(result_json)),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (task_id, run_id),
    CHECK ((package_id IS NULL) = (package_version IS NULL)),
    FOREIGN KEY (task_id, package_id, package_version)
        REFERENCES package_versions (task_id, package_id, version)
) STRICT;

CREATE INDEX runs_task_time ON runs (task_id, created_at);

CREATE TABLE jobs (
    job_id TEXT NOT NULL PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    run_id TEXT,
    operation_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    status TEXT NOT NULL DEFAULT 'QUEUED' CHECK (
        status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')
    ),
    worker_id TEXT,
    lease_expires_at INTEGER,
    cancel_requested_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE (task_id, job_id),
    UNIQUE (task_id, operation_id),
    CHECK ((worker_id IS NULL) = (lease_expires_at IS NULL)),
    CHECK ((status = 'RUNNING') = (worker_id IS NOT NULL)),
    FOREIGN KEY (task_id, run_id) REFERENCES runs (task_id, run_id)
) STRICT;

CREATE INDEX jobs_claim_order ON jobs (status, created_at, job_id);
CREATE INDEX jobs_lease_expiry ON jobs (status, lease_expires_at)
    WHERE lease_expires_at IS NOT NULL;

CREATE TABLE sandboxes (
    sandbox_id TEXT NOT NULL PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    run_id TEXT,
    job_id TEXT,
    provider_ref TEXT,
    status TEXT NOT NULL DEFAULT 'CREATING' CHECK (
        status IN ('CREATING', 'READY', 'ACTIVE', 'STOPPED', 'EXPIRED', 'DESTROYED')
    ),
    quota TEXT NOT NULL CHECK (json_valid(quota) AND json_type(quota) = 'object'),
    ttl_expires_at INTEGER NOT NULL,
    retention_policy TEXT NOT NULL DEFAULT 'destroy_on_stop' CHECK (
        retention_policy IN ('destroy_on_stop', 'retain_until_ttl')
    ),
    requested_action TEXT CHECK (requested_action IN ('stop', 'release')),
    action_requested_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    CHECK ((requested_action IS NULL) = (action_requested_at IS NULL)),
    FOREIGN KEY (task_id, run_id) REFERENCES runs (task_id, run_id),
    FOREIGN KEY (task_id, job_id) REFERENCES jobs (task_id, job_id)
) STRICT;

CREATE INDEX sandboxes_task_status ON sandboxes (task_id, status);
CREATE INDEX sandboxes_job ON sandboxes (task_id, job_id);
CREATE INDEX sandboxes_ttl_expiry ON sandboxes (status, ttl_expires_at);

CREATE TABLE events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    run_id TEXT,
    type TEXT NOT NULL,
    timestamp INTEGER NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    FOREIGN KEY (task_id, run_id) REFERENCES runs (task_id, run_id)
) STRICT;

CREATE INDEX events_task_seq ON events (task_id, seq);

CREATE TABLE artifacts (
    artifact_id TEXT NOT NULL PRIMARY KEY,
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    media_type TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    created_at INTEGER NOT NULL
) STRICT;

CREATE TABLE budget_ledger (
    reservation_id TEXT NOT NULL PRIMARY KEY,
    task_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    estimate_json TEXT NOT NULL CHECK (json_valid(estimate_json)),
    usage_json TEXT CHECK (usage_json IS NULL OR json_valid(usage_json)),
    estimate_basis TEXT,
    reserved_at INTEGER NOT NULL,
    settled_at INTEGER,
    UNIQUE (task_id, run_id, operation_id),
    CHECK ((usage_json IS NULL) = (settled_at IS NULL)),
    FOREIGN KEY (task_id, run_id) REFERENCES runs (task_id, run_id)
) STRICT;

CREATE TABLE settings (
    key TEXT NOT NULL PRIMARY KEY,
    value_json TEXT NOT NULL CHECK (json_valid(value_json)),
    updated_at INTEGER NOT NULL
) STRICT;
