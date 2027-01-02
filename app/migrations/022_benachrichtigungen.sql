-- Welche Nachrichten ein Konto auch per E-Mail bekommt; Schlüssel aus app/inbox.py (TOPICS). Einladungen kamen schon immer per E-Mail,
-- freischaltung wirkt nur bei Konten, die andere freischalten dürfen
ALTER TABLE users ADD mail_topics text[] NOT NULL DEFAULT '{einladungen,freischaltung}';
