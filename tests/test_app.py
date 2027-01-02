import base64
import re

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult

from conftest import ORIGIN, PW, Inbox


def gid(sql, name="Mitglieder"):
    return sql("SELECT id FROM groups WHERE name = %s", name)[0]["id"]


def rid(sql, name):
    return sql("SELECT id FROM roles WHERE name = %s", name)[0]["id"]


def group(admin, sql, name, members, **modules):
    admin.post("/verwaltung/gruppen/neu", name=name, members=members, **{f"role_{m}": rid(sql, r) for m, r in modules.items()})
    return gid(sql, name)


# --- Einrichtung und Anmeldung ---------------------------------------------------------

def test_setup(browser, sql):
    b = browser()
    assert "Einrichtungscode" in b.get("/")                                             # ohne Administrator führt alles hierher
    assert "Einrichtungscode stimmt nicht" in b.post("/einrichten", code="falsch", name="X", username="xxx", password=PW, repeat=PW)
    assert "mindestens 10" in b.post("/einrichten", code="setup-test", name="X", username="xxx", password="kurz", repeat="kurz")
    assert sql("SELECT count(*) AS n FROM users")[0]["n"] == 0
    assert "<h1>Übersicht</h1>" in b.post("/einrichten", code="setup-test", name="Ada", username="Ada", password=PW, repeat=PW)
    b.get("/einrichten", 404)
    browser().post("/einrichten", 404, code="setup-test", name="Eve", username="eve", password=PW, repeat=PW)


def test_login(admin, browser, sql):
    b = browser()
    assert "Anmelden" in b.get("/konto")
    assert "stimmt nicht" in b.login("ada", "falsch-falsch")
    assert "stimmt nicht" in b.login("niemand")
    assert "<h1>Übersicht</h1>" in b.login(" ADA ")
    b.post("/abmelden")
    assert "Anmelden" in b.get("/konto")
    r = browser().c.post("/anmelden?next=//boese.example", data={"ident": "ada", "password": PW}, headers=ORIGIN)
    assert r.headers["Location"] == "/"
    cookie = next(c for c in r.headers.getlist("Set-Cookie") if c.startswith("cockpit="))
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    assert cookie.split("=")[1].split(";")[0] not in str(sql("SELECT token_hash FROM sessions"))      # gespeichert ist nur der Hash


def test_login_throttle(admin, browser):
    b = browser()
    for _ in range(8):
        assert "stimmt nicht" in b.login("ada", "falsch-falsch")
    assert "Zu viele Versuche" in b.login("ada")


def test_foreign_forms_are_rejected(admin):
    for headers in ({}, {"Origin": "http://boese.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site", "Origin": "http://localhost"}):
        assert admin.c.post("/konto", data={"name": "Eve"}, headers=headers).status_code == 403
    assert "<h1>Übersicht</h1>" in admin.get("/")


def test_headers(admin):
    r = admin.c.get("/")
    assert "default-src 'none'" in r.headers["Content-Security-Policy"] and r.headers["Cache-Control"] == "no-store"
    assert not re.search(r"<script(?![^>]* src=)", r.text) and "style=" not in r.text


# --- Lokale Konten ----------------------------------------------------------------------

def test_local_account(admin, browser, sql):
    t = admin.post("/verwaltung/benutzer/neu", kind="lokal", name="Bo <b>", username="bo", password="start-passwort", email="Bo@Example.org", groups=[gid(sql)])
    assert "3 bis 40 Zeichen" in t
    t = admin.post("/verwaltung/benutzer/neu", kind="lokal", name="Bo <b>", username="bob", password="start-passwort", email="Bo@Example.org", groups=[gid(sql)])
    assert "Bo &lt;b&gt;" in t and "<b>&lt;" not in t
    assert "Benutzernamen gibt es schon" in admin.post("/verwaltung/benutzer/neu", kind="lokal", name="B", username="bob", password="start-passwort")
    assert "E-Mail-Adresse gibt es schon" in admin.post("/verwaltung/benutzer/neu", kind="lokal", name="B", username="bob2", password="start-passwort", email="bo@example.org")
    b = browser()
    assert "eigenes Passwort" in b.login("bo@example.org", "start-passwort")               # geht auch mit E-Mail
    assert "eigenes Passwort" in b.get("/pistenplaene/")                                  # vorher nichts anderes
    assert "anderes Passwort" in b.post("/konto/passwort", current="start-passwort", password="start-passwort", repeat="start-passwort")
    assert "Passwort geändert" in b.post("/konto/passwort", current="start-passwort", password=PW, repeat=PW)
    assert "Noch kein Pistenplan" in b.get("/pistenplaene/")


