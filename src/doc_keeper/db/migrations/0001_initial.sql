-- Keeper schema v1. Timestamps are ISO-8601 UTC strings ('...Z'); calendar dates are 'YYYY-MM-DD';
-- money is integer cents. Paperless owns documents (ADR-008); Keeper rows refer to them by
-- paperless_id. JSON columns are validated by the Python layer that writes them.

-- Internal key/value state (sync cursors, last-run markers). Not user-facing.
CREATE TABLE state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- User-tunable settings; the registry in db/settings.py defines keys, types and bounds.
CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Durable job queue (jobs/queue.py). At most one live job per dedupe_key.
CREATE TABLE jobs (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,
    dedupe_key   TEXT,
    payload      TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'done', 'failed', 'cancelled')),
    priority     INTEGER NOT NULL DEFAULT 100,
    attempts     INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    run_after    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    locked_by    TEXT,
    locked_at    TEXT,
    last_error   TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at  TEXT
);
CREATE UNIQUE INDEX jobs_live_dedupe ON jobs (dedupe_key)
    WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running');
CREATE INDEX jobs_ready ON jobs (status, priority, run_after);

-- Phone captures waiting to become Paperless documents (capture/).
CREATE TABLE captures (
    id                INTEGER PRIMARY KEY,
    client_id         TEXT NOT NULL UNIQUE,
    source            TEXT NOT NULL CHECK (source IN ('camera', 'share', 'upload')),
    status            TEXT NOT NULL DEFAULT 'staged'
                      CHECK (status IN ('staged', 'uploading', 'consuming', 'filed', 'duplicate',
                                        'failed')),
    hints             TEXT NOT NULL DEFAULT '{}',
    upload_sha256     TEXT,
    paperless_task_id TEXT,
    paperless_id      INTEGER,
    error             TEXT,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX captures_status ON captures (status);

CREATE TABLE capture_files (
    id            INTEGER PRIMARY KEY,
    capture_id    INTEGER NOT NULL REFERENCES captures (id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL,
    original_name TEXT,
    mime          TEXT NOT NULL,
    size          INTEGER NOT NULL,
    sha256        TEXT NOT NULL,
    staged_path   TEXT NOT NULL,
    UNIQUE (capture_id, seq)
);

-- Keeper's mirror of each Paperless document plus enrichment results.
CREATE TABLE documents (
    paperless_id      INTEGER PRIMARY KEY,
    title             TEXT NOT NULL DEFAULT '',
    doc_type          TEXT,
    correspondent     TEXT,
    created_date      TEXT,
    added_at          TEXT,
    modified_at       TEXT,
    original_checksum TEXT,
    mime              TEXT,
    page_count        INTEGER,
    content_sha256    TEXT,
    summary           TEXT,
    issued_on         TEXT,
    expires_on        TEXT,
    amount_cents      INTEGER,
    currency          TEXT,
    status            TEXT NOT NULL DEFAULT 'new'
                      CHECK (status IN ('new', 'enriching', 'ready', 'needs_review', 'error',
                                        'deleted')),
    review_reason     TEXT,
    enrich_version    INTEGER NOT NULL DEFAULT 0,
    synced_at         TEXT,
    enriched_at       TEXT,
    indexed_at        TEXT
);
CREATE INDEX documents_expires ON documents (expires_on) WHERE expires_on IS NOT NULL;
CREATE INDEX documents_type ON documents (doc_type);
CREATE INDEX documents_status ON documents (status);

-- Every model run is kept so a better model or prompt can be compared and replayed.
CREATE TABLE extractions (
    id               INTEGER PRIMARY KEY,
    paperless_id     INTEGER NOT NULL REFERENCES documents (paperless_id) ON DELETE CASCADE,
    pipeline_version INTEGER NOT NULL,
    model            TEXT NOT NULL,
    prompt_version   TEXT NOT NULL,
    raw              TEXT NOT NULL,
    parsed           TEXT,
    confidence       REAL,
    duration_ms      INTEGER,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX extractions_doc ON extractions (paperless_id, created_at);

-- Typed facts pulled from a document (license number, VIN, policy number, ...).
CREATE TABLE doc_fields (
    paperless_id INTEGER NOT NULL REFERENCES documents (paperless_id) ON DELETE CASCADE,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL,
    value_type   TEXT NOT NULL DEFAULT 'text'
                 CHECK (value_type IN ('text', 'date', 'money', 'number', 'id')),
    confidence   REAL,
    source       TEXT NOT NULL CHECK (source IN ('model', 'barcode', 'mrz', 'user', 'paperless')),
    evidence     TEXT,
    verified     INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (paperless_id, key)
);

CREATE TABLE people (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE COLLATE NOCASE,
    relationship     TEXT,
    is_self          INTEGER NOT NULL DEFAULT 0,
    birth_date       TEXT,
    notes            TEXT,
    paperless_tag_id INTEGER,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE UNIQUE INDEX people_one_self ON people (is_self) WHERE is_self = 1;

CREATE TABLE document_people (
    paperless_id INTEGER NOT NULL REFERENCES documents (paperless_id) ON DELETE CASCADE,
    person_id    INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
    PRIMARY KEY (paperless_id, person_id)
);

CREATE TABLE locations (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    parent_id INTEGER REFERENCES locations (id) ON DELETE SET NULL,
    notes     TEXT,
    UNIQUE (parent_id, name)
);

-- Things, vehicles and property (ADR-014). Field names follow Homebox.
CREATE TABLE items (
    id                   INTEGER PRIMARY KEY,
    kind                 TEXT NOT NULL DEFAULT 'thing'
                         CHECK (kind IN ('thing', 'vehicle', 'property')),
    name                 TEXT NOT NULL,
    category             TEXT,
    manufacturer         TEXT,
    model_number         TEXT,
    serial_number        TEXT,
    asset_tag            TEXT,
    quantity             INTEGER NOT NULL DEFAULT 1 CHECK (quantity >= 0),
    location_id          INTEGER REFERENCES locations (id) ON DELETE SET NULL,
    owner_person_id      INTEGER REFERENCES people (id) ON DELETE SET NULL,
    purchase_date        TEXT,
    purchase_from        TEXT,
    purchase_price_cents INTEGER,
    warranty_expires     TEXT,
    lifetime_warranty    INTEGER NOT NULL DEFAULT 0,
    warranty_details     TEXT,
    insured              INTEGER NOT NULL DEFAULT 0,
    value_cents          INTEGER,
    status               TEXT NOT NULL DEFAULT 'active'
                         CHECK (status IN ('active', 'sold', 'disposed', 'lost', 'gifted')),
    sold_date            TEXT,
    sold_to              TEXT,
    sold_price_cents     INTEGER,
    attrs                TEXT NOT NULL DEFAULT '{}',
    notes                TEXT,
    created_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX items_kind ON items (kind, status);
CREATE INDEX items_serial ON items (serial_number) WHERE serial_number IS NOT NULL;
CREATE INDEX items_warranty ON items (warranty_expires) WHERE warranty_expires IS NOT NULL;

CREATE TABLE item_documents (
    item_id      INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    paperless_id INTEGER NOT NULL REFERENCES documents (paperless_id) ON DELETE CASCADE,
    role         TEXT NOT NULL
                 CHECK (role IN ('receipt', 'manual', 'warranty', 'insurance', 'registration',
                                 'title', 'service', 'photo', 'appraisal', 'other')),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (item_id, paperless_id, role)
);
CREATE INDEX item_documents_doc ON item_documents (paperless_id);

CREATE TABLE maintenance_plans (
    id              INTEGER PRIMARY KEY,
    item_id         INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    interval_days   INTEGER CHECK (interval_days IS NULL OR interval_days > 0),
    interval_miles  INTEGER CHECK (interval_miles IS NULL OR interval_miles > 0),
    last_done_on    TEXT,
    last_done_miles INTEGER,
    next_due_on     TEXT,
    notes           TEXT,
    active          INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (interval_days IS NOT NULL OR interval_miles IS NOT NULL)
);
CREATE INDEX maintenance_plans_due ON maintenance_plans (next_due_on) WHERE active = 1;

CREATE TABLE maintenance_log (
    id           INTEGER PRIMARY KEY,
    item_id      INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    plan_id      INTEGER REFERENCES maintenance_plans (id) ON DELETE SET NULL,
    performed_on TEXT NOT NULL,
    title        TEXT NOT NULL,
    cost_cents   INTEGER,
    odometer     INTEGER,
    performed_by TEXT,
    notes        TEXT,
    paperless_id INTEGER REFERENCES documents (paperless_id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX maintenance_log_item ON maintenance_log (item_id, performed_on);

-- Insurance policies, subscriptions, memberships, utilities, loans, accounts.
CREATE TABLE subscriptions (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL
                 CHECK (kind IN ('insurance', 'subscription', 'membership', 'utility', 'loan',
                                 'account', 'other')),
    provider     TEXT,
    account_hint TEXT,
    cost_cents   INTEGER,
    period       TEXT CHECK (period IN ('weekly', 'monthly', 'quarterly', 'semiannual', 'yearly',
                                        'one_time')),
    renews_on    TEXT,
    auto_renew   INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled', 'expired')),
    item_id      INTEGER REFERENCES items (id) ON DELETE SET NULL,
    person_id    INTEGER REFERENCES people (id) ON DELETE SET NULL,
    notes        TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX subscriptions_renews ON subscriptions (renews_on) WHERE status = 'active';

CREATE TABLE subscription_documents (
    subscription_id INTEGER NOT NULL REFERENCES subscriptions (id) ON DELETE CASCADE,
    paperless_id    INTEGER NOT NULL REFERENCES documents (paperless_id) ON DELETE CASCADE,
    role            TEXT NOT NULL
                    CHECK (role IN ('policy', 'statement', 'contract', 'receipt', 'other')),
    PRIMARY KEY (subscription_id, paperless_id, role)
);

-- Per-occurrence reminder state. A new due date is a new row, so snoozes never carry over.
CREATE TABLE reminder_state (
    source           TEXT NOT NULL
                     CHECK (source IN ('document', 'warranty', 'maintenance', 'subscription')),
    source_id        INTEGER NOT NULL,
    due_on           TEXT NOT NULL,
    snoozed_until    TEXT,
    done_at          TEXT,
    last_notified_at TEXT,
    last_threshold   INTEGER,
    PRIMARY KEY (source, source_id, due_on)
);

-- Model-proposed links and records awaiting a yes/no from the owner.
CREATE TABLE suggestions (
    id           INTEGER PRIMARY KEY,
    paperless_id INTEGER REFERENCES documents (paperless_id) ON DELETE CASCADE,
    kind         TEXT NOT NULL
                 CHECK (kind IN ('link_item', 'new_item', 'new_vehicle', 'new_subscription',
                                 'link_person')),
    fingerprint  TEXT NOT NULL,
    payload      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'accepted', 'dismissed')),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    resolved_at  TEXT,
    UNIQUE (kind, fingerprint)
);
CREATE INDEX suggestions_pending ON suggestions (status, created_at);

-- Home-screen activity feed.
CREATE TABLE activity (
    id       INTEGER PRIMARY KEY,
    at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    kind     TEXT NOT NULL,
    message  TEXT NOT NULL,
    ref_kind TEXT,
    ref_id   INTEGER
);
CREATE INDEX activity_at ON activity (at);

-- Assistant audit trail (tool calls and answers), kept for debugging and evals.
CREATE TABLE agent_log (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'tool')),
    tool_name  TEXT,
    content    TEXT NOT NULL
);
CREATE INDEX agent_log_session ON agent_log (session_id, at);

-- Search index (ADR-015). One chunk table feeds a stemmed FTS5 index, a trigram FTS5 index
-- (serials, model numbers, OCR-mangled tokens) and a sqlite-vec table.
CREATE TABLE chunks (
    id          INTEGER PRIMARY KEY,
    owner_kind  TEXT NOT NULL CHECK (owner_kind IN ('document', 'item', 'subscription')),
    owner_id    INTEGER NOT NULL,
    seq         INTEGER NOT NULL,
    text        TEXT NOT NULL,
    embed_model TEXT,
    UNIQUE (owner_kind, owner_id, seq)
);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    text, content = 'chunks', content_rowid = 'id',
    tokenize = 'porter unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE chunks_tri USING fts5(
    text, content = 'chunks', content_rowid = 'id', tokenize = 'trigram'
);

-- 1024 dims = qwen3-embedding:0.6b (ADR-003). Changing the embedding model needs a migration
-- that recreates this table and re-embeds.
CREATE VIRTUAL TABLE chunks_vec USING vec0(
    chunk_id INTEGER PRIMARY KEY,
    embedding float[1024] distance_metric=cosine
);

CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts (rowid, text) VALUES (new.id, new.text);
    INSERT INTO chunks_tri (rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts (chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_tri (chunks_tri, rowid, text) VALUES ('delete', old.id, old.text);
    DELETE FROM chunks_vec WHERE chunk_id = old.id;
END;
CREATE TRIGGER chunks_au AFTER UPDATE OF text ON chunks BEGIN
    INSERT INTO chunks_fts (chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_tri (chunks_tri, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_fts (rowid, text) VALUES (new.id, new.text);
    INSERT INTO chunks_tri (rowid, text) VALUES (new.id, new.text);
    DELETE FROM chunks_vec WHERE chunk_id = old.id;
END;
