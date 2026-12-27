CREATE TABLE accounts (
  id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name text UNIQUE NOT NULL,
  password_hash text NOT NULL
);
CREATE TABLE sessions (
  token char(64) PRIMARY KEY,
  account_id integer NOT NULL REFERENCES accounts ON DELETE CASCADE,
  expires timestamptz NOT NULL DEFAULT now() + interval '30 days'
);
CREATE TABLE messages (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  sender integer NOT NULL REFERENCES accounts,
  recipient integer NOT NULL REFERENCES accounts,
  body text NOT NULL,
  sent_at timestamptz NOT NULL DEFAULT now(),
  CHECK (sender <> recipient)
);
CREATE INDEX dialog_history ON messages (least(sender,recipient), greatest(sender,recipient), id);
