-- BOX2 Director link (Issue #11 V3). Additive only: no existing table or row is changed, so bookings,
-- consent and the host desk are untouched. Rollback: the previous code ignores these tables; to remove them,
-- DROP TABLE director_commands; DROP TABLE director_status; DROP TABLE director_nonces;
-- DELETE FROM schema_migrations WHERE version='004_director_link.sql';
CREATE TABLE IF NOT EXISTS director_commands (
 id TEXT PRIMARY KEY CHECK(length(id)=32),
 command TEXT NOT NULL,
 kid TEXT NOT NULL, body TEXT NOT NULL, sig TEXT NOT NULL,
 created_by TEXT NOT NULL, created_at TEXT NOT NULL, expires_at INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','delivered','done','refused','expired')),
 delivered_at TEXT, completed_at TEXT,
 result_reason TEXT NOT NULL DEFAULT '', result_message TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS director_commands_state ON director_commands(state, expires_at);
CREATE TABLE IF NOT EXISTS director_status (
 id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, received_at TEXT NOT NULL, issued_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS director_nonces (id TEXT PRIMARY KEY, expires_at INTEGER NOT NULL);
