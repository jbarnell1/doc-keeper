-- Ask page (ADR-048): saved conversations per Tailscale login, deleted 90 days after last use.
CREATE TABLE ask_conversations (
    id         INTEGER PRIMARY KEY,
    person     TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT 'New conversation',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX ask_conversations_person ON ask_conversations (person, updated_at);

-- Every message the model saw, in order, so a conversation can continue where it stopped.
-- tool_calls is the assistant's JSON list; meta holds what the page shows besides the text
-- (model used, sources, lookups).
CREATE TABLE ask_messages (
    id              INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES ask_conversations (id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'tool')),
    content         TEXT NOT NULL DEFAULT '',
    tool_calls      TEXT,
    tool_name       TEXT,
    meta            TEXT NOT NULL DEFAULT '{}',
    at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX ask_messages_conversation ON ask_messages (conversation_id, id);

-- A change the model asked for. Code runs it only after the person taps Confirm.
CREATE TABLE ask_actions (
    id              INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES ask_conversations (id) ON DELETE CASCADE,
    tool            TEXT NOT NULL,
    args            TEXT NOT NULL,
    summary         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'done', 'cancelled', 'failed')),
    result          TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX ask_actions_conversation ON ask_actions (conversation_id);
