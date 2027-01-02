"""Einrichtung, Anmelden, Registrieren, Passwort und das eigene Konto."""
import hmac

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from app import COOKIE, access, accounts, db, inbox, modus, settings, tenants
from app.accounts import Invalid

bp = Blueprint("auth", __name__)


def signed_in(user_id, target):
    r = redirect(target)
    r.set_cookie(COOKIE, accounts.start_session(user_id), max_age=accounts.SESSION_DAYS * 86400, httponly=True, samesite="Lax", secure=request.is_secure)
    return r


def local_path(path):
    """Nur Ziele innerhalb der App."""
    return path if path and path.startswith("/") and not path.startswith("//") and "\\" not in path else url_for("home")


@bp.route("/einrichten", methods=["GET", "POST"])
def setup():
    """Erster Start: das Administratorkonto anlegen, geschützt durch den Code aus .env. Danach gibt es die Seite nicht mehr."""
    if db.value("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin)"):
        abort(404)
    f = request.form
    code = f.get("code") or request.args.get("code", "")
    if request.method == "POST":
        try:
            if accounts.throttle("setup:" + (request.remote_addr or ""), 10, 15):
                raise Invalid("Zu viele Versuche. Bitte warte eine Viertelstunde.")
            if not hmac.compare_digest(code.strip().encode(), current_app.config["SETUP_CODE"].encode()):
                raise Invalid("Der Einrichtungscode stimmt nicht.")
            name, username = accounts.clean_name(f.get("name")), accounts.clean_username(f.get("username"))
            password = accounts.clean_password(f.get("password"), f.get("repeat", ""))
            db.run("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
            if db.value("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin)"):
                abort(404)
            uid = db.value("INSERT INTO users (name, username, origin, is_admin) VALUES (%s, %s, 'setup', true) RETURNING id", (name, username))
            accounts.set_password(uid, password)
            settings.save(base_url=request.url_root.rstrip("/"))
            return signed_in(uid, url_for("home"))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("setup.html", f=f, code=code)


@bp.route("/anmelden", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("home"))
    f = request.form
    if request.method == "POST":
        ip = request.remote_addr or ""
        key = f"login:{ip}:{f.get('ident', '').strip().lower()[:254]}"
        try:
            if accounts.throttle(key, 8, 15) or accounts.throttle("login:" + ip, 60, 15):
                raise Invalid("Zu viele Versuche. Bitte warte eine Viertelstunde.")
            u = accounts.check_login(f.get("ident"), f.get("password"))
            if not u:
                raise Invalid("Benutzername, E-Mail-Adresse oder Passwort stimmt nicht.")
            if u["status"] == "waiting":
                raise Invalid("Dein Konto wartet noch auf die Freischaltung durch einen Administrator.")
            if u["status"] != "active":
                raise Invalid("Dieses Konto ist gesperrt. Wende dich an einen Administrator.")
            accounts.forget_attempts(key)
            target = local_path(request.args.get("next"))
            return signed_in(u["id"], tenants.last(u) if target == "/" else target)
        except Invalid as e:
            flash(str(e), "error")
    return render_template("login.html", f=f)


@bp.post("/abmelden")
def logout():
    db.run("DELETE FROM sessions WHERE token_hash = %s", (accounts.digest(request.cookies.get(COOKIE, "")),))
    r = redirect(url_for("auth.login"))
    r.delete_cookie(COOKIE)
    return r


@bp.route("/registrieren", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("home"))
    if not settings.registration_open():
        abort(404)
    f = request.form
    if request.method == "POST":
        try:
            name, email = accounts.clean_name(f.get("name")), accounts.clean_email(f.get("email"))
            if accounts.throttle("mail:" + (request.remote_addr or ""), 20, 60):
                raise Invalid("Zu viele Anfragen. Bitte warte eine Stunde.")
            if not accounts.throttle("mail:" + email, 3, 60):         # mehr Mails bekommt eine Adresse nicht; die Antwort bleibt gleich
                accounts.register(name, email)
            return render_template("sent.html", title="Fast geschafft", email=email,
                                   text="Öffne den Link in der E-Mail und setze dein Passwort. Damit ist deine Adresse bestätigt.")
        except Invalid as e:
            flash(str(e), "error")
    return render_template("register.html", f=f)


@bp.route("/passwort-vergessen", methods=["GET", "POST"])
def forgot():
    if g.user:
        return redirect(url_for("home"))
    if request.method == "POST" and settings.mail_ready():
        try:
            email = accounts.clean_email(request.form.get("email"))
            if accounts.throttle("mail:" + (request.remote_addr or ""), 20, 60):
                raise Invalid("Zu viele Anfragen. Bitte warte eine Stunde.")
            u = db.row("SELECT * FROM users WHERE email = %s AND status <> 'locked'", (email,))
            if not accounts.throttle("mail:" + email, 3, 60) and u:
                accounts.send_reset(u)
            return render_template("sent.html", title="E-Mail ist unterwegs", email=email,
                                   text="Gibt es zu dieser Adresse ein Konto, bekommst du einen Link für ein neues Passwort. Er gilt zwei Stunden.")
        except Invalid as e:
            flash(str(e), "error")
    return render_template("forgot.html", f=request.form)


@bp.route("/passwort/<token>", methods=["GET", "POST"])
def new_password(token):
    """Ziel aller Links aus E-Mails: Passwort setzen. Bestätigt zugleich die Adresse."""
    u = accounts.link_user(token, lock=request.method == "POST")
    if not u:
        return render_template("link_invalid.html"), 410
    if request.method == "POST":
        try:
            password = accounts.clean_password(request.form.get("password"), request.form.get("repeat", ""))
            accounts.set_password(u["id"], password)
            status = u["status"]
            if status == "invited":
                status = "waiting" if u["origin"] == "registration" and settings.get("approval") else "active"
                db.run("UPDATE users SET status = %s WHERE id = %s", (status, u["id"]))
                if status == "waiting":
                    inbox.tell(access.holders("benutzer", "bearbeiten"), "freischaltung", f"{u['name']} ({u['email']}) wartet auf die Freischaltung.", url_for("admin.user", uid=u["id"]), f"freischaltung:{u['id']}")
            if status == "waiting":
                return render_template("sent.html", title="Adresse bestätigt", email=None,
                                       text="Ein Administrator schaltet dein Konto noch frei. Du bekommst dann eine E-Mail.")
            return signed_in(u["id"], tenants.last(u))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("new_password.html", account=u)


@bp.route("/konto", methods=["GET", "POST"])
@access.login_required
def account():
    if request.method == "POST":
        try:
            db.run("UPDATE users SET name = %s WHERE id = %s", (accounts.clean_name(request.form.get("name")), g.user["id"]))
            flash("Name gespeichert.", "ok")
            return redirect(url_for(".account"))
        except Invalid as e:
            flash(str(e), "error")
    groups = db.rows("SELECT g.name FROM groups g JOIN group_members m ON m.group_id = g.id WHERE m.user_id = %s ORDER BY lower(g.name)", (g.user["id"],))
    return render_template("account.html", groups=groups, rights=access.rights_of(g.user), private=modus.private_entries(),
                           given=modus.shares(), items=modus.shared_items(), received=modus.shares(False), shareable=modus.shareable(), topics=topics(),
                           modes=accounts.MODES, color_names={k: name for k, (name, _) in accounts.COLORS.items()}, color_dots={k: dot for k, (_, dot) in accounts.COLORS.items()})


def topics():
    """Arten von Nachrichten, die dieses Konto überhaupt bekommen kann."""
    return {k: t for k, t in inbox.TOPICS.items() if k != "freischaltung" or access.can("benutzer", "bearbeiten")}


@bp.post("/konto/benachrichtigungen")
@access.login_required
def notifications():
    offered, chosen = topics(), request.form.getlist("topic")
    keep = [k for k in inbox.TOPICS if (k in chosen if k in offered else k in g.user["mail_topics"])]       # was die Seite nicht zeigt, bleibt, wie es war
    db.run("UPDATE users SET mail_topics = %s WHERE id = %s", (keep, g.user["id"]))
    flash("Benachrichtigungen gespeichert.", "ok")
    return redirect(url_for(".account"))


def give(share, *args):
    """Freigeben und melden."""
    try:
        if accounts.throttle(f"share:{g.user['id']}", 30, 15):              # sonst ließen sich Konten durchprobieren
            raise Invalid("Zu viele Versuche. Bitte warte eine Viertelstunde.")
        flash(f"Freigegeben für {share(*args)}.", "ok")
    except Invalid as e:
        flash(str(e), "error")


@bp.post("/konto/freigaben")
@access.login_required
def share():
    give(modus.share, request.form.get("ident"), request.form.getlist("module"))
    return redirect(url_for(".account"))


@bp.post("/konto/freigaben/<int:uid>/beenden")
@access.login_required
def unshare(uid):
    modus.unshare(uid)
    flash("Freigabe beendet.", "ok")
    return redirect(url_for(".account"))


@bp.post("/konto/freigaben/<kind>/<int:iid>")
@access.login_required
def share_item(kind, iid):
    column, (page, args) = modus.own_item(kind, iid)
    give(modus.share_item, column, iid, request.form.get("ident"))
    return redirect(url_for(page, **args))


@bp.post("/konto/freigaben/<kind>/<int:iid>/<int:uid>/beenden")
@access.login_required
def unshare_item(kind, iid, uid):
    column, (page, args) = modus.own_item(kind, iid)
    modus.unshare_item(column, iid, uid)
    flash("Freigabe beendet.", "ok")
    return redirect(url_for(".account") if "konto" in request.form else url_for(page, **args))


@bp.post("/konto/freigeben")
@access.login_required
def release():
    """Eigene Einträge aus dem Shared Mode für alle sichtbar machen, nur im Personal Mode."""
    if not modus.shared():
        modus.release()
        flash("Deine Einträge sind jetzt für alle mit Zugriff sichtbar.", "ok")
    return redirect(url_for(".account"))


@bp.post("/konto/design")
@access.login_required
def design():
    mode, color = request.form.get("mode"), request.form.get("color")
    if mode not in accounts.MODES or color not in accounts.COLORS:
        flash("Bitte wähle Helligkeit und Farbe aus der Liste.", "error")
    else:
        db.run("UPDATE users SET design_mode = %s, design_color = %s WHERE id = %s", (mode, color, g.user["id"]))
        flash("Design gespeichert.", "ok")
    return redirect(url_for(".account"))


@bp.post("/konto/passwort")
@access.login_required
def change_password():
    f = request.form
    try:
        if accounts.throttle(f"password:{g.user['id']}", 10, 15):
            raise Invalid("Zu viele Versuche. Bitte warte eine Viertelstunde.")
        if not accounts.check_login(g.user["username"] or g.user["email"], f.get("current")):
            raise Invalid("Das bisherige Passwort stimmt nicht.")
        password = accounts.clean_password(f.get("password"), f.get("repeat", ""))
        if password == f.get("current"):
            raise Invalid("Bitte wähle ein anderes Passwort als bisher.")
        accounts.set_password(g.user["id"], password)
        flash("Passwort geändert. Auf anderen Geräten bist du jetzt abgemeldet.", "ok")
        return signed_in(g.user["id"], url_for("home") if g.user["must_change"] else url_for(".account"))
    except Invalid as e:
        flash(str(e), "error")
        return redirect(url_for(".account"))
