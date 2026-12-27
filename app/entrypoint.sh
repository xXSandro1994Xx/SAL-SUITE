#!/bin/bash
mkdir -p /app/certs /app/netbios /app/uploads /app/chat_media /app/cloud_files /app/plugins /app/backups /app/camera_recordings

if [ ! -f /app/netbios/name.txt ]; then
  echo "SAL-SUITE" > /app/netbios/name.txt
fi
if [ ! -f /app/netbios/ip.txt ]; then
  echo "192.168.210.96" > /app/netbios/ip.txt
fi

NB_NAME=$(cat /app/netbios/name.txt | tr -d '[:space:]')
NB_LOWER=$(echo "$NB_NAME" | tr '[:upper:]' '[:lower:]')
SRV_IP=$(cat /app/netbios/ip.txt | tr -d '[:space:]')
HTTPS_REDIRECT_PORT=""
case "${SAL_HTTPS_PORT:-443}" in
  443) ;;
  *[!0-9]*) exit 1 ;;
  *) HTTPS_REDIRECT_PORT=":${SAL_HTTPS_PORT}" ;;
esac

if [ ! -f /app/certs/server.crt ]; then
  openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
    -keyout /app/certs/server.key -out /app/certs/server.crt \
    -subj "/CN=${NB_LOWER}" \
    -addext "subjectAltName=DNS:${NB_LOWER},DNS:${NB_NAME},DNS:retouren,DNS:retourenerfassung,DNS:${NB_LOWER}.local,DNS:retouren.local,DNS:localhost,IP:127.0.0.1,IP:${SRV_IP}"
fi

cat << 'NGINX' > /etc/nginx/sites-available/default
map $http_upgrade $studio_obs_upgrade {
    default "";
    websocket websocket;
}

limit_req_zone $binary_remote_addr zone=calendar_limit:10m rate=60r/m;

map $studio_obs_upgrade $studio_obs_connection {
    default upgrade;
    "" close;
}

map $platform_service $platform_video_cookie {
    default /SALVideos;
    video /;
}

map $platform_service $platform_music_cookie {
    default /SALMUSIC/;
    music /;
}

map $platform_service $platform_social_cookie {
    default /SALSocial/;
    social /;
}

# Ordinary resource requests may omit Origin. Browser WebSockets must have the portal's origin.
map "$studio_obs_upgrade:$http_origin" $studio_obs_request_origin {
    default $http_origin;
    ":" "$scheme://$http_host";
}

server {
    listen 8081;
    server_name _;

    location = /agency/chat-identity {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ^~ /agency/media-auth/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ^~ /internal/seo/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ^~ /internal/license/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ^~ /internal/license-server/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ^~ /internal/artist-portal/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ~ ^/(agency/(artists|website-news|cloud|news)|api/|artist-website/|static/|uploads/) {
        access_log off;
        client_max_body_size 512m;
        proxy_read_timeout 300s;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-SAL-Artist-Proxy-Token $http_x_sal_artist_proxy_token;
    }

    location ~ ^/cloud/(raw_download|callback)/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location ~ ^/agency/private-office/(raw|callback)/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
    }

    location = /cloud/video-stream {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Range $http_range;
        proxy_set_header Authorization $http_authorization;
    }

    location / {
        return 404;
    }
}

server {
    listen 80;
    server_name _;

    location = / {
        proxy_pass http://127.0.0.1:8000/http-setup;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
    }

    location = /download_cert {
        proxy_pass http://127.0.0.1:8000/download_cert;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
    }

    location / {
        return 301 https://$host__SAL_HTTPS_PORT__$request_uri;
    }
}

