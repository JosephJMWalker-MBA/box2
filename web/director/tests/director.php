<?php
declare(strict_types=1);
// Director link tests, run inside a booking site with the add-on applied (web/director/overlay.py):
//   php tests/director.php
// Covers: additive migration that preserves existing bookings, envelope verification (signature, key revocation,
// audience/direction, expiry, replay), command queue (admin only, allow-list, confirmation, never late, handed
// over once), results, and output encoding of Jetson-reported text.
require dirname(__DIR__).'/app/bootstrap.php';
$directory=sys_get_temp_dir().'/box2-director-'.bin2hex(random_bytes(6));
mkdir($directory,0700,true);
$secret=random_bytes(32);$encoded=rtrim(strtr(base64_encode($secret),'+/','-_'),'=');
$settings=['storage_path'=>$directory,'secret'=>str_repeat('d',64),'environment'=>'local','mail_transport'=>'disabled','allow_bookings'=>true,'venue_public_enabled'=>true,
    'director_link_enabled'=>true,'director_link_keys'=>['k1'=>$encoded],'director_link_revoked'=>[]];
config($settings);
$_SERVER['REMOTE_ADDR']='127.0.0.1';$_SESSION=[];
$checks=0;
function check(bool $condition,string $label): void {global $checks;if(!$condition) throw new RuntimeException('FAIL: '.$label);$checks++;echo "PASS {$label}\n";}
function rejected(callable $work,string $reason,string $label): void {
    try {$work();} catch (DirectorRejected $e) {check($e->reason===$reason,$label.' ('.$e->reason.')');return;}
    check(false,$label);
}
function status_env(array $over=[],string $purpose='status',?string $secret=null,string $kid='k1'): string {
    global $settings;
    $now=time();
    $body=$over+['v'=>1,'typ'=>'status','aud'=>'box2-website','src'=>'jetson','id'=>bin2hex(random_bytes(16)),
        'iat'=>$now,'exp'=>$now+60,'status'=>['mode'=>'standby','mode_label'=>'Standby','gateway'=>['website_capabilities'=>['view.safe']]],'results'=>[]];
    $raw=json_encode($body,JSON_UNESCAPED_SLASHES);
    $key=$secret??base64_decode(strtr($settings['director_link_keys']['k1'],'-_','+/').'==');
    return json_encode(['kid'=>$kid,'body'=>$raw,'sig'=>hash_hmac('sha256',$raw,director_derive($key,$purpose))]);
}

// ---- migration: additive, idempotent, existing bookings untouched
foreach (glob(dirname(__DIR__).'/migrations/*.sql') as $file) {
    if (basename($file)==='004_director_link.sql') continue;
    db()->exec('CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)');
    db()->exec(file_get_contents($file));query('INSERT INTO schema_migrations VALUES (?,?)',[basename($file),utc()]);
}
$night=schedule_night('2030-10-11');$slot=availability($night)[0];
$booking=create_booking(['slot_id'=>$slot['id'],'stage_name'=>'Synthetic Comic','email'=>'synthetic@example.test',
    'performance_type'=>'standup','orientation_agreed'=>'1','orientation_version'=>BOX2_TERMS,'terms_agreed'=>'1','livestream_allowed'=>'1']);
$before=query('SELECT * FROM bookings')->fetchAll();$tablesBefore=query("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'director_%'")->fetchAll();
migrate();migrate();
check(query('SELECT * FROM bookings')->fetchAll()===$before,'migration 004 leaves existing bookings byte-identical');
check(query("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'director_%'")->fetchAll()===$tablesBefore,'no existing table definition changes');
check((int)query("SELECT count(*) FROM schema_migrations WHERE version='004_director_link.sql'")->fetchColumn()===1,'migration recorded once');

