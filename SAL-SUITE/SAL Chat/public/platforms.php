<?php
function platformConfig($p) {
 if(!in_array($p,['music','video','social'],true)) fail('Unbekannte Plattform.',400);
 $s=settings(); $hosts=['music'=>'music','video'=>'videos','social'=>'social'];
 return ['url'=>$s['platform_'.$p.'_url']??('https://'.$hosts[$p].'.example.local'),'key'=>$s['platform_'.$p.'_key']??''];
}
function platformGet($p,$path) {
 $c=platformConfig($p); if(!$c['key']) fail('API-Key fehlt in der Verwaltung.',422);
 $ctx=stream_context_create(['http'=>['timeout'=>8,'follow_location'=>0,'header'=>"Authorization: Bearer ".$c['key']."\r\nAccept: application/json\r\n"]]);
 $raw=@file_get_contents($c['url'].$path,false,$ctx,0,8000000);
 $r=$raw?json_decode($raw,true):null;
 if(!is_array($r)) fail('Plattform nicht erreichbar oder API-Key ungültig.',502);
 return $r;
}
function platformChoices($p,$id) {
 $subject=query('SELECT suite_subject FROM accounts WHERE id=?',[$id])->fetchColumn();
 if(!$subject || !ctype_digit((string)$subject)) fail('Bitte zuerst SAL Suite verknüpfen.',403);
 if($p==='music') {$r=platformGet($p,'/api/agency/v1/social-profile/'.$subject);return $r['artists']??[];}
 if($p==='video') {$r=platformGet($p,'/internal/social-profile/'.$subject);return $r['channels']??[];}
 fail('Für diese Plattform ist noch keine Profil-API eingerichtet.',422);
}
