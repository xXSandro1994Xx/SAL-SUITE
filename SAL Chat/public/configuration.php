<?php
function settings(): array {
    return query('SELECT key,value FROM chat_settings')->fetchAll(PDO::FETCH_KEY_PAIR);
}
function mailReady(array $cfg): bool {
    return !empty($cfg['smtp_host']) && !empty($cfg['from']) && !empty($cfg['public_url']);
}
function sendMail(array $cfg,string $to,string $subject,string $body): void {
    require_once '/usr/share/php/libphp-phpmailer/autoload.php';
    $mail=new \PHPMailer\PHPMailer\PHPMailer(true);
    $mail->isSMTP();
    $mail->Host=$cfg['smtp_host'];
    $mail->Port=(int)$cfg['port'];
    $mail->SMTPSecure=$cfg['tls'];
    $mail->Timeout=5;
    $mail->SMTPAuth=!empty($cfg['smtp_user']);
    $mail->Username=$cfg['smtp_user'] ?? '';
    $mail->Password=$cfg['smtp_password'] ?? '';
    $mail->CharSet='UTF-8';
    $mail->setFrom($cfg['from'],'SAL Chat');
    $mail->addAddress($to);
    $mail->Subject=$subject;
    $mail->Body=$body;
    $mail->send();
}
function requestMailLink(array $cfg,string $email,string $purpose): void {
    $account=query("SELECT id,email FROM accounts WHERE lower(email)=lower(?) AND suite_name IS NULL
                    AND verified=?::boolean",[$email,$purpose==='reset'?'true':'false'])->fetch(PDO::FETCH_ASSOC);
    if (!$account || !mailReady($cfg)) return;
    $token=bin2hex(random_bytes(32));
    $digest=hash('sha256',$token);
    $sent=query("INSERT INTO chat_mail_tokens(account_id,purpose,digest) VALUES (?,?,?)
              ON CONFLICT(account_id,purpose) DO UPDATE SET digest=excluded.digest,created=now()
              WHERE chat_mail_tokens.created < now()-interval '2 minutes' RETURNING digest",[$account['id'],$purpose,$digest])->fetchColumn();
    if (!$sent) return;
    try {
        $subject=$purpose==='reset'?'Passwort zurücksetzen':'E-Mail-Adresse bestätigen';
        sendMail($cfg,$account['email'],$subject, $subject." (30 Minuten gültig):\n".rtrim($cfg['public_url'],'/').'/#'.$purpose.'='.$token);
    } catch (Throwable $e) {
        query('DELETE FROM chat_mail_tokens WHERE digest=?',[$digest]);
        error_log('SAL Chat: Mailversand fehlgeschlagen');
    }
}
function manageConfig(string $action,array $data): never {
    $cfg=settings();
    if ($action==='configuration') {
        foreach(['music','video','social'] as $p){$c=platformConfig($p);$cfg['platform_'.$p.'_url']=$c['url'];$cfg['platform_'.$p.'_has_key']=!empty($c['key']);unset($cfg['platform_'.$p.'_key']);}
        $cfg['has_password']=!empty($cfg['smtp_password']);
        unset($cfg['smtp_password']);
        reply(['settings'=>(object)$cfg,'groups'=>query('SELECT * FROM chat_groups ORDER BY name')->fetchAll(PDO::FETCH_ASSOC),
               'suite'=>rtrim((string)getenv('SUITE_PUBLIC_URL'),'/')]);
    }
    if ($action==='platform-save') {
        $p=$data['platform']??'';platformConfig($p);
        $url=rtrim(trim($data['url']??''),'/');$key=$data['key']??'';
        if(!filter_var($url,FILTER_VALIDATE_URL)||parse_url($url,PHP_URL_SCHEME)!=='https'||parse_url($url,PHP_URL_USER)||parse_url($url,PHP_URL_QUERY)||parse_url($url,PHP_URL_FRAGMENT)||parse_url($url,PHP_URL_PASS))fail('HTTPS-Basisadresse ohne Zugangsdaten oder Query angeben.',400);
        if(!is_string($key)||strlen($key)>4096||preg_match('/[\r\n]/',$key))fail('Ungültiger API-Key.',400);
        $values=['url'=>$url];if($key!==''||!empty($data['clear']))$values['key']=$key;
        global $db;$db->beginTransaction();foreach($values as $k=>$v)query('INSERT INTO chat_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',['platform_'.$p.'_'.$k,$v]);$db->commit();reply(true);
    }
    if ($action==='mail-test') {
        if (!mailReady($cfg) || !filter_var($data['email']??'',FILTER_VALIDATE_EMAIL)) fail('Mailserver und Empfänger prüfen.',400);
        try {sendMail($cfg,$data['email'],'SAL Chat: Testmail','Die SMTP-Einstellungen funktionieren.');}
        catch(Throwable $e){fail('Versand fehlgeschlagen. Server, TLS und Zugangsdaten prüfen.',502);}
        reply(true);
    }
    if ($action==='group-create' || $action==='group-rename') {
        $name=trim($data['name']??'');
        if (!$name || strlen($name)>100) fail('Gruppenname fehlt oder ist zu lang.',400);
        if ($action==='group-rename') {
            try {
                if (!query('UPDATE chat_groups SET name=? WHERE id=? RETURNING id',[$name,(int)$data['id']])->fetchColumn()) fail('Gruppe nicht gefunden.',404);
            } catch (PDOException $e) {if ($e->getCode()==='23505') fail('Gruppe existiert bereits.',409); throw $e;}
        } elseif (!query('INSERT INTO chat_groups(name) VALUES (?) ON CONFLICT DO NOTHING RETURNING id',[$name])->fetchColumn()) fail('Gruppe existiert bereits.',409);
        reply(true);
    }
    if ($action==='group-right') {
        if (!is_bool($data['send']??null) || !query('UPDATE chat_groups SET can_send=? WHERE id=? RETURNING id',[$data['send']?'true':'false',(int)$data['id']])->fetchColumn()) fail('Gruppe ungültig.',400);
        reply(true);
    }
    if ($action==='group-member') {
        $group=$data['group']?(int)$data['group']:null;
        if ($group && !query('SELECT id FROM chat_groups WHERE id=?',[$group])->fetchColumn()) fail('Unbekannte Gruppe.',400);
        if (!query('UPDATE accounts SET group_id=? WHERE id=? RETURNING id',[$group,(int)$data['account']])->fetchColumn()) fail('Unbekanntes Konto.',400);
        reply(true);
    }
    $values=[];
    foreach (['logo','contact','imprint','public_url','smtp_host','port','tls','smtp_user','smtp_password','from'] as $key) {
        $v=$data[$key]??'';
        if (!is_string($v) || strlen($v)>12000) fail('Ungültiger Einstellungswert.',400);
        if ($key==='smtp_password' && $v==='') continue;
        $values[$key]=$key==='smtp_password'?$v:trim($v);
    }
    foreach (['logo','public_url'] as $k) {
        if ($values[$k] && (!filter_var($values[$k],FILTER_VALIDATE_URL) || parse_url($values[$k],PHP_URL_SCHEME)!=='https')) fail('Eine HTTPS-Adresse angeben.',400);
    }
    if ($values['smtp_host'] && (!filter_var($values['smtp_host'],FILTER_VALIDATE_DOMAIN,FILTER_FLAG_HOSTNAME) ||
        !filter_var($values['from'],FILTER_VALIDATE_EMAIL) || !$values['public_url'] || !in_array($values['tls'],['tls','ssl'],true) ||
        !filter_var($values['port'],FILTER_VALIDATE_INT,['options'=>['min_range'=>1,'max_range'=>65535]]))) fail('SMTP-Host, Port, TLS, Absender und öffentliche Chat-Adresse prüfen.',400);
    global $db;
    $db->beginTransaction();
    foreach($values as $k=>$v) query('INSERT INTO chat_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',[$k,$v]);
    $db->commit();
    reply(true);
}