// ---- the queue: admin only, allow-list, confirmation
$_SESSION=[];
try {director_queue(['command'=>'view.standby']);check(false,'anonymous queue refused');} catch (RuntimeException $e) {check($e->getCode()===403,'anonymous queue refused');}
$_SESSION['admin']=true;$_SESSION['last_active']=time();
foreach (['shell','ptz.move','config.set','sessions.delete',''] as $bad) {
    try {director_queue(['command'=>$bad]);check(false,"unlisted command $bad refused");} catch (InvalidArgumentException) {check(true,"unlisted command '$bad' refused");}
}
try {director_queue(['command'=>'view.stage']);check(false,'on-air without confirmation refused');} catch (InvalidArgumentException) {check(true,'on-air command needs the confirmation');}
try {director_queue(['command'=>'timer.extend','minutes'=>'99']);check(false,'out-of-range argument refused');} catch (InvalidArgumentException) {check(true,'argument range enforced');}
foreach (['', str_repeat('x',141)] as $badText) {
    try {director_queue(['command'=>'message.add','text'=>$badText,'hours'=>'4']);check(false,'bad message length refused');} catch (InvalidArgumentException) {check(true,'message length enforced ('.strlen($badText).')');}
}
try {director_queue(['command'=>'message.add','text'=>'Hi','phase'=>'private','hours'=>'4']);check(false,'unknown phase refused');} catch (InvalidArgumentException) {check(true,'message phase allow-listed (no "private" phase)');}
$mid=director_queue(['command'=>'message.add','text'=>"Book at box2.yurrmom.com\r\n<script>",'phase'=>'house','hours'=>'6']);
$margs=json_decode(query('SELECT body FROM director_commands WHERE id=?',[$mid])->fetchColumn(),true)['args'];
check($margs==['text'=>'Book at box2.yurrmom.com <script>','phase'=>'house','hours'=>6],'message queued as one line; the Jetson does the character and link checks');
query("UPDATE director_commands SET state='expired' WHERE id=?",[$mid]);
$id=director_queue(['command'=>'view.private']);
$row=query('SELECT * FROM director_commands WHERE id=?',[$id])->fetch();
check($row['state']==='queued' && strlen($id)===32,'command queued');
$body=json_decode($row['body'],true);
check($body['typ']==='command' && $body['aud']==='box2-jetson' && $body['exp']-$body['iat']===DIRECTOR_TTL && $body['sub']==='host','signed command envelope fields');
check(hash_equals(hash_hmac('sha256',$row['body'],director_derive($secret,'command')),$row['sig']),'command signature uses the command-direction key');
check(str_contains($row['body'],'"args":{}'),'empty arguments are a JSON object');
check(str_starts_with((string)query("SELECT action FROM host_actions ORDER BY rowid DESC LIMIT 1")->fetchColumn(),'director_view.private'),'queueing is audited on the host desk');

// ---- the poll: verification
rejected(fn()=>director_poll('{not json'),'format','malformed poll');
rejected(fn()=>director_poll(status_env([],'status',random_bytes(32))),'signature','wrong secret');
rejected(fn()=>director_poll(status_env([],'command')),'signature','a command-direction signature is not a status');
rejected(fn()=>director_poll(status_env(['aud'=>'box2-jetson'])),'audience','wrong audience');
rejected(fn()=>director_poll(status_env(['iat'=>time()-200,'exp'=>time()-100])),'expired','expired status');
rejected(fn()=>director_poll(status_env(['exp'=>time()+3600])),'expired','status valid for too long');
rejected(fn()=>director_poll(status_env(['iat'=>time()+300,'exp'=>time()+330])),'expired','status from the future');
rejected(fn()=>director_poll(status_env([],'status',null,'k9')),'key','unknown key id');
$env=status_env();
$reply=director_poll($env);
check(count($reply['commands'])===1 && json_decode($reply['commands'][0]['body'],true)['id']===$id,'queued command handed to the Jetson');
check(query('SELECT state FROM director_commands WHERE id=?',[$id])->fetchColumn()==='delivered','marked delivered');
rejected(fn()=>director_poll($env),'replay','replayed status refused');
check(director_poll(status_env())['commands']===[],'a command is handed over once');

// ---- results and the never-late rule
director_poll(status_env(['results'=>[['id'=>$id,'ok'=>false,'reason'=>'capability<script>','message'=>'not permitted: <b>x</b>']]]));
$row=query('SELECT * FROM director_commands WHERE id=?',[$id])->fetch();
check($row['state']==='refused' && $row['result_reason']==='capabilityscript','refusal recorded, reason sanitized');
$late=director_queue(['command'=>'view.standby']);
query('UPDATE director_commands SET expires_at=? WHERE id=?',[time()+3,$late]);
check(director_poll(status_env())['commands']===[],'a command about to expire is never handed over');
check(query('SELECT state FROM director_commands WHERE id=?',[$late])->fetchColumn()==='expired','it is marked expired');

