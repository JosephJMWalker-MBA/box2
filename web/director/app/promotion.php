<?php
declare(strict_types=1);
/*
 * Performer promotion (Issue #11 V6), an add-on to the PR #5 booking site.
 *
 * - Opt-in only, and separate from the recording choices: promoting a performer never implies livestream,
 *   archive or clip permission, and a recording choice never implies promotion.
 * - What may be shown: a display name (a stage name, never the legal name), up to three social links on
 *   known platforms (https only), a short "next show" line and a ticket link that the host has checked.
 *   Never an email address, phone number or legal name.
 * - Nothing is public until the host approves it. The performer can withdraw at any time with the link shown
 *   once after booking; the host can correct, revoke and set the expiry. Everything expires (default 30 days
 *   after the show night).
 * - Data lives in its own table (migration 005); the bookings table is not changed.
 */

const PROMO_SOCIAL_HOSTS = ['instagram.com' => 'Instagram', 'tiktok.com' => 'TikTok', 'youtube.com' => 'YouTube',
    'x.com' => 'X', 'twitter.com' => 'X', 'facebook.com' => 'Facebook', 'threads.net' => 'Threads',
    'twitch.tv' => 'Twitch', 'bsky.app' => 'Bluesky', 'linktr.ee' => 'Linktree'];
const PROMO_DAYS_DEFAULT = 30;
const PROMO_DAYS_MAX = 90;

/** One line of plain text: control characters removed, length-limited; no contact details. */
function promo_text(mixed $value, int $max, string $label): string
{
    if ($value !== null && !is_string($value)) throw new InvalidArgumentException("Invalid {$label}.");
    $text = trim((string)preg_replace('/[\x00-\x1F\x7F]+/u', ' ', (string)$value));
    $text = (string)preg_replace('/\s+/u', ' ', $text);
    if (mb_strlen($text) > $max) throw new InvalidArgumentException("The {$label} is at most {$max} characters.");
    if (preg_match('/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/i', $text) || preg_match('/(?:\d[\s().-]*){7,}/', $text)) {
        throw new InvalidArgumentException("Contact details (email or phone) are never shown; remove them from the {$label}.");
    }
    if (preg_match('#(?:https?://|www\.)#i', $text)) {
        throw new InvalidArgumentException("Put links in the link fields, not in the {$label}.");
    }
    return $text;
}

/** An https URL; with $hosts, only those hosts (or their subdomains). Returns '' for an empty value. */
function promo_url(mixed $value, ?array $hosts, string $label): string
{
    if ($value !== null && !is_string($value)) throw new InvalidArgumentException("Invalid {$label}.");
    $url = trim((string)$value);
    if ($url === '') return '';
    if (strlen($url) > 200 || preg_match('/[\s<>"\'\\\\]/', $url)) throw new InvalidArgumentException("The {$label} is not a valid link.");
    $parts = parse_url($url);
    if (!is_array($parts) || strtolower($parts['scheme'] ?? '') !== 'https' || empty($parts['host'])
        || isset($parts['user']) || isset($parts['pass']) || isset($parts['port'])) {
        throw new InvalidArgumentException("The {$label} must be a plain https:// link.");
    }
    $host = strtolower($parts['host']);
    if (filter_var($host, FILTER_VALIDATE_IP) || !str_contains($host, '.')) throw new InvalidArgumentException("The {$label} must use a website name.");
    if ($hosts !== null && promo_platform($host) === null) {
        throw new InvalidArgumentException("The {$label} must be on " . implode(', ', array_unique(array_values(PROMO_SOCIAL_HOSTS))) . '.');
    }
    return $url;
}

function promo_platform(string $host): ?string
{
    $host = strtolower($host);
    foreach (PROMO_SOCIAL_HOSTS as $domain => $name) {
        if ($host === $domain || str_ends_with($host, '.' . $domain)) return $name;
    }
    return null;
}

