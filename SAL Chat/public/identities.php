<?php
function identityAllowed($owner,$identity): bool {
 $r=query('SELECT external_platform,external_id FROM accounts WHERE id=?',[$identity])->fetch(PDO::FETCH_ASSOC);
 if(!$r || !$r['external_platform'])return false;
 foreach(platformChoices($r['external_platform'],$owner) as $p)if((string)$p['id']===(string)$r['external_id'])return true;
 return false;
}
if($action==='identities'){
 $out=[['id'=>$id,'name'=>$me['name'],'type'=>'Profil']];$errors=[];
 foreach(['music'=>'Artist','video'=>'Channel'] as $platform=>$type){
  // Avoid terminating the whole menu when a platform is unavailable.
  $cfg=platformConfig($platform);$subject=query('SELECT suite_subject FROM accounts WHERE id=?',[$id])->fetchColumn();
  if(!$subject||!$cfg['key']){$errors[]=$platform;continue;}
  $path=$platform==='music'?'/api/agency/v1/social-profile/':'/internal/social-profile/';
  $ctx=stream_context_create(['http'=>['timeout'=>5,'follow_location'=>0,'header'=>"Authorization: Bearer ".$cfg['key']."\r\nAccept: application/json\r\n"]]);
  $raw=@file_get_contents($cfg['url'].$path.$subject,false,$ctx,0,8000000);$r=$raw?json_decode($raw,true):null;
  $rows=$r[$platform==='music'?'artists':'channels']??null;if(!is_array($rows)){$errors[]=$platform;continue;}
  foreach($rows as $p){$n=filter_var($p['id']??null,FILTER_VALIDATE_INT);if(!$n||$n<1)continue;$name=trim($p['title']??$p['name']??'');if(!$name)continue;
   $identity=query("INSERT INTO accounts(name,password_hash,suite_name,external_platform,external_id) VALUES (?,'!',?,?,?) ON CONFLICT(external_platform,external_id) DO UPDATE SET suite_name=excluded.suite_name RETURNING id",['identity:'.$platform.':'.$n,$name,$platform,$n])->fetchColumn();
   query('INSERT INTO chat_identity_access VALUES (?,?) ON CONFLICT DO NOTHING',[$id,$identity]);$out[]=['id'=>$identity,'name'=>$name,'type'=>$type];
  }
 }
 reply(['profiles'=>$out,'errors'=>$errors]);
}
if($action==='identity-switch'){
 $target=filter_var($data['identity']??null,FILTER_VALIDATE_INT);
 if(!$target||($target!=$id&&!identityAllowed($id,$target)))fail('Profil nicht berechtigt.',403);
 query('UPDATE sessions SET active_identity=? WHERE token=?',[$target==$id?null:$target,$hash]);reply(true);
}