// ---- revocation
$settings['director_link_revoked']=['k1'];config($settings);
rejected(fn()=>director_poll(status_env()),'key','revoked key refused');
check(!director_enabled(),'with its only key revoked, the link is off');
$settings['director_link_revoked']=[];config($settings);

// ---- output encoding of Jetson-reported text on the page
director_poll(status_env(['status'=>['mode'=>'standby','mode_label'=>'<script>alert(1)</script>','service_running'=>true,
    'gateway'=>['website_capabilities'=>['view.safe']]]]));
$route='/admin/director';
ob_start();require dirname(__DIR__).'/app/views/director.php';$html=ob_get_clean();
check(str_contains($html,'&lt;script&gt;alert(1)&lt;/script&gt;') && !str_contains($html,'<script>alert'),'Jetson-reported text is escaped');
check(str_contains($html,'not permitted: &lt;b&gt;x&lt;/b&gt;'),'results are escaped');
check(preg_match('#value="view.standby">\s*<button class="secondary" >#',$html)===1,'granted command enabled');
check(str_contains($html,'box2-stream gateway grant website:host view.public'),'ungranted command explains the grant');
query("UPDATE director_status SET received_at=? WHERE id=1",[utc(new DateTimeImmutable('-10 minutes'))]);
ob_start();require dirname(__DIR__).'/app/views/director.php';$html=ob_get_clean();
check(str_contains($html,'No contact for 10 min') && !preg_match('#<button class="secondary" >#',$html),'stale contact disables every command');

// ---- Issue #11 Oration: programming profiles through the same queue
query("UPDATE director_status SET received_at=? WHERE id=1",[utc()]);
query("UPDATE director_commands SET state='expired' WHERE state IN ('queued','delivered')");
$args=fn(string $id): array => json_decode(query('SELECT body FROM director_commands WHERE id=?',[$id])->fetchColumn(),true);
foreach ([['profile'=>'Scripture'],['profile'=>'../x'],['profile'=>'']] as $bad) {
    try {director_queue(['command'=>'profile.select']+$bad);check(false,'bad profile id refused');} catch (InvalidArgumentException) {check(true,'profile id pattern enforced');}
}
$pid=director_queue(['command'=>'profile.select','profile'=>'scripture']);
check($args($pid)['cmd']==='profile.select' && $args($pid)['args']==['profile'=>'scripture'],'profile selection queued (a draft only)');
$sid=director_queue(['command'=>'profile.set','field'=>'speaker','value'=>"Ruth\r\nExample"]);
check($args($sid)['args']==['field'=>'speaker','value'=>'Ruth Example'],'a detail is one line; the Jetson checks it against the profile');
try {director_queue(['command'=>'profile.set','field'=>'speaker','value'=>str_repeat('x',201)]);check(false,'long value refused');} catch (InvalidArgumentException) {check(true,'detail length enforced');}
try {director_queue(['command'=>'profile.news.add','headline'=>'Council votes','kind'=>'reported','date'=>'2026-13-40']);check(false,'bad date refused');} catch (InvalidArgumentException) {check(true,'news date must be a real YYYY-MM-DD date');}
try {director_queue(['command'=>'profile.news.add','headline'=>'Council votes','kind'=>'rumour']);check(false,'unknown kind refused');} catch (InvalidArgumentException) {check(true,'news kind allow-listed');}
$nid=director_queue(['command'=>'profile.news.add','headline'=>'Council votes','kind'=>'reported','source'=>'AP','date'=>'2026-12-05']);
check($args($nid)['args']==['headline'=>'Council votes','kind'=>'reported','source'=>'AP','date'=>'2026-12-05'],'news item queued with its label');
$bid=director_queue(['command'=>'profile.begin.private','minutes'=>'20','audience'=>'public']);
check($args($bid)['cmd']==='profile.begin' && $args($bid)['args']==['audience'=>'private','minutes'=>20],'begin private: fixed audience cannot be overridden');
try {director_queue(['command'=>'profile.begin.public']);check(false,'on-air program without confirmation refused');} catch (InvalidArgumentException) {check(true,'beginning a program on air needs the confirmation');}
$gid=director_queue(['command'=>'profile.begin.public','confirm_public'=>'yes']);
check($args($gid)['args']==['audience'=>'public','confirm_public'=>true],'begin public carries the confirmation');
check(query('SELECT command FROM director_commands WHERE id=?',[$gid])->fetchColumn()==='profile.begin.public','the queue keeps the website button for its label');
query("UPDATE director_commands SET state='expired' WHERE state='queued'");
director_poll(status_env(['status'=>['mode'=>'public_stage','mode_label'=>'Public stage','service_running'=>true,
    'program'=>['profile'=>'scripture','label'=>'Scripture <reading>'],
    'profiles'=>[['id'=>'standup','label'=>'Stand-up comedy'],['id'=>'scripture','label'=>'Scripture reading']],
    'gateway'=>['website_capabilities'=>['view.safe','profile.manage']]]]));
