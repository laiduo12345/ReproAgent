-- A user message identifies one generation. Only completed text belongs in model history.
CREATE TABLE clarification_turns (
    turn_id TEXT PRIMARY KEY REFERENCES messages(message_id) ON DELETE CASCADE,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    reply_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('generating','completed','stopped','failed'))
) STRICT;

CREATE UNIQUE INDEX one_active_clarification ON clarification_turns(task_id) WHERE status='generating';
