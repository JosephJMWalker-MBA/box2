<?php
declare(strict_types=1);

/*
 * BOX2 Director link, website side (Issue #11 V3).
 *
 * The website never controls the venue. The authenticated host queues a command here; the Jetson fetches it on
 * its next outbound poll, and the Jetson's shared gateway decides whether to run it (owner grants, operating
 * mode, expiry, replay ledger, kill switch). The Jetson's signed status is the only status shown: nothing on
 * this page is asserted by the website itself.
 *
 * Needs the host application's helpers: config(), query(), transaction(), utc(), e(), csrf(), verify_csrf(),
 * require_admin(), audit(), throttle(). Keys live only in the private configuration (outside the web root):
 *   'director_link_enabled' => true,
 *   'director_link_keys' => ['k1' => '<secret printed by "box2-stream link key new">'],
 *   'director_link_revoked' => [],
 */

const DIRECTOR_TTL = 90;            // a queued command is valid for 90 seconds, then expires unexecuted
const DIRECTOR_MAX_TTL = 120;
const DIRECTOR_SKEW = 30;
const DIRECTOR_STALE = 30;          // no status for 30 s: the page says the Jetson is not in contact
const DIRECTOR_MAX_BODY = 32768;

// The commands this page can queue. The Jetson's gateway is the authority: it refuses what the website has not
// been granted, and its answer is shown next to the command.
const DIRECTOR_COMMANDS = [
    'view.standby' => ['cap' => 'view.safe', 'label' => 'Standby (wall sign)', 'group' => 'safe'],
    'view.private' => ['cap' => 'view.safe', 'label' => 'Private room (no camera or microphone)', 'group' => 'safe'],
    'restore-standby' => ['cap' => 'view.safe', 'label' => 'End everything, standby', 'group' => 'safe'],
    'session.finish' => ['cap' => 'capture.stop', 'label' => 'Finish the session (kept)', 'group' => 'session', 'args' => ['then' => ['standby', 'private', 'auto']]],
    'session.cancel' => ['cap' => 'capture.stop', 'label' => 'Cancel the session (restorable for 24 h)', 'group' => 'session'],
    'record.stop' => ['cap' => 'capture.stop', 'label' => 'Stop the public recording', 'group' => 'session'],
    'cue.clear' => ['cap' => 'cue.clear', 'label' => 'Clear performer cues now', 'group' => 'stage'],
    'message.add' => ['cap' => 'message.post', 'label' => 'Add a ticker message', 'group' => 'messages', 'args' => ['text' => 'text', 'phase' => ['all', 'house', 'live', 'between'], 'hours' => [1, 168]]],
    'message.remove' => ['cap' => 'message.post', 'label' => 'Remove a ticker message', 'group' => 'messages', 'args' => ['id' => 'id']],
    'stage.checkin' => ['cap' => 'stage.manage', 'label' => 'Check in', 'group' => 'stage', 'args' => ['booking' => 'id']],
    'stage.start' => ['cap' => 'stage.manage', 'label' => 'Start the next set', 'group' => 'stage'],
    'stage.advance' => ['cap' => 'stage.manage', 'label' => 'End this set, next performer', 'group' => 'stage'],
    'stage.noshow' => ['cap' => 'stage.manage', 'label' => 'Mark the next performer no-show', 'group' => 'stage'],
    'timer.start' => ['cap' => 'timer.control', 'label' => 'Start (or resume) the set timer now', 'group' => 'stage'],
    'timer.stop' => ['cap' => 'timer.control', 'label' => 'Stop the set timer', 'group' => 'stage'],
    'timer.extend' => ['cap' => 'timer.control', 'label' => 'Extend the set', 'group' => 'stage', 'args' => ['minutes' => [1, 10]]],
    'view.off' => ['cap' => 'stream.off', 'label' => 'Stream off', 'group' => 'stream'],
    'view.stage' => ['cap' => 'view.public', 'label' => 'Public stage ON AIR', 'group' => 'public', 'confirm' => true],
    'rehearse.public' => ['cap' => 'view.public', 'label' => 'Public rehearsal ON AIR', 'group' => 'public', 'confirm' => true, 'args' => ['minutes' => [1, 240]]],
    'view.auto' => ['cap' => 'view.auto', 'label' => 'Resume the nightly schedule', 'group' => 'public', 'confirm' => true],
    'view.on' => ['cap' => 'stream.on', 'label' => 'Stream on', 'group' => 'public', 'confirm' => true],
    // Issue #11 Oration and Programming Profiles. Choosing and describing a program changes nothing on air;
    // beginning it also needs the grant for what it starts ('also'). Private notes are entered only at the venue.
    'profile.select' => ['cap' => 'profile.manage', 'label' => 'Choose the program (a draft; nothing goes on air)', 'group' => 'program', 'args' => ['profile' => 'profile']],
    'profile.set' => ['cap' => 'profile.manage', 'label' => 'Save a detail (empty clears it)', 'group' => 'program', 'args' => ['field' => 'field', 'value' => 'line']],
    'profile.news.add' => ['cap' => 'profile.manage', 'label' => 'Add a news item', 'group' => 'program', 'args' => ['headline' => 'text', 'kind' => ['reported', 'commentary', 'unverified'], 'source' => 'line', 'date' => 'date']],
    'profile.news.remove' => ['cap' => 'profile.manage', 'label' => 'Remove a news item', 'group' => 'program', 'args' => ['number' => [1, 8]]],
    'profile.clear' => ['cap' => 'profile.manage', 'label' => 'Clear the draft', 'group' => 'program'],
    'profile.begin.private' => ['cmd' => 'profile.begin', 'fixed' => ['audience' => 'private'], 'cap' => 'profile.manage', 'also' => ['capture.private'], 'label' => 'Begin private practice (recorded at the venue only)', 'group' => 'program', 'args' => ['minutes' => [1, 240]]],
    'profile.end' => ['cap' => 'profile.manage', 'label' => 'End the program', 'group' => 'program', 'args' => ['then' => ['stay', 'standby', 'private']]],
    'profile.begin.public' => ['cmd' => 'profile.begin', 'fixed' => ['audience' => 'public'], 'cap' => 'profile.manage', 'also' => ['view.public'], 'label' => 'Begin the program ON AIR', 'group' => 'public', 'confirm' => true, 'args' => ['rehearsal_minutes' => [1, 240]]],
    // Issue #11 adaptive layouts: house programming only. They never change what the room shows and never interrupt
    // a set or reading. Not granted to the website by default: box2-stream gateway grant website:host layout.manage
    'layout.hold' => ['cap' => 'layout.manage', 'label' => 'Hold a house segment', 'group' => 'house', 'args' => ['segment' => ['house_sign', 'chessheat_live', 'chess_chill', 'position_study'], 'minutes' => [1, 720]]],
    'layout.release' => ['cap' => 'layout.manage', 'label' => 'Release the hold (the rotation continues)', 'group' => 'house'],
    'layout.next' => ['cap' => 'layout.manage', 'label' => 'Next house segment', 'group' => 'house'],
    'guide.add' => ['cap' => 'layout.manage', 'label' => 'Add a program-guide line (up to 80 characters)', 'group' => 'house', 'args' => ['text' => 'text']],
    'guide.remove' => ['cap' => 'layout.manage', 'label' => 'Remove a program-guide line', 'group' => 'house', 'args' => ['id' => 'id']],
];

