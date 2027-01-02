"""Rechte: Module, Aktionen und die Prüfung.

Ein neues Modul trägt sich hier in MODULES ein und schützt seine Seiten mit @requires("schluessel", "aktion").
Danach lässt es sich ohne weitere Arbeit in jeder Gruppe mit einer Rolle belegen, und die Navigation zeigt es nur, wer es ansehen darf.
Rechte aus mehreren Gruppen addieren sich. Administratoren dürfen immer alles. In einem Tenant gelten die Gruppen nicht: Dort dürfen Mitglieder in jedem Modul alles, das der Tenant nicht ausgeschaltet hat.
"""
from dataclasses import dataclass
from functools import wraps

from flask import abort, g, redirect, request, url_for

import app.db as db

ACTIONS = {"ansehen": "Ansehen", "anlegen": "Anlegen", "bearbeiten": "Bearbeiten", "loeschen": "Löschen"}


@dataclass(frozen=True)
class Module:
    key: str
    name: str
    description: str
    endpoint: str
    icon: str                   # aus templates/icons.html
    short: str = ""             # für die schmale Navigation am Handy, sonst der Name
    admin: bool = False         # erscheint unter „Administration“ statt in der Hauptnavigation
    tenant_only: bool = False   # gibt es nur in Tenants, deshalb nicht für Gruppen


MODULES = {m.key: m for m in (
    Module("anlagen", "Anlagen", "Minigolfanlagen mit Ort und Kontakt", "anlagen.index", "map-pin"),
    Module("pistenplaene", "Pistenpläne", "Zu jeder Anlage die Bahnen mit ihren Läufen", "pistenplaene.index", "route"),
    Module("ergebnisse", "Ergebnismanagement", "Runden und Turniere erfassen und auswerten", "ergebnisse.index", "clipboard-list", "Ergebnisse"),
    Module("baelle", "Ballverwaltung", "Alle Bälle im Besitz mit ihren Werten", "baelle.index", "circle-dot", "Bälle"),
    Module("termine", "Termine", "Trainingstage und Turniere planen, Anwesenheit abfragen", "termine.index", "calendar-days", tenant_only=True),
    Module("benutzer", "Benutzerverwaltung", "Konten anlegen, freischalten und sperren (ohne Administratoren)", "admin.users", "settings-2", admin=True),
)}


def rights_of(user):
    """{Modul: Aktionen} eines Kontos."""
    if user["is_admin"]:
        return {k: set(ACTIONS) for k, m in MODULES.items() if not m.tenant_only}
    out = {}
    for r in db.rows("""SELECT gr.module, r.actions FROM group_members m JOIN group_roles gr USING (group_id)
                        JOIN roles r ON r.id = gr.role_id WHERE m.user_id = %s""", (user["id"],)):
        if r["module"] in MODULES:
            out.setdefault(r["module"], set()).update(r["actions"])
    return out


def holders(module, action):
    """Aktive Konten, die das außerhalb der Tenants dürfen: Administratoren und wer das Recht über eine Gruppe hat."""
    return [r["id"] for r in db.rows("""SELECT id FROM users u WHERE status = 'active' AND (is_admin OR EXISTS (SELECT 1 FROM group_members m JOIN group_roles gr USING (group_id)
                                        JOIN roles r ON r.id = gr.role_id WHERE m.user_id = u.id AND gr.module = %s AND %s = ANY(r.actions)))""", (module, action))]


def can(module, action="ansehen"):
    if not g.get("user"):
        return False
    if g.get("tenant") and module in MODULES and not MODULES[module].admin:
        return module not in g.tenant["modules_off"]
    if "rights" not in g:
        g.rights = rights_of(g.user)
    return action in g.rights.get(module, ())


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user:
            return redirect(url_for("auth.login", next=request.script_root + request.path if request.method == "GET" else None))
        return view(*args, **kwargs)
    return wrapped


def requires(module, action="ansehen"):
    assert module in MODULES and action in ACTIONS

    def decorate(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not can(module, action):
                abort(403)
            return view(*args, **kwargs)
        return login_required(wrapped)
    return decorate


def admin_only(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user["is_admin"]:
            abort(403)
        return view(*args, **kwargs)
    return login_required(wrapped)