def test_lock_ends_sessions(admin, make, browser):
    b, uid = make("bob")
    assert "gesperrt" in admin.post(f"/verwaltung/benutzer/{uid}/status", to="locked")
    assert "Anmelden" in b.get("/")
    assert "gesperrt" in browser().login("bob") and "stimmt nicht" in browser().login("bob", "falsch-falsch")
    admin.post(f"/verwaltung/benutzer/{uid}/status", to="active")
    assert "<h1>Übersicht</h1>" in browser().login("bob")


def test_last_admin_is_protected(admin, make, sql):
    me = sql("SELECT id FROM users WHERE username = 'ada'")[0]["id"]
    assert "eigene Konto" in admin.post(f"/verwaltung/benutzer/{me}/loeschen")
    assert "eigene Konto" in admin.post(f"/verwaltung/benutzer/{me}/status", to="locked")
    assert "eigene Konto" in admin.post(f"/verwaltung/benutzer/{me}", name="Ada", username="ada")
    assert sql("SELECT is_admin, status FROM users WHERE id = %s", me)[0] == {"is_admin": True, "status": "active"}
    b, uid = make("bob")
    admin.post(f"/verwaltung/benutzer/{uid}", name="Bob", username="bob", is_admin="1")
    b.get("/verwaltung/einstellungen")
    assert "gelöscht" in b.post(f"/verwaltung/benutzer/{me}/loeschen")                     # jetzt gibt es einen zweiten
    assert "Anmelden" in admin.get("/")


# --- Rechte -----------------------------------------------------------------------------

def test_rights_come_from_groups_and_add_up(admin, make, sql):
    b, uid = make("bob")
    assert "Noch nichts freigegeben" in b.get("/")
    b.get("/pistenplaene/", 403)
    g1 = group(admin, sql, "Leser", [uid], pistenplaene="Lesen")
    assert "Pistenpläne" in b.get("/") and "Noch kein Pistenplan" in b.get("/pistenplaene/")
    b.get("/verwaltung/benutzer", 403)
    group(admin, sql, "Büro", [uid], pistenplaene="Verwalten", benutzer="Lesen")
    t = b.get("/konto")
    assert "Ansehen, Anlegen, Bearbeiten, Löschen" in t and re.search(r"Benutzerverwaltung</dt><dd>Ansehen</dd>", t)
    b.get("/verwaltung/benutzer")
    b.get("/verwaltung/benutzer/neu", 403)
    b.post(f"/verwaltung/benutzer/{uid}/status", 403, to="locked")
    # Rolle ändern wirkt sofort; Gruppe löschen nimmt die Rechte
    admin.post(f"/verwaltung/rollen/{rid(sql, 'Lesen')}", name="Lesen", actions=["anlegen"])
    b.get("/verwaltung/benutzer/neu")
    admin.post(f"/verwaltung/gruppen/{gid(sql, 'Büro')}/loeschen")
    b.get("/verwaltung/benutzer", 403)
    admin.post(f"/verwaltung/gruppen/{g1}/loeschen")
    b.get("/pistenplaene/", 403)


