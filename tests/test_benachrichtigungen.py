"""E-Mails zur Inbox: Arten wählen, Empfänger, keine Wiederholung, Hinweis auf neue Konten."""
import time
from datetime import timedelta

from conftest import PW
from test_app import group
from test_tenants import In, found, join
from test_termine import SOON, plan, texts

ON = dict(app_name="Verein", base_url="http://localhost", registration="1", approval="1")


def choose(b, *topics):
    assert "Benachrichtigungen gespeichert" in b.post("/konto/benachrichtigungen", topic=list(topics))


def sent(inbox, n):
    """Die n-te E-Mail und die Gewissheit, dass es nicht mehr sind."""
    if n:
        inbox.wait(n)
    time.sleep(.3)
    assert len(inbox.mails) == n, [m["subject"] for m in inbox.mails]
    return inbox.mails[-1] if n else None


def test_choice(admin, inbox, make, sql):
    b, _ = make("bob")
    assert "keine E-Mail-Adresse" in b.get("/konto")
    e, eid = make("eva", email="eva@example.org")
    t = e.get("/konto")
    assert 'value="termine"' in t and "Neue Konten" not in t                                # freischalten darf Eva nicht
    choose(e, "termine", "quatsch", "freischaltung")
    assert sql("SELECT mail_topics FROM users WHERE id = %s", eid)[0]["mail_topics"] == ["freischaltung", "termine"]      # Unsichtbares bleibt, wie es war
    choose(e)
    assert sql("SELECT mail_topics FROM users WHERE id = %s", eid)[0]["mail_topics"] == ["freischaltung"]


def test_mails_follow_the_choice(admin, inbox, make, sql):
    (b, _), (e, eid) = make("bob", email="bob@example.org"), make("eva", email="eva@example.org")
    found(b)
    join(b, e, "eva")
    assert "Einladung" in sent(inbox, 1)["subject"] and inbox.mails[0]["to"] == "eva@example.org"      # wie bisher, ohne etwas einzustellen
    In(b, 1).post("/anlagen/neu", name="Park")
    sent(inbox, 1)                                                                                     # nicht gewählt: nur die Inbox
    assert "Bob hat die Anlage „Park“ angelegt." in texts(sql, eid)
    choose(e, "termine", "anlagen")
    plan(In(b, 1))
    m = sent(inbox, 2)
    assert m["to"] == "eva@example.org" and "Training" in m["subject"] and "http://localhost/tenant/1/termine/1" in m["text"] and "Tenant: Team" in m["text"] and "/konto#benachrichtigungen" in m["text"]
    venue = dict(name="Park")
    for n in range(3):
        In(b, 1).post("/anlagen/1/bearbeiten", **venue, notes=str(n))
    assert "geändert" in sent(inbox, 3)["subject"]                                                     # dreimal gespeichert, eine E-Mail
    sql("UPDATE notices SET created = now() - interval '2 hours' RETURNING 1")
    In(b, 1).post("/anlagen/1/bearbeiten", **venue, notes="neu")
    sent(inbox, 4)
    for days in (1, 2, 1):                                                                             # jeder neue Tag ist eine neue Meldung
        plan(In(b, 1), "/termine/1/bearbeiten", day=str(SOON + timedelta(days=days)))
    sent(inbox, 7)
    In(b, 1).post("/termine/neu", kind="training", title="", day=str(SOON))                            # abgelehnt: nichts geht raus
    admin.post(f"/verwaltung/benutzer/{eid}/status", to="locked")
    In(b, 1).post("/termine/1/absagen", cancelled="1")
    sent(inbox, 7)                                                                                     # gesperrte Konten bekommen nichts


def test_invitation_mail_can_be_switched_off(admin, inbox, make):
    (b, _), (e, _) = make("bob"), make("eva", email="eva@example.org")
    choose(e)
    found(b)
    join(b, e, "eva")
    sent(inbox, 0)


def test_new_accounts_reach_everyone_who_may_approve(admin, inbox, make, browser, sql):
    (b, bid), (e, eid), (k, kid) = make("bob", email="bob@example.org"), make("eva", email="eva@example.org"), make("kai", email="kai@example.org")
    admin.post(f"/verwaltung/benutzer/{bid}", name="Bob", username="bob", email="bob@example.org", is_admin="1")
    group(admin, sql, "Empfang", [kid], benutzer="Bearbeiten")
    admin.post("/verwaltung/einstellungen", **ON)
    d = browser()
    d.post("/registrieren", name="Dora", email="dora@example.org")
    link = inbox.link()
    sent(inbox, 1)                                                                                     # vor der Bestätigung erfährt es niemand
    d.post(link, password=PW, repeat=PW)
    sent(inbox, 3)
    uid = sql("SELECT id FROM users WHERE email = 'dora@example.org'")[0]["id"]
    assert {m["to"] for m in inbox.mails[1:]} == {"bob@example.org", "kai@example.org"}
    assert all(f"http://localhost/verwaltung/benutzer/{uid}" in m["text"] and "Dora (dora@example.org)" in m["text"] for m in inbox.mails[1:])
    assert "Dora (dora@example.org) wartet auf die Freischaltung." in admin.get("/inbox/aenderungen")  # ohne Adresse wenigstens in der Inbox
    assert not texts(sql, eid)
    browser().post("/passwort-vergessen", email="dora@example.org")                                    # wer wartet und ein neues Passwort setzt, meldet sich nicht noch einmal
    browser().post(inbox.link(4), password=PW + "x", repeat=PW + "x")
    sent(inbox, 4)
    admin.post(f"/verwaltung/benutzer/{uid}/status", to="active")
    assert not texts(sql, bid) and sent(inbox, 5)["to"] == "dora@example.org"                          # erledigt
