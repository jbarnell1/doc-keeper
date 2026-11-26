-- Allow suggestions to file a document under an existing plan (link_subscription). SQLite cannot
-- alter a CHECK constraint, so the table is rebuilt and its rows copied.
CREATE TABLE suggestions_new (
    id           INTEGER PRIMARY KEY,
    paperless_id INTEGER REFERENCES documents (paperless_id) ON DELETE CASCADE,
    kind         TEXT NOT NULL
                 CHECK (kind IN ('link_item', 'new_item', 'new_vehicle', 'new_subscription',
                                 'link_subscription', 'link_person')),
    fingerprint  TEXT NOT NULL,
    payload      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'accepted', 'dismissed')),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    resolved_at  TEXT,
    UNIQUE (kind, fingerprint)
);
INSERT INTO suggestions_new SELECT * FROM suggestions;
DROP TABLE suggestions;
ALTER TABLE suggestions_new RENAME TO suggestions;
CREATE INDEX suggestions_pending ON suggestions (status, created_at);
