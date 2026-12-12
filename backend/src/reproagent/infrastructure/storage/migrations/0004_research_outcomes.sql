-- Timestamps are UTC Unix milliseconds. Version snapshot JSON uses the domain models.
CREATE TABLE tasks_next (
    task_id TEXT NOT NULL PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'CREATED' CHECK (
        status IN ('CREATED', 'WAITING_USER', 'RESEARCHING', 'EXECUTING', 'PAUSED',
                   'CANCELLING', 'CANCELLED', 'COMPLETED', 'FAILED')
    ),
    waiting_reason TEXT CHECK (
        waiting_reason IN ('confirm_goal', 'confirm_package', 'budget_exhausted',
                           'plan_change', 'recovery_uncertain', 'research_followup')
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


INSERT INTO tasks_next SELECT * FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_next RENAME TO tasks;

CREATE TABLE research_outcomes (
    job_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    task_revision INTEGER NOT NULL CHECK (task_revision > 0),
    outcome_json TEXT NOT NULL CHECK (json_valid(outcome_json)),
    FOREIGN KEY (task_id, job_id) REFERENCES jobs (task_id, job_id),
    UNIQUE (task_id, task_revision)
) STRICT;
