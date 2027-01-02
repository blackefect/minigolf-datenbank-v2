"""Konten: Passwörter, Sitzungen, Links zum Setzen des Passworts, Bremse gegen Ausprobieren."""
import hashlib
import re
import secrets

from werkzeug.security import check_password_hash, generate_password_hash

import app.db as db
import app.mail as mail
import app.settings as settings

STATUS = {"invited": "Eingeladen", "waiting": "Wartet auf Freischaltung", "active": "Aktiv", "locked": "Gesperrt"}
ORIGIN = {"setup": "Einrichtung", "local": "Lokal angelegt", "invite": "Per E-Mail eingeladen", "registration": "Selbst registriert"}
MODES = {"auto": "Wie das Gerät", "hell": "Hell", "dunkel": "Dunkel"}
COLORS = {"gruen": ("Waldgrün", "#356859"), "blau": ("Blau", "#2f5f8f"), "beere": ("Beere", "#7d4272"), "schiefer": ("Schiefer", "#4d5b6b")}     # Werte dazu in app.css
MIN_PASSWORD = 10
SESSION_DAYS = 14
USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,39}")
EMAIL = re.compile(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\".]+")
_DUMMY = generate_password_hash("kein Konto")


class Invalid(Exception):
    """Eingabe abgelehnt; der Text ist für die Oberfläche gedacht."""


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


# --- Eingaben ------------------------------------------------------------------------

def clean_name(text, label="Der Name", limit=80):
    text = " ".join((text or "").split())
    if not text:
        raise Invalid(f"{label} fehlt.")
    if len(text) > limit:
        raise Invalid(f"{label} ist zu lang (höchstens {limit} Zeichen).")
    return text


def clean_username(text):
    text = (text or "").strip().lower()
    if not USERNAME.fullmatch(text):
        raise Invalid("Der Benutzername braucht 3 bis 40 Zeichen: Kleinbuchstaben, Ziffern, Punkt, Binde- und Unterstrich.")
    return text


def clean_email(text, label="Die E-Mail-Adresse"):
    text = (text or "").strip().lower()
    if not EMAIL.fullmatch(text) or len(text) > 254:
        raise Invalid(f"{label} ist ungültig.")
    return text


def clean_password(password, repeat=None):
    if len(password or "") < MIN_PASSWORD:
        raise Invalid(f"Das Passwort braucht mindestens {MIN_PASSWORD} Zeichen.")
    if len(password) > 200:
        raise Invalid("Das Passwort ist zu lang (höchstens 200 Zeichen).")
    if repeat is not None and password != repeat:
        raise Invalid("Die beiden Passwörter stimmen nicht überein.")
    return password


# --- Anmeldung -----------------------------------------------------------------------

def check_login(ident, password):
    """Konto zu Benutzername oder E-Mail, wenn das Passwort stimmt; sonst None."""
    ident = (ident or "").strip().lower()
    u = db.row(f"SELECT * FROM users WHERE {'email' if '@' in ident else 'username'} = %s", (ident,))
    ok = check_password_hash((u and u["password_hash"]) or _DUMMY, password or "")
    return u if ok and u and u["password_hash"] else None


def set_password(user_id, password, must_change=False):
    """Neues Passwort; meldet das Konto überall ab und macht alte Links ungültig."""
    db.run("UPDATE users SET password_hash = %s, must_change = %s WHERE id = %s", (generate_password_hash(password), must_change, user_id))
    end_sessions(user_id)
    db.run("DELETE FROM password_links WHERE user_id = %s", (user_id,))


def start_session(user_id):
    token = secrets.token_urlsafe(32)
    db.run("INSERT INTO sessions (token_hash, user_id) VALUES (%s, %s)", (digest(token), user_id))
    db.run("UPDATE users SET last_login = now() WHERE id = %s", (user_id,))
    db.run("DELETE FROM sessions WHERE seen < now() - make_interval(days => %s)", (SESSION_DAYS,))
    return token


def session_user(token):
    if not token:
        return None
    u = db.row("""SELECT u.*, s.seen < now() - interval '1 hour' AS stale FROM sessions s JOIN users u ON u.id = s.user_id
                  WHERE s.token_hash = %s AND s.seen > now() - make_interval(days => %s) AND u.status = 'active'""", (digest(token), SESSION_DAYS))
    if u and u.pop("stale"):
        db.run("UPDATE sessions SET seen = now() WHERE token_hash = %s", (digest(token),))
    return u


