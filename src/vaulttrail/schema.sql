CREATE TABLE header (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    version INTEGER NOT NULL CHECK (version = 1),
    repository BLOB NOT NULL CHECK (length(repository) = 16),
    envelope BLOB NOT NULL CHECK (length(envelope) = 76),
    catalog BLOB NOT NULL
);

CREATE TABLE manifests (
    id BLOB PRIMARY KEY CHECK (length(id) = 16),
    payload BLOB NOT NULL
) WITHOUT ROWID;

CREATE TABLE chunks (
    id BLOB PRIMARY KEY CHECK (length(id) = 32),
    payload BLOB NOT NULL
) WITHOUT ROWID;
