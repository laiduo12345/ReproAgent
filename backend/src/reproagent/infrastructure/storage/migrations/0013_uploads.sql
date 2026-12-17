CREATE TABLE pending_uploads (
    upload_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    content BLOB NOT NULL,
    expires INTEGER NOT NULL
) STRICT;
CREATE INDEX pending_upload_expiry ON pending_uploads(expires);
CREATE INDEX pending_upload_task ON pending_uploads(task_id);
