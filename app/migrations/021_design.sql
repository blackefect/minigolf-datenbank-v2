-- Eigenes Design je Konto; die Werte stehen in app/accounts.py (MODES, COLORS)
ALTER TABLE users ADD design_mode text NOT NULL DEFAULT 'auto', ADD design_color text NOT NULL DEFAULT 'gruen';
