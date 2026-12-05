<?php
declare(strict_types=1);
// Performer promotion tests (Issue #11 V6), run inside a booking site with the add-on applied
// (web/director/overlay.py):   php tests/promotion.php
// Covers: additive migration that preserves existing bookings, text and link validation (contact details, legal
// name, schemes, hosts, credentials, IPs), opt-in kept apart from the recording choices, nothing public before
// approval, ticket link only once checked, correction needs approval again, performer withdrawal, host revoke,
// expiry, cancelled and private bookings never promoted, the Jetson line-up (signed; no contact details) and
// output encoding on the public page.
require dirname(__DIR__).'/app/bootstrap.php';
$directory=sys_get_temp_dir().'/box2-promotion-'.bin2hex(random_bytes(6));
mkdir($directory,0700,true);
$secret=random_bytes(32);$encoded=rtrim(strtr(base64_encode($secret),'+/','-_'),'=');
config(['storage_path'=>$directory,'secret'=>str_repeat('p',64),'environment'=>'local','mail_transport'=>'disabled','allow_bookings'=>true,
    'venue_public_enabled'=>true,'base_url'=>'https://box2.example.test','director_link_enabled'=>true,'director_link_keys'=>['k1'=>$encoded],'director_link_revoked'=>[]]);
$_SERVER['REMOTE_ADDR']='127.0.0.1';$_SESSION=[];
$checks=0;
function check(bool $condition,string $label): void {global $checks;if(!$condition) throw new RuntimeException('FAIL: '.$label);$checks++;echo "PASS {$label}\n";}
function refused(callable $work,string $label,string $needle=''): void {
    try {$work();} catch (InvalidArgumentException $e) {check($needle===''||str_contains($e->getMessage(),$needle),$label);return;}
    check(false,$label);
}
function base(array $slot,array $over=[]): array {
    return $over+['slot_id'=>$slot['id'],'stage_name'=>'Synthetic Comic','email'=>'synthetic@example.test','performance_type'=>'standup',
        'orientation_agreed'=>'1','orientation_version'=>BOX2_TERMS,'terms_agreed'=>'1','livestream_allowed'=>'1'];
}
function row(string $id): array {return query('SELECT p.*,b.status FROM performer_promotions p JOIN bookings b ON b.id=p.booking_id WHERE p.booking_id=?',[$id])->fetch() ?: [];}

// ---- migration: additive; existing bookings untouched
foreach (glob(dirname(__DIR__).'/migrations/*.sql') as $file) {
    if (basename($file)==='005_performer_promotion.sql') continue;
    db()->exec('CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)');
    db()->exec(file_get_contents($file));query('INSERT INTO schema_migrations VALUES (?,?)',[basename($file),utc()]);
}
$night=schedule_night('2030-10-11');$slots=availability($night);
$old=create_booking(base($slots[0],['stage_name'=>'Earlier Booking']));
$before=query('SELECT * FROM bookings')->fetchAll();
$tablesBefore=query("SELECT name,sql FROM sqlite_master WHERE type='table' AND name!='performer_promotions'")->fetchAll();
migrate();migrate();
check(query('SELECT * FROM bookings')->fetchAll()===$before,'migration 005 leaves existing bookings byte-identical');
check(query("SELECT name,sql FROM sqlite_master WHERE type='table' AND name!='performer_promotions'")->fetchAll()===$tablesBefore,'no existing table definition changes');
check((int)query("SELECT count(*) FROM schema_migrations WHERE version='005_performer_promotion.sql'")->fetchColumn()===1,'migration 005 recorded once');
check(promotion_book(base($slots[1],['stage_name'=>'No Promo']))['promotion_link']===null,'no opt-in: no promotion row, booking as before');
check((int)query('SELECT count(*) FROM performer_promotions')->fetchColumn()===0,'opt-in is off by default');

