-- Current review drafts are separate from the append-only confirmed versions.
CREATE TABLE review_drafts (
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    kind TEXT NOT NULL CHECK (kind IN ('goal', 'plan')),
    object_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    content_hash TEXT NOT NULL CHECK (
        length(content_hash) = 64 AND content_hash NOT GLOB '*[^0-9a-f]*'
    ),
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    PRIMARY KEY (task_id, kind)
) STRICT;
