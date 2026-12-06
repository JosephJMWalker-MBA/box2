<?php
declare(strict_types=1);
// Director (Jetson link) page for the authenticated host. Everything shown about the venue comes from the
// Jetson's last signed status; nothing here is asserted by the website.
require_admin();
$flash = $_SESSION['notice'] ?? ''; unset($_SESSION['notice']);
$yes = fn($v): string => $v ? 'yes' : 'no';
?>
<section class="page-heading host-heading"><div><p class="eyebrow">PRIVATE — NEVER PROJECT THIS PAGE</p><h1>Director.</h1></div>
<p><a href="<?= e(url('/admin')) ?>">Host desk</a></p></section>
<?php if ($flash): ?><p class="message" role="status"><?= e($flash) ?></p><?php endif; ?>
<?php if (!director_enabled()): ?>
<section class="panel"><h2>The Director link is not configured.</h2>
<p>On the Jetson run <code>box2-stream link key new</code>, put the key it prints in this site's private configuration
(<code>director_link_enabled</code>, <code>director_link_keys</code>), and set <code>link.url</code> and <code>link.enabled</code> in the Jetson's config.json.
The venue works without this page: the Director Console and the CLI always do.</p></section>
<?php return; endif;
$link = director_status();
$s = is_array($link['status']) ? $link['status'] : null;
$fresh = $s !== null && $link['age'] !== null && $link['age'] <= DIRECTOR_STALE;
$caps = $fresh ? array_values(array_filter((array)($s['gateway']['website_capabilities'] ?? []), 'is_string')) : [];
$paused = $fresh && (!empty($s['gateway']['remote_paused']) || !empty($s['gateway']['website_paused']));
?>
<section class="panel" id="director-contact" aria-live="polite">
<?php if ($s === null): ?>
<h2>The Jetson has not contacted this site yet.</h2>
<p>Commands can be queued only once it does. At the venue, use the Director Console or the CLI.</p>
<?php elseif (!$fresh): ?>
<h2>No contact for <?= e((string)max(1, intdiv((int)$link['age'], 60))) ?> min.</h2>
<p>Last status <?= e($link['received_at']) ?> UTC. The Jetson keeps running on its own. Commands queued now expire unexecuted after <?= DIRECTOR_TTL ?> seconds; at the venue, use the Director Console or the CLI.</p>
<?php else: ?>
<h2>In contact with the Jetson (<?= e((string)$link['age']) ?> s ago).</h2>
<?php endif; ?>
<?php if ($s !== null): ?>
<dl class="facts">
<dt>Mode</dt><dd id="director-mode"><?= e($s['mode_label'] ?? '?') ?></dd>
<dt>On air</dt><dd><?= e(is_string($s['on_air'] ?? null) ? $s['on_air'] : (($s['public'] ?? false) ? 'the stage' : 'house programming')) ?></dd>
<dt>Room camera on air</dt><dd><?= $yes($s['authorities']['room_video'] ?? false) ?></dd>
<dt>Room microphone on air</dt><dd><?= $yes($s['authorities']['room_audio'] ?? false) ?></dd>
<dt>Recording</dt><dd><?= $yes($s['recording'] ?? false) ?><?= !empty($s['session_active']) ? e(' (' . str_replace('_', ' ', (string)($s['session_kind'] ?? 'session')) . ')') : '' ?></dd>
<dt>Stream service</dt><dd><?= ($s['service_running'] ?? false) ? 'running' : 'NOT running' ?></dd>
<?php if (is_array($s['standby_sign'] ?? null)): ?><dt>Standby picture</dt><dd><?= e(($s['standby_sign']['show_sign'] ?? false) ? 'wall sign' : 'BOX 2 card') ?> (<?= e((string)($s['standby_sign']['state'] ?? '?')) ?>)</dd><?php endif; ?>
<?php if (is_array($s['stage'] ?? null)): ?><dt>Stage</dt><dd><?= e((string)($s['stage']['state'] ?? '')) ?><?= isset($s['stage']['elapsed_s']) ? e(' · ' . gmdate('i:s', (int)$s['stage']['elapsed_s'])) : '' ?><?= isset($s['stage']['allotted_s']) ? e(' of ' . gmdate('i:s', (int)$s['stage']['allotted_s'])) : '' ?></dd><?php endif; ?>
<?php if (is_array($s['program'] ?? null) && is_string($s['program']['label'] ?? null)): ?><dt>Program on air</dt><dd id="director-program"><?= e($s['program']['label']) ?></dd><?php endif; ?>
<dt>Next live window</dt><dd><?= e(is_array($s['next_live_window_local'] ?? null) ? implode(' – ', array_map('strval', $s['next_live_window_local'])) : (string)($s['next_live_window_local'] ?? 'none')) ?></dd>
<dt>Commands from this site</dt><dd><?= $paused ? 'PAUSED on the Jetson' : ($fresh ? 'accepted (subject to the Jetson\'s grants)' : 'not until the Jetson is in contact') ?></dd>
</dl>
<?php endif; ?>
</section>
<?php
$groups = ['safe' => 'Room', 'session' => 'Rehearsal or recording', 'stage' => 'Stage', 'messages' => 'Ticker messages (they always expire; "house" runs in standby and private alike)', 'program' => 'Program (choose and describe it, then begin it; nothing goes on air until it begins on the public stage; private notes are entered only at the venue)', 'house' => 'House programming (layouts and program guide; never during a set or reading, never what the room shows)', 'stream' => 'Stream', 'public' => 'On air (needs an owner grant on the Jetson)'];
$labels = ['then' => 'Afterwards', 'minutes' => 'Minutes', 'hours' => 'Hours', 'phase' => 'Shown during', 'text' => 'Message', 'booking' => 'Booking reference', 'id' => 'Number (as listed)',
    'profile' => 'Programming profile', 'field' => 'Detail (e.g. speaker, title, book, chapter, verses, translation, rights)', 'value' => 'Value', 'headline' => 'Headline', 'kind' => 'Kind',
    'source' => 'Source (needed for reported items)', 'date' => 'Date reported', 'number' => 'Item number', 'rehearsal_minutes' => 'As a timed public rehearsal (minutes, optional)', 'segment' => 'House segment'];
