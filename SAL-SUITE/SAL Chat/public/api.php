<?php
declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
function reply(mixed $value, int $status = 200): never {
    http_response_code($status);
    echo json_encode($value, JSON_THROW_ON_ERROR);
    exit;
}
function fail(string $message, int $status): never { reply(['error' => $message], $status); }
try {
    $db = new PDO('pgsql:host=sal-chat-db;dbname=salchat', 'salchat', getenv('CHAT_DB_PASSWORD'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
    function query(string $sql, array $params = []): PDOStatement {
        global $db;
        $stmt = $db->prepare($sql);
        $stmt->execute($params);
        return $stmt;
    }
    $action = $_GET['action'] ?? '';
    require_once __DIR__.'/configuration.php';
    require_once __DIR__.'/platforms.php';
    $adminWrites=['platform-save','config-save','mail-test','group-create','group-rename','group-member','group-right'];
    $post = in_array($action, [...$adminWrites,'identity-switch','profile-link','profile-unlink','profile-save','profile-sync','profile-image','space-create','space-members','mail-request','mail-confirm','mail-notify','login','register','logout','send','suite-finish','revoke'], true);
    if ($_SERVER['REQUEST_METHOD'] !== ($post ? 'POST' : 'GET')) fail('Methode nicht erlaubt.',405);
    if ($post) {
        if (($_SERVER['CONTENT_TYPE'] ?? '') !== 'application/json') fail('JSON erwartet.',415);
        $limit=$action==='profile-image'?2800000:32768;
        $raw = file_get_contents('php://input', false, null, 0, $limit+1);
        if (strlen($raw) > $limit) fail('Eingabe zu lang.',413);
        $data = json_decode($raw,true);
        if (!is_array($data)) fail('Ungültige Eingabe.',400);
    }
    $cookie = ['path'=>'/', 'httponly'=>true, 'secure'=>true, 'samesite'=>'Strict'];
    function issueSession(int $id, bool $admin = false): void {
        global $cookie;
        $token = bin2hex(random_bytes(32));
        $ttl = $admin ? 43200 : 2592000;
        query('DELETE FROM sessions WHERE expires <= now()');
        query("INSERT INTO sessions(token,account_id,chat_admin,expires) VALUES (?,?,?,now()+?::integer*interval '1 second')",
              [hash('sha256',$token),$id,$admin ? 'true' : 'false',$ttl]);
        setcookie('sal_chat',$token,$cookie + ['expires'=>time()+$ttl]);
    }
    if ($action === 'suite-start' || $action === 'suite-finish') {
        session_name('sal_chat_login');
        session_start(['use_strict_mode'=>1,'cookie_secure'=>1,'cookie_httponly'=>1,'cookie_samesite'=>'Lax']);
        if ($action === 'suite-start') {
            $base = rtrim((string)getenv('SUITE_PUBLIC_URL'),'/');
            if (!filter_var($base,FILTER_VALIDATE_URL) || parse_url($base,PHP_URL_SCHEME)!=='https') {
                fail('Suite-Login nicht eingerichtet: SAL_PUBLIC_URL für den Chat setzen.',503);
            }
            $prefix = ($_SERVER['HTTP_X_FORWARDED_PREFIX'] ?? '') === '/SALChat' ? 'p' : '';
            $_SESSION['state'] = bin2hex(random_bytes(32));
            $_SESSION['until'] = time()+600;
            unset($_SESSION['link']);
            if (($_GET['link']??'')==='1') {
                $sessionHash=hash('sha256',$_COOKIE['sal_chat']??'');
                if (!query('SELECT 1 FROM sessions WHERE token=? AND expires>now()',[$sessionHash])->fetchColumn()) fail('Bitte zuerst im Chat anmelden.',401);
                $_SESSION['link']=$sessionHash;
            }
            header('Location: '.$base.'/agency/chat-login?state='.$prefix.$_SESSION['state'],true,303);
            exit;
        }
        $state = $_SESSION['state'] ?? '';
        if (!$state || ($_SESSION['until'] ?? 0)<time()) fail('Bitte die Suite-Anmeldung erneut starten.',401);
        $context = stream_context_create(['http'=>['method'=>'POST','timeout'=>5,'follow_location'=>0,
            'header'=>'Content-Type: application/x-www-form-urlencoded',
            'content'=>http_build_query(['ticket'=>$data['ticket'] ?? ''])]]);
        $response = @file_get_contents('http://suite:8081/agency/chat-identity',false,$context);
        if ($response===false && empty($http_response_header)) fail('Suite derzeit nicht erreichbar.',503);
        $identity = json_decode($response ?: '',true);
        if (!is_array($identity) || !hash_equals($state,$identity['state'] ?? '') || !ctype_digit($identity['id'] ?? '')) {
            fail('Suite-Anmeldung ungültig oder abgelaufen.',401);
        }
        unset($_SESSION['state'],$_SESSION['until']);
        // The colon is not allowed in local login names. Never link by display name.
        $db->beginTransaction();
        query('SELECT pg_advisory_xact_lock(?::bigint)',[$identity['id']]);
        $id=query('SELECT id FROM accounts WHERE suite_subject=?',[$identity['id']])->fetchColumn();
        if (isset($_SESSION['link'])) {
            $local=query('SELECT a.id FROM sessions s JOIN accounts a ON a.id=s.account_id WHERE s.token=? AND s.expires>now() AND (a.suite_subject IS NULL OR a.suite_subject=?) FOR UPDATE OF a',[$_SESSION['link'],$identity['id']])->fetchColumn();
            if (!$local || !hash_equals($_SESSION['link'],hash('sha256',$_COOKIE['sal_chat']??'')) || ($id && $local!=$id)) {
                $db->rollBack();fail('Verknüpfung nicht möglich: Sitzung abgelaufen oder Konto bereits anderweitig verbunden.',409);
            }
            $id=$local;
        }
        unset($_SESSION['link']);
        if ($id) query('UPDATE accounts SET suite_subject=?,suite_name=? WHERE id=?',[$identity['id'],$identity['name'],$id]);
        else $id=query('INSERT INTO accounts(name,password_hash,suite_name,suite_subject) VALUES (?,?,?,?) RETURNING id',['suite:'.$identity['id'],'!',$identity['name'],$identity['id']])->fetchColumn();
        issueSession((int)$id,$identity['admin']===true);
        $db->commit();
        reply(true);
    }
    if ($action==='public-settings') {
        $cfg=settings();
        reply(['logo'=>$cfg['logo']??'', 'contact'=>$cfg['contact']??'', 'imprint'=>$cfg['imprint']??'', 'mail'=>mailReady($cfg)]);
    }
    if ($action==='mail-request') {
        $purpose=$data['purpose']??'';
        if (!in_array($purpose,['reset','activate'],true) || !filter_var($data['email']??'',FILTER_VALIDATE_EMAIL)) fail('E-Mail-Adresse prüfen.',400);
        requestMailLink(settings(),$data['email'],$purpose);
        reply(true);
    }
    if ($action==='mail-confirm') {
        $purpose=$data['purpose']??'';
        $pass=$data['password']??'';
        if (!in_array($purpose,['reset','activate'],true) || !is_string($pass) ||
            ($purpose==='reset' && (strlen($pass)<12 || strlen($pass)>72 || str_contains($pass,"\0")))) fail('Passwort muss 12–72 Bytes lang sein.',400);
        $db->beginTransaction();
        $account=query("DELETE FROM chat_mail_tokens WHERE digest=? AND purpose=? AND created>now()-interval '30 minutes' RETURNING account_id",
                       [hash('sha256',$data['token']??''),$purpose])->fetchColumn();
        if (!$account) { $db->rollBack(); fail('Link ungültig oder abgelaufen.',400); }
        if ($purpose==='activate') query('UPDATE accounts SET verified=true WHERE id=?',[$account]);
        else {
            query('UPDATE accounts SET password_hash=? WHERE id=?',[password_hash($pass,PASSWORD_DEFAULT),$account]);
            query('DELETE FROM sessions WHERE account_id=?',[$account]);
        }
        $db->commit();
        reply(true);
    }
    if ($action === 'register' || $action === 'login') {
        $name = strtolower(trim((string)($data['name'] ?? '')));
        $pass = $data['password'] ?? '';
        if (!preg_match('/^[a-z0-9._-]{3,32}$/D',$name) || !is_string($pass) || strlen($pass)>72 || str_contains($pass,"\0")) fail('Name oder Passwort ungültig.',400);
        if ($action === 'register') {
            if (!hash_equals(getenv('CHAT_INVITE'), (string)($data['invite'] ?? ''))) fail('Einladungscode ungültig.',403);
            if (strlen($pass)<12) fail('Mindestens 12 Zeichen für das Passwort verwenden.',400);
            $cfg=settings();
            $email=mailReady($cfg)?strtolower(trim($data['email']??'')):null;
            if ($email!==null && !filter_var($email,FILTER_VALIDATE_EMAIL)) fail('Gültige E-Mail-Adresse erforderlich.',400);
            $id = query('INSERT INTO accounts(name,password_hash,email) VALUES (?,?,?) ON CONFLICT DO NOTHING RETURNING id',[$name,password_hash($pass,PASSWORD_DEFAULT),$email])->fetchColumn();
            if (!$id) fail('Name oder E-Mail-Adresse bereits vergeben.',409);
            if ($email!==null) {requestMailLink($cfg,$email,'activate');reply(['activation'=>true]);}
        } else {
            $account = query('SELECT * FROM accounts WHERE name=?',[$name])->fetch(PDO::FETCH_ASSOC);
            if (!$account || !password_verify($pass,$account['password_hash'])) fail('Anmeldung fehlgeschlagen.',401);
            if ($account['email'] && !$account['verified']) fail('Bitte zuerst die E-Mail-Adresse bestätigen.',403);
            $id = $account['id'];
        }
        issueSession((int)$id);
        reply(['name'=>$name]);
    }
    $hash = hash('sha256',$_COOKIE['sal_chat'] ?? '');
    $me = query('SELECT a.id,coalesce(a.suite_name,a.name) AS name,s.chat_admin,s.active_identity,a.verified,a.notify FROM sessions s JOIN accounts a ON a.id=s.account_id WHERE s.token=? AND s.expires>now()',[$hash])->fetch(PDO::FETCH_ASSOC);
    if (!$me) fail('Bitte anmelden.',401);
    $id = $me['id'];
    require __DIR__.'/identities.php';
    $owner=$id;
    if ($me['active_identity'] && in_array($action,['me','contacts','history','send','spaces','space-create','space-members','profile-inboxes','profile-inbox'],true)) {
        if ($action!=='me' && !identityAllowed($owner,$me['active_identity'])) fail('Profil nicht mehr berechtigt. Bitte Profil wechseln.',403);
        $id=$me['active_identity'];
        $me['id']=$id;$me['name']=query('SELECT suite_name FROM accounts WHERE id=?',[$id])->fetchColumn();
    }
    if (str_starts_with($action,'profile') || str_starts_with($action,'space')) require __DIR__.'/profiles.php';
    if ($action === 'me') reply($me);
    if ($action==='configuration' || in_array($action,$adminWrites,true)) {
        if ($me['chat_admin']!==true) fail('Keine Adminrechte.',403);
        manageConfig($action,$data??[]);
    }
    if ($action==='mail-notify') {
        if (!$me['verified']) fail('Bestätigte E-Mail erforderlich.',400);
        query('UPDATE accounts SET notify=? WHERE id=?',[($data['enabled']??false)===true?'true':'false',$id]);
        reply(true);
    }
    if ($action === 'admin' || $action === 'revoke') {
        if ($me['chat_admin'] !== true) fail('Keine Adminrechte.',403);
        if ($action === 'admin') reply(query("SELECT a.id,a.group_id,coalesce(a.suite_name,a.name) AS name,
            CASE WHEN suite_name IS NULL THEN 'Lokal' ELSE 'SAL Suite' END AS source,
            count(s.token) AS sessions FROM accounts a LEFT JOIN sessions s ON s.account_id=a.id
            AND s.expires>now() GROUP BY a.id ORDER BY lower(coalesce(a.suite_name,a.name)),a.id")->fetchAll(PDO::FETCH_ASSOC));
        $target = filter_var($data['account'] ?? null,FILTER_VALIDATE_INT);
        if (!$target || $target==(int)$id) fail('Anderes Konto auswählen.',400);
        query('DELETE FROM sessions WHERE account_id=?',[$target]);
        reply(true);
    }
    if ($action === 'logout') {
        query('DELETE FROM sessions WHERE token=?',[$hash]);
        setcookie('sal_chat','',$cookie + ['expires'=>1]);
        reply(true);
    }
    if ($action === 'contacts') reply(query('SELECT a.id,coalesce(a.suite_name,a.name) AS name,(a.suite_name IS NOT NULL) AS suite,EXISTS(SELECT 1 FROM chat_images i WHERE i.account_id=a.id AND i.slot=\'avatar\') AS has_avatar,a.channel#>>\'{imported,avatar}\' AS remote_avatar,m.body AS preview FROM accounts a LEFT JOIN LATERAL (SELECT body,id FROM messages WHERE least(sender,recipient)=least(?::integer,a.id) AND greatest(sender,recipient)=greatest(?::integer,a.id) ORDER BY id DESC LIMIT 1) m ON true WHERE a.id<>? ORDER BY m.id DESC NULLS LAST,a.name',[$id,$id,$id])->fetchAll(PDO::FETCH_ASSOC));
    if (!in_array($action,['history','send'],true)) fail('Nicht gefunden.',404);
    $peer = filter_var($data['peer'] ?? $_GET['peer'] ?? null,FILTER_VALIDATE_INT);
    if (!$peer || $peer==(int)$id || !query('SELECT 1 FROM accounts WHERE id=?',[$peer])->fetchColumn()) fail('Kontakt nicht gefunden.',404);
    if ($action === 'send') {
        if (query('SELECT 1 FROM accounts a JOIN chat_groups g ON g.id=a.group_id WHERE a.id=? AND NOT g.can_send',[$owner])->fetchColumn()) fail('Deine Gruppe darf nur lesen.',403);
        $body=trim((string)($data['body'] ?? ''));
        if ($body==='' || strlen($body)>16000) fail('Nachricht leer oder zu lang.',400);
        query('INSERT INTO messages(sender,recipient,body) VALUES (?,?,?)',[$id,$peer,$body]);
        $to=query('SELECT email FROM accounts WHERE id=? AND verified AND notify',[$peer])->fetchColumn();
        if ($to) {
            $cfg=settings();
            if (mailReady($cfg)) try {sendMail($cfg,$to,'Neue Nachricht in SAL Chat','Eine neue Nachricht wartet auf dich: '.$cfg['public_url']);}
            catch(Throwable $e){error_log('SAL Chat: Benachrichtigung nicht zugestellt');}
        }
        reply(true,201);
    }
    $before = filter_var($_GET['before'] ?? PHP_INT_MAX,FILTER_VALIDATE_INT);
    if (!$before) fail('Ungültige Position.',400);
    reply(array_reverse(query('SELECT id,sender,body,sent_at FROM messages WHERE least(sender,recipient)=least(?::integer,?::integer) AND greatest(sender,recipient)=greatest(?::integer,?::integer) AND id<? ORDER BY id DESC LIMIT 100',[$id,$peer,$id,$peer,$before])->fetchAll(PDO::FETCH_ASSOC)));
} catch (Throwable $e) {
    error_log('SAL Chat API: '.get_class($e).' '.$e->getCode());
    fail('Server derzeit nicht verfügbar.',503);
}