def test_user_manager_cannot_gain_rights(admin, make, sql):
    b, uid = make("bob")
    _, other = make("cara")
    group(admin, sql, "Büro", [uid], benutzer="Verwalten")
    me = sql("SELECT id FROM users WHERE username = 'ada'")[0]["id"]
    for path in ("gruppen", "gruppen/neu", "rollen", "rollen/neu", "einstellungen", "betriebsmodus", "e-mail", "design"):
        b.get("/verwaltung/" + path, 403)
        b.post("/verwaltung/" + path, 403 if path not in ("gruppen", "rollen", "design") else 405, name="x")
    for path, data in ((f"{me}", {"name": "X", "username": "ada"}), (f"{me}/passwort", {"password": "uebernommen-1"}), (f"{me}/status", {"to": "locked"}), (f"{me}/loeschen", {})):
        b.post("/verwaltung/benutzer/" + path, 403, **data)
    b.post(f"/verwaltung/benutzer/{uid}", name="Bob", username="bob", is_admin="1", groups=[gid(sql)])
    b.post("/verwaltung/benutzer/neu", kind="lokal", name="Dora", username="dora", password="start-passwort", is_admin="1", groups=[gid(sql)])
    assert sql("SELECT count(*) AS n FROM users WHERE is_admin")[0]["n"] == 1
    assert [r["user_id"] for r in sql("SELECT user_id FROM group_members")] == [uid]
    assert "gelöscht" in b.post(f"/verwaltung/benutzer/{other}/loeschen")


def test_roles(admin, sql):
    assert "noch Gruppen zugeteilt" in admin.post(f"/verwaltung/rollen/{rid(sql, 'Lesen')}/loeschen")
    admin.post("/verwaltung/rollen/neu", name="Zeichner", actions=["bearbeiten", "quatsch"])
    assert sql("SELECT actions FROM roles WHERE name = 'Zeichner'")[0]["actions"] == ["ansehen", "bearbeiten"]
    assert "gibt es schon" in admin.post("/verwaltung/rollen/neu", name="zeichner")
    assert "gelöscht" in admin.post(f"/verwaltung/rollen/{rid(sql, 'Zeichner')}/loeschen")


# --- E-Mail: Einstellungen, Einladung, Registrierung, Passwort vergessen ----------------------

def test_mail_settings(admin, inbox, sql):
    assert "Test-E-Mail an x@example.org angenommen" in admin.post("/verwaltung/e-mail/test", to="x@example.org")
    m = inbox.wait()
    assert (m["to"], m["from"]) == ("x@example.org", "Verein <cockpit@example.org>")
    form = dict(smtp_host="127.0.0.1", smtp_port="18025", smtp_security="none", smtp_user="u", mail_from="cockpit@example.org")
    t = admin.post("/verwaltung/e-mail", smtp_password="sehr-geheim", **form)
    assert "sehr-geheim" not in t and "Leer lassen" in t
    stored = sql("SELECT value FROM settings WHERE key = 'smtp_password'")[0]["value"]
    assert stored and "sehr-geheim" not in stored
    admin.post("/verwaltung/e-mail", **form)                                              # leer: bleibt
    assert sql("SELECT value FROM settings WHERE key = 'smtp_password'")[0]["value"] == stored
    admin.post("/verwaltung/e-mail", **{**form, "smtp_user": "", "smtp_port": "1"})
    assert sql("SELECT value FROM settings WHERE key = 'smtp_password'")[0]["value"] == ""
    assert "Fehler: Der Mailserver ist nicht erreichbar" in admin.post("/verwaltung/e-mail/test", to="x@example.org")
    for bad in ({"smtp_host": "a b"}, {"smtp_port": "99999"}, {"smtp_security": "x"}, {"mail_from": "keine"}):
        assert 'class="note error"' in admin.post("/verwaltung/e-mail", **{**form, **bad})


@pytest.mark.parametrize("other", ["PLAIN", "LOGIN"])
def test_mail_log_hides_password(admin, other):
    ctl = Controller(Inbox(), hostname="127.0.0.1", port=18026, auth_require_tls=False, auth_exclude_mechanism=[other],
                     authenticator=lambda server, session, envelope, mechanism, data: AuthResult(success=data.password == b"sehr-geheim", handled=False))
    ctl.start()
    try:
        form = dict(smtp_host="127.0.0.1", smtp_port="18026", smtp_security="none", smtp_user="nutzer", mail_from="cockpit@example.org")
        admin.post("/verwaltung/e-mail", smtp_password="sehr-geheim", **form)
        t = admin.post("/verwaltung/e-mail/test", to="x@example.org")
        assert "Zugangsdaten ausgeblendet" in t and "Server: 235" in t and "App: rcpt to:" in t and "Server: 250 OK" in t
        for secret in (b"sehr-geheim", b"\0nutzer\0sehr-geheim"):
            assert secret.decode() not in t and base64.b64encode(secret).decode() not in t
        admin.post("/verwaltung/e-mail", smtp_password="falsch-falsch", **form)
        t = admin.post("/verwaltung/e-mail/test", to="x@example.org")
        assert "Server: 535" in t and "Fehler: Der Mailserver lehnt Benutzername oder Passwort ab." in t
    finally:
        ctl.stop()


