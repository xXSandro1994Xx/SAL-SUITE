<?php
// This controller is included after authentication by api.php.
if (!isset($me,$action)) {http_response_code(404);exit;}
function safeLinks($links): array {
    if (!is_array($links) || count($links)>8) fail('Maximal acht Website-Links.',400);
    $out=[];
    foreach ($links as $url) {
        if (!is_string($url) || strlen($url)>2000 || !filter_var($url,FILTER_VALIDATE_URL) ||
            !in_array(parse_url($url,PHP_URL_SCHEME),['http','https'],true)) fail('Website-Link ungültig.',400);
        $out[]=$url;
    }
    return array_values(array_unique($out));
}
if ($action==='profile-choices') {
 $p=$_GET['platform']??'';$rows=platformChoices($p,$id);reply(array_map(fn($r)=>['id'=>$r['id'],'title'=>$r['title']??$r['name']],$rows));
}
if ($action==='profile-link' || $action==='profile-unlink') {
 $p=$data['platform']??'';if(!in_array($p,['music','video'],true))fail('Ungültige Plattform.',400);
 $db->beginTransaction();$c=json_decode(query('SELECT channel FROM accounts WHERE id=? FOR UPDATE',[$id])->fetchColumn(),true);$links=$c['platform_links']??[];
 if($action==='profile-link'){$n=(int)($data['number']??0);$ok=false;foreach(platformChoices($p,$id) as $r)if((int)$r['id']===$n)$ok=true;if(!$ok)fail('Profil nicht berechtigt.',403);$links[$p]=$n;}else unset($links[$p]);
 $c['platform_links']=(object)$links;if(($c['source']??'')===$p){$c['source']='';$c['number']=null;$c['imported']=[];}
 query('UPDATE accounts SET channel=?::jsonb WHERE id=?',[json_encode($c),$id]);$db->commit();reply(true);
}
if ($action==='profile-picture') {
    $pic=query('SELECT mime,content FROM chat_images WHERE account_id=? AND slot=?',[(int)($_GET['account']??0),$_GET['slot']??'avatar'])->fetch(PDO::FETCH_ASSOC);
    if (!$pic) fail('Bild nicht gefunden.',404);
    header('Content-Type: '.$pic['mime']);header('X-Content-Type-Options: nosniff');echo base64_decode($pic['content']);exit;
}
if ($action==='profile-image') {
    $slot=$data['slot']??'';
    if (!in_array($slot,['avatar','banner'],true)) fail('Ungültiger Bildtyp.',400);
    if (($data['remove']??false)===true) {query('DELETE FROM chat_images WHERE account_id=? AND slot=?',[$id,$slot]);reply(true);}
    $raw=base64_decode($data['image']??'',true);
    $info=$raw?@getimagesizefromstring($raw):false;
    if (!$info || strlen($raw)>2000000 || max($info[0],$info[1])>4096 || !in_array($info['mime'],['image/jpeg','image/png','image/webp'],true)) fail('Bitte ein Bild bis 2 MB und 4096 Pixel verwenden.',400);
    query('INSERT INTO chat_images VALUES (?,?,?,?) ON CONFLICT(account_id,slot) DO UPDATE SET mime=excluded.mime,content=excluded.content',[$id,$slot,$info['mime'],base64_encode($raw)]);
    reply(true);
}
if ($action==='profile-save' || $action==='profile-sync') {
    if ($action==='profile-save') {
        $handle=strtolower(trim($data['handle']??''));
        if ($handle!=='' && !preg_match('/^[a-z0-9_][a-z0-9_.-]{2,31}$/D',$handle)) fail('@Name: 3–32 Buchstaben, Ziffern, Punkt, Unter- oder Bindestrich.',400);
        $title=trim($data['title']??'');if(strlen($title)>200)fail('Titel zu lang.',400);
        $fields=['title'=>$title,'links'=>safeLinks($data['links']??[])];
        try {query('UPDATE accounts SET handle=?,channel=channel || ?::jsonb WHERE id=?',[$handle?:null,json_encode($fields),$id]);}
        catch(PDOException $e){if($e->getCode()==='23505')fail('Dieser @Name ist bereits vergeben.',409);throw $e;}
    } else {
        $source=$data['source']??'';$number=null;$result=[];
        if($source!=='') {
            $links=json_decode(query('SELECT channel FROM accounts WHERE id=?',[$id])->fetchColumn(),true)['platform_links']??[];
            $number=(int)($links[$source]??0);if(!$number)fail('Bitte zuerst ein Profil verknüpfen.',403);
            $allowed=false;foreach(platformChoices($source,$id) as $choice)if((int)$choice['id']===$number)$allowed=true;
            if(!$allowed)fail('Profil nicht mehr berechtigt.',403);
            $base=platformConfig($source)['url'];$video=$source==='video';
            $src=platformGet($source,($video?'/internal/public/channel-summary/':'/api/agency/v1/public-artists/').$number);
            $links=array_filter($src['links']??[],fn($u)=>is_string($u)&&filter_var($u,FILTER_VALIDATE_URL)&&in_array(parse_url($u,PHP_URL_SCHEME),['http','https'],true));
            $result=['title'=>$src['title']??$src['name']??'','links'=>array_slice(array_values($links),0,8)];
            foreach(['avatar','banner'] as $slot){$file=$src[$video?$slot:($slot==='avatar'?'profile_image_filename':'banner_image_filename')]??'';if($file)$result[$slot]=$base.($video?'/channels/'.$number.'/'.$slot:'/media/'.rawurlencode(basename($file)));}
        }
        query('UPDATE accounts SET channel=channel || ?::jsonb WHERE id=?',[json_encode(['source'=>$source,'number'=>$number?:null,'imported'=>$result]),$id]);
    }
    reply(true);
}
if ($action==='profile') {
    $byHandle=isset($_GET['handle']);
    $p=query('SELECT id,coalesce(suite_name,name) AS name,handle,channel,suite_subject IS NOT NULL AS linked FROM accounts WHERE '.($byHandle?'handle=?':'id=?'),[$byHandle?strtolower($_GET['handle']):(int)($_GET['account']??$id)])->fetch(PDO::FETCH_ASSOC);
    if(!$p)fail('Profil nicht gefunden.',404);
    $c=json_decode($p['channel'],true);$import=$c['imported']??[];unset($p['channel']);
    $p['title']=($c['title']??'')?:($import['title']??$p['name']);
    $p['links']=($c['links']??[])?:($import['links']??[]);
    $slots=query('SELECT slot FROM chat_images WHERE account_id=?',[$p['id']])->fetchAll(PDO::FETCH_COLUMN);
    foreach(['avatar','banner'] as $slot)$p[$slot]=in_array($slot,$slots,true)?'./api.php?action=profile-picture&account='.$p['id'].'&slot='.$slot:($import[$slot]??'');
    if($p['id']==$id)$p['settings']=['title'=>$c['title']??'','links'=>$c['links']??[],'source'=>$c['source']??'','number'=>$c['number']??'','platform_links'=>$c['platform_links']??(object)[],'suite'=>getenv('SUITE_PUBLIC_URL')?:''];
    reply($p);
}
if ($action==='spaces')reply(query('SELECT s.id,s.name,coalesce((SELECT json_agg(peer) FROM chat_space_members WHERE space_id=s.id),\'[]\')::text AS members FROM chat_spaces s WHERE owner=? ORDER BY s.id',[$id])->fetchAll(PDO::FETCH_ASSOC));
if ($action==='space-create'){
    $name=trim($data['name']??'');if(!$name||strlen($name)>80)fail('Space-Name fehlt oder ist zu lang.',400);
    $space=query('INSERT INTO chat_spaces(owner,name) VALUES (?,?) ON CONFLICT DO NOTHING RETURNING id',[$id,$name])->fetchColumn();
    if(!$space)fail('Dieser Space existiert bereits.',409);reply($space);
}
if ($action==='space-members'){
    $db->beginTransaction();
    $space=(int)$data['space'];
    if(!query('SELECT id FROM chat_spaces WHERE id=? AND owner=? FOR UPDATE',[$space,$id])->fetchColumn())fail('Space nicht gefunden.',404);
    query('DELETE FROM chat_space_members WHERE space_id=?',[$space]);
    foreach(array_unique($data['members']??[]) as $member)query('INSERT INTO chat_space_members SELECT ?,id FROM accounts WHERE id=? AND id<>?',[$space,(int)$member,$id]);
    $db->commit();reply(true);
}
if ($action==='profile-inboxes')reply(query('SELECT id,provider FROM chat_inboxes WHERE owner=? ORDER BY provider',[$id])->fetchAll(PDO::FETCH_ASSOC));
if ($action==='profile-inbox')reply(query('SELECT m.sender,m.body,m.received FROM chat_inbox_messages m JOIN chat_inboxes i ON i.id=m.inbox WHERE i.owner=? AND i.id=? ORDER BY m.id DESC LIMIT 100',[$id,(int)($_GET['inbox']??0)])->fetchAll(PDO::FETCH_ASSOC));
fail('Nicht gefunden.',404);
