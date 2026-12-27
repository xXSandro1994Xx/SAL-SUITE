-- ============================================================================
-- SAL Suite - PostgreSQL Datenbank-Initialisierung (Single-PostgreSQL-Stack)
-- ----------------------------------------------------------------------------
-- Legt neben der Hauptdatenbank 'agency' automatisch alle isolierten
-- Datenbanken für die SAL-Suite-Plattformen im selben PostgreSQL-Container an.
-- ============================================================================
SELECT 'CREATE DATABASE sal_videos OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'sal_videos')\gexec
SELECT 'CREATE DATABASE salmusic OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'salmusic')\gexec
SELECT 'CREATE DATABASE salsocial OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'salsocial')\gexec
SELECT 'CREATE DATABASE salchat OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'salchat')\gexec
SELECT 'CREATE DATABASE salgit OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'salgit')\gexec
SELECT 'CREATE DATABASE eurooffice OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'eurooffice')\gexec
SELECT 'CREATE DATABASE sal_wiki OWNER agency' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'sal_wiki')\gexec