def end_sessions(user_id):
    db.run("DELETE FROM sessions WHERE user_id = %s", (user_id,))


def throttle(key, limit, minutes):
    """Versuch zählen; True, wenn es zu viele waren. Der Zähler bleibt auch, wenn die Anfrage scheitert."""
    db.run("DELETE FROM attempts WHERE at < now() - interval '1 day'")
    n = db.value("SELECT count(*) FROM attempts WHERE key = %s AND at > now() - make_interval(mins => %s)", (key, minutes))
    if n < limit:
        db.run("INSERT INTO attempts (key) VALUES (%s)", (key,))
    db.conn().commit()
    return n >= limit


def forget_attempts(key):
    db.run("DELETE FROM attempts WHERE key = %s", (key,))


# --- Links zum Setzen des Passworts (Registrierung, Einladung, Passwort vergessen) -----

def password_link(user_id, hours):
    token = secrets.token_urlsafe(32)
    db.run("DELETE FROM password_links WHERE user_id = %s OR expires < now()", (user_id,))
    db.run("INSERT INTO password_links VALUES (%s, %s, now() + make_interval(hours => %s))", (digest(token), user_id, hours))
    return f"{settings.get('base_url')}/passwort/{token}"


def link_user(token, lock=False):
    return db.row(f"""SELECT u.* FROM password_links l JOIN users u ON u.id = l.user_id
                      WHERE l.token_hash = %s AND l.expires > now() AND u.status <> 'locked' {'FOR UPDATE' if lock else ''}""", (digest(token),))


def send_invite(user):
    """Einladung sofort senden: Wer einlädt, soll einen Fehler sehen. Vorher speichern, damit ein langsamer Mailserver nichts blockiert."""
    link = password_link(user["id"], 72)
    db.conn().commit()
    mail.send(user["email"], "Einladung", f"Hallo {user['name']},\n\nfür dich wurde ein Konto angelegt. Setze hier dein Passwort:\n\n"
              f"{link}\n\nDer Link gilt drei Tage.")


def send_reset(user):
    link = password_link(user["id"], 2)
    db.conn().commit()
    mail.send_later(user["email"], "Passwort zurücksetzen", f"Hallo {user['name']},\n\nhier setzt du ein neues Passwort:\n\n{link}\n\n"
                    "Der Link gilt zwei Stunden. Wenn du das nicht angefordert hast, musst du nichts tun.")


def register(name, email):
    """Selbst registrieren. Das Ergebnis ist für jede Adresse gleich, damit niemand herausfindet, wer ein Konto hat.
    Das Passwort setzt erst, wer den Link in der E-Mail öffnet: So kann niemand ein Konto für eine fremde Adresse vorbereiten."""
    db.run("""DELETE FROM users WHERE origin = 'registration' AND status = 'invited' AND created < now() - interval '7 days'""")
    u = db.row("SELECT * FROM users WHERE email = %s", (email,))
    if not u:
        u = db.row("INSERT INTO users (name, email, status, origin) VALUES (%s, %s, 'invited', 'registration') ON CONFLICT DO NOTHING RETURNING *", (name, email))
        if not u:
            return
        if settings.get("default_group"):
            db.run("INSERT INTO group_members SELECT id, %s FROM groups WHERE id = %s", (u["id"], settings.get("default_group")))
    if u["status"] == "invited":
        link = password_link(u["id"], 24)
        db.conn().commit()
        mail.send_later(email, "Registrierung bestätigen", f"Hallo {u['name']},\n\nbestätige deine E-Mail-Adresse und setze dein Passwort:\n\n{link}\n\n"
                        "Der Link gilt 24 Stunden. Wenn du dich nicht registriert hast, musst du nichts tun.")
    elif u["status"] != "locked":
        mail.send_later(email, "Du hast schon ein Konto", f"Hallo {u['name']},\n\njemand wollte sich mit deiner E-Mail-Adresse registrieren. "
                        f"Du hast aber schon ein Konto. Melde dich hier an oder setze dein Passwort zurück:\n\n{settings.get('base_url')}/anmelden")


def approve(user):
    db.run("UPDATE users SET status = 'active' WHERE id = %s", (user["id"],))
    if user["email"]:
        mail.send_later(user["email"], "Dein Konto ist freigeschaltet", f"Hallo {user['name']},\n\ndu kannst dich jetzt anmelden:\n\n{settings.get('base_url')}/anmelden")
