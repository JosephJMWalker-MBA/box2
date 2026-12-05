<?php
declare(strict_types=1);
// Host desk: performer promotions (Issue #11 V6). Approve, correct, check the ticket link, revoke, expiry.
require_admin();
$flash = $_SESSION['notice'] ?? ''; unset($_SESSION['notice']);
$rows = promotions_for_admin();
$hidden = '<input type="hidden" name="csrf" value="' . e(csrf()) . '">';
?>
<section class="page-heading host-heading"><div><p class="eyebrow">PRIVATE HOST DESK</p><h1>Promotions.</h1></div>
<p><a href="<?= e(url('/admin')) ?>">Host desk</a> · <a href="<?= e(url('/lineup')) ?>">Public line-up</a></p></section>
<?php if ($flash): ?><p class="message" role="status"><?= e($flash) ?></p><?php endif; ?>
<section class="panel"><p>Only approved, current promotions are public (the line-up page, the stream's ticker and chat). A correction needs approval again. Check a ticket link yourself before marking it checked: it is shown only after that.</p></section>
<?php if (!$rows): ?><section class="panel"><p>No promotions for upcoming shows.</p></section><?php endif; ?>
<?php foreach ($rows as $row):
    $socials = array_values(array_filter((array)json_decode($row['socials'], true), 'is_string'));
    $state = $row['revoked_at'] ? 'withdrawn or revoked (' . $row['revoked_by'] . ')' : ($row['approved_at'] ? (promotion_live($row) ? 'public' : 'expired or booking closed') : 'awaiting approval');
    $b = e($row['booking_id']);
?>
<section class="panel promotion" id="promo-<?= $b ?>"><h2><?= e($row['display_name']) ?></h2>
<p><?= e(local_label($row['start_at_utc'])) ?> · booking <?= $b ?> (<?= e($row['stage_name']) ?>, <?= e($row['status']) ?>) · <strong><?= e($state) ?></strong> · expires <?= e($row['expires_at']) ?></p>
<p>Links: <?= $socials ? implode(' · ', array_map(fn($u) => e($u), $socials)) : 'none' ?></p>
<p>Next show: <?= e($row['next_show'] ?: '-') ?> · Ticket link: <?= e($row['ticket_url'] ?: '-') ?><?= $row['ticket_url'] ? ($row['ticket_verified_at'] ? ' (checked)' : ' (NOT checked: not shown)') : '' ?></p>
<?php if (!$row['revoked_at']): ?>
<form method="post" action="<?= e(url('/admin/promotions')) ?>" class="inline"><?= $hidden ?><input type="hidden" name="booking" value="<?= $b ?>"><input type="hidden" name="action" value="approve"><button class="secondary">Approve</button></form>
<?php if ($row['ticket_url'] && !$row['ticket_verified_at']): ?><form method="post" action="<?= e(url('/admin/promotions')) ?>" class="inline"><?= $hidden ?><input type="hidden" name="booking" value="<?= $b ?>"><input type="hidden" name="action" value="verify_ticket"><button class="secondary">I checked the ticket link</button></form><?php endif; ?>
<form method="post" action="<?= e(url('/admin/promotions')) ?>" class="inline"><?= $hidden ?><input type="hidden" name="booking" value="<?= $b ?>"><input type="hidden" name="action" value="revoke"><button class="danger">Revoke</button></form>
<details><summary>Correct</summary><form method="post" action="<?= e(url('/admin/promotions')) ?>"><?= $hidden ?><input type="hidden" name="booking" value="<?= $b ?>"><input type="hidden" name="action" value="correct">
<label>Name to show<input name="promo_display_name" maxlength="40" value="<?= e($row['display_name']) ?>" required></label>
<?php for ($i = 1; $i <= 3; $i++): ?><label>Social link <?= $i ?><input name="promo_social_<?= $i ?>" type="url" maxlength="200" value="<?= e($socials[$i - 1] ?? '') ?>"></label><?php endfor; ?>
<label>Next show<input name="promo_next_show" maxlength="80" value="<?= e($row['next_show']) ?>"></label>
<label>Ticket link<input name="promo_ticket_url" type="url" maxlength="200" value="<?= e($row['ticket_url']) ?>"></label>
<button class="secondary">Save correction</button></form></details>
<form method="post" action="<?= e(url('/admin/promotions')) ?>" class="inline"><?= $hidden ?><input type="hidden" name="booking" value="<?= $b ?>"><input type="hidden" name="action" value="expiry"><label>Expire after the show (days)<input name="days" type="number" min="0" max="<?= PROMO_DAYS_MAX ?>" value="<?= PROMO_DAYS_DEFAULT ?>" inputmode="numeric"></label><button class="secondary">Set expiry</button></form>
<?php endif; ?>
</section>
<?php endforeach; ?>