$profiles = $fresh && is_array($s['profiles'] ?? null) ? array_values(array_filter($s['profiles'], fn($p): bool => is_array($p) && is_string($p['id'] ?? null) && is_string($p['label'] ?? null))) : [];
foreach ($groups as $group => $heading):
    $items = array_filter(DIRECTOR_COMMANDS, fn(array $c): bool => $c['group'] === $group);
?>
<section class="panel director-group"><h2><?= e($heading) ?></h2>
<?php foreach ($items as $command => $spec):
    $needs = array_merge([$spec['cap']], $spec['also'] ?? []);
    $missing = array_values(array_diff($needs, $caps));
    $allowed = $fresh && !$paused && $missing === [];
?>
<form method="post" action="<?= e(url('/admin/director/command')) ?>" class="director-command">
<input type="hidden" name="csrf" value="<?= e(csrf()) ?>"><input type="hidden" name="command" value="<?= e($command) ?>">
<?php foreach (($spec['args'] ?? []) as $name => $rule): $id = 'd-' . str_replace('.', '-', $command) . '-' . $name; ?>
<?php $label = $labels[$name] ?? ucfirst($name); if ($rule === 'text'): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><input id="<?= e($id) ?>" name="<?= e($name) ?>" maxlength="140" required>
<?php elseif ($rule === 'profile' && $profiles !== []): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><select id="<?= e($id) ?>" name="<?= e($name) ?>"><?php foreach ($profiles as $p): ?><option value="<?= e($p['id']) ?>"><?= e($p['label']) ?></option><?php endforeach; ?></select>
<?php elseif ($rule === 'profile' || $rule === 'field'): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><input id="<?= e($id) ?>" name="<?= e($name) ?>" maxlength="32" pattern="[a-z][a-z0-9_]*" required>
<?php elseif ($rule === 'line'): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><input id="<?= e($id) ?>" name="<?= e($name) ?>" maxlength="200">
<?php elseif ($rule === 'date'): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><input id="<?= e($id) ?>" name="<?= e($name) ?>" type="date">
<?php elseif ($rule === 'id'): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><input id="<?= e($id) ?>" name="<?= e($name) ?>" maxlength="40" pattern="[A-Za-z0-9_-]+">
<?php elseif (is_int($rule[0] ?? null)): ?><label for="<?= e($id) ?>"><?= e($label) ?></label><input id="<?= e($id) ?>" name="<?= e($name) ?>" type="number" min="<?= (int)$rule[0] ?>" max="<?= (int)$rule[1] ?>" inputmode="numeric"<?= $name === 'hours' ? ' required' : '' ?>>
<?php else: ?><label for="<?= e($id) ?>"><?= e($label) ?></label><select id="<?= e($id) ?>" name="<?= e($name) ?>"><?php foreach ($rule as $option): ?><option value="<?= e($option) ?>"><?= e($option) ?></option><?php endforeach; ?></select>
<?php endif; endforeach; ?>
<?php if (!empty($spec['confirm'])): ?><label class="check"><input type="checkbox" name="confirm_public" value="yes" required> This puts the stage on air</label><?php endif; ?>
<button class="<?= $group === 'public' ? 'danger' : 'secondary' ?>" <?= $allowed ? '' : 'disabled' ?>><?= e($spec['label']) ?></button>
<?php if (!$allowed && $fresh && !$paused): ?><small>Not granted to this site. On the Jetson: <?php foreach ($missing as $cap): ?><code>box2-stream gateway grant website:host <?= e($cap) ?></code> <?php endforeach; ?></small><?php endif; ?>
</form>
<?php endforeach; ?>
</section>
<?php endforeach; ?>
<section class="panel"><h2>Recent commands</h2>
<?php $recent = director_recent(); if (!$recent): ?><p>None yet.</p><?php else: ?>
<table><thead><tr><th scope="col">Queued (UTC)</th><th scope="col">Command</th><th scope="col">Result</th></tr></thead><tbody>
<?php foreach ($recent as $row): ?>
<tr><td><?= e($row['created_at']) ?></td><td><?= e(DIRECTOR_COMMANDS[$row['command']]['label'] ?? $row['command']) ?></td>
<td><?= e(match ($row['state']) {'queued' => 'waiting for the Jetson', 'delivered' => 'sent; waiting for the result', 'done' => 'done', 'refused' => 'refused by the Jetson', 'expired' => 'expired unexecuted', default => $row['state']}) ?><?= $row['result_message'] !== '' ? ': ' . e($row['result_message']) : '' ?></td></tr>
<?php endforeach; ?></tbody></table><?php endif; ?>
<p><a href="<?= e(url('/admin/director')) ?>">Refresh</a></p></section>
