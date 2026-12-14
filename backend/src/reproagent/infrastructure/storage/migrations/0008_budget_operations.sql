-- Clarification and research precede the first Run. A NULL run is never a synthetic Run.
ALTER TABLE budget_ledger RENAME TO old_budget_ledger;
CREATE TABLE budget_ledger (
    reservation_id TEXT NOT NULL PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    run_id TEXT CHECK (run_id IS NULL OR length(run_id) > 0),
    operation_id TEXT NOT NULL,
    estimate_json TEXT NOT NULL CHECK (json_valid(estimate_json)),
    usage_json TEXT CHECK (usage_json IS NULL OR json_valid(usage_json)),
    estimate_basis TEXT,
    reserved_at INTEGER NOT NULL,
    settled_at INTEGER,
    category TEXT NOT NULL DEFAULT 'compute' CHECK (category IN ('model','search','compute')),
    cost_known INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER,
    download_ms INTEGER,
    scheduling_ms INTEGER,
    CHECK ((usage_json IS NULL) = (settled_at IS NULL)),
    FOREIGN KEY (task_id,run_id) REFERENCES runs(task_id,run_id)
) STRICT;
INSERT INTO budget_ledger (reservation_id,task_id,run_id,operation_id,estimate_json,usage_json,
                           estimate_basis,reserved_at,settled_at,cost_known)
SELECT *, json_extract(coalesce(usage_json,estimate_json),'$.cost_usd_micros') IS NOT NULL
  FROM old_budget_ledger;
DROP TABLE old_budget_ledger;
CREATE UNIQUE INDEX budget_intent ON budget_ledger(task_id,coalesce(run_id,''),operation_id);
CREATE INDEX budget_run ON budget_ledger(task_id,run_id,reserved_at);