// ---- validation: never contact details, legal names, non-https or odd links
$p=['promo_opt_in'=>'1','promo_display_name'=>'Synthetic Comic'];
refused(fn()=>promotion_input(['promo_opt_in'=>'1']),'a display name is required to opt in');
refused(fn()=>promotion_input(['promo_display_name'=>'Call 330-555-0100']+$p),'phone number in the name refused','Contact details');
refused(fn()=>promotion_input(['promo_next_show'=>'mail me: a.b@example.test']+$p),'email in the next-show line refused','Contact details');
refused(fn()=>promotion_input(['promo_next_show'=>'see www.example.test']+$p),'links in a text field refused');
refused(fn()=>promotion_input(['promo_display_name'=>'Jane Q Public','full_name'=>'Jane Q Public','stage_name'=>'JQ']+$p),'legal name refused when it differs from the stage name','legal name');
check(promotion_input(['promo_display_name'=>'JQ','full_name'=>'JQ','stage_name'=>'JQ']+$p)['display_name']==='JQ','a stage name that is also the legal name is the performer\'s choice');
refused(fn()=>promotion_input(['promo_display_name'=>str_repeat('x',41)]+$p),'display name length limited');
foreach (['http://instagram.com/x'=>'http','javascript:alert(1)'=>'javascript','https://user:pw@instagram.com/x'=>'credentials',
          'https://instagram.com:8443/x'=>'port','https://192.0.2.10/x'=>'ip','https://evil.example/x'=>'unknown host',
          'https://instagram.com.evil.example/x'=>'lookalike host','https://instagram.com/x"onmouseover=1'=>'quote',
          'https://instagram.com/'.str_repeat('a',200)=>'too long'] as $bad=>$why) {
    refused(fn()=>promotion_input(['promo_social_1'=>$bad]+$p),"social link refused: {$why}");
}
refused(fn()=>promotion_input(['promo_ticket_url'=>'http://tickets.example/x']+$p),'ticket link must be https');
$ok=promotion_input(['promo_social_1'=>'https://www.instagram.com/synthetic','promo_social_2'=>'https://www.instagram.com/synthetic',
    'promo_social_3'=>'https://bsky.app/profile/synthetic','promo_next_show'=>"Fri\r\nDec 12\x07 Akron",'promo_ticket_url'=>'https://tickets.example/e/1']+$p);
check($ok['socials']===['https://www.instagram.com/synthetic','https://bsky.app/profile/synthetic'],'duplicate links collapse; subdomains of known platforms pass');
check($ok['next_show']==='Fri Dec 12 Akron','control characters and line breaks become spaces');

// ---- booking with promotion: separate from recording, nothing public before approval
$promoFields=['promo_opt_in'=>'1','promo_display_name'=>'<b>Synthetic</b> & Co','promo_social_1'=>'https://www.tiktok.com/@synthetic',
    'promo_next_show'=>'Dec 12, Akron','promo_ticket_url'=>'https://tickets.example/e/1','full_name'=>'Legal Person','phone'=>'330-555-0100'];
refused(fn()=>promotion_book(base($slots[2],['promo_social_1'=>'http://bad.example']+$promoFields)),'a bad link refuses the whole booking');
check((int)query('SELECT count(*) FROM bookings WHERE slot_id=?',[$slots[2]['id']])->fetchColumn()===0,'no half-made booking after a refused promotion');
$res=promotion_book(base($slots[2],$promoFields));$id=(string)$res['booking']['id'];
check(is_string($res['promotion_link']) && preg_match('#/promotion\?token=[a-f0-9]{32}$#',$res['promotion_link'])===1,'withdrawal link returned once');
check($res['booking']['archive_allowed']==0 && $res['booking']['clips_allowed']==0,'promotion grants no recording permission');
$r=row($id);
check($r['approved_at']===null && (int)$r['opt_in']===1,'saved as awaiting approval');
check(!str_contains(json_encode($r),substr($res['promotion_link'],-32)) && $r['withdraw_hash']===hash('sha256',substr($res['promotion_link'],-32)),'only a hash of the withdrawal token is stored');
$from='2030-10-11T00:00:00Z';$to='2030-10-13T00:00:00Z';
check(promotion_public($from,$to)===[],'not public before the host approves');

