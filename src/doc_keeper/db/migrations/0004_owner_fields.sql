-- Fields the owner set on Keeper's Edit screen, as a JSON list of names (title, doc_type,
-- correspondent, created_date, issued_on, expires_on, amount, doc_number). Re-reads leave these
-- alone in Keeper and in the vault (ADR-036).
ALTER TABLE documents ADD COLUMN owner_fields TEXT NOT NULL DEFAULT '[]';
