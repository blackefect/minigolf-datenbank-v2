"""Administration: Benutzer, Gruppen, Rollen, Einstellungen, E-Mail.

Benutzer verwalten kann auch, wer das Recht über eine Gruppe hat; Administratoren und Gruppenzugehörigkeiten sind dann tabu,
sonst könnte man sich selbst mehr Rechte geben. Alles andere hier ist Administratoren vorbehalten.
"""
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit

import psycopg
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from app import access, accounts, db, inbox, mail, modus, settings
from app.access import ACTIONS, MODULES, admin_only, requires
from app.accounts import Invalid

bp = Blueprint("admin", __name__, url_prefix="/verwaltung")
SECURITY = {"starttls": "STARTTLS (meist Port 587)", "tls": "TLS (meist Port 465)", "none": "Keine (nur im eigenen Netz)"}


@bp.get("/")
@access.login_required
def index():
    if access.can("benutzer"):
        return redirect(url_for(".users"))
    abort(403)


def ids(name):
    return sorted({int(v) for v in request.form.getlist(name) if v.isdecimal() and len(v) < 10})


# --- Benutzer ------------------------------------------------------------------------

def load_user(uid):
    u = db.row("SELECT * FROM users WHERE id = %s", (uid,)) or abort(404)
    return u


def editable(uid):
    """Konto zum Ändern laden und sperren. Administratoren ändern nur Administratoren."""
    db.run("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
    u = load_user(uid)
    if u["is_admin"] and not g.user["is_admin"]:
        abort(403)
    return u


def keep_an_admin(u, action):
    if u["id"] == g.user["id"]:
        raise Invalid(f"Das eigene Konto kannst du nicht {action}.")
    if u["is_admin"] and not db.value("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin AND status = 'active' AND id <> %s)", (u["id"],)):
        raise Invalid("Das ist der letzte aktive Administrator.")


def save_unique(sql, args):
    try:
        with db.conn().transaction():
            return db.run(sql, args)
    except psycopg.errors.UniqueViolation as e:
        what = {"users_username": "Diesen Benutzernamen", "users_email": "Diese E-Mail-Adresse"}.get(e.diag.constraint_name, "Diesen Namen")
        raise Invalid(f"{what} gibt es schon.")


def set_groups(uid):
    if g.user["is_admin"]:
        db.run("DELETE FROM group_members WHERE user_id = %s", (uid,))
        db.run("INSERT INTO group_members SELECT id, %s FROM groups WHERE id = ANY(%s)", (uid, ids("groups")))


@bp.get("/benutzer")
@requires("benutzer")
def users():
    q, status = request.args.get("q", "").strip(), request.args.get("status", "")
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    found = db.rows("""SELECT u.*, ARRAY(SELECT g.name FROM groups g JOIN group_members m ON m.group_id = g.id WHERE m.user_id = u.id ORDER BY lower(g.name)) AS groups
                       FROM users u WHERE (u.name ILIKE %(q)s OR u.username ILIKE %(q)s OR u.email ILIKE %(q)s) AND (%(s)s = '' OR u.status = %(s)s)
                       ORDER BY u.status <> 'waiting', lower(u.name), u.id""", {"q": like, "s": status})
    return render_template("admin/users.html", users=found, q=q, status=status)


@bp.route("/benutzer/neu", methods=["GET", "POST"])
@requires("benutzer", "anlegen")
def user_new():
    f = request.form
    kind = f.get("kind") or request.args.get("art", "lokal")
    kind = kind if kind in ("lokal", "email") else "lokal"
    if request.method == "POST":
        try:
            name = accounts.clean_name(f.get("name"))
            if kind == "email":
                if not settings.mail_ready():
                    raise Invalid("Der E-Mail-Versand ist noch nicht eingerichtet.")
                args = (name, None, accounts.clean_email(f.get("email")), "invited", "invite")
            else:
                password = accounts.clean_password(f.get("password"))
                args = (name, accounts.clean_username(f.get("username")), accounts.clean_email(f["email"]) if f.get("email", "").strip() else None, "active", "local")
            u = save_unique("INSERT INTO users (name, username, email, status, origin) VALUES (%s, %s, %s, %s, %s) RETURNING *", args).fetchone()
            set_groups(u["id"])
            if kind == "lokal":
                accounts.set_password(u["id"], password, must_change=True)
                flash(f"Konto „{name}“ angelegt. Das Startpasswort muss beim ersten Anmelden geändert werden.", "ok")
            else:
                invite(u)
            return redirect(url_for(".user", uid=u["id"]))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("admin/user_new.html", f=f, kind=kind, groups=db.rows("SELECT * FROM groups ORDER BY lower(name)"),
                           chosen=ids("groups"), suggestion=f.get("password") or secrets.token_urlsafe(10))


def invite(u):
    try:
        accounts.send_invite(u)
        flash(f"Einladung an {u['email']} gesendet.", "ok")
    except mail.MailError as e:
        flash(f"Das Konto ist angelegt, aber die Einladung ging nicht raus: {e}", "error")


@bp.route("/benutzer/<int:uid>", methods=["GET", "POST"])
@requires("benutzer")
def user(uid):
    f = request.form
    if request.method == "POST":
        if not access.can("benutzer", "bearbeiten"):
            abort(403)
        u = editable(uid)
        try:
            name = accounts.clean_name(f.get("name"))
            username = accounts.clean_username(f["username"]) if f.get("username", "").strip() else None
            email = accounts.clean_email(f["email"]) if f.get("email", "").strip() else None
            if not username and not email:
                raise Invalid("Ein Konto braucht einen Benutzernamen oder eine E-Mail-Adresse.")
            admin = u["is_admin"]
            if g.user["is_admin"]:
                admin = f.get("is_admin") == "1"
                if u["is_admin"] and not admin:
                    keep_an_admin(u, "herabstufen")
            save_unique("UPDATE users SET name = %s, username = %s, email = %s, is_admin = %s WHERE id = %s", (name, username, email, admin, uid))
            if email != u["email"]:                                     # alte Links gingen an die alte Adresse
                db.run("DELETE FROM password_links WHERE user_id = %s", (uid,))
            set_groups(uid)
            flash("Änderungen gespeichert.", "ok")
            return redirect(url_for(".user", uid=uid))
        except Invalid as e:
            flash(str(e), "error")
    u = load_user(uid)
    member = [r["group_id"] for r in db.rows("SELECT group_id FROM group_members WHERE user_id = %s", (uid,))]
    return render_template("admin/user.html", u=u, f=f, member=member, groups=db.rows("SELECT * FROM groups ORDER BY lower(name)"), rights=access.rights_of(u),
                           editable=access.can("benutzer", "bearbeiten") and (g.user["is_admin"] or not u["is_admin"]))


@bp.post("/benutzer/<int:uid>/status")
@requires("benutzer", "bearbeiten")
def user_status(uid):
    u, to = editable(uid), request.form.get("to")
    try:
        if to == "locked" and u["status"] != "locked":
            keep_an_admin(u, "sperren")
            db.run("UPDATE users SET status = 'locked' WHERE id = %s", (uid,))
            accounts.end_sessions(uid)
            db.run("DELETE FROM password_links WHERE user_id = %s", (uid,))
            flash(f"„{u['name']}“ ist gesperrt und überall abgemeldet.", "ok")
        elif to == "active" and u["status"] == "waiting":
            accounts.approve(u)
            flash(f"„{u['name']}“ ist freigeschaltet.", "ok")
        elif to == "active" and u["status"] == "locked":
            db.run("UPDATE users SET status = CASE WHEN password_hash IS NULL THEN 'invited' ELSE 'active' END WHERE id = %s", (uid,))
            flash(f"„{u['name']}“ ist entsperrt.", "ok")
        inbox.drop(f"freischaltung:{uid}")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(url_for(".user", uid=uid))


@bp.post("/benutzer/<int:uid>/passwort")
@requires("benutzer", "bearbeiten")
def user_password(uid):
    """Neues Startpasswort setzen oder einen Link per E-Mail schicken."""
    u = editable(uid)
    try:
        if u["status"] == "locked":
            raise Invalid("Das Konto ist gesperrt. Entsperre es zuerst.")
        if request.form.get("how") == "mail":
            if not u["email"] or not settings.mail_ready():
                raise Invalid("Dafür braucht das Konto eine E-Mail-Adresse, und der E-Mail-Versand muss eingerichtet sein.")
            if u["status"] == "invited":
                invite(u)
            else:
                accounts.send_reset(u)
                flash(f"Link für ein neues Passwort an {u['email']} gesendet.", "ok")
        else:
            if u["id"] == g.user["id"]:
                raise Invalid("Dein eigenes Passwort änderst du unter „Mein Konto“.")
            accounts.set_password(uid, accounts.clean_password(request.form.get("password")), must_change=True)
            db.run("UPDATE users SET status = 'active' WHERE id = %s AND status = 'invited'", (uid,))
            flash("Neues Startpasswort gesetzt. Es muss beim nächsten Anmelden geändert werden.", "ok")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(url_for(".user", uid=uid))


@bp.post("/benutzer/<int:uid>/loeschen")
@requires("benutzer", "loeschen")
def user_delete(uid):
    u = editable(uid)
    try:
        keep_an_admin(u, "löschen")
        with db.unscoped():
            played = db.value("SELECT EXISTS (SELECT 1 FROM rounds WHERE player_id = %(u)s UNION ALL SELECT 1 FROM tournament_players WHERE player_id = %(u)s)", {"u": uid})
        if modus.blocks_deletion(uid):
            raise Invalid("Diesem Konto gehören Einträge, die sonst niemand sieht. Sperre es stattdessen, dann bleibt alles erhalten.")
        if played:
            raise Invalid("Zu diesem Konto gibt es Runden oder Turniere. Lösche sie zuerst oder sperre das Konto, dann bleiben die Ergebnisse erhalten.")
    except Invalid as e:
        flash(str(e), "error")
        return redirect(url_for(".user", uid=uid))
    db.run("DELETE FROM users WHERE id = %s", (uid,))
    inbox.drop(f"freischaltung:{uid}")
    flash(f"Konto „{u['name']}“ gelöscht.", "ok")
    return redirect(url_for(".users"))


# --- Gruppen: Mitglieder und je Modul eine Rolle ----------------------------------------

@bp.get("/gruppen")
@admin_only
def groups():
    found = db.rows("""SELECT g.*, (SELECT count(*) FROM group_members m WHERE m.group_id = g.id) AS members,
                              COALESCE((SELECT jsonb_object_agg(gr.module, r.name) FROM group_roles gr JOIN roles r ON r.id = gr.role_id WHERE gr.group_id = g.id), '{}') AS roles
                       FROM groups g ORDER BY lower(g.name)""")
    return render_template("admin/groups.html", groups=found)


@bp.route("/gruppen/neu", methods=["GET", "POST"], defaults={"gid": None})
@bp.route("/gruppen/<int:gid>", methods=["GET", "POST"])
@admin_only
def group(gid):
    row = db.row("SELECT * FROM groups WHERE id = %s", (gid,)) if gid else {"name": "", "description": ""}
    if not row:
        abort(404)
    f = request.form
    if request.method == "POST":
        try:
            name, text = accounts.clean_name(f.get("name"), limit=60), f.get("description", "").strip()[:300]
            new = save_unique("UPDATE groups SET name = %s, description = %s WHERE id = %s RETURNING id" if gid else
                              "INSERT INTO groups (name, description) VALUES (%s, %s) RETURNING id", (name, text, gid) if gid else (name, text)).fetchone()
            if not new:
                abort(404)
            db.run("DELETE FROM group_members WHERE group_id = %s", (new["id"],))
            db.run("INSERT INTO group_members SELECT %s, id FROM users WHERE id = ANY(%s)", (new["id"], ids("members")))
            db.run("DELETE FROM group_roles WHERE group_id = %s", (new["id"],))
            for m in (k for k, m in MODULES.items() if not m.tenant_only):
                role = f.get("role_" + m, "")
                if role.isdecimal() and len(role) < 10:
                    db.run("INSERT INTO group_roles SELECT %s, %s, id FROM roles WHERE id = %s", (new["id"], m, int(role)))
            flash(f"Gruppe „{name}“ gespeichert.", "ok")
            return redirect(url_for(".groups"))
        except Invalid as e:
            flash(str(e), "error")
    members = ids("members") if f else [r["user_id"] for r in db.rows("SELECT user_id FROM group_members WHERE group_id = %s", (gid,))]
    chosen = {m: f.get("role_" + m, "") for m in MODULES} if f else {r["module"]: str(r["role_id"]) for r in db.rows("SELECT * FROM group_roles WHERE group_id = %s", (gid,))}
    options = [(r["id"], f"{r['name']}" + (f" – {r['description']}" if r["description"] else ""))
               for r in db.rows("SELECT * FROM roles ORDER BY cardinality(actions), lower(name)")]
    return render_template("admin/group.html", group=row, gid=gid, f=f, members=members, chosen=chosen, users=db.rows("SELECT * FROM users ORDER BY lower(name), id"),
                           role_options=options, is_default=gid and settings.get("default_group") == gid)


@bp.post("/gruppen/<int:gid>/loeschen")
@admin_only
def group_delete(gid):
    r = db.row("DELETE FROM groups WHERE id = %s RETURNING name", (gid,)) or abort(404)
    if settings.get("default_group") == gid:
        settings.save(default_group=None)
    flash(f"Gruppe „{r['name']}“ gelöscht. Die Konten ihrer Mitglieder bleiben.", "ok")
    return redirect(url_for(".groups"))


# --- Rollen ------------------------------------------------------------------------------

@bp.get("/rollen")
@admin_only
def roles():
    return render_template("admin/roles.html", roles=db.rows("""SELECT r.*, (SELECT count(DISTINCT group_id)::int FROM group_roles WHERE role_id = r.id) AS used
                                                                 FROM roles r ORDER BY cardinality(actions), lower(name)"""))


@bp.route("/rollen/neu", methods=["GET", "POST"], defaults={"rid": None})
@bp.route("/rollen/<int:rid>", methods=["GET", "POST"])
@admin_only
def role(rid):
    row = db.row("SELECT * FROM roles WHERE id = %s", (rid,)) if rid else {"name": "", "description": "", "actions": ["ansehen"]}
    if not row:
        abort(404)
    f = request.form
    if request.method == "POST":
        try:
            name, text = accounts.clean_name(f.get("name"), limit=60), f.get("description", "").strip()[:300]
            actions = [a for a in ACTIONS if a == "ansehen" or a in f.getlist("actions")]       # ohne Ansehen geht nichts anderes
            save_unique("UPDATE roles SET name = %s, description = %s, actions = %s WHERE id = %s" if rid else
                        "INSERT INTO roles (name, description, actions) VALUES (%s, %s, %s)", (name, text, actions, rid) if rid else (name, text, actions))
            flash(f"Rolle „{name}“ gespeichert.", "ok")
            return redirect(url_for(".roles"))
        except Invalid as e:
            flash(str(e), "error")
    used = db.rows("SELECT DISTINCT g.name FROM groups g JOIN group_roles gr ON gr.group_id = g.id WHERE gr.role_id = %s ORDER BY g.name", (rid,))
    return render_template("admin/role.html", role=row, rid=rid, f=f, actions=f.getlist("actions") + ["ansehen"] if f else row["actions"], used=used)


@bp.post("/rollen/<int:rid>/loeschen")
@admin_only
def role_delete(rid):
    try:
        with db.conn().transaction():
            r = db.row("DELETE FROM roles WHERE id = %s RETURNING name", (rid,)) or abort(404)
    except psycopg.errors.ForeignKeyViolation:
        flash("Diese Rolle ist noch Gruppen zugeteilt. Gib ihnen zuerst eine andere.", "error")
        return redirect(url_for(".role", rid=rid))
    flash(f"Rolle „{r['name']}“ gelöscht.", "ok")
    return redirect(url_for(".roles"))


# --- Einstellungen -------------------------------------------------------------------------

@bp.route("/einstellungen", methods=["GET", "POST"])
@admin_only
def general():
    f = request.form
    if request.method == "POST":
        try:
            url = f.get("base_url", "").strip().rstrip("/")
            p = urlsplit(url)
            if p.scheme not in ("http", "https") or not p.netloc or p.path or p.query or p.fragment or "@" in p.netloc:
                raise Invalid("Die Adresse der App muss mit http:// oder https:// beginnen und ohne Pfad enden.")
            group = f.get("default_group", "")
            group = int(group) if group.isdecimal() and len(group) < 10 and db.value("SELECT id FROM groups WHERE id = %s", (int(group),)) else None
            settings.save(app_name=accounts.clean_name(f.get("app_name"), "Der Name der App", 40), base_url=url,
                          registration=f.get("registration") == "1", approval=f.get("approval") == "1", default_group=group)
            flash("Einstellungen gespeichert.", "ok")
            return redirect(url_for(".general"))
        except (Invalid, ValueError) as e:
            flash(str(e) if isinstance(e, Invalid) else "Die Adresse der App ist ungültig.", "error")
    return render_template("admin/general.html", s={**settings.all(), "registration": False, "approval": False, **f.to_dict()} if f else settings.all(),
                           group_options=[("", "Keine (sieht zunächst nichts)")] + [(r["id"], r["name"]) for r in db.rows("SELECT * FROM groups ORDER BY lower(name)")])


@bp.route("/betriebsmodus", methods=["GET", "POST"])
@admin_only
def mode():
    f, to = request.form, "personal" if settings.get("mode") == "shared" else "shared"
    if request.method == "POST":
        try:
            if f.get("to") != to:                                           # inzwischen schon gewechselt oder zweimal abgeschickt
                raise Invalid("Der Betriebsmodus wurde inzwischen geändert.")
            modus.switch(to, f)
            flash(f"Die App läuft jetzt im {modus.MODES[to]}.", "ok")
            return redirect(url_for(".mode"))
        except Invalid as e:
            db.conn().rollback()                                            # keine halbe Zuordnung
            flash(str(e), "error")
            modus.enter()
    return render_template("admin/mode.html", f=f, to=to, mode=settings.get("mode"), MODES=modus.MODES, OWNED=modus.OWNED, open=modus.unassigned(),
                           users=[(u["id"], u["name"]) for u in db.rows("SELECT id, name FROM users ORDER BY lower(name), id")])


@bp.route("/e-mail", methods=["GET", "POST"])
@admin_only
def email():
    f = request.form
    if request.method == "POST":
        try:
            host, port, security = f.get("smtp_host", "").strip(), f.get("smtp_port", "").strip(), f.get("smtp_security")
            if not host or len(host) > 253 or any(c.isspace() or c in "/@:" for c in host):
                raise Invalid("Der Mailserver ist ungültig. Erwartet wird ein Name wie smtp.example.org.")
            if not (port.isdecimal() and len(port) < 6 and 1 <= int(port) <= 65535):
                raise Invalid("Der Port muss zwischen 1 und 65535 liegen.")
            if security not in SECURITY:
                raise Invalid("Unbekannte Verschlüsselung.")
            values = dict(smtp_host=host, smtp_port=int(port), smtp_security=security, smtp_user=f.get("smtp_user", "").strip()[:254],
                          mail_from=accounts.clean_email(f.get("mail_from"), "Die Absenderadresse"), mail_name=" ".join(f.get("mail_name", "").split())[:80])
            if f.get("smtp_password") or not values["smtp_user"]:                # leer: gespeichertes Passwort bleibt
                values["smtp_password"] = settings.encrypt(f.get("smtp_password", "") if values["smtp_user"] else "")
            settings.save(**values)
            flash("E-Mail-Einstellungen gespeichert. Prüfe sie jetzt mit einer Test-E-Mail.", "ok")
            return redirect(url_for(".email"))
        except Invalid as e:
            flash(str(e), "error")
    s = settings.all()
    log = s["mail_log"]
    return render_template("admin/email.html", log=log and {**log, "at": datetime.fromisoformat(log["at"])}, s={**s, **{k: v for k, v in f.items() if k != "smtp_password"}}, SECURITY=SECURITY, has_password=bool(s["smtp_password"]))


@bp.post("/e-mail/test")
@admin_only
def email_test():
    log = []
    try:
        to = accounts.clean_email(request.form.get("to"))
        mail.send(to, "Test", "Der E-Mail-Versand funktioniert.", log)
        flash(f"Der Mailserver hat die Test-E-Mail an {to} angenommen.", "ok")
    except (Invalid, mail.MailError) as e:
        if log:
            log.append(f"Fehler: {e}")
        flash(str(e), "error")
    if log:
        settings.save(mail_log={"at": datetime.now(timezone.utc).isoformat(), "to": to, "lines": log})
    return redirect(url_for(".email"))


@bp.get("/design")
@admin_only
def design():
    return render_template("admin/design.html")
