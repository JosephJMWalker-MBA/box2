# Director link and performer promotion: website add-on (Issue #11 V3, V6)

The host desk at the booking site gets a **Director** page. From there the authenticated host can queue a
small set of commands for the Jetson and see the Jetson's own signed status. The website never controls the
venue:

- The Jetson polls the website **outbound** every few seconds. Nothing on the Jetson listens for the
  website, and no port is opened.
- Each command is signed, expires 90 seconds after it is queued, and is handed over at most once. The
  Jetson's shared gateway decides whether to run it: owner grants, operating mode, replay ledger, kill switch
  and audit. Its answer is shown on the page.
- Only the Jetson's signed status is shown: mode, on-air state, whether something is recording, the standby
  picture and the stage timer. Session ids, titles, guest names, consent references, transcripts and media
  never leave the Jetson.
- If the website is down, the Jetson carries on. The Director Console and the CLI always work at the venue.

V6 adds **performer promotion**, built on the existing booking form and tables (nothing in them changes):

- The booking form gets an optional "Promote me" section, separate from the recording choices. It asks for
  a display name (the stage name, never the legal name), up to three https social links on known platforms,
  a short next-show line and a ticket link. Contact details and links in the text fields are refused, and
  private rehearsals are never promoted.
- Nothing is public until the host approves it on **Performer promotions** (host desk). The host can
  correct it (which needs approval again), check the ticket link (only a checked link is shown), revoke it
  and set its expiry (0 to 90 days after the show; 30 by default).
- The performer can withdraw at any time with the link shown once on their booking receipt (only a hash of
  it is stored). It takes effect at once on the site and on the Jetson's next poll.
- `/lineup` is the public line-up: approved, current promotions only, escaped, links opened without a
  referrer, and not indexed by search engines.
- With each poll the Jetson also receives tonight's line-up, signed for the purpose "lineup" (so it can never
  pass as a command): booking references, set lengths, check-ins and cancellations, plus the name and links
  only where the promotion is live. Check-in at the host desk binds the performer to the stage timer and
  the ticker.

## What is checked here

`tools/jetson/tests/test_v3_link.py` and `tools/jetson/tests/test_v6_promotion.py` run in CI. Together
they do the following:

