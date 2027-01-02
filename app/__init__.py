"""Minigolf-Cockpit: Grundlage mit Konten, Rechten und Einstellungen. Module kommen als eigene Dateien dazu (siehe access.py)."""
import os
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import psycopg
from flask import Flask, abort, flash, g, jsonify, redirect, render_template, request, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from app import access, accounts, db, modus, settings

COOKIE = "cockpit"
BERLIN = ZoneInfo("Europe/Berlin")
ERRORS = {403: ("Kein Zugriff", "Für diese Seite fehlt dir die Berechtigung. Ein Administrator kann sie freigeben."),
          404: ("Nicht gefunden", "Diese Seite gibt es nicht oder nicht mehr."),
          413: ("Datei zu groß", "Ein Foto darf höchstens 20 MB groß sein, ein PDF höchstens 50 MB."),
          500: ("Etwas ist schiefgegangen", "Der Fehler wurde protokolliert. Versuche es bitte noch einmal.")}


def serve():
    """Für den Server: die App samt Hintergrundprozess."""
    from app import tenants
    app = create_app()
    tenants.start(app)
    return app


def create_app():
    from app import admin, anlagen, auth, baelle, ergebnisse, inbox, pistenplaene, tenants, termine
    app = Flask(__name__)
    app.config.update(SECRET_KEY=os.environ["SECRET_KEY"], SETUP_CODE=os.environ["SETUP_CODE"], MAX_CONTENT_LENGTH=1024 * 1024,
                      SESSION_COOKIE_NAME="cockpit_msg", SESSION_COOKIE_SAMESITE="Lax")       # Flask-Sitzung nur für kurze Meldungen
    if os.environ.get("TRUST_PROXY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app)
    app.wsgi_app = tenants.Path(app.wsgi_app)
    app.after_request(inbox.deliver)                    # vor db.init eingetragen, läuft also nach dem Speichern
    db.init(app, os.environ["DATABASE_URL"])

    @app.before_request
    def before():
        if request.endpoint in ("static", "healthz", "manifest"):
            return None
        if request.method not in ("GET", "HEAD", "OPTIONS") and not same_origin():
            abort(403)
        g.tenant = None
        g.user = accounts.session_user(request.cookies.get(COOKIE))
        if not g.user and request.endpoint != "auth.setup" and not db.value("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin)"):
            return redirect(url_for("auth.setup"))
        if g.user and g.user["must_change"] and request.endpoint not in ("auth.account", "auth.change_password", "auth.logout"):
            return redirect(url_for("auth.account"))
        elsewhere = tenants.enter()
        modus.enter()
        return elsewhere

    @app.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; manifest-src 'self'; "
                                                "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            r.headers.setdefault("Cache-Control", "no-store")
        return r

    @app.context_processor
    def context():
        s = settings.all()
        waiting = access.can("benutzer") and db.value("SELECT count(*) FROM users WHERE status = 'waiting'")
        return {"app_name": s["app_name"], "user": g.get("user"), "can": access.can, "shared": modus.shared(), "editable": modus.editable, "from_other": modus.from_other, "shared_with": modus.shared_with, "side": modus.side(), "side_of": modus.side_of, "MODULES": access.MODULES, "ACTIONS": access.ACTIONS,
                "STATUS": accounts.STATUS, "ORIGIN": accounts.ORIGIN, "MIN_PASSWORD": accounts.MIN_PASSWORD, "waiting": waiting or 0,
                "tenant": g.get("tenant"), "settings_mode": s["mode"], "workspaces": tenants.overview() if g.get("user") else {}, "inbox_open": inbox.open_items() if g.get("user") else {}, "workspace_home": tenants.home, "copy_targets": tenants.targets, "COPIES": tenants.kopieren.KINDS,
                "registration_open": settings.registration_open(), "mail_ready": settings.mail_ready()}

    app.jinja_env.globals.update(STATUS_NAMES=accounts.STATUS, ACTION_NAMES=access.ACTIONS, MODULE_NAMES={k: m.name for k, m in access.MODULES.items()})
    app.template_filter("datum")(lambda t: t.astimezone(BERLIN).strftime("%d.%m.%Y, %H:%M Uhr") if t else "noch nie")

    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(500)
    def error(e):
        code = getattr(e, "code", 500)
        if "db" in g:
            g.db.rollback()
        g.setdefault("user", None)
        title, text = ERRORS.get(code, ERRORS[500])
        return render_template("error.html", title=title, text=text), code

    @app.errorhandler(psycopg.errors.ForeignKeyViolation)
    def in_use(e):
        """Etwas hängt noch daran, das der Nutzer nicht sieht; was er sieht, melden die Module vorher selbst."""
        g.db.rollback()
        g.pop("mails", None)
        flash("Das geht nicht, weil Einträge anderer Benutzer daran hängen.", "error")
        return redirect(request.referrer or url_for("home"))

    @app.get("/healthz")
    def healthz():
        db.value("SELECT 1")
        return "ok"

    @app.get("/app.webmanifest")
    def manifest():
        """Damit sich das Cockpit auf dem Handy wie eine App ablegen lässt. Ohne Anmeldung: Browser holen die Datei ohne Cookies."""
        name = settings.all()["app_name"]
        icons = [{"src": f"/static/app-{size}.png", "sizes": f"{px}x{px}", "type": "image/png", "purpose": purpose} for size, px, purpose in (("192", 192, "any"), ("512", 512, "any"), ("maske", 512, "maskable"))]
        r = jsonify(id="/", name=name, short_name=name, lang="de", start_url="/", scope="/", display="standalone", background_color="#f7f8f6", theme_color="#f7f8f6", icons=icons)
        r.mimetype = "application/manifest+json"
        return r

    @app.get("/")
    @access.login_required
    def home():
        return tenants.remember() or render_template("home.html", visible=[m for m in access.MODULES if access.can(m)])

    for m in (auth, tenants, inbox, admin, anlagen, pistenplaene, ergebnisse, baelle, termine):
        app.register_blueprint(m.bp)
    return app


def same_origin():
    """Schutz vor fremden Formularen (CSRF): Browser nennen bei jedem POST die Herkunft."""
    site = request.headers.get("Sec-Fetch-Site")
    if site:
        return site in ("same-origin", "none")
    origin = request.headers.get("Origin")
    return bool(origin) and urlsplit(origin).netloc == request.host