ob_start();require dirname(__DIR__).'/app/views/director.php';$html=ob_get_clean();
check(str_contains($html,'Scripture &lt;reading&gt;'),'the program on air is shown, escaped');
check(str_contains($html,'<option value="scripture">Scripture reading</option>'),'profiles offered from the Jetson\'s catalog');
check(preg_match('#value="profile.select">.*?<button class="secondary" >#s',$html)===1,'profile.manage enables choosing a program');
check(str_contains($html,'box2-stream gateway grant website:host capture.private'),'beginning private practice also needs capture.private');
check(str_contains($html,'box2-stream gateway grant website:host view.public'),'beginning on air also needs view.public');
// ---- Issue #11 adaptive layouts: house programming through the same queue (layout.manage, never by default)
query("UPDATE director_commands SET state='expired' WHERE state='queued'");
query('DELETE FROM rate_limits'); // a new 10-minute window: this script queues more than one admin would
$hid=director_queue(['command'=>'layout.hold','segment'=>'chess_chill','minutes'=>'30']);
check($args($hid)['cmd']==='layout.hold' && $args($hid)['args']==['segment'=>'chess_chill','minutes'=>30],'hold queued with an allow-listed segment');
foreach ([['segment'=>'stage_first'],['segment'=>'../x'],['segment'=>'chess_chill','minutes'=>'721']] as $bad) {
    try {director_queue(['command'=>'layout.hold']+$bad);check(false,'bad hold refused');} catch (InvalidArgumentException) {check(true,'hold segment and minutes enforced');}
}
$gid2=director_queue(['command'=>'guide.add','text'=>"Chess & Chill at 4\r\nPM"]);
check($args($gid2)['args']==['text'=>'Chess & Chill at 4 PM'],'guide line queued as one line; the Jetson enforces 80 characters');
check($args(director_queue(['command'=>'layout.next']))['args']===[],'next segment takes no arguments');
query("UPDATE director_commands SET state='expired' WHERE state='queued'");
director_poll(status_env(['status'=>['mode'=>'standby','mode_label'=>'Standby','service_running'=>true,
    'gateway'=>['website_capabilities'=>['view.safe']]]]));
ob_start();require dirname(__DIR__).'/app/views/director.php';$html=ob_get_clean();
check(str_contains($html,'House programming'),'house programming group shown');
check(preg_match('#value="layout.hold">.*?<button class="secondary" disabled>#s',$html)===1,'layout controls disabled without layout.manage');
check(str_contains($html,'box2-stream gateway grant website:host layout.manage'),'the owner grant is named');
director_poll(status_env(['status'=>['mode'=>'standby','mode_label'=>'Standby','service_running'=>true,
    'gateway'=>['website_capabilities'=>['view.safe','layout.manage']]]]));
ob_start();require dirname(__DIR__).'/app/views/director.php';$html=ob_get_clean();
check(preg_match('#value="layout.hold">.*?<option value="position_study">.*?<button class="secondary" >#s',$html)===1,'layout.manage enables holding a segment');
echo "director checks: {$checks}\n";