// ---- host desk
$_SESSION=[];
try {promotion_admin(['booking'=>$id,'action'=>'approve']);check(false,'anonymous approve refused');} catch (RuntimeException $e) {check($e->getCode()===403,'anonymous approve refused');}
$_SESSION['admin']=true;$_SESSION['last_active']=time();
promotion_admin(['booking'=>$id,'action'=>'approve']);
$pub=promotion_public($from,$to);
check(count($pub)===1 && $pub[0]['display_name']==='<b>Synthetic</b> & Co','approved: public');
check($pub[0]['ticket_url']==='','ticket link hidden until the host checks it');
$json=json_encode($pub);
foreach (['Legal Person','synthetic@example.test','330-555-0100'] as $secretBit) check(!str_contains($json,$secretBit),"public data never carries {$secretBit}");
promotion_admin(['booking'=>$id,'action'=>'verify_ticket']);
check(promotion_public($from,$to)[0]['ticket_url']==='https://tickets.example/e/1','ticket link shown once checked');
promotion_admin(['booking'=>$id,'action'=>'correct','promo_display_name'=>'Synthetic','promo_social_1'=>'https://www.tiktok.com/@synthetic',
    'promo_next_show'=>'Dec 12, Akron','promo_ticket_url'=>'https://tickets.example/e/2']);
$r=row($id);
check($r['approved_at']===null && $r['ticket_verified_at']===null,'a correction needs approval again, and a changed ticket link a new check');
check(promotion_public($from,$to)===[],'corrected: not public until approved again');
promotion_admin(['booking'=>$id,'action'=>'approve']);
refused(fn()=>promotion_admin(['booking'=>$id,'action'=>'expiry','days'=>'91']),'expiry is bounded');
promotion_admin(['booking'=>$id,'action'=>'expiry','days'=>'0']);
check(row($id)['expires_at']===query('SELECT end_at_utc FROM show_nights WHERE id=?',[$night])->fetchColumn(),'expiry 0: ends with the show night');
check(!promotion_live(row($id),'2030-10-12T07:00:01Z') && promotion_live(row($id),'2030-10-12T05:00:00Z'),'an expired promotion is not live');

// ---- performer withdrawal and host revoke
refused(fn()=>promotion_withdraw(['token'=>str_repeat('0',32)]),'unknown withdrawal token refused');
refused(fn()=>promotion_withdraw(['token'=>'../../etc']),'malformed withdrawal token refused');
promotion_withdraw(['token'=>substr($res['promotion_link'],-32)]);
check(promotion_public($from,$to)===[] && row($id)['revoked_by']==='performer','withdrawn: gone at once');
refused(fn()=>promotion_admin(['booking'=>$id,'action'=>'approve']),'the host cannot re-approve a withdrawal','only the performer');
$res2=promotion_book(base($slots[3],['promo_opt_in'=>'1','promo_display_name'=>'Second Comic']));$id2=(string)$res2['booking']['id'];
promotion_admin(['booking'=>$id2,'action'=>'approve']);
check(count(promotion_public($from,$to))===1,'second performer public');
query("UPDATE bookings SET status='cancelled' WHERE id=?",[$id2]);
check(promotion_public($from,$to)===[],'a cancelled booking is never promoted');
query("UPDATE bookings SET status='booked' WHERE id=?",[$id2]);
promotion_admin(['booking'=>$id2,'action'=>'revoke']);
check(promotion_public($from,$to)===[] && row($id2)['revoked_by']==='host','host revoke: gone');

// ---- private rehearsals are never promoted
query("UPDATE slots SET visibility='private' WHERE id=?",[$slots[5]['id']]);
$priv=promotion_book(base($slots[5],['livestream_allowed'=>'','promo_opt_in'=>'1','promo_display_name'=>'Private Person']));
check($priv['booking']['consent_level']==='private' && $priv['promotion_link']===null && str_contains($priv['promotion_note'],'never promoted'),'private rehearsal: promotion not saved');

