CREATE TABLE IF NOT EXISTS app.conversations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    position bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    user_id uuid NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    title varchar(200) NOT NULL CHECK (length(btrim(title)) > 0),
    request_key varchar(128) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (user_id, request_key)
);
CREATE INDEX IF NOT EXISTS conversations_by_owner ON app.conversations(user_id, position DESC);

CREATE TABLE IF NOT EXISTS app.messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    position bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    conversation_id uuid NOT NULL REFERENCES app.conversations(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL CHECK (length(content) BETWEEN 1 AND 16000),
    as_of date NOT NULL,
    requested_as_of date,
    request_key varchar(128) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (conversation_id, role, request_key)
);
CREATE INDEX IF NOT EXISTS messages_by_conversation ON app.messages(conversation_id, position);
