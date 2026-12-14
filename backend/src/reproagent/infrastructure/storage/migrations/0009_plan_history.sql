-- Keep every published plan independently of its current review eligibility.
CREATE TABLE plan_history (
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    version INTEGER NOT NULL CHECK (version > 0),
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    PRIMARY KEY (task_id, version)
) STRICT;

INSERT INTO plan_history SELECT task_id, version, snapshot_json FROM review_drafts WHERE kind='plan';