def test_invite(admin, inbox, browser):
    admin.post("/verwaltung/benutzer/neu", kind="email", name="Cara", email="cara@example.org")
    link = inbox.link()
    b = browser()
    assert "stimmen nicht überein" in b.post(link, password=PW, repeat="anders-anders")
    assert "<h1>Übersicht</h1>" in b.post(link, password=PW, repeat=PW)                            # Eingeladene brauchen keine Freischaltung
    browser().get(link, 410)
    assert "<h1>Übersicht</h1>" in browser().login("cara@example.org")


def test_registration_with_approval(admin, inbox, browser, sql):
    b = browser()
    b.get("/registrieren", 404)                                                           # zuerst abgeschaltet
    assert "Registrieren" not in b.get("/anmelden")
    admin.post("/verwaltung/einstellungen", app_name="Mein Verein", base_url="http://localhost", registration="1", approval="1", default_group=gid(sql))
    assert "Mein Verein" in b.get("/anmelden") and "Registrieren" in b.get("/anmelden")
    first = b.post("/registrieren", name="Dora", email="Dora@example.org")
    link = inbox.link()
    assert "stimmt nicht" in b.login("dora@example.org")
    assert "schaltet dein Konto noch frei" in b.post(link, password=PW, repeat=PW)
    assert "wartet noch auf die Freischaltung" in b.login("dora@example.org")
    assert "1 Konto wartet" in admin.get("/verwaltung/benutzer")
    uid = sql("SELECT id FROM users WHERE email = 'dora@example.org'")[0]["id"]
    admin.post(f"/verwaltung/benutzer/{uid}/status", to="active")
    assert "freigeschaltet" in inbox.wait(2)["subject"]
    b.login("dora@example.org")
    assert "Noch kein Pistenplan" in b.get("/pistenplaene/")                                         # Gruppe für neue Konten
    # Zu einer bekannten Adresse sieht die Seite gleich aus, es kommt nur eine andere E-Mail
    assert browser().post("/registrieren", name="Eve", email="dora@example.org") == first
    assert "schon ein Konto" in inbox.wait(3)["subject"]
    assert sql("SELECT name FROM users WHERE id = %s", uid)[0]["name"] == "Dora"


def test_registration_without_approval(admin, inbox, browser):
    admin.post("/verwaltung/einstellungen", app_name="X", base_url="http://localhost", registration="1")
    b = browser()
    b.post("/registrieren", name="Dora", email="dora@example.org")
    assert "<h1>Übersicht</h1>" in b.post(inbox.link(), password=PW, repeat=PW)
    for _ in range(4):                                                                     # höchstens drei Mails je Stunde und Adresse
        browser().post("/registrieren", name="Dora", email="dora@example.org")
    inbox.wait(3)


def test_forgot_password(admin, inbox, make, browser, sql):
    b, uid = make("bob", email="bob@example.org")
    unknown = browser().post("/passwort-vergessen", email="niemand@example.org")
    assert "Link für ein neues Passwort" in unknown
    browser().post("/passwort-vergessen", email="bob@example.org")
    link = inbox.link(1)
    assert "<h1>Übersicht</h1>" in browser().post(link, password="neues-passwort-1", repeat="neues-passwort-1")
    assert "Anmelden" in b.get("/")                                                        # alte Sitzungen sind beendet
    assert "stimmt nicht" in browser().login("bob")
    # abgelaufen, gesperrt, oder Adresse geändert: Der Link gilt nicht mehr
    browser().post("/passwort-vergessen", email="bob@example.org")
    link = inbox.link(2)
    sql("UPDATE password_links SET expires = now() - interval '1 minute'")
    browser().get(link, 410)
    browser().post("/passwort-vergessen", email="bob@example.org")
    link = inbox.link(3)
    admin.post(f"/verwaltung/benutzer/{uid}", name="Bob", username="bob", email="neu@example.org")
    browser().post(link, 410, password=PW, repeat=PW)


