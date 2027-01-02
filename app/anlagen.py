"""Modul Anlagen: die Minigolfanlagen mit Ort und Kontakt. Andere Module verknüpfen ihre Daten über venues.id, zuerst die Pistenpläne."""
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from app import db, inbox
from app.access import can, requires
from app.accounts import Invalid, clean_name
from app.modus import OWN, editable, on_side
from app.pistenplaene import plans_of

bp = Blueprint("anlagen", __name__, url_prefix="/anlagen")

STATES = ("Baden-Württemberg", "Bayern", "Berlin", "Brandenburg", "Bremen", "Hamburg", "Hessen", "Mecklenburg-Vorpommern", "Niedersachsen", "Nordrhein-Westfalen",
          "Rheinland-Pfalz", "Saarland", "Sachsen", "Sachsen-Anhalt", "Schleswig-Holstein", "Thüringen")
STATE_OPTIONS = [(s, s) for s in STATES]
EMPTY = {"name": "", "place": "", "state": "", "address": "", "website": "", "notes": ""}


def load(vid):
    return db.row("SELECT * FROM venues WHERE id = %s", (vid,)) or abort(404)


def clean_website(text):
    text = (text or "").strip()
    if text and "://" not in text:
        text = "https://" + text
    if text and (len(text) > 300 or not re.fullmatch(r"https?://[^\s/?#]+\.[^\s]+", text, re.IGNORECASE)):
        raise Invalid("Die Website sieht nicht richtig aus. Beispiel: www.minigolf-godesberg.de")
    return re.sub(r"^https?", lambda m: m[0].lower(), text, flags=re.IGNORECASE)


@bp.get("/")
@requires("anlagen")
def index():
    state = request.args.get("state", "")
    found = db.rows("""SELECT v.*, (SELECT count(*) FROM courses WHERE venue_id = v.id) AS plans FROM venues v
                       WHERE %(s)s = '' OR v.state = %(s)s ORDER BY lower(v.name), lower(v.place)""", {"s": state})
    return render_template("anlagen/index.html", venues=on_side(found), others=db.value(f"SELECT EXISTS (SELECT 1 FROM venues WHERE NOT {OWN})"), state=state, states=STATE_OPTIONS)


@bp.get("/<int:vid>")
@requires("anlagen")
def venue(vid):
    plans = plans_of(vid) if can("pistenplaene") else []
    return render_template("anlagen/venue.html", v=load(vid), plans=[c for c in plans if editable(c)], others=[c for c in plans if not editable(c)])


@bp.route("/neu", methods=["GET", "POST"], defaults={"vid": None})
@bp.route("/<int:vid>/bearbeiten", methods=["GET", "POST"])
@requires("anlagen")
def edit(vid):
    if not can("anlagen", "bearbeiten" if vid else "anlegen"):
        abort(403)
    v, f = load(vid) if vid else EMPTY, request.form
    if vid and not editable(v):
        abort(403)
    if request.method == "POST":
        try:
            if f.get("state", "") not in ("", *STATES):
                raise Invalid("Dieses Bundesland gibt es nicht.")
            new = {"state": f.get("state", ""), "name": clean_name(f.get("name")), "website": clean_website(f.get("website")), "notes": f.get("notes", "").replace("\r\n", "\n").strip()[:4000],
                   "place": " ".join(f.get("place", "").split())[:80], "address": " ".join(f.get("address", "").split())[:200]}
            if any(map(editable, db.rows("SELECT * FROM venues WHERE lower(name) = lower(%s) AND lower(place) = lower(%s) AND id IS DISTINCT FROM %s", (new["name"], new["place"], vid)))):
                raise Invalid("Diese Anlage gibt es schon. Gleiche Namen gehen nur mit verschiedenen Orten.")
            if vid:
                inbox.news("anlagen", f"hat die Anlage „{new['name']}“ geändert.", url_for(".venue", vid=vid), f"anlage:{vid}")
                db.run("UPDATE venues SET name = %(name)s, place = %(place)s, state = %(state)s, address = %(address)s, website = %(website)s, notes = %(notes)s WHERE id = %(id)s", {**new, "id": vid})
            else:
                vid = db.value("INSERT INTO venues (name, place, state, address, website, notes) VALUES (%(name)s, %(place)s, %(state)s, %(address)s, %(website)s, %(notes)s) RETURNING id", new)
                inbox.news("anlagen", f"hat die Anlage „{new['name']}“ angelegt.", url_for(".venue", vid=vid))
            flash(f"Anlage „{new['name']}“ gespeichert.", "ok")
            return redirect(url_for(".venue", vid=vid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("anlagen/edit.html", v=v, vid=vid, f=f, states=STATE_OPTIONS, plans=db.value("SELECT count(*) FROM courses WHERE venue_id = %s", (vid,)))


@bp.post("/<int:vid>/loeschen")
@requires("anlagen", "loeschen")
def delete(vid):
    v = load(vid)
    if not editable(v):
        abort(403)
    if db.value("SELECT EXISTS (SELECT 1 FROM courses WHERE venue_id = %s)", (vid,)):
        flash("Zu dieser Anlage gibt es noch Pistenpläne. Lösche sie zuerst oder ordne sie einer anderen Anlage zu.", "error")
        return redirect(url_for(".venue", vid=vid))
    if db.value("SELECT EXISTS (SELECT 1 FROM rounds WHERE venue_id = %(v)s UNION ALL SELECT 1 FROM tournaments WHERE venue_id = %(v)s)", {"v": vid}):
        flash("Zu dieser Anlage gibt es Runden oder Turniere. Lösche sie zuerst.", "error")
        return redirect(url_for(".venue", vid=vid))
    db.run("DELETE FROM venues WHERE id = %s", (vid,))
    inbox.news("anlagen", f"hat die Anlage „{v['name']}“ gelöscht.")
    flash(f"Anlage „{v['name']}“ gelöscht.", "ok")
    return redirect(url_for(".index"))
