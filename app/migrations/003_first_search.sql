ALTER TABLE app.conversations
    ADD COLUMN IF NOT EXISTS draft jsonb,
    ADD COLUMN IF NOT EXISTS criteria_version integer,
    ADD COLUMN IF NOT EXISTS candidate_version integer,
    ADD COLUMN IF NOT EXISTS active_result_id uuid;

-- Retain the original card on the assistant message even after edits.
ALTER TABLE app.messages ADD COLUMN IF NOT EXISTS draft jsonb;

CREATE TABLE IF NOT EXISTS app.criteria_versions (
    conversation_id uuid NOT NULL REFERENCES app.conversations(id) ON DELETE CASCADE,
    version integer NOT NULL,
    criteria jsonb NOT NULL,
    PRIMARY KEY (conversation_id, version)
);

CREATE TABLE IF NOT EXISTS app.initial_results (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id uuid NOT NULL,
    criteria_version integer NOT NULL,
    candidate_version integer NOT NULL,
    matches jsonb NOT NULL,
    UNIQUE (conversation_id, criteria_version),
    UNIQUE (conversation_id, candidate_version),
    FOREIGN KEY (conversation_id, criteria_version)
        REFERENCES app.criteria_versions(conversation_id, version) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS app.criteria_requests (
    conversation_id uuid NOT NULL REFERENCES app.conversations(id) ON DELETE CASCADE,
    operation text NOT NULL,
    request_key varchar(128) NOT NULL,
    payload jsonb NOT NULL,
    response jsonb,
    PRIMARY KEY (conversation_id, operation, request_key)
);
