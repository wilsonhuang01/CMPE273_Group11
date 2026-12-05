CREATE TABLE bedrock_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    model_id TEXT NOT NULL
);
