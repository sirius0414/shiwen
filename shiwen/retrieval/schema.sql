CREATE TABLE IF NOT EXISTS search_documents (
    row_id INTEGER PRIMARY KEY,
    scope_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    doc_type TEXT NOT NULL CHECK(doc_type IN ('message','version')),
    revision TEXT NOT NULL,
    text TEXT NOT NULL,
    body TEXT NOT NULL,
    aliases TEXT NOT NULL,
    conditions TEXT NOT NULL,
    verified INTEGER NOT NULL CHECK(verified IN (0,1)),
    blocked INTEGER NOT NULL CHECK(blocked IN (0,1)),
    occurred_at INTEGER,
    folded_title TEXT NOT NULL,
    UNIQUE(scope_id, doc_type, doc_id)
);
CREATE INDEX IF NOT EXISTS search_by_document ON search_documents(doc_id, doc_type);
CREATE INDEX IF NOT EXISTS search_by_title ON search_documents(scope_id, folded_title, occurred_at DESC, row_id DESC);
CREATE INDEX IF NOT EXISTS search_recent ON search_documents(scope_id, occurred_at DESC, row_id DESC);
CREATE TABLE IF NOT EXISTS search_vectors (
    document INTEGER NOT NULL REFERENCES search_documents(row_id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    revision TEXT NOT NULL,
    dimensions INTEGER NOT NULL CHECK(dimensions BETWEEN 1 AND 16384),
    embedding BLOB NOT NULL CHECK(length(embedding)=4 * dimensions),
    PRIMARY KEY(document, model)
);
CREATE INDEX IF NOT EXISTS search_by_model ON search_vectors(model, dimensions);
CREATE TABLE IF NOT EXISTS search_format (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    generation INTEGER NOT NULL
);
