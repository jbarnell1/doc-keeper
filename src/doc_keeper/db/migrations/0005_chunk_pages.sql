-- The page of the original each text chunk came from (1-based; NULL for the summary card or
-- when it could not be told). Lets the assistant cite and show the page (ADR-038).
ALTER TABLE chunks ADD COLUMN page INTEGER;
