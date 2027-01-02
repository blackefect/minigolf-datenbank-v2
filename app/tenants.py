"""Tenants: eigene Arbeitsbereiche neben dem bisherigen Bestand, mit Mitgliedern, Einladungen und automatischer Bereinigung.

Der Arbeitsbereich steht in der Adresse: /tenant/5/baelle/ ist die Ballverwaltung im Tenant 5, ohne Vorsatz gilt der bisherige Bestand. Path nimmt den Vorsatz ab,
enter() prüft die Mitgliedschaft, url_for() setzt ihn von selbst wieder davor. Die Zeilen trennt die Datenbank (migrations/018_tenants.sql)."""
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeSerializer

from app import BERLIN, accounts, baelle, db, inbox, kopieren, mail, modus, settings
from app.access import MODULES, login_required
from app.accounts import Invalid

bp = Blueprint("tenants", __name__, url_prefix="/tenants")

WAIT = timedelta(days=30)           # bis zur Frage und von der Frage bis zur Löschung
INVITE = timedelta(days=14)
MINE = """SELECT t.*, m.is_admin, (SELECT count(*) FROM tenant_members WHERE tenant_id = t.id) AS members
          FROM tenants t JOIN tenant_members m ON m.tenant_id = t.id WHERE m.user_id = %(me)s"""


# --- Arbeitsbereich ---------------------------------------------------------------------------

class Path:
    """Nimmt /tenant/<id> vom Anfang der Adresse ab, damit die Seiten der Module in jedem Arbeitsbereich dieselben sind."""
    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        m = re.match(r"/tenant/([1-9][0-9]{0,8})(?=/|$)", environ["PATH_INFO"])
        if m:
            environ.update({"SCRIPT_NAME": environ.get("SCRIPT_NAME", "") + m[0], "PATH_INFO": environ["PATH_INFO"][m.end():] or "/", "cockpit.tenant": int(m[1])})
        return self.app(environ, start_response)


def home(tid):
    """Startseite eines Arbeitsbereichs, auch aus einem anderen heraus."""
    return f"/tenant/{tid}/" if tid else "/"


def member(tid, uid):
    return db.row(MINE + " AND t.id = %(t)s", {"me": uid, "t": tid}) if tid else None


def enter():
    """Arbeitsbereich aus der Adresse. Liefert eine Weiterleitung, wenn es ihn für dieses Konto nicht gibt."""
    tid = request.environ.get("cockpit.tenant")
    g.tenant = member(tid, g.user["id"]) if g.user else None
    if g.user and tid and not g.tenant:
        flash("Diesen Tenant gibt es nicht, oder du gehörst nicht dazu.", "error")
        return redirect(home(None))
    return None


def last(user):
    """Startseite des zuletzt gewählten Arbeitsbereichs."""
    return home(user["workspace"] if member(user["workspace"], user["id"]) else None)


def remember():
    """Die Startseite wählt den Arbeitsbereich. Wer neu zur App kommt, landet im zuletzt gewählten; dann liefert dies die Weiterleitung."""
    if not g.tenant and not request.referrer and last(g.user) != home(None):
        return redirect(last(g.user))
    tid = g.tenant and g.tenant["id"]
    if tid != g.user["workspace"]:
        db.run("UPDATE users SET workspace = %s WHERE id = %s", (tid, g.user["id"]))
    return None


def overview():
    """Meine Tenants, Einladungen an mich und offene Fragen, ob ein Tenant noch gebraucht wird."""
    if "tenants" not in g:
        me = {"me": g.user["id"], "wait": WAIT}
        g.tenants = {"mine": db.rows(MINE + " ORDER BY lower(t.name), t.id", me),
                     "invites": [{**i, "token": tokens().dumps(i["id"])} for i in db.rows(INVITES + " ORDER BY i.id", me)],
                     "questions": db.rows("""SELECT t.*, t.asked_at + %(wait)s AS delete_at FROM tenants t WHERE asked_at IS NOT NULL
                                             AND (EXISTS (SELECT 1 FROM tenant_members WHERE tenant_id = t.id AND user_id = %(me)s)
                                                  OR creator_id = %(me)s AND NOT EXISTS (SELECT 1 FROM tenant_members WHERE tenant_id = t.id)) ORDER BY asked_at, id""", me)}
    return g.tenants


# --- Verwaltung ----------------------------------------------------------------------------------