/** The booking form's optional promotion fields. Null when the performer did not opt in. Validated before
 *  the booking is created, so a bad link never leaves a half-made booking. */
function promotion_input(array $data): ?array
{
    if (!flag($data, 'promo_opt_in')) return null;
    $name = promo_text($data['promo_display_name'] ?? '', 40, 'display name');
    if ($name === '') throw new InvalidArgumentException('Give the name to show (your stage name), or leave promotion off.');
    $legal = trim((string)($data['full_name'] ?? ''));
    if ($legal !== '' && mb_strtolower($name) === mb_strtolower($legal) && mb_strtolower($name) !== mb_strtolower(trim((string)($data['stage_name'] ?? '')))) {
        throw new InvalidArgumentException('Use your stage name for promotion, not your legal name.');
    }
    $socials = [];
    foreach (['promo_social_1', 'promo_social_2', 'promo_social_3'] as $i => $key) {
        $u = promo_url($data[$key] ?? '', array_keys(PROMO_SOCIAL_HOSTS), 'social link ' . ($i + 1));
        if ($u !== '' && !in_array($u, $socials, true)) $socials[] = $u;
    }
    return ['display_name' => $name, 'socials' => $socials,
        'next_show' => promo_text($data['promo_next_show'] ?? '', 80, 'next show'),
        'ticket_url' => promo_url($data['promo_ticket_url'] ?? '', null, 'ticket link')];
}

/** The public booking form with the optional promotion fields. The promotion is validated before the booking
 *  is made; if saving it then fails (say migration 005 has not run), the booking stands and the receipt says the
 *  promotion was not saved, so nobody books twice. A private rehearsal is never promoted. */
function promotion_book(array $data): array
{
    $promo = promotion_input($data);
    $result = create_booking($data);
    $result['promotion_link'] = null;
    if ($promo === null) return $result;
    if (($result['booking']['consent_level'] ?? '') === 'private') {
        $result['promotion_note'] = 'Private rehearsals are never promoted, so your promotion was not saved.';
        return $result;
    }
    try {
        $result['promotion_link'] = promotion_save((string)$result['booking']['id'], $promo);
        $result['promotion_note'] = 'Your promotion waits for the host to approve it. Keep this link to withdraw it at any time:';
    } catch (Throwable $exception) {
        error_log('BOX2 promotion not saved: ' . get_class($exception));
        $result['promotion_note'] = 'Your booking is confirmed, but your promotion could not be saved. Ask the host.';
    }
    return $result;
}

/** Save the opt-in (awaiting host approval). Returns the withdrawal link, shown once. */
function promotion_save(string $bookingId, ?array $promo): ?string
{
    if ($promo === null) return null;
    $token = bin2hex(random_bytes(16));
    $night = query('SELECT n.end_at_utc FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN show_nights n ON n.id=s.show_night_id WHERE b.id=?', [$bookingId])->fetchColumn();
    $expires = utc((new DateTimeImmutable((string)$night))->modify('+' . PROMO_DAYS_DEFAULT . ' days'));
    query('INSERT INTO performer_promotions(booking_id,opt_in,display_name,socials,next_show,ticket_url,withdraw_hash,expires_at,created_at,updated_at)
        VALUES (?,1,?,?,?,?,?,?,?,?)',
        [$bookingId, $promo['display_name'], json_encode($promo['socials'], JSON_UNESCAPED_SLASHES), $promo['next_show'],
         $promo['ticket_url'], hash('sha256', $token), $expires, utc(), utc()]);
    return url('/promotion?token=' . $token);
}

/** The performer withdraws (the link from their booking). Immediate; the Jetson drops it on its next poll. */
function promotion_withdraw(array $data): void
{
    $token = field($data, 'token', 64, true);
    if (!preg_match('/^[a-f0-9]{32}$/D', $token)) throw new InvalidArgumentException('This withdrawal link is not valid.');
    $row = query('SELECT booking_id FROM performer_promotions WHERE withdraw_hash=?', [hash('sha256', $token)])->fetch();
    if (!$row) throw new InvalidArgumentException('This withdrawal link is not valid.');
    query("UPDATE performer_promotions SET opt_in=0, revoked_at=COALESCE(revoked_at,?), revoked_by='performer', updated_at=? WHERE booking_id=?",
        [utc(), utc(), $row['booking_id']]);
}

