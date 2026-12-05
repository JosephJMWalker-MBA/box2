<?php
declare(strict_types=1);
// The performer's own withdrawal link (Issue #11 V6). Withdrawing is immediate and needs no sign-in.
?>
<section class="page-heading"><p class="eyebrow">YOUR PROMOTION</p><h1>Withdraw promotion.</h1>
<p>This removes your name and links from the public line-up, the stream and chat. Your booking and your recording choices do not change.</p></section>
<?php if (!$notice): ?>
<form method="post" class="panel" action="<?= e(url('/promotion')) ?>"><input type="hidden" name="csrf" value="<?= e(csrf()) ?>">
<input type="hidden" name="token" value="<?= e(is_string($_GET['token'] ?? null) ? substr($_GET['token'], 0, 64) : '') ?>">
<button class="button">Withdraw my promotion</button></form>
<?php endif; ?>
