<?php
// Runs before the web server accepts requests, including on pre-SSO volumes.
$db = new PDO('pgsql:host=sal-chat-db;dbname=salchat', 'salchat', getenv('CHAT_DB_PASSWORD'));
$db->exec('ALTER TABLE accounts ADD COLUMN IF NOT EXISTS suite_name text');
$db->exec('ALTER TABLE sessions ADD COLUMN IF NOT EXISTS chat_admin boolean NOT NULL DEFAULT false');
$db->exec(file_get_contents(__DIR__.'/admin-schema.sql'));