/** Host actions: approve, revoke, verify or clear the ticket link, correct the fields, set the expiry. */
function promotion_admin(array $data): string
{
    require_admin();
    $id = field($data, 'booking', 40, true);
    $row = query('SELECT * FROM performer_promotions WHERE booking_id=?', [$id])->fetch();
    if (!$row) throw new InvalidArgumentException('No promotion for that booking.');
    $action = field($data, 'action', 20, true);
    switch ($action) {
        case 'approve':
            if (!(int)$row['opt_in'] || $row['revoked_at']) throw new InvalidArgumentException('Withdrawn or revoked: only the performer can opt in again (a new booking).');
            query('UPDATE performer_promotions SET approved_at=?, approved_by=?, updated_at=? WHERE booking_id=?', [utc(), 'host', utc(), $id]);
            break;
        case 'revoke':
            query("UPDATE performer_promotions SET approved_at=NULL, revoked_at=COALESCE(revoked_at,?), revoked_by=COALESCE(revoked_by,'host'), updated_at=? WHERE booking_id=?", [utc(), utc(), $id]);
            break;
        case 'verify_ticket':
            if ($row['ticket_url'] === '') throw new InvalidArgumentException('There is no ticket link to verify.');
            query('UPDATE performer_promotions SET ticket_verified_at=?, updated_at=? WHERE booking_id=?', [utc(), utc(), $id]);
            break;
        case 'correct':
            $fix = promotion_input(['promo_opt_in' => '1'] + $data);
            $ticketChanged = $fix['ticket_url'] !== $row['ticket_url'];
            query('UPDATE performer_promotions SET display_name=?, socials=?, next_show=?, ticket_url=?,
                ticket_verified_at=CASE WHEN ? THEN NULL ELSE ticket_verified_at END, approved_at=NULL, updated_at=? WHERE booking_id=?',
                [$fix['display_name'], json_encode($fix['socials'], JSON_UNESCAPED_SLASHES), $fix['next_show'], $fix['ticket_url'],
                 $ticketChanged ? 1 : 0, utc(), $id]);
            break;
        case 'expiry':
            $days = filter_var($data['days'] ?? null, FILTER_VALIDATE_INT, ['options' => ['min_range' => 0, 'max_range' => PROMO_DAYS_MAX]]);
            if ($days === false) throw new InvalidArgumentException('Expiry is 0 to ' . PROMO_DAYS_MAX . ' days after the show night.');
            $night = query('SELECT n.end_at_utc FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN show_nights n ON n.id=s.show_night_id WHERE b.id=?', [$id])->fetchColumn();
            query('UPDATE performer_promotions SET expires_at=?, updated_at=? WHERE booking_id=?',
                [utc((new DateTimeImmutable((string)$night))->modify("+{$days} days")), utc(), $id]);
            break;
        default:
            throw new InvalidArgumentException('Unknown promotion action.');
    }
    audit('promotion_' . $action, $id);
    return match ($action) {'approve' => 'Approved: it is now public and goes to the Jetson.', 'revoke' => 'Revoked everywhere.',
        'verify_ticket' => 'Ticket link marked as checked.', 'correct' => 'Corrected; approve it again to publish.', default => 'Expiry updated.'};
}

/** Is a promotion row public right now? */
function promotion_live(array $row, ?string $now = null): bool
{
    $now ??= utc();
    return (int)$row['opt_in'] === 1 && $row['approved_at'] !== null && $row['revoked_at'] === null && $row['expires_at'] > $now
        && !in_array($row['status'] ?? '', ['cancelled', 'no_show'], true);
}