final class DirectorRejected extends RuntimeException
{
    public function __construct(public readonly string $reason, string $message)
    {
        parent::__construct($message);
    }
}

function director_enabled(): bool
{
    return (config()['director_link_enabled'] ?? false) === true && director_keys() !== [];
}

/** @return array<string,string> kid => raw secret (revoked and malformed keys left out) */
function director_keys(): array
{
    $out = [];
    $revoked = (array)(config()['director_link_revoked'] ?? []);
    foreach ((array)(config()['director_link_keys'] ?? []) as $kid => $text) {
        if (!is_string($kid) || !preg_match('/^[A-Za-z0-9_-]{1,16}$/D', $kid) || in_array($kid, $revoked, true) || !is_string($text)) continue;
        $raw = base64_decode(strtr($text, '-_', '+/') . str_repeat('=', (4 - strlen($text) % 4) % 4), true);
        if ($raw !== false && strlen($raw) >= 32) $out[$kid] = $raw;
    }
    return $out;
}

function director_derive(string $secret, string $purpose): string
{
    return hash_hmac('sha256', 'box2-link/v1/' . $purpose, $secret, true);
}

/** @return array{kid:string,body:string,sig:string} */
function director_seal(string $kid, string $purpose, array $body): array
{
    $keys = director_keys();
    if (!isset($keys[$kid])) throw new RuntimeException('No director link key configured.');
    $raw = json_encode($body, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES);
    return ['kid' => $kid, 'body' => $raw, 'sig' => hash_hmac('sha256', $raw, director_derive($keys[$kid], $purpose))];
}

