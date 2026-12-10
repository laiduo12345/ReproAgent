ALTER TABLE messages ADD COLUMN source_json TEXT CHECK (
    source_json IS NULL OR (json_valid(source_json) AND json_type(source_json) = 'object')
);
