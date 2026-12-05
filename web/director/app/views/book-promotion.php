<?php
declare(strict_types=1);
// Booking form, step 3 (Issue #11 V6): optional performer promotion. Included by book.php; uses its $posted
// and $value. Separate from the recording choices above it.
?>
<fieldset class="permissions promotion-opt-in"><legend>Promote me (optional, separate from recording)</legend>
<label class="check"><input type="checkbox" name="promo_opt_in" value="1" <?= flag($posted,'promo_opt_in')?'checked':'' ?>>List me on the public line-up, the stream's ticker and chat. Nothing is shown until the host approves it; you can withdraw at any time.</label>
<p>Never your legal name, email or phone. Links must be https:// on Instagram, TikTok, YouTube, X, Facebook, Threads, Twitch, Bluesky or Linktree. A ticket link is shown only after the host checks it. Promotion ends <?= (int)PROMO_DAYS_DEFAULT ?> days after your show unless the host changes it.</p>
<div class="field-grid"><label>Name to show (your stage name)<input name="promo_display_name" maxlength="40" value="<?= $value('promo_display_name') ?>"></label>
<label>Social link 1<input type="url" name="promo_social_1" maxlength="200" inputmode="url" value="<?= $value('promo_social_1') ?>"></label>
<label>Social link 2<input type="url" name="promo_social_2" maxlength="200" inputmode="url" value="<?= $value('promo_social_2') ?>"></label>
<label>Social link 3<input type="url" name="promo_social_3" maxlength="200" inputmode="url" value="<?= $value('promo_social_3') ?>"></label>
<label>Your next show (optional)<input name="promo_next_show" maxlength="80" value="<?= $value('promo_next_show') ?>"></label>
<label>Ticket link (optional)<input type="url" name="promo_ticket_url" maxlength="200" inputmode="url" value="<?= $value('promo_ticket_url') ?>"></label></div>
</fieldset>