/** Public: approved, current promotions for bookings in [from, to). Nothing else about a booking. */
function promotion_public(string $fromUtc, string $toUtc): array
{
    $rows = query("SELECT p.*, b.status, s.start_at_utc FROM performer_promotions p JOIN bookings b ON b.id=p.booking_id
        JOIN slots s ON s.id=b.slot_id WHERE s.start_at_utc>=? AND s.start_at_utc<? AND b.consent_level!='private'
        ORDER BY s.start_at_utc", [$fromUtc, $toUtc])->fetchAll();
    $out = [];
    foreach ($rows as $row) {
        if (!promotion_live($row)) continue;
        $out[] = ['display_name' => $row['display_name'], 'start_at_utc' => $row['start_at_utc'],
            'socials' => array_values(array_filter((array)json_decode($row['socials'], true), 'is_string')),
            'next_show' => $row['next_show'], 'ticket_url' => $row['ticket_verified_at'] ? $row['ticket_url'] : ''];
    }
    return $out;
}

/** The line-up for the Jetson (signed in director_poll): tonight's public sets, in order. Each set has its
 *  booking reference, length, check-in state and whether it was cancelled (or a no-show), so the stage manager
 *  can end a cancelled set and clear its cues; the name and promotion only if live. Performed sets drop out. */
function promotion_lineup_payload(?int $now = null): array
{
    $now ??= time();
    $nowUtc = utc((new DateTimeImmutable('@' . $now)));
    $soon = utc((new DateTimeImmutable('@' . $now))->modify('+12 hours'));
    $night = query('SELECT id FROM show_nights WHERE end_at_utc>? AND start_at_utc<? ORDER BY start_at_utc LIMIT 1', [$nowUtc, $soon])->fetchColumn();
    if (!$night) return [];
    $rows = query("SELECT b.id, b.status, b.duration_minutes, s.start_at_utc, p.opt_in, p.display_name, p.socials, p.next_show,
            p.ticket_url, p.ticket_verified_at, p.approved_at, p.revoked_at, p.expires_at
        FROM bookings b JOIN slots s ON s.id=b.slot_id LEFT JOIN performer_promotions p ON p.booking_id=b.id
        WHERE s.show_night_id=? AND b.consent_level!='private' AND b.status!='performed'
        ORDER BY s.start_at_utc LIMIT 40", [$night])->fetchAll();
    $out = [];
    foreach ($rows as $row) {
        $cancelled = in_array($row['status'], ['cancelled', 'no_show'], true);
        $live = !$cancelled && $row['opt_in'] !== null && promotion_live($row, $nowUtc);
        $item = ['ref' => $row['id'], 'allotted_s' => 60 * (int)$row['duration_minutes'],
            'checked_in' => $row['status'] === 'checked_in', 'cancelled' => $cancelled,
            'start_epoch' => (new DateTimeImmutable($row['start_at_utc']))->getTimestamp()];
        if ($live) {
            $item += ['name' => $row['display_name'],
                'socials' => array_values(array_filter((array)json_decode((string)$row['socials'], true), 'is_string')),
                'next_show' => $row['next_show'], 'ticket_url' => $row['ticket_verified_at'] ? $row['ticket_url'] : '',
                'expires_epoch' => (new DateTimeImmutable($row['expires_at']))->getTimestamp()];
        }
        $out[] = $item;
    }
    return $out;
}

/** Host desk list: upcoming and recent bookings with a promotion. */
function promotions_for_admin(): array
{
    $from = utc((new DateTimeImmutable())->modify('-2 days'));
    return query('SELECT p.*, b.stage_name, b.status, s.start_at_utc FROM performer_promotions p JOIN bookings b ON b.id=p.booking_id
        JOIN slots s ON s.id=b.slot_id WHERE s.start_at_utc>=? ORDER BY s.start_at_utc LIMIT 200', [$from])->fetchAll();
}
