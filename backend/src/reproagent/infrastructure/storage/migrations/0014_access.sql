CREATE TABLE instance_access (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    instance_id TEXT NOT NULL,
    password_hash TEXT NOT NULL
);
CREATE TABLE client_sessions (
    digest TEXT PRIMARY KEY,
    origin TEXT NOT NULL,
    expires INTEGER NOT NULL
);
CREATE INDEX session_expiry ON client_sessions(expires);
CREATE TABLE extension_receipts (
    submission_id TEXT PRIMARY KEY,
    payload_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