def test_settings_validation(admin):
    for url in ("minigolf", "ftp://x", "http://x/pfad", "http://u@x", "http://[x"):
        assert 'class="note error"' in admin.post("/verwaltung/einstellungen", app_name="X", base_url=url), url


def test_all_pages(admin, sql):
    for p in ("", "konto", "anlagen/", "anlagen/neu", "pistenplaene/", "pistenplaene/neu", "pistenplaene/import", "pistenplaene/import/text", "baelle/", "baelle/neu", "baelle/import", "baelle/lackierungen", "ergebnisse/", "ergebnisse/neu", "ergebnisse/turniere/", "ergebnisse/turniere/neu", "ergebnisse/statistik", "tenants/", "tenants/neu", "inbox/", "inbox/aenderungen", "inbox/einladungen", "inbox/termine", *(f"verwaltung/{x}" for x in ("", "benutzer", "benutzer?q=%25&status=active", "benutzer/neu", "benutzer/neu?art=email", "benutzer/1",
              "gruppen", "gruppen/neu", f"gruppen/{gid(sql)}", "rollen", "rollen/neu", "rollen/1", "einstellungen", "betriebsmodus", "e-mail", "design"))):
        admin.get("/" + p)
    for p in ("gibt-es-nicht", "verwaltung/benutzer/99", "verwaltung/gruppen/99", "verwaltung/rollen/99"):
        admin.get("/" + p, 404)


def test_restart_keeps_everything(admin, browser, sql):
    import app as cockpit
    again = cockpit.create_app()                                                           # Migrationen laufen nur einmal
    try:
        assert sql("SELECT count(*) AS n FROM roles")[0]["n"] == 3
        r = again.test_client().post("/anmelden", data={"ident": "ada", "password": PW}, headers=ORIGIN)
        assert r.status_code == 302
    finally:
        again.extensions["pool"].close()


def test_web_app(app, admin):
    """Ohne Anmeldung und mit dem Namen aus den Einstellungen; alle Zeichen gibt es in der genannten Größe."""
    import io
    from PIL import Image
    r = app.test_client().get("/app.webmanifest")
    m = r.get_json(force=True)
    assert r.status_code == 200 and r.mimetype == "application/manifest+json" and (m["name"], m["display"], m["start_url"], m["scope"]) == ("Minigolf-Cockpit", "standalone", "/", "/")
    for i in [*m["icons"], {"src": "/static/app-180.png", "sizes": "180x180"}]:
        assert "{}x{}".format(*Image.open(io.BytesIO(app.test_client().get(i["src"]).data)).size) == i["sizes"]
    t = admin.get("/konto")
    assert 'rel="manifest" href="/app.webmanifest"' in t and "app-180.png" in t and "Zum Home-Bildschirm" in t and "Ohne HTTPS" in t


def test_design(admin, make, browser):
    b, _ = make("bob")
    assert 'data-mode="auto" data-color="gruen"' in b.get("/konto")
    t = b.post("/konto/design", mode="dunkel", color="blau")
    assert "Design gespeichert" in t and 'data-mode="dunkel" data-color="blau"' in t and t.count('name="theme-color"') == 1
    for bad in ({"mode": "x", "color": "blau"}, {"mode": "hell", "color": '"><b>'}, {}):
        t = b.post("/konto/design", **bad)
        assert "aus der Liste" in t and 'data-mode="dunkel" data-color="blau"' in t, bad
    again = browser()
    assert 'data-mode="dunkel" data-color="blau"' in again.login("bob")          # gilt auf jedem Gerät
    assert 'data-mode="auto" data-color="gruen"' in admin.get("/konto")           # nur für das eigene Konto
    assert "data-mode" not in browser().get("/anmelden")
    browser().post("/konto/design", mode="hell", color="blau")
    t = admin.get("/verwaltung/betriebsmodus")                                      # das Design überdeckt den Betriebsmodus nicht
    assert t.index("Personal Mode</b>") < t.index(">Aktiv<") < t.index("Shared Mode</b>")
    assert 'data-mode="dunkel"' in b.get("/")
