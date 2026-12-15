-- Preserve the original pricing input for reservation retries.
ALTER TABLE budget_ledger ADD COLUMN settled_cost_known INTEGER CHECK (settled_cost_known IN (0, 1));