// ---- the Jetson line-up: tonight's public sets, names only where live, signed for "lineup"
$res3=promotion_book(base($slots[4],['promo_opt_in'=>'1','promo_display_name'=>'Third Comic','promo_social_1'=>'https://www.youtube.com/@third',
    'promo_ticket_url'=>'https://tickets.example/t3','full_name'=>'Hidden Legal','phone'=>'3305550199']));
$id3=(string)$res3['booking']['id'];
promotion_admin(['booking'=>$id3,'action'=>'approve']);
query("UPDATE bookings SET status='checked_in' WHERE id=?",[$id3]);
$start=(new DateTimeImmutable(query('SELECT start_at_utc FROM show_nights WHERE id=?',[$night])->fetchColumn()))->getTimestamp();
$rows=promotion_lineup_payload($start+60);
$refs=array_column($rows,'ref');
check(!in_array($priv['booking']['id'],$refs,true),'private bookings never reach the Jetson line-up');
$third=$rows[array_search($id3,$refs,true)];
check($third['name']==='Third Comic' && $third['checked_in']===true && $third['ticket_url']==='','checked-in, approved performer carries name; unchecked ticket withheld');
$anon=$rows[array_search($old['booking']['id'],$refs,true)];
check(!isset($anon['name']) && array_keys($anon)===['ref','allotted_s','checked_in','cancelled','start_epoch'],'no promotion: reference, length, check-in and cancellation only');
query("UPDATE bookings SET status='cancelled' WHERE id=?",[$id3]);
$gone=promotion_lineup_payload($start+60)[array_search($id3,$refs,true)];
check($gone['cancelled']===true && !isset($gone['name']),'a cancelled set is flagged, without its name');
query("UPDATE bookings SET status='performed' WHERE id=?",[$id3]);
check(!in_array($id3,array_column(promotion_lineup_payload($start+60),'ref'),true),'a performed set drops out of the line-up');
query("UPDATE bookings SET status='checked_in' WHERE id=?",[$id3]);
$all=json_encode($rows);
foreach (['Hidden Legal','3305550199','synthetic@example.test','Private Person','teleprompter'] as $bit) check(!str_contains($all,$bit),"line-up never carries {$bit}");
check(promotion_lineup_payload($start-86400)===[],'no line-up when no show night is near');
$env=director_lineup('k1',$start+60);
$body=json_decode($env['body'],true);
check($body['typ']==='lineup' && $body['aud']==='box2-jetson' && $body['exp']-$body['iat']<=120,'line-up envelope typed and short-lived');
check(hash_equals(hash_hmac('sha256',$env['body'],director_derive($secret,'lineup')),$env['sig']),'line-up signed with the lineup-direction key');
check(!hash_equals(hash_hmac('sha256',$env['body'],director_derive($secret,'command')),$env['sig']),'a line-up can never pass as a command');

// ---- the public page escapes everything
promotion_admin(['booking'=>$id3,'action'=>'correct','promo_display_name'=>'<script>x</script>','promo_social_1'=>'https://www.youtube.com/@third']);
promotion_admin(['booking'=>$id3,'action'=>'approve']);
query("UPDATE slots SET start_at_utc=? WHERE id=?",[utc((new DateTimeImmutable())->modify('+2 hours')),$slots[4]['id']]);
$notice='';ob_start();require dirname(__DIR__).'/app/views/lineup.php';$html=ob_get_clean();
check(str_contains($html,'&lt;script&gt;x&lt;/script&gt;') && !str_contains($html,'<script>x'),'public line-up escapes names');
check(str_contains($html,'rel="nofollow noopener noreferrer"') && str_contains($html,'>YouTube<'),'links labelled by platform, opened without referrer');
check(!str_contains($html,'Hidden Legal') && !str_contains($html,'example.test"'),'no legal names or contact on the public page');
echo "{$checks} promotion checks passed\n";
