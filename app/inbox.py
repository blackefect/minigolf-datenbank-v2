"""Inbox jedes Kontos: Änderungen (Tabelle notices), Einladungen in Tenants und Terminabfragen. Sie gilt über alle Arbeitsbereiche hinweg.

Module melden Änderungen mit news() an die anderen Mitglieder des Tenants, tell() schreibt an bestimmte Konten. Jede Nachricht hat eine Art aus TOPICS;
wer sie unter „Mein Konto“ gewählt hat, bekommt sie auch per E-Mail."""
from flask import Blueprint, abort, g, redirect, render_template, request, url_for

from app import db, mail, settings
from app.access import login_required

bp = Blueprint("inbox", __name__, url_prefix="/inbox")

TABS = {"aenderungen": "Änderungen", "einladungen": "Einladungen", "termine": "Termine"}
KEEP = "90 days"
# Arten von Nachrichten, in der Reihenfolge der Seite „Mein Konto“. Was ein Konto gewählt hat, steht in users.mail_topics
TOPICS = {
    "freischaltung": ("Neue Konten", "Jemand hat sich registriert und wartet auf die Freischaltung"),
    "einladungen": ("Einladungen", "Jemand lädt dich in einen Tenant ein"),
    "termine": ("Termine", "In deinen Tenants neu, geändert, verschoben, abgesagt oder gelöscht"),
    "runden": ("Deine Runden", "Jemand erfasst, ändert oder löscht eine Runde von dir"),
    "turniere": ("Turniere", "In deinen Tenants neu, geändert oder gelöscht"),
    "plaene": ("Pistenpläne", "In deinen Tenants neu, geändert oder gelöscht"),
    "anlagen": ("Anlagen", "In deinen Tenants neu, geändert oder gelöscht"),
    "teilen": ("Geteiltes", "Jemand teilt etwas mit dir"),
    "tenant": ("Tenants", "Mitglieder, Rollen, Module und hineinkopierte Einträge"),
}
# Nachrichten aus einem Tenant sieht nur, wer noch dazugehört
VISIBLE = "user_id = %(me)s AND (tenant_id IS NULL OR EXISTS (SELECT 1 FROM tenant_members m WHERE m.tenant_id = notices.tenant_id AND m.user_id = %(me)s))"


def write(users, topic, text, path="", tenant_id=None):
    """E-Mail an die Konten, die diese Art gewählt haben. Sie geht erst raus, wenn die Anfrage gespeichert ist (deliver)."""
    if not settings.mail_ready():
        return
    base, tenant = settings.get("base_url"), db.value("SELECT name FROM tenants WHERE id = %s", (tenant_id,))
    body = "\n\n".join(filter(None, (text, tenant and f"Tenant: {tenant}", path and base + path, f"Welche E-Mails du bekommst, stellst du hier ein:\n{base}/konto#benachrichtigungen")))
    for u in db.rows("SELECT name, email FROM users WHERE id = ANY(%s) AND status = 'active' AND email IS NOT NULL AND %s = ANY(mail_topics)", (users, topic)):
        g.setdefault("mails", []).append((u["email"], " ".join(text.split()).rstrip(".")[:150], f"Hallo {u['name']},\n\n{body}"))


def deliver(response):
    """Läuft nach dem Speichern der Anfrage. Hat sie nicht geklappt, geht auch nichts raus."""
    mails = g.pop("mails", None)
    if mails and response.status_code < 400:
        mail.send_all(mails)
    return response


def tell(users, topic, text, path="", key="", tenant_id=None):
    """Nachricht an Konten, nie an mich selbst. path ist eine Adresse dieser App, samt Arbeitsbereich."""
    assert topic in TOPICS
    users = [u for u in users if u and not (g.user and u == g.user["id"])]
    if users:
        with db.unscoped():
            # Wer an einem Plan arbeitet, speichert oft: dieselbe Meldung kommt erst nach einer Stunde Ruhe wieder per E-Mail
            recent = {r["user_id"] for r in db.rows("""SELECT user_id FROM (SELECT DISTINCT ON (user_id) user_id, text, created FROM notices WHERE user_id = ANY(%s) AND key = %s AND key <> '' ORDER BY user_id, created DESC, id DESC) last
                                                       WHERE text = %s AND created > now() - interval '1 hour'""", (users, key, text))}
            write([u for u in users if u not in recent], topic, text, path, tenant_id)
            db.run("""INSERT INTO notices (user_id, tenant_id, key, text, path) SELECT u, %s, %s, %s, %s FROM unnest(%s::int[]) u
                      ON CONFLICT (user_id, key) WHERE read_at IS NULL AND key <> '' DO UPDATE SET text = EXCLUDED.text, path = EXCLUDED.path, created = now()""", (tenant_id, key, text, path, users))


def drop(key):
    """Erledigt: die Nachricht bei allen entfernen."""
    with db.unscoped():
        db.run("DELETE FROM notices WHERE key = %s", (key,))


def others(tid):
    return [r["user_id"] for r in db.rows("SELECT user_id FROM tenant_members WHERE tenant_id = %s AND user_id <> %s", (tid, g.user["id"]))]


def tell_members(tid, topic, text, path="", key=""):
    """Allen anderen Mitgliedern eines Tenants: „Eva hat …“."""
    tell(others(tid), topic, f"{g.user['name']} {text}", path, key, tid)


def news(topic, text, path="", key=""):
    """Etwas hat sich im jetzigen Tenant geändert. Außerhalb der Tenants meldet die App nichts."""
    if g.tenant:
        tell_members(g.tenant["id"], topic, text, path, key)


def open_items():
    """{Reiter: Zahl}, was noch ungelesen ist oder eine Antwort braucht."""
    from app import tenants, termine
    if "inbox" not in g:
        w = tenants.overview()
        g.inbox = {"aenderungen": db.value(f"SELECT count(*) FROM notices WHERE read_at IS NULL AND {VISIBLE}", {"me": g.user["id"]}) + len(w["questions"]),
                   "einladungen": len(w["invites"]), "termine": termine.waiting()}
    return g.inbox


@bp.get("/", defaults={"tab": None})
@bp.get("/<tab>")
@login_required
def index(tab):
    """Ohne Reiter der erste, in dem etwas offen ist. Gezeigte Nachrichten gelten als gelesen."""
    from app import termine
    counts = open_items()
    if tab is None:
        tab = next((t for t in TABS if counts[t]), "aenderungen")
    if tab not in TABS:
        abort(404)
    me, notices = {"me": g.user["id"]}, []
    if tab == "aenderungen":
        db.run(f"DELETE FROM notices WHERE user_id = %(me)s AND created < now() - interval '{KEEP}'", me)
        notices = db.rows(f"SELECT notices.*, (SELECT name FROM tenants WHERE id = tenant_id) AS tenant FROM notices WHERE {VISIBLE} ORDER BY created DESC, id DESC LIMIT 100", me)
        db.run("UPDATE notices SET read_at = now() WHERE read_at IS NULL AND id = ANY(%s)", ([n["id"] for n in notices],))
        del g.inbox
    return render_template("inbox/index.html", tab=tab, TABS=TABS, notices=notices, events=termine.mine() if tab == "termine" else [])


@bp.post("/termine/<int:eid>")
@login_required
def reply(eid):
    from app import termine
    termine.reply(eid, request.form)
    return redirect(url_for(".index", tab="termine"))