server {
    listen 443 ssl;
    server_name _;
    absolute_redirect off;
    recursive_error_pages on;

    ssl_certificate /app/certs/server.crt;
    ssl_certificate_key /app/certs/server.key;

    gzip on;
    gzip_vary on;
    gzip_min_length 1024;
    gzip_comp_level 5;
    gzip_types text/plain text/css application/json application/javascript text/xml application/xml application/rss+xml image/svg+xml;

    client_max_body_size 25g;

    resolver 127.0.0.11 ipv6=off valid=30s;

    location = /_license_gate {
        internal;
        proxy_pass http://127.0.0.1:8000/internal/license/gate;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-URI $request_uri;
        proxy_set_header X-Original-Host $host;
        proxy_connect_timeout 3s;
        proxy_read_timeout 5s;
    }

    location @license_gate_page {
        rewrite ^ /internal/license/gate-page break;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Original-URI $request_uri;
    }

    location = /_platform_route {
        internal;
        proxy_pass http://127.0.0.1:8000/internal/platform-domain-route;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-Host $host;
        proxy_set_header X-Original-URI $request_uri;
        proxy_connect_timeout 5s;
        proxy_read_timeout 10s;
    }
    location = /_platform_dispatch {
        internal;
        proxy_pass http://127.0.0.1:8000/internal/platform-domain-route?dispatch=true;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-Host $host;
        proxy_connect_timeout 5s;
        proxy_read_timeout 10s;
    }

    location = /internal/platform-domain-route { return 404; }

    location = /api/platform-domains {
        proxy_pass http://127.0.0.1:8000/api/platform-domains;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location = /SALChat { return 308 /SALChat/$is_args$args; }
    location ^~ /SALChat/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $chat_upstream sal-chat:80;
        rewrite ^/SALChat/(.*)$ /$1 break;
        proxy_pass http://$chat_upstream;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $studio_obs_upgrade;
        proxy_set_header Connection $studio_obs_connection;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Cookie "sal_chat=$cookie_sal_chat; sal_chat_login=$cookie_sal_chat_login";
        proxy_set_header X-Forwarded-Prefix /SALChat;
        proxy_cookie_path / /SALChat/;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location = /SALCalendar { return 308 /SALCalendar/; }
    location = /_calendar_auth {
        internal;
        proxy_pass http://127.0.0.1:8000/agency/calendar/auth;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-Method $request_method;
        proxy_set_header X-Original-Origin $http_origin;
        proxy_set_header X-Original-Fetch-Site $http_sec_fetch_site;
        proxy_set_header Host $http_host;
    }
    location ^~ /SALCalendar/ {
        limit_req zone=calendar_limit burst=60 nodelay;
        auth_request /_calendar_auth;
        auth_request_set $calendar_user $upstream_http_x_calendar_user;
        set $calendar_upstream sal-calendar:5232;
        rewrite ^/SALCalendar/(.*)$ /$1 break;
        proxy_pass http://$calendar_upstream;
        proxy_set_header X-Remote-User $calendar_user;
        proxy_set_header X-Script-Name /SALCalendar;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        access_log off;
    }

    location = /SALMail/webmail { return 308 /SALMail/webmail/; }
    location ^~ /SALMail/webmail/ {
        set $mail_web_upstream sal-webmail:80;
        rewrite ^/SALMail/webmail/(.*)$ /$1 break;
        proxy_pass http://$mail_web_upstream;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_cookie_path / /SALMail/webmail/;
    }

    location = /SALBackend {
        return 308 /SALBackend/;
    }

    location ^~ /SALBackend/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $backend_upstream sal-backend:8000;
        rewrite ^/SALBackend/(.*)$ /$1 break;
        proxy_pass http://$backend_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALBackend;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /SALBackend/;
        client_max_body_size 1g;
        proxy_read_timeout 600s;
    }

    location = /GIT {
        return 308 /GIT/;
    }

    location ^~ /GIT/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $git_upstream sal-git:8000;
        rewrite ^/GIT/(.*)$ /$1 break;
        proxy_pass http://$git_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /GIT;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /GIT/;
        client_max_body_size 2g;
        proxy_request_buffering off;
        proxy_read_timeout 600s;
    }

    location = /SALGit {
        return 308 /SALGit/;
    }

    location ^~ /SALGit/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $git_upstream sal-git:8000;
        rewrite ^/SALGit/(.*)$ /$1 break;
        proxy_pass http://$git_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALGit;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /SALGit/;
        client_max_body_size 2g;
        proxy_request_buffering off;
        proxy_read_timeout 600s;
    }

    location = /ARTIST {
        return 308 /ARTIST/;
    }

    location ^~ /ARTIST/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $artist_upstream sal-artist:8000;
        rewrite ^/ARTIST/(.*)$ /$1 break;
        proxy_pass http://$artist_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /ARTIST;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /ARTIST/;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALWiki {
        return 308 /SALWiki/;
    }

    location ^~ /SALWiki/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $wiki_upstream sal-git:8000;
        rewrite ^/SALWiki/(.*)$ /$1 break;
        proxy_pass http://$wiki_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALWiki;
        proxy_cookie_path / /SALWiki/;
    }

    location = /Artist {
        return 308 /Artist/;
    }

    location ^~ /Artist/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $artist_upstream sal-artist:8000;
        rewrite ^/Artist/(.*)$ /$1 break;
        proxy_pass http://$artist_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /Artist;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /Artist/;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALArtist {
        return 308 /SALArtist/;
    }

    location ^~ /SALArtist/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $artist_upstream sal-artist:8000;
        rewrite ^/SALArtist/(.*)$ /$1 break;
        proxy_pass http://$artist_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALArtist;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /SALArtist/;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALPictures {
        return 308 /SALPictures/;
    }

    location ^~ /SALPictures/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $pictures_upstream sal-pictures:8000;
        rewrite ^/SALPictures/(.*)$ /$1 break;
        proxy_pass http://$pictures_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALPictures;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /SALPictures/;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALPhotos {
        return 308 /SALPhotos/;
    }

    location ^~ /SALPhotos/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $pictures_upstream sal-pictures:8000;
        rewrite ^/SALPhotos/(.*)$ /$1 break;
        proxy_pass http://$pictures_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALPhotos;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /SALPhotos/;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALCloud {
        return 308 /SALCloud/;
    }

    location ^~ /SALCloud/ {
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $cloud_upstream sal-cloud:8000;
        rewrite ^/SALCloud/(.*)$ /$1 break;
        proxy_pass http://$cloud_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Prefix /SALCloud;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path / /SALCloud/;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALVideos {
        return 308 /SALVideos/;
    }

    location ^~ /SALVideos/ {
        error_page 403 = @license_gate_page;
        auth_request /_platform_route;
        auth_request_set $platform_service $upstream_http_x_platform_service;
        set $video_upstream sal-videos:8000;
        rewrite ^/SALVideos/(.*)$ /$1 break;
        proxy_pass http://$video_upstream;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_cookie_path /SALVideos $platform_video_cookie;
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location = /SALSocial {
        return 308 /SALSocial/;
    }

    location ^~ /SALSocial/ {
        error_page 403 = @license_gate_page;
        auth_request /_platform_route;
        auth_request_set $platform_service $upstream_http_x_platform_service;
        set $social_upstream sal-social:5000;
        rewrite ^/SALSocial/(.*)$ /$1 break;
        proxy_pass http://$social_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header Accept-Encoding "";
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_redirect ~^(/.*)$ /SALSocial$1;
        proxy_cookie_path / $platform_social_cookie;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_request_buffering off;
        client_max_body_size 120m;
        sub_filter_once off;
        sub_filter_types text/html application/javascript text/javascript application/json text/css;
        sub_filter '"/' '"/SALSocial/';
        sub_filter "'/" "'/SALSocial/";
        sub_filter '`/' '`/SALSocial/';
    }

    location = /SALMusic {
        return 308 /SALMUSIC/;
    }

    location ^~ /SALMusic/ {
        rewrite ^/SALMusic/(.*)$ /SALMUSIC/$1 permanent;
    }

    location = /SALMUSIC {
        return 308 /SALMUSIC/;
    }

    location ^~ /SALMUSIC/ {
        error_page 403 = @license_gate_page;
        auth_request /_platform_route;
        auth_request_set $platform_service $upstream_http_x_platform_service;
        set $music_upstream sal-music:8000;
        rewrite ^/SALMUSIC/(.*)$ /$1 break;
        proxy_pass http://$music_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;
        proxy_set_header Accept-Encoding "";
        proxy_set_header X-SAL-Direct-Alias "";
        proxy_redirect ~^(/.*)$ /SALMUSIC$1;
        proxy_cookie_path / $platform_music_cookie;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_request_buffering off;
        client_max_body_size 25g;
        sub_filter_once off;
        sub_filter_types text/html application/javascript text/javascript application/json text/css;
        sub_filter '"/' '"/SALMUSIC/';
        sub_filter "'/" "'/SALMUSIC/";
        sub_filter '`/' '`/SALMUSIC/';
    }

    location ^~ /media-hls/ {
        auth_request /agency-media-access;
        set $media_hls mediamtx:8888;
        rewrite ^/media-hls/(.*)$ /$1 break;
        proxy_pass http://$media_hls;
        proxy_redirect / /media-hls/;
    }

    location ^~ /media-webrtc/ {
        access_log off;
        add_header Referrer-Policy no-referrer always;
        set $media_webrtc mediamtx:8889;
        rewrite ^/media-webrtc/(.*)$ /$1 break;
        proxy_pass http://$media_webrtc;
        proxy_redirect / /media-webrtc/;
    }

    location = /agency-media-access {
        internal;
        proxy_pass http://127.0.0.1:8000/agency/media-view;
        proxy_method GET;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
    }

    location = /studio-obs {
        return 308 /studio-obs/;
    }

    location ^~ /studio-obs/ {
        if ($studio_obs_request_origin != "$scheme://$http_host") {
            return 403;
        }

        auth_request /agency-obs-access;
        set $studio_obs_upstream obs-studio:3000;
        # Selkies is configured with SUBFOLDER=/studio-obs/ and expects the prefix intact.
        proxy_pass http://$studio_obs_upstream;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $studio_obs_upgrade;
        proxy_set_header Connection $studio_obs_connection;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Cookie "";
        proxy_set_header Authorization "";
        proxy_hide_header Set-Cookie;
        proxy_hide_header Cache-Control;
        add_header Cache-Control "no-store" always;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location = /agency-obs-access {
        internal;
        proxy_pass http://127.0.0.1:8000/agency/studio/obs-access;
        proxy_method GET;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header Host $http_host;
        proxy_set_header Cookie $http_cookie;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location = /agency/studio/obs-access {
        return 404;
    }

    location ^~ /agency/media-auth/ {
        access_log off;
        return 404;
    }

    location ^~ /agency/guest/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location ^~ /artist-links/ {
        access_log off;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location ~ ^/(agency/remote|RDP|rdp)/ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $studio_obs_connection;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location / {
        auth_request /_platform_dispatch;
        # nginx checks body size before auth_request selects the platform.
        client_max_body_size 25g;
        auth_request_set $platform_service $upstream_http_x_platform_service;
        auth_request_set $platform_upstream $upstream_http_x_platform_upstream;
        error_page 401 = @platform_music;
        error_page 403 = @platform_video;
        proxy_pass http://$platform_upstream;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $studio_obs_connection;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-SAL-Direct-Alias $platform_service;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location @platform_music {
        recursive_error_pages on;
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $music_upstream sal-music:8000;
        proxy_pass http://$music_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-SAL-Direct-Alias music;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        client_max_body_size 25g;
    }

    location @platform_video {
        recursive_error_pages on;
        auth_request /_license_gate;
        error_page 403 = @license_gate_page;
        set $video_upstream sal-videos:8000;
        proxy_pass http://$video_upstream;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $studio_obs_upgrade;
        proxy_set_header Connection $studio_obs_connection;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-SAL-Direct-Alias video;
        proxy_set_header Accept-Encoding "";
        proxy_redirect ~^/SALVideos(/.*)$ $1;
        proxy_redirect ~^/SALVideos$ /;
        proxy_cookie_path /SALVideos /;
        sub_filter_once off;
        sub_filter_types application/javascript text/javascript application/json text/css;
        sub_filter '/SALVideos/' /;
        sub_filter '/SALVideos' '';
        client_max_body_size 25g;
        proxy_request_buffering off;
        proxy_read_timeout 3600s;
    }

    location /ds-vpath/ {
        set $office_host eurooffice;
        rewrite ^/ds-vpath/(.*)$ /$1 break;
        proxy_pass http://$office_host;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $studio_obs_connection;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Host $http_host/ds-vpath;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Cookie "";
        proxy_read_timeout 3600s;
    }
}
NGINX

sed -i "s/\$host__SAL_HTTPS_PORT__/\${host}${HTTPS_REDIRECT_PORT}/g" /etc/nginx/sites-available/default
service nginx start
exec uvicorn main:app --host 127.0.0.1 --port 8000 --no-access-log
