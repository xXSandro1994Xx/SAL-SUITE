-- ============================================================================
-- SAL Suite - PostgreSQL Datenbank-Initialisierung
-- ----------------------------------------------------------------------------
-- Zweck dieser Datei:
--   Wird beim allerersten Start des zentralen PostgreSQL-Containers ausgeführt
--   und legt neben der Hauptdatenbank 'agency' automatisch die Datenbank
--   'sal_videos' für die Video- & Livestream-Plattform an.
-- ============================================================================
SELECT 'CREATE DATABASE sal_videos OWNER agency'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'sal_videos')\gexec