function director_open(mixed $envelope, string $purpose, string $audience, ?int $now = null): array
{
    $now ??= time();
    if (!is_array($envelope) || !is_string($envelope['kid'] ?? null) || !is_string($envelope['body'] ?? null) || !is_string($envelope['sig'] ?? null)) {
        throw new DirectorRejected('format', 'not an envelope');
    }
    if (strlen($envelope['body']) > DIRECTOR_MAX_BODY) throw new DirectorRejected('format', 'too large');
    $keys = director_keys();
    if (!isset($keys[$envelope['kid']])) throw new DirectorRejected('key', 'unknown or revoked key');
    $want = hash_hmac('sha256', $envelope['body'], director_derive($keys[$envelope['kid']], $purpose));
    if (!hash_equals($want, strtolower($envelope['sig']))) throw new DirectorRejected('signature', 'signature does not verify');
    try {
        $body = json_decode($envelope['body'], true, 16, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        throw new DirectorRejected('format', 'body is not JSON');
    }
    if (!is_array($body) || ($body['aud'] ?? null) !== $audience || ($body['typ'] ?? null) !== $purpose) {
        throw new DirectorRejected('audience', 'addressed to someone else');
    }
    $iat = $body['iat'] ?? null; $exp = $body['exp'] ?? null; $id = $body['id'] ?? null;
    if (!is_numeric($iat) || !is_numeric($exp) || !is_string($id) || !preg_match('/^[A-Za-z0-9_-]{16,64}$/D', $id)) {
        throw new DirectorRejected('format', 'missing id, iat or exp');
    }
    if ($exp <= $now || $iat > $now + DIRECTOR_SKEW || $exp - $iat > DIRECTOR_MAX_TTL || $exp < $iat) {
        throw new DirectorRejected('expired', 'expired, not yet valid, or valid for too long');
    }
    query('DELETE FROM director_nonces WHERE expires_at < ?', [$now - 3600]);
    $fresh = query('INSERT OR IGNORE INTO director_nonces(id,expires_at) VALUES (?,?)', [$purpose . ':' . $id, (int)ceil((float)$exp)])->rowCount();
    if ($fresh !== 1) throw new DirectorRejected('replay', 'already used');
    return $body;
}

/** Queue a command for the Jetson (authenticated host, CSRF already verified by the caller). Returns its id. */
function director_queue(array $input): string
{
    require_admin();
    if (!director_enabled()) throw new InvalidArgumentException('The Director link is not configured.');
    throttle('director_command', 30, 600);
    $command = is_string($input['command'] ?? null) ? $input['command'] : '';
    $spec = DIRECTOR_COMMANDS[$command] ?? null;
    if ($spec === null) throw new InvalidArgumentException('Unknown Director command.');
    $args = [];
    foreach (($spec['args'] ?? []) as $name => $rule) {
        $value = $input[$name] ?? '';
        if ($rule === 'text' && (!is_string($value) || trim($value) === '')) throw new InvalidArgumentException('Write the message.');
        if (($rule === 'profile' || $rule === 'field') && (!is_string($value) || $value === '')) throw new InvalidArgumentException('Choose the ' . $name . '.');
        if (!is_string($value) || $value === '') continue;
        if ($rule === 'text') {
            // One line of at most 140 characters; the Jetson checks it again (characters, links) before it airs.
            $value = trim((string)preg_replace('/[\x00-\x1F\x7F]+/u', ' ', $value));
            if ($value === '' || mb_strlen($value) > 140) throw new InvalidArgumentException('A message is 1 to 140 characters.');
            $args[$name] = $value;
        } elseif ($rule === 'id') {
            if (!preg_match('/^[A-Za-z0-9_-]{1,40}$/D', $value)) throw new InvalidArgumentException('Invalid ' . $name . '.');
            $args[$name] = $value;
        } elseif ($rule === 'profile' || $rule === 'field') {
            if (!preg_match('/^[a-z][a-z0-9_]{0,31}$/D', $value)) throw new InvalidArgumentException('Invalid ' . $name . '.');
            $args[$name] = $value;
        } elseif ($rule === 'line') {
            // One line of at most 200 characters; the Jetson checks it again against the profile's field rules.
            $value = trim((string)preg_replace('/[\x00-\x1F\x7F]+/u', ' ', $value));
            if (mb_strlen($value) > 200) throw new InvalidArgumentException('Keep ' . $name . ' to 200 characters.');
            if ($value !== '') $args[$name] = $value;
        } elseif ($rule === 'date') {
            $d = DateTimeImmutable::createFromFormat('!Y-m-d', $value);
            if ($d === false || $d->format('Y-m-d') !== $value) throw new InvalidArgumentException('Give the date as YYYY-MM-DD.');
            $args[$name] = $value;
        } elseif (is_array($rule) && is_int($rule[0] ?? null)) {
            $n = filter_var($value, FILTER_VALIDATE_INT, ['options' => ['min_range' => $rule[0], 'max_range' => $rule[1]]]);
            if ($n === false) throw new InvalidArgumentException('Choose ' . $name . ' from ' . $rule[0] . ' to ' . $rule[1] . '.');
            $args[$name] = $n;
        } else {
            if (!in_array($value, $rule, true)) throw new InvalidArgumentException('Invalid ' . $name . '.');
            $args[$name] = $value;
        }
    }
    if (!empty($spec['confirm'])) {
        if (($input['confirm_public'] ?? '') !== 'yes') throw new InvalidArgumentException('Tick the confirmation: this puts the stage on air.');
        $args['confirm_public'] = true;
    }
    $args = ($spec['fixed'] ?? []) + $args;
    $sent = $spec['cmd'] ?? $command; // several website buttons may run one Jetson command with fixed arguments
    $keys = director_keys();
    $kid = array_key_last($keys);
    $now = time();
    $id = bin2hex(random_bytes(16));
    $body = ['v' => 1, 'typ' => 'command', 'aud' => 'box2-jetson', 'id' => $id, 'iat' => $now, 'exp' => $now + DIRECTOR_TTL,
        'src' => 'website', 'sub' => 'host', 'cmd' => $sent, 'args' => (object)$args];
    $env = director_seal((string)$kid, 'command', $body);
    query('INSERT INTO director_commands(id,command,kid,body,sig,created_by,created_at,expires_at) VALUES (?,?,?,?,?,?,?,?)',
        [$id, $command, $env['kid'], $env['body'], $env['sig'], 'host', utc(), $now + DIRECTOR_TTL]);
    audit('director_' . $command, $id);
    return $id;
}

/** The Jetson's poll: verify its status, record results, hand over unexpired commands once. */
function director_poll(string $raw, ?int $now = null): array
{
    $now ??= time();
    if (strlen($raw) > DIRECTOR_MAX_BODY * 2) throw new DirectorRejected('format', 'too large');
    try {
        $envelope = json_decode($raw, true, 8, JSON_THROW_ON_ERROR);
    } catch (JsonException) {
        throw new DirectorRejected('format', 'not JSON');
    }
    $body = director_open($envelope, 'status', 'box2-website', $now);
    if (($body['src'] ?? null) !== 'jetson' || !is_array($body['status'] ?? null)) throw new DirectorRejected('format', 'not a Jetson status');
    $kid = (string)$envelope['kid'];
    return transaction(function () use ($body, $now, $kid): array {
        query('INSERT INTO director_status(id,body,received_at,issued_at) VALUES (1,?,?,?)
            ON CONFLICT(id) DO UPDATE SET body=excluded.body, received_at=excluded.received_at, issued_at=excluded.issued_at',
            [json_encode($body['status'], JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES), utc(), (int)$body['iat']]);
        foreach (array_slice(is_array($body['results'] ?? null) ? $body['results'] : [], 0, 20) as $result) {
            if (!is_array($result) || !is_string($result['id'] ?? null) || !preg_match('/^[a-f0-9]{32}$/D', $result['id'])) continue;
            $reason = is_string($result['reason'] ?? null) ? substr(preg_replace('/[^a-z_]/', '', $result['reason']), 0, 40) : '';
            $message = is_string($result['message'] ?? null) ? mb_substr($result['message'], 0, 300) : '';
            query("UPDATE director_commands SET state=?, completed_at=?, result_reason=?, result_message=? WHERE id=? AND state='delivered'",
                [($result['ok'] ?? false) === true ? 'done' : 'refused', utc(), $reason, $message, $result['id']]);
        }
        // Never late: a command that was not fetched in time expires here and is never handed over.
        query("UPDATE director_commands SET state='expired', completed_at=? WHERE state='queued' AND expires_at <= ?", [utc(), $now + 5]);
        $rows = query("SELECT id,kid,body,sig FROM director_commands WHERE state='queued' ORDER BY created_at LIMIT 5")->fetchAll();
        foreach ($rows as $row) query("UPDATE director_commands SET state='delivered', delivered_at=? WHERE id=?", [utc(), $row['id']]);
        $reply = ['commands' => array_map(fn(array $r): array => ['kid' => $r['kid'], 'body' => $r['body'], 'sig' => $r['sig']], $rows),
            'server_time' => $now];
        $lineup = director_lineup($kid, $now);
        if ($lineup !== null) $reply['lineup'] = $lineup;
        return $reply;
    });
}

/** Tonight's line-up for the Jetson (Issue #11 V6), signed for the purpose "lineup" with the key the Jetson just
 *  used. Only when the promotion add-on is installed; a set's booking reference, length and check-in, and the
 *  name and promotion only where the performer opted in and the host approved. Never contact details. */
function director_lineup(string $kid, int $now): ?array
{
    if (!function_exists('promotion_lineup_payload')) return null;
    try {
        $rows = promotion_lineup_payload($now);
    } catch (Throwable $exception) {
        error_log('BOX2 lineup unavailable: ' . get_class($exception));
        return null;
    }
    $body = ['v' => 1, 'typ' => 'lineup', 'aud' => 'box2-jetson', 'src' => 'website', 'id' => bin2hex(random_bytes(16)),
        'iat' => $now, 'exp' => $now + 90, 'rows' => $rows];
    return director_seal($kid, 'lineup', $body);
}

/** HTTP entry point for POST /director/api/poll (no session, no cookie: the signature is the authentication). */
function director_api(): never
{
    header('Content-Type: application/json');
    header('Cache-Control: no-store');
    if (!director_enabled()) {http_response_code(404);echo '{"error":"not found"}';exit;}
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {http_response_code(405);echo '{"error":"method"}';exit;}
    try {
        throttle('director_poll', 400, 600);
        $raw = (string)file_get_contents('php://input', false, null, 0, DIRECTOR_MAX_BODY * 2 + 1);
        echo json_encode(director_poll($raw), JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES);
    } catch (DirectorRejected $rejected) {
        http_response_code(403);
        echo json_encode(['error' => $rejected->reason]);
    } catch (Throwable $exception) {
        $code = $exception->getCode() === 429 ? 429 : 500;
        http_response_code($code);
        if ($code === 500) error_log('BOX2 director link error: ' . get_class($exception));
        echo json_encode(['error' => $code === 429 ? 'rate' : 'internal']);
    }
    exit;
}

/** @return array{status:?array,age:?int,received_at:?string} */
function director_status(?int $now = null): array
{
    $now ??= time();
    $row = query('SELECT body,received_at FROM director_status WHERE id=1')->fetch();
    if (!$row) return ['status' => null, 'age' => null, 'received_at' => null];
    $age = $now - (new DateTimeImmutable($row['received_at']))->getTimestamp();
    return ['status' => json_decode($row['body'], true), 'age' => $age, 'received_at' => $row['received_at']];
}

function director_recent(int $limit = 15): array
{
    query("UPDATE director_commands SET state='expired', completed_at=? WHERE state='queued' AND expires_at <= ?", [utc(), time()]);
    return query('SELECT id,command,state,created_at,completed_at,result_reason,result_message FROM director_commands ORDER BY created_at DESC LIMIT ?', [$limit])->fetchAll();
}
