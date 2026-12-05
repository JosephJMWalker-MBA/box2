<?php
declare(strict_types=1);
// Public line-up (Issue #11 V6): only performers who opted in and whose promotion the host approved, while it
// is current. Nothing else about any booking appears here: no other names, no counts, no contact details.
$from = utc((new DateTimeImmutable())->modify('-6 hours'));
$to = utc((new DateTimeImmutable())->modify('+14 days'));
$rows = promotion_public($from, $to);
?>
<section class="page-heading"><p class="eyebrow">WHO'S UP</p><h1>The line-up.</h1>
<p>Performers listed here chose to be promoted. Watch live on <a href="https://www.twitch.tv/cantonrefinery">Twitch</a>.</p></section>
<?php if (!$rows): ?>
<section class="panel"><p>No performers are listed right now. <a href="<?= e(url('/book')) ?>">Book a set</a>.</p></section>
<?php else: ?>
<section class="panel"><ul class="lineup">
<?php foreach ($rows as $row): ?>
<li><h2><?= e($row['display_name']) ?></h2><p><?= e(local_label($row['start_at_utc'])) ?></p>
<?php if ($row['socials']): ?><p><?php foreach ($row['socials'] as $i => $link): $platform = promo_platform((string)parse_url($link, PHP_URL_HOST)) ?? 'Link'; ?><?= $i ? ' · ' : '' ?><a href="<?= e($link) ?>" rel="nofollow noopener noreferrer" target="_blank"><?= e($platform) ?></a><?php endforeach; ?></p><?php endif; ?>
<?php if ($row['next_show'] !== '' || $row['ticket_url'] !== ''): ?><p><?php if ($row['next_show'] !== ''): ?>Next show: <?= e($row['next_show']) ?><?php endif; ?><?php if ($row['ticket_url'] !== ''): ?><?= $row['next_show'] !== '' ? ' · ' : '' ?><a href="<?= e($row['ticket_url']) ?>" rel="nofollow noopener noreferrer" target="_blank">Tickets</a><?php endif; ?></p><?php endif; ?>
</li>
<?php endforeach; ?>
</ul></section>
<?php endif; ?>
