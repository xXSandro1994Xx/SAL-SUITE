<#
==============================================================================
SAL Suite - Windows PowerShell Verwaltung & Einrichtung
------------------------------------------------------------------------------
Zweck dieses Skripts:
  Bietet unter Windows dieselben Befehle wie die Linux-Skripte:
    .\sal-suite.ps1 setup    -> Interaktive Ersteinrichtung (.env, NetBIOS/Domain, Test-Admin)
    .\sal-suite.ps1 start    -> Startet alle 8 SAL-Plattformen
    .\sal-suite.ps1 stop     -> Stoppt alle Container sauber (Volumes bleiben erhalten)
    .\sal-suite.ps1 restart  -> Startet alle Container neu
    .\sal-suite.ps1 status   -> Zeigt Container-Status, IP, NetBIOS-Name (SAL-SUITE) & URLs
    .\sal-suite.ps1 logs     -> Zeigt Live-Logs
    .\sal-suite.ps1 update   -> Führt Git Pull, Rebuild und Neustart ohne Datenverlust aus
==============================================================================
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet("setup", "start", "stop", "restart", "status", "logs", "update", "uninstall")]
    [string]$Action = "status",

    [Parameter(Position = 1)]
    [string]$Service = ""
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function New-RandomSecret {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
}

function Get-LocalLanIp {
    try {
        $ip = (Get-NetIPAddress -AddressFamily IPv4 |
            Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
            Select-Object -First 1 -ExpandProperty IPAddress)
        if ($ip) { return $ip }
    } catch {}
    return "127.0.0.1"
}

function Read-DotEnv {
    $map = @{}
    if (Test-Path ".env") {
        Get-Content ".env" | ForEach-Object {
            if ($_ -match '^\s*([^#=]+?)\s*=\s*(.*)\s*$') {
                $map[$matches[1]] = $matches[2]
            }
        }
    }
    return $map
}

function Show-ConnectionInfo {
    $cfg = Read-DotEnv
    $nb  = if ($cfg["SAL_NETBIOS_NAME"]) { $cfg["SAL_NETBIOS_NAME"] } else { "SAL-SUITE" }
    $ip  = if ($cfg["SAL_SERVER_IP"]) { $cfg["SAL_SERVER_IP"] } else { Get-LocalLanIp }
    $pub = if ($cfg["SAL_PUBLIC_URL"]) { $cfg["SAL_PUBLIC_URL"] } else { "https://sal-suite" }
    Write-Host "------------------------------------------------------------------" -ForegroundColor Cyan
    Write-Host "  Server-IP:        $ip"
    Write-Host "  NetBIOS-Name:     $nb"
    Write-Host "  SAL Agency:       $pub/"
    Write-Host "  SAL SSO:          $(if ($cfg['SAL_SSO_URL']) { $cfg['SAL_SSO_URL'] } else { "$pub/sso" })"
    Write-Host "  SAL Videos:       $(if ($cfg['SAL_VIDEO_PUBLIC_URL']) { $cfg['SAL_VIDEO_PUBLIC_URL'] } else { "$pub/SALVideos" })/"
    Write-Host "  SAL Music:        $(if ($cfg['SAL_MUSIC_PUBLIC_URL']) { $cfg['SAL_MUSIC_PUBLIC_URL'] } else { "$pub/SALMUSIC" })/"
    Write-Host "  SAL Chat:         $(if ($cfg['CHAT_PUBLIC_URL']) { $cfg['CHAT_PUBLIC_URL'] } else { "$pub/SALChat" })/"
    Write-Host "  SAL Cloud:        $(if ($cfg['SAL_CLOUD_PUBLIC_URL']) { $cfg['SAL_CLOUD_PUBLIC_URL'] } else { "$pub/SALCloud" })/"
    Write-Host "  SAL Pictures:     $(if ($cfg['SAL_PHOTOS_PUBLIC_URL']) { $cfg['SAL_PHOTOS_PUBLIC_URL'] } else { "$pub/SALPhotos" })/"
    Write-Host "  SAL Social:       $(if ($cfg['SAL_SOCIAL_PUBLIC_URL']) { $cfg['SAL_SOCIAL_PUBLIC_URL'] } else { "$pub/SALSocial" })/"
    Write-Host "------------------------------------------------------------------" -ForegroundColor Cyan
}

