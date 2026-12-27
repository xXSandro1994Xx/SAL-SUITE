CREATE TABLE IF NOT EXISTS chat_settings (key text PRIMARY KEY, value text NOT NULL);
CREATE TABLE IF NOT EXISTS chat_groups (id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text UNIQUE NOT NULL, can_send boolean NOT NULL DEFAULT true);
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS group_id integer REFERENCES chat_groups ON DELETE SET NULL;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS email text;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS verified boolean NOT NULL DEFAULT false;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS notify boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS chat_email ON accounts(lower(email)) WHERE email IS NOT NULL;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS suite_subject text UNIQUE;
UPDATE accounts SET suite_subject=substring(name from 7) WHERE suite_subject IS NULL AND name ~ '^suite:[0-9]+$';
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS handle text UNIQUE;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS channel jsonb NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS chat_images(account_id integer REFERENCES accounts ON DELETE CASCADE, slot text, mime text NOT NULL, content text NOT NULL, PRIMARY KEY(account_id,slot));
CREATE TABLE IF NOT EXISTS chat_spaces(id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner integer NOT NULL REFERENCES accounts ON DELETE CASCADE, name text NOT NULL, UNIQUE(owner,name));
CREATE TABLE IF NOT EXISTS chat_space_members(space_id integer REFERENCES chat_spaces ON DELETE CASCADE, peer integer REFERENCES accounts ON DELETE CASCADE, PRIMARY KEY(space_id,peer));
CREATE TABLE IF NOT EXISTS chat_inboxes(id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner integer NOT NULL REFERENCES accounts ON DELETE CASCADE, provider text NOT NULL CHECK(provider IN ('whatsapp','facebook','instagram')), UNIQUE(owner,provider));
CREATE TABLE IF NOT EXISTS chat_inbox_messages(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, inbox integer NOT NULL REFERENCES chat_inboxes ON DELETE CASCADE, sender text NOT NULL, body text NOT NULL, received timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS chat_mail_tokens (
 account_id integer REFERENCES accounts ON DELETE CASCADE, purpose text NOT NULL, digest text UNIQUE NOT NULL,
 created timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(account_id,purpose)
);
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS external_platform text;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS external_id bigint;
CREATE UNIQUE INDEX IF NOT EXISTS chat_external_identity ON accounts(external_platform,external_id);
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS active_identity integer REFERENCES accounts ON DELETE SET NULL;
CREATE TABLE IF NOT EXISTS chat_identity_access(owner integer REFERENCES accounts ON DELETE CASCADE, identity integer REFERENCES accounts ON DELETE CASCADE, PRIMARY KEY(owner,identity));
