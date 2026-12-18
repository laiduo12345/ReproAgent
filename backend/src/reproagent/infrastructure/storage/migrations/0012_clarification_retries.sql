-- A manual retry reuses the input and artifacts but owns a fresh cancellation ID.
CREATE TABLE new_clarification_turns (
    turn_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    input_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
    reply_id TEXT NOT NULL UNIQUE,
    retry_of TEXT,
    steps_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (status IN ('generating','completed','stopped','failed'))
) STRICT;

INSERT INTO new_clarification_turns(turn_id, task_id, input_id, reply_id, status)
SELECT turn_id, task_id, turn_id, reply_id, status FROM clarification_turns;
DROP TABLE clarification_turns;
ALTER TABLE new_clarification_turns RENAME TO clarification_turns;

CREATE UNIQUE INDEX one_active_clarification ON clarification_turns(task_id) WHERE status='generating';
CREATE UNIQUE INDEX one_retry_per_failure ON clarification_turns(retry_of)
    WHERE retry_of IS NOT NULL AND status <> 'stopped';