if ($Action -eq "uninstall") {
    Write-Host "WARNUNG: Alle SAL Suite Container, Volumes (Datenbanken/Dateien) und .env werden gelöscht!" -ForegroundColor Red
    $confirm = Read-Host "Zum Bestätigen exakt 'LOESCHEN' eingeben"
    if ($confirm -ne "LOESCHEN") { Write-Host "Abgebrochen."; exit 0 }
    $rmImg = Read-Host "Auch lokal gebaute Docker-Images entfernen? (j/N)"
    if (Test-Path ".env") {
        if ($rmImg -match '^[jJyY]$') { docker compose down -v --remove-orphans --rmi local }
        else { docker compose down -v --remove-orphans }
    }
    Remove-Item -Path ".env", "nginx\subdomains.conf" -Force -ErrorAction SilentlyContinue
    Remove-Item -Path "data" -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] SAL Suite vollständig zurückgesetzt. Neu einrichten mit: .\sal-suite.ps1 setup" -ForegroundColor Green
    exit 0
}

if ($Action -eq "setup") {
    Write-Host "==================================================================" -ForegroundColor Green
    Write-Host "  SAL Suite - Einrichtung (Windows PowerShell)" -ForegroundColor Green
    Write-Host "==================================================================" -ForegroundColor Green

    $detectedIp = Get-LocalLanIp
    $nb = Read-Host "NetBIOS-Name des Servers [SAL-SUITE]"
    if ([string]::IsNullOrWhiteSpace($nb)) { $nb = "SAL-SUITE" }

    $ip = Read-Host "Erkannte Server-IP [$detectedIp]"
    if ([string]::IsNullOrWhiteSpace($ip)) { $ip = $detectedIp }

    $httpPort = Read-Host "HTTP-Port [80]"
    if ([string]::IsNullOrWhiteSpace($httpPort)) { $httpPort = "80" }

    $httpsPort = Read-Host "HTTPS-Port [443]"
    if ([string]::IsNullOrWhiteSpace($httpsPort)) { $httpsPort = "443" }
    $portSuffix = if ($httpsPort -ne "443") { ":$httpsPort" } else { "" }

    Write-Host ""
    Write-Host "Routing-Modus:"
    Write-Host "  1) NetBIOS / LAN-IP ($nb / $ip) -> Pfad-URLs (/SALCloud/, /SALPhotos/, ...)"
    Write-Host "  2) Echte Domain OHNE Subdomains (Pfad-URLs + Subdomain-Vorlage reserviert)"
    Write-Host "  3) Echte Domain MIT Subdomains (agency., sso., videos., music., chat., cloud., photos., social.)"
    $mode = Read-Host "Auswahl [1]"
    if ([string]::IsNullOrWhiteSpace($mode)) { $mode = "1" }

    $mainDomain = ""
    $useSub = "false"
    $cookieDomain = ""
    $cookieSecure = "false"
    $streamHost = $ip

    if ($mode -eq "2" -or $mode -eq "3") {
        $mainDomain = (Read-Host "Hauptdomain eingeben (z. B. example.com)") -replace '^https?://', '' -replace '/.*$', ''
        if ([string]::IsNullOrWhiteSpace($mainDomain)) { $mode = "1" }
    }

    if ($mode -eq "3" -and $mainDomain) {
        $useSub = "true"
        $pubUrl = "https://agency.$mainDomain$portSuffix"
        $ssoUrl = "https://sso.$mainDomain$portSuffix"
        $vidUrl = "https://videos.$mainDomain$portSuffix"
        $musUrl = "https://music.$mainDomain$portSuffix"
        $chtUrl = "https://chat.$mainDomain$portSuffix"
        $cldUrl = "https://cloud.$mainDomain$portSuffix"
        $phoUrl = "https://photos.$mainDomain$portSuffix"
        $socUrl = "https://social.$mainDomain$portSuffix"
        $cookieDomain = ".$mainDomain"
        $cookieSecure = "true"
        $streamHost = "videos.$mainDomain"
    } elseif ($mode -eq "2" -and $mainDomain) {
        $pubUrl = "https://$mainDomain$portSuffix"
        $ssoUrl = "$pubUrl/sso"
        $vidUrl = "$pubUrl/SALVideos"
        $musUrl = "$pubUrl/SALMUSIC"
        $chtUrl = "$pubUrl/SALChat"
        $cldUrl = "$pubUrl/SALCloud"
        $phoUrl = "$pubUrl/SALPhotos"
        $socUrl = "$pubUrl/SALSocial"
        $cookieSecure = "true"
        $streamHost = $mainDomain
    } else {
        $nbLower = $nb.ToLowerInvariant()
        $pubUrl = "https://$nbLower$portSuffix"
        $ssoUrl = "$pubUrl/sso"
        $vidUrl = "$pubUrl/SALVideos"
        $musUrl = "$pubUrl/SALMUSIC"
        $chtUrl = "$pubUrl/SALChat"
        $cldUrl = "$pubUrl/SALCloud"
        $phoUrl = "$pubUrl/SALPhotos"
        $socUrl = "$pubUrl/SALSocial"
    }

    $videoWebRtcUrl = if ($useSub -eq "true") { "$vidUrl/media-webrtc/" } else { "$pubUrl/MediaWebRTC/" }

    $adminUser = Read-Host "Test-Admin Benutzername [admin]"
    if ([string]::IsNullOrWhiteSpace($adminUser)) { $adminUser = "admin" }
    $defAdminPass = "AdminTest-" + (New-RandomSecret).Substring(0, 8) + "!"
    $adminPass = Read-Host "Test-Admin Passwort (mind. 12 Zeichen) [$defAdminPass]"
    if ([string]::IsNullOrWhiteSpace($adminPass)) { $adminPass = $defAdminPass }

    $defChatInvite = "SAL-" + (New-RandomSecret).Substring(0, 8).ToUpperInvariant()
    $chatInvite = Read-Host "SAL Chat Einladungscode [$defChatInvite]"
    if ([string]::IsNullOrWhiteSpace($chatInvite)) { $chatInvite = $defChatInvite }

    $defDbPw = (New-RandomSecret).Substring(0, 32)
    $defMusicDbPw = (New-RandomSecret).Substring(0, 32)
    $defSocialDbPw = (New-RandomSecret).Substring(0, 32)
    $defChatDbPw = (New-RandomSecret).Substring(0, 32)
    $defSessSecret = New-RandomSecret
    $defOfficeJwt = New-RandomSecret
    $defMediaKey = (New-RandomSecret).Substring(0, 32)
    $defRtmpPw = (New-RandomSecret).Substring(0, 24)

    $useAuto = Read-Host "Alle generierten langen Passwörter/Schlüssel direkt übernehmen? (J/n) [J]"
    if ([string]::IsNullOrWhiteSpace($useAuto) -or $useAuto -match '^[jJyY]$') {
        $dbPw = $defDbPw; $musicDbPw = $defMusicDbPw; $socialDbPw = $defSocialDbPw; $chatDbPw = $defChatDbPw
        $sessSecret = $defSessSecret; $officeJwt = $defOfficeJwt; $mediaKey = $defMediaKey; $rtmpPw = $defRtmpPw
    } else {
        $dbPw = Read-Host "PostgreSQL Passwort (Agency/Videos/Cloud) [$defDbPw]"; if (!$dbPw) { $dbPw = $defDbPw }
        $musicDbPw = Read-Host "PostgreSQL Passwort (SAL Music) [$defMusicDbPw]"; if (!$musicDbPw) { $musicDbPw = $defMusicDbPw }
        $socialDbPw = Read-Host "PostgreSQL Passwort (SAL Social) [$defSocialDbPw]"; if (!$socialDbPw) { $socialDbPw = $defSocialDbPw }
        $chatDbPw = Read-Host "PostgreSQL Passwort (SAL Chat) [$defChatDbPw]"; if (!$chatDbPw) { $chatDbPw = $defChatDbPw }
        $sessSecret = Read-Host "Zentraler Session- & SSO-Schlüssel [$defSessSecret]"; if (!$sessSecret) { $sessSecret = $defSessSecret }
        $officeJwt = Read-Host "Office / Cloud JWT-Schlüssel [$defOfficeJwt]"; if (!$officeJwt) { $officeJwt = $defOfficeJwt }
        $mediaKey = Read-Host "Livestream Media-Auth-Schlüssel [$defMediaKey]"; if (!$mediaKey) { $mediaKey = $defMediaKey }
        $rtmpPw = Read-Host "RTMP Stream-Passwort [$defRtmpPw]"; if (!$rtmpPw) { $rtmpPw = $defRtmpPw }
    }

    $envContent = @"
# SAL Suite - Automatisch generierte .env (NIEMALS auf GitHub committen!)
SAL_NETBIOS_NAME=$nb
SAL_SERVER_IP=$ip
SAL_HTTP_PORT=$httpPort
SAL_HTTPS_PORT=$httpsPort
SAL_STREAM_HOST=$streamHost
SAL_RTMP_PORT=1936
SAL_WEBRTC_PORT=8190
SAL_MAIN_DOMAIN=$mainDomain
SAL_USE_SUBDOMAINS=$useSub
SAL_COOKIE_SECURE=$cookieSecure
SAL_SSO_COOKIE_DOMAIN=$cookieDomain
SAL_PUBLIC_URL=$pubUrl
SAL_SSO_URL=$ssoUrl
SAL_VIDEO_PUBLIC_URL=$vidUrl
SAL_VIDEO_WEBRTC_URL=$videoWebRtcUrl
SAL_MUSIC_PUBLIC_URL=$musUrl
CHAT_PUBLIC_URL=$chtUrl
SAL_CLOUD_PUBLIC_URL=$cldUrl
SAL_PHOTOS_PUBLIC_URL=$phoUrl
SAL_SOCIAL_PUBLIC_URL=$socUrl
SAL_ADMIN_USERNAME=$adminUser
SAL_INITIAL_ADMIN_PASSWORD=$adminPass
SAL_DB_PASSWORD=$dbPw
SAL_MUSIC_DB_PASSWORD=$musicDbPw
SAL_SOCIAL_DB_PASSWORD=$socialDbPw
SAL_CHAT_DB_PASSWORD=$chatDbPw
SAL_SESSION_SECRET=$sessSecret
SAL_SUITE_SSO_SECRET=$sessSecret
SAL_VIDEO_SSO_SECRET=$sessSecret
SAL_MUSIC_SSO_SECRET=$sessSecret
SAL_MUSIC_API_KEY=$sessSecret
SAL_CLOUD_SSO_SECRET=$sessSecret
SAL_PICTURES_SSO_SECRET=$sessSecret
SAL_CHAT_VIDEO_KEY=$sessSecret
SAL_OFFICE_JWT_SECRET=$officeJwt
SAL_MEDIA_AUTH_KEY=$mediaKey
SAL_RTMP_PASSWORD=$rtmpPw
SAL_CHAT_INVITE=$chatInvite
"@
    Set-Content -Path ".env" -Value $envContent -Encoding UTF8

    if ($mainDomain -and (Test-Path "nginx\subdomains.conf.example")) {
        (Get-Content "nginx\subdomains.conf.example" -Raw) -replace "__DOMAIN__", $mainDomain |
            Set-Content -Path "nginx\subdomains.conf" -Encoding UTF8
    }

    docker compose up -d --build
    Write-Host "`nTest-Admin: $adminUser | Passwort: $adminPass | Chat-Einladung: $chatInvite" -ForegroundColor Yellow
    Show-ConnectionInfo
    exit 0
}