def load(tid, admin=True):
    """Mein Tenant, zum Ändern gesperrt: So bleiben Prüfungen wie „letzter Admin“ bis zum Speichern richtig."""
    if request.method == "POST":
        db.run("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (tid,))
    t = member(tid, g.user["id"]) or abort(404)
    if admin and not t["is_admin"]:
        abort(403)
    return t


def clean(f):
    return accounts.clean_name(f.get("name"), limit=60), f.get("description", "").replace("\r\n", "\n").strip()[:300]


@bp.get("/")
@login_required
def index():
    return render_template("tenants/index.html")


@bp.route("/neu", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        try:
            tid = db.value("INSERT INTO tenants (name, description, creator_id) VALUES (%s, %s, %s) RETURNING id", (*clean(request.form), g.user["id"]))
            db.run("INSERT INTO tenant_members (tenant_id, user_id, is_admin) VALUES (%s, %s, true)", (tid, g.user["id"]))
            with modus.inside(tid):
                db.run("INSERT INTO ball_finishes (name) SELECT unnest(%s::text[])", (list(baelle.FINISHES),))
            flash("Tenant angelegt. Lade jetzt die anderen ein.", "ok")
            return redirect(url_for(".tenant", tid=tid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("tenants/new.html", f=request.form)


@bp.route("/<int:tid>", methods=["GET", "POST"])
@login_required
def tenant(tid):
    t = load(tid, admin=request.method == "POST")
    if request.method == "POST":
        try:
            db.run("UPDATE tenants SET name = %s, description = %s WHERE id = %s", (*clean(request.form), tid))
            inbox.tell_members(tid, "tenant", "hat die Angaben des Tenants geändert.", f"/tenants/{tid}", f"tenant:{tid}")
            flash("Tenant gespeichert.", "ok")
            return redirect(url_for(".tenant", tid=tid))
        except Invalid as e:
            flash(str(e), "error")
    members = db.rows("SELECT u.id, u.name, m.is_admin FROM tenant_members m JOIN users u ON u.id = m.user_id WHERE m.tenant_id = %s ORDER BY NOT m.is_admin, lower(u.name), u.id", (tid,))
    invited = db.rows("SELECT i.id, i.expires, u.name FROM tenant_invites i JOIN users u ON u.id = i.user_id WHERE i.tenant_id = %s AND i.expires > now() ORDER BY lower(u.name), i.id", (tid,))
    return render_template("tenants/tenant.html", t=t, f=request.form, members=members, invited=invited, admins=sum(m["is_admin"] for m in members))


@bp.post("/<int:tid>/module")
@login_required
def modules(tid):
    """Module für alle Mitglieder ein- und ausschalten. Gespeichert sind die ausgeschalteten, die Daten bleiben."""
    t, on = load(tid), request.form.getlist("module")
    off = [m.key for m in MODULES.values() if not m.admin and m.key not in on]
    changes = [f"{MODULES[k].name} {'ausgeschaltet' if k in off else 'eingeschaltet'}" for k in MODULES if (k in off) != (k in t["modules_off"])]
    if changes:
        db.run("UPDATE tenants SET modules_off = %s WHERE id = %s", (off, tid))
        inbox.tell_members(tid, "tenant", f"hat Module umgestellt: {', '.join(changes)}.", home(tid))
    flash("Module gespeichert.", "ok")
    return redirect(url_for(".tenant", tid=tid))


def other_admin(tid, uid, text):
    """Solange jemand bleibt, braucht ein Tenant einen Admin."""
    if db.value("SELECT EXISTS (SELECT 1 FROM tenant_members WHERE tenant_id = %(t)s AND user_id <> %(u)s) AND NOT EXISTS (SELECT 1 FROM tenant_members WHERE tenant_id = %(t)s AND user_id <> %(u)s AND is_admin)",
                {"t": tid, "u": uid}):
        raise Invalid(text)


@bp.post("/<int:tid>/mitglieder/<int:uid>/rolle")
@login_required
def role(tid, uid):
    load(tid)
    admin = request.form.get("admin") == "1"
    try:
        if not admin:
            other_admin(tid, uid, "Das ist der einzige Admin. Ernenne zuerst einen weiteren.")
        name = db.value("UPDATE tenant_members SET is_admin = %s WHERE tenant_id = %s AND user_id = %s RETURNING (SELECT name FROM users WHERE id = user_id)", (admin, tid, uid)) or abort(404)
        inbox.tell([uid], "tenant", f"{g.user['name']} hat dich zum {'Admin' if admin else 'Mitglied'} gemacht.", f"/tenants/{tid}", f"rolle:{tid}", tid)
        flash(f"{name} ist jetzt {'Admin' if admin else 'Mitglied'}.", "ok")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(url_for(".tenant", tid=tid))


@bp.post("/<int:tid>/mitglieder/<int:uid>/entfernen")
@login_required
def remove(tid, uid):
    t = load(tid)
    if uid == g.user["id"]:
        abort(400)                                                          # dafür gibt es „verlassen“
    db.run("DELETE FROM tenant_members WHERE tenant_id = %s AND user_id = %s RETURNING user_id", (tid, uid)).fetchone() or abort(404)
    db.run("UPDATE tenants SET creator_id = %s WHERE id = %s AND creator_id = %s", (g.user["id"], tid, uid))       # ein Ausgeschlossener bekommt später keinen Zugriff zurück
    inbox.tell([uid], "tenant", f"{g.user['name']} hat dich aus dem Tenant „{t['name']}“ entfernt.")
    flash("Mitglied entfernt. Was es hier angelegt hat, bleibt im Tenant.", "ok")
    return redirect(url_for(".tenant", tid=tid))


@bp.post("/<int:tid>/verlassen")
@login_required
def leave(tid):
    t = load(tid, admin=False)
    try:
        other_admin(tid, g.user["id"], "Du bist der einzige Admin. Ernenne zuerst einen weiteren, dann kannst du gehen.")
    except Invalid as e:
        flash(str(e), "error")
        return redirect(url_for(".tenant", tid=tid))
    db.run("DELETE FROM tenant_members WHERE tenant_id = %s AND user_id = %s", (tid, g.user["id"]))
    inbox.tell_members(tid, "tenant", "hat den Tenant verlassen.", f"/tenants/{tid}")
    flash(f"Du hast „{t['name']}“ verlassen.", "ok")
    return redirect("/tenants/")                                            # ohne url_for: der Arbeitsbereich dieser Adresse ist jetzt vielleicht zu


# --- Einladungen: nur für bestehende Konten, 14 Tage gültig ------------------------------------------

INVITES = """SELECT i.id, i.tenant_id, i.invited_by, i.expires, t.name, t.description, u.name AS inviter FROM tenant_invites i JOIN tenants t ON t.id = i.tenant_id LEFT JOIN users u ON u.id = i.invited_by
             WHERE i.user_id = %(me)s AND i.expires > now()"""


def tokens():
    """Signierter Verweis auf eine Einladung. Gültig ist er nur für das eingeladene Konto und solange es sie gibt."""
    return URLSafeSerializer(current_app.config["SECRET_KEY"], salt="tenant-invite")


@bp.post("/<int:tid>/einladen")
@login_required
def invite(tid):
    t = load(tid)
    try:
        if accounts.throttle(f"share:{g.user['id']}", 30, 15):              # wie beim Freigeben: sonst ließen sich Konten durchprobieren
            raise Invalid("Zu viele Versuche. Bitte warte eine Viertelstunde.")
        load(tid)                                                           # throttle hat gespeichert und die Sperre gelöst
        other = modus.recipient(request.form.get("ident"))
        if member(tid, other["id"]):
            raise Invalid(f"{other['name']} ist schon dabei.")
        iid = db.value("""INSERT INTO tenant_invites (tenant_id, user_id, invited_by, expires) VALUES (%s, %s, %s, now() + %s)
                          ON CONFLICT (tenant_id, user_id) DO UPDATE SET invited_by = EXCLUDED.invited_by, expires = EXCLUDED.expires RETURNING id""", (tid, other["id"], g.user["id"], INVITE))
        flash(f"{other['name']} ist eingeladen und sieht die Einladung in der Inbox.", "ok")
        if other["email"] and "einladungen" in other["mail_topics"]:
            mail.send_later(other["email"], "Einladung in einen Tenant", f"Hallo {other['name']},\n\n{g.user['name']} lädt dich in den Tenant „{t['name']}“ ein. Dort teilt ihr alle Daten. Hier nimmst du an oder lehnst ab:\n\n"
                            f"{settings.get('base_url')}/tenants/einladung/{tokens().dumps(iid)}\n\nDie Einladung gilt {INVITE.days} Tage.")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(url_for(".tenant", tid=tid))


@bp.post("/<int:tid>/einladungen/<int:iid>/zurueckziehen")
@login_required
def withdraw(tid, iid):
    load(tid)
    db.run("DELETE FROM tenant_invites WHERE id = %s AND tenant_id = %s", (iid, tid))
    flash("Einladung zurückgezogen.", "ok")
    return redirect(url_for(".tenant", tid=tid))


@bp.route("/einladung/<token>", methods=["GET", "POST"])
@login_required
def answer(token):
    try:
        args = {"me": g.user["id"], "id": tokens().loads(token)}
    except BadSignature:
        abort(404)
    if request.method == "POST":
        db.run("SELECT 1 FROM tenants WHERE id = (SELECT tenant_id FROM tenant_invites WHERE id = %(id)s) FOR UPDATE", args)
    i = db.row(INVITES + " AND i.id = %(id)s", args)
    if not i:
        flash("Diese Einladung gilt nicht mehr oder gehört zu einem anderen Konto.", "error")
        return redirect("/tenants/")
    if request.method == "GET":
        return render_template("tenants/invite.html", i={**i, "token": token})
    db.run("DELETE FROM tenant_invites WHERE id = %s", (i["id"],))
    if request.form.get("answer") != "annehmen":
        inbox.tell([i["invited_by"]], "tenant", f"{g.user['name']} hat die Einladung abgelehnt.", tenant_id=i["tenant_id"])
        flash(f"Einladung in „{i['name']}“ abgelehnt.", "ok")
        return redirect("/tenants/")
    db.run("INSERT INTO tenant_members (tenant_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (i["tenant_id"], g.user["id"]))
    inbox.tell_members(i["tenant_id"], "tenant", "ist jetzt Mitglied.", f"/tenants/{i['tenant_id']}")
    flash(f"Du bist jetzt Mitglied in „{i['name']}“.", "ok")
    return redirect(home(i["tenant_id"]))


# --- In einen Tenant kopieren ----------------------------------------------------------------------------

def targets(kind, row):
    """Meine anderen Tenants, wenn ich diesen Eintrag kopieren darf: nur was ich ändern dürfte, nichts bloß Freigegebenes."""
    here = g.tenant and g.tenant["id"]
    return [(t["id"], t["name"]) for t in overview()["mine"] if t["id"] != here and kopieren.KINDS[kind][0] not in t["modules_off"]] if kopieren.allowed(kind, row) else []


@bp.post("/kopieren/<kind>/<int:iid>")
@login_required
def copy(kind, iid):
    row, back = kopieren.load(kind, iid)
    options = {str(k): name for k, name in targets(kind, row)}
    try:
        to = request.form.get("tenant", "")
        if to not in options:
            raise Invalid("Bitte wähle den Tenant aus.")
        db.run("SELECT 1 FROM tenants WHERE id = %s FOR UPDATE", (to,))     # doppelt abgeschickt: die zweite Anfrage sieht die Kopie der ersten
        member(int(to), g.user["id"]) or abort(404)
        with modus.inside(int(to)):
            kopieren.copy(kind, row, int(to))
        inbox.tell_members(int(to), "tenant", f"hat etwas in den Tenant kopiert: {kopieren.NAMES[kind]}.", f"{home(to)}{kopieren.KINDS[kind][0]}/")
        flash(f"In den Tenant „{options[to]}“ kopiert. Original und Kopie sind unabhängig voneinander.", "ok")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(back)


# --- Löschen und automatische Bereinigung ------------------------------------------------------------------

def erase(tid):
    """Tenant mit allem, was ihm gehört; nur innerhalb von db.unscoped(). Die Tabellen in umgekehrter Reihenfolge: erst was an anderem hängt."""
    db.scope(None, "")
    for t in (*reversed(modus.OWNED), "plan_images"):
        db.run(f"DELETE FROM {t} WHERE tenant_id = %s", (tid,))
    db.run("DELETE FROM tenants WHERE id = %s", (tid,))


def responsible(tid):
    """Löschen und behalten darf ein Admin, ohne Mitglieder der Ersteller. Liefert den gesperrten Tenant."""
    t = db.row("SELECT t.*, (SELECT count(*) FROM tenant_members WHERE tenant_id = t.id) AS members FROM tenants t WHERE id = %s FOR UPDATE", (tid,)) or abort(404)
    if not (t["creator_id"] == g.user["id"] and not t["members"]):
        load(tid)
    return t


@bp.route("/<int:tid>/loeschen", methods=["GET", "POST"])
@login_required
def delete(tid):
    t = responsible(tid)
    if request.method == "POST":
        if " ".join(request.form.get("name", "").split()).lower() == t["name"].lower():
            members = [r["user_id"] for r in db.rows("SELECT user_id FROM tenant_members WHERE tenant_id = %s", (tid,))]
            inbox.tell(members, "tenant", f"{g.user['name']} hat den Tenant „{t['name']}“ mit allen Daten gelöscht.")
            with db.unscoped():
                erase(tid)
            flash(f"Tenant „{t['name']}“ und seine Daten sind gelöscht.", "ok")
            return redirect("/tenants/")
        flash("Der Name stimmt nicht. Gelöscht wurde nichts.", "error")
    with db.unscoped():
        content = {name: n for table, name in modus.OWNED.items() if table != "ball_finishes" and (n := db.value(f"SELECT count(*) FROM {table} WHERE tenant_id = %s", (tid,)))}
        if n := db.value("SELECT count(*) FROM events WHERE tenant_id = %s", (tid,)):
            content["Termine"] = n
    return render_template("tenants/delete.html", t=t, content=content)


@bp.post("/<int:tid>/behalten")
@login_required
def keep(tid):
    """Antwort auf die Frage: Die Frist beginnt neu. Gibt es keine Mitglieder mehr, ist der Ersteller wieder dabei."""
    t = responsible(tid)
    if t["asked_at"]:
        db.run("UPDATE tenants SET idle_since = now(), asked_at = NULL WHERE id = %s", (tid,))
        if not t["members"]:
            db.run("INSERT INTO tenant_members (tenant_id, user_id, is_admin) VALUES (%s, %s, true)", (tid, g.user["id"]))
        flash(f"„{t['name']}“ bleibt. Solange du allein bist, fragen wir in {WAIT.days} Tagen wieder.", "ok")
    return redirect("/tenants/")


def sweep(now=None):
    """Fällige Tenants mit höchstens einem Mitglied: erst fragen, 30 Tage später ohne Antwort löschen. Jeder Schritt wird gleich gespeichert und wirkt deshalb nur einmal."""
    now = now or datetime.now(timezone.utc)
    alone = "(SELECT count(*) FROM tenant_members WHERE tenant_id = tenants.id) <= 1"
    with db.unscoped():
        db.run("DELETE FROM tenant_invites WHERE expires < %s", (now,))
        db.conn().commit()
        for r in db.rows("SELECT id FROM tenants WHERE asked_at <= %s ORDER BY id", (now - WAIT,)):
            # Sperre und erneute Prüfung: Jemand kann gerade beigetreten sein oder geantwortet haben
            if db.row("SELECT 1 FROM tenants WHERE id = %s AND asked_at <= %s FOR UPDATE SKIP LOCKED", (r["id"], now - WAIT)) and db.value(f"SELECT {alone} FROM tenants WHERE id = %s", (r["id"],)):
                erase(r["id"])
                current_app.logger.warning("Tenant %s ohne Antwort gelöscht", r["id"])
            db.conn().commit()
        asked = db.rows(f"UPDATE tenants SET asked_at = %s WHERE idle_since <= %s AND asked_at IS NULL AND {alone} RETURNING id, name, creator_id", (now, now - WAIT))
        db.conn().commit()                                                  # vor dem Versand: lieber keine E-Mail als zwei
        for t in asked if settings.mail_ready() else ():
            u = db.row("""SELECT u.name, u.email FROM users u WHERE u.status = 'active' AND u.email IS NOT NULL
                          AND u.id = coalesce((SELECT user_id FROM tenant_members WHERE tenant_id = %(id)s LIMIT 1), %(creator_id)s)""", t)
            if u:
                mail.send_later(u["email"], "Wird dieser Arbeitsbereich noch benötigt?", f"Hallo {u['name']},\n\nder Tenant „{t['name']}“ hat höchstens ein Mitglied. Wird dieser Arbeitsbereich noch benötigt? Antworte hier mit „Behalten“ oder „Löschen“:\n\n"
                                f"{settings.get('base_url')}/tenants/\n\nOhne Antwort wird er am {(now + WAIT).astimezone(BERLIN):%d.%m.%Y} mit allen Daten gelöscht.")


def start(app):
    """Hintergrundprozess: gleich nach dem Start und dann jede Stunde. Die Fristen stehen in der Datenbank und überstehen Neustarts."""
    def loop():
        while True:
            try:
                with app.app_context():
                    sweep()
            except Exception:
                app.logger.exception("Bereinigung der Tenants fehlgeschlagen")
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True).start()