1. Builds the booking site from the `codex/private-room-top5` branch (PR #5) and applies this add-on with
   `overlay.py`.
2. Lints every PHP file of the add-on.
3. Runs `tests/director.php`. It covers:
   - the migration;
   - argument checks, including ticker message length and phases;
   - signatures, revocation, audience, expiry and replay;
   - the never-late rule and at-most-once delivery;
   - escaping.
4. Runs PR #5's own suites on the patched site, with the same pass counts as unpatched:
   - `run` (78)
   - `http` (67)
   - `migrations` (65)
   - `blocks` (64)
   - `p1` (67)
5. Runs the site on PHP's built-in server, signs in as the host, queues commands, and checks how the real
   Jetson link handles them:
   - an allowed command runs;
   - an ungranted on-air command is refused;
   - a command sent while the owner has paused the website is refused;
   - bad CSRF is rejected;
   - a ticker message is refused until the owner grants `message.post`, then saved, and its text is
     escaped on the page and never written to the audit log.
6. Runs `tests/promotion.php` (V6). It covers:
   - migration 005 (additive; existing bookings byte-identical);
   - text and link validation (contact details, legal name, schemes, hosts, credentials, IP addresses);
   - approval, correction, ticket check, withdrawal, revoke, expiry, cancelled and private bookings;
   - the line-up for the Jetson (no contact details; signed for its own purpose);
   - escaping on the public page.
7. End to end (V6): a performer books with promotion, the host approves and checks in over HTTP, the real
   link carries the line-up to the Jetson, and the performer's withdrawal removes the name from the site
   and the Jetson.
8. Builds an older (V3-only) patched site and re-runs `overlay.py`: the upgrade gives the same files as a
   fresh install.

## Applying it (a maintainer, on a branch of the booking site; never directly in production)

```bash
python3 web/director/overlay.py /path/to/booking-site --check
```
```bash
python3 web/director/overlay.py /path/to/booking-site
```

`overlay.py` copies these files:

- `app/director.php`, `app/views/director.php`, `migrations/004_director_link.sql` (V3);
- `app/promotion.php`, `app/views/lineup.php`, `app/views/promotion.php`, `app/views/promotions.php`,
  `app/views/book-promotion.php`, `migrations/005_performer_promotion.sql` (V6).

It then makes small anchored insertions:

- the bootstrap `require` lines;
- in the router: the poll route, the command route, the booking route (with promotion), the withdrawal and
  promotions routes, the allowed routes, the error page;
- in the layout: titles, views and a **Line-up** link in the main navigation;
- in the booking form: the promotion section before the teleprompter notes, and the withdrawal link on the
  receipt;
- links on the host desk;
- three keys in `config.example.php`.

If any anchor is missing or repeated, it changes nothing. A second run changes nothing. Running it on a site
patched by the V3 version upgrades that site in place.

Migrations run by themselves (PR #5's `migrate()` applies `migrations/*.sql` in order and records each once).

## Configuration (private config outside the web root; never committed)

```php
'director_link_enabled' => true,
'director_link_keys' => ['k1' => '<printed once by "box2-stream link key new" on the Jetson>'],
'director_link_revoked' => [],
```

- The **last** key listed signs new commands.
- To rotate keys:
  1. Run `box2-stream link key new` on the Jetson.
  2. Add the new key last on the website.
  3. Once the website shows "In contact", revoke the old key on both sides
     (`box2-stream link key revoke k1`, and add `'k1'` to `director_link_revoked`).

On the Jetson, in `config.json`:

```json
"link": {"enabled": true, "url": "https://box2.yurrmom.com/director/api/poll", "interval_s": 5},
"gateway": {"sources": {"website": {"enabled": true}}}
```

By default the website may only:

- read the status;
- switch to standby or private;
- finish or cancel a session (kept, or restorable for 24 hours);
- clear cues.

Anything that puts the stage on air needs a named owner grant on the Jetson, for example:

```bash
box2-stream gateway grant website:host view.public --hours 4 --note "Friday show"
```

Ticker messages (add and remove) need `message.post`:

```bash
box2-stream gateway grant website:host message.post --hours 12
```

The page limits a message to one line of 140 characters. The Jetson checks it again before it can air:
printable characters only, and links only to its allowed domains. Every message expires (1 to 168 hours from
this page). The Jetson's audit log records who added a message, never its text.

## Database

`005_performer_promotion.sql` (V6) adds one table, `performer_promotions`, keyed by booking (deleted with
it). It holds only the opt-in, display name, links, next-show line, ticket link, approval, revocation,
expiry and the hash of the withdrawal link. It changes no existing table or row; the test checks the bookings
and every other table definition are byte-identical before and after. **Rollback:** the previous code
ignores the table; removing it is optional (`DROP TABLE IF EXISTS performer_promotions;`).

`004_director_link.sql` adds three tables:

- `director_commands`
- `director_status`
- `director_nonces`

It changes no existing table or row. The test checks that the bookings and every other table definition are
byte-identical before and after the migration.

**Rollback:** the previous code ignores these tables. Removing them is optional, and is the `DROP TABLE`
lines at the top of the migration.

## Blocker: the live site

The admin at `box2.yurrmom.com` that is live today is not in this repository, and its code and database
could not be inspected (403). This add-on is built against the PR #5 booking site, the canonical schema.
Before any use on the live host:

1. The owner runs the read-only schema inspection in `docs/runbooks/ISSUE11_PHYSICAL_VALIDATION.md`
   (section W1). It produces table names and columns, never rows.
2. A maintainer compares the result with PR #5.

Nothing here changes DNS, hosting or the live site.
