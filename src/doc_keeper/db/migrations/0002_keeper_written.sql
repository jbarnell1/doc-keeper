-- What Keeper last wrote to each Paperless document (title, type, correspondent, created), as
-- JSON. A field whose current Paperless value differs from both this and the automatic value was
-- edited by the owner, and Keeper leaves it alone on later re-reads.
ALTER TABLE documents ADD COLUMN keeper_written TEXT NOT NULL DEFAULT '{}';
