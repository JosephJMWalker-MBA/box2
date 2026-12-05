-- Issue #11 V6: performer promotion, opt-in and separate from the recording choices.
-- Additive: one new table; no existing table or row changes. Rollback (optional; the previous code ignores
-- this table):
--   DROP TABLE IF EXISTS performer_promotions;
CREATE TABLE IF NOT EXISTS performer_promotions (
 booking_id TEXT PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
 opt_in INTEGER NOT NULL DEFAULT 0 CHECK(opt_in IN (0,1)),
 display_name TEXT NOT NULL DEFAULT '' CHECK(length(display_name) <= 40),
 socials TEXT NOT NULL DEFAULT '[]' CHECK(length(socials) <= 700),
 next_show TEXT NOT NULL DEFAULT '' CHECK(length(next_show) <= 80),
 ticket_url TEXT NOT NULL DEFAULT '' CHECK(length(ticket_url) <= 200),
 ticket_verified_at TEXT,
 approved_at TEXT, approved_by TEXT,
 revoked_at TEXT, revoked_by TEXT,
 withdraw_hash TEXT NOT NULL UNIQUE,
 expires_at TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS performer_promotions_live ON performer_promotions(approved_at, revoked_at, expires_at);