$cfgCheck = Read-DotEnv
$requiredKeys = @("SAL_DB_PASSWORD", "SAL_MUSIC_DB_PASSWORD", "SAL_SOCIAL_DB_PASSWORD", "SAL_CHAT_DB_PASSWORD", "SAL_SESSION_SECRET", "SAL_INITIAL_ADMIN_PASSWORD", "SAL_PUBLIC_URL")
$missingKey = $requiredKeys | Where-Object { [string]::IsNullOrWhiteSpace($cfgCheck[$_]) } | Select-Object -First 1
if (-not (Test-Path ".env") -or $missingKey) {
    Write-Host "[HINWEIS] Die SAL Suite ist noch nicht vollständig eingerichtet (.env fehlt oder Variable '$missingKey' fehlt)." -ForegroundColor Yellow
    $runSetup = Read-Host "Einrichtungs-Assistent jetzt starten? (J/n) [J]"
    if ([string]::IsNullOrWhiteSpace($runSetup) -or $runSetup -match '^[jJyY]$') {
        & $PSCommandPath setup
        exit $LASTEXITCODE
    }
    exit 1
}

switch ($Action) {
    "start"   { docker compose up -d; Show-ConnectionInfo }
    "stop"    { docker compose down }
    "restart" { docker compose restart; Show-ConnectionInfo }
    "status"  { docker compose ps; Show-ConnectionInfo }
    "logs"    { if ($Service) { docker compose logs -f --tail=100 $Service } else { docker compose logs -f --tail=100 } }
    "update"  {
        if (Test-Path ".git") { git pull --ff-only }
        docker compose pull --ignore-pull-failures
        docker compose up -d --build --remove-orphans
        docker compose ps
        Show-ConnectionInfo
    }
}
