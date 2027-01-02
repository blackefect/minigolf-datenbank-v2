"""Modul Pistenpläne: Ein Pistenplan (course) gehört zu einer Anlage (venue, siehe anlagen.py) und hat zu jeder Bahn den Plan. Geometrie und Prüfung: plan.py, Ausgabe als PDF: pdf.py, Einlesen: lesen.py."""
import io
import json
import re
import unicodedata
from datetime import datetime

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for
from psycopg.types.json import Jsonb
from werkzeug.datastructures import FileStorage

from app import BERLIN, baelle, db, inbox
from app.access import can, requires
from app.accounts import Invalid
from app.modus import OWN, USABLE_VENUE, editable, on_side
from app.pistenplaene import lesen, pdf, plan, schreiben

bp = Blueprint("pistenplaene", __name__, url_prefix="/pistenplaene")

SYSTEMS = {"beton": "Beton", "miniaturgolf": "Miniaturgolf (Eternit)", "filz": "Filz", "cobigolf": "Kleincobigolf", "grosscobigolf": "Großcobigolf", "andere": "Andere"}
MAX_LANES = 36
KEEP_VERSIONS = 50              # je Bahn
MAX_UPLOAD = 20 * 1024 * 1024
MAX_PDF = 50 * 1024 * 1024      # ein Cockpit-PDF mit 36 Fotos trägt jedes zweimal

for name in ("lines", "stroke", "stroke_path", "course_map", "spots", "back_stroke"):
    bp.add_app_template_global(getattr(plan, name), "plan_" + name)
bp.add_app_template_global(plan.COLORS, "RUN_COLORS")
bp.add_app_template_global(plan.FIELDS, "TEE_FIELDS")
bp.add_app_template_global(plan.arts_of, "plan_arts_of")
bp.add_app_template_global(plan.mirrored, "plan_mirrored")
bp.add_app_template_global(plan.first_line, "plan_first_line")


# --- Laden und Speichern ----------------------------------------------------------------------

def named(c):
    """Ein Plan ohne eigenen Namen heißt nach seiner Art."""
    kind = SYSTEMS[c["system"]]
    label = c["name"] or kind
    return {**c, "system_name": kind, "label": label, "title": f"{c['venue']} · {label}", "details": " · ".join(t for t in (c["place"], c["name"] and kind) if t)}


def load_course(cid):
    c = db.row("""SELECT c.*, v.name AS venue, v.place, i.height AS map_height FROM courses c JOIN venues v ON v.id = c.venue_id
                  LEFT JOIN plan_images i ON i.id = c.map_id WHERE c.id = %s""", (cid,)) or abort(404)
    if not editable(c) and request.endpoint.split(".")[1] not in ("course", "course_pdf", "lane"):       # freigegeben: nur ansehen
        abort(403)
    return named(c)


def plans_of(vid=None):
    """Pistenpläne einer oder aller Anlagen, nach Anlagen sortiert; position zählt die Anlagen durch."""
    found = db.rows("""SELECT c.*, v.name AS venue, v.place, dense_rank() OVER (ORDER BY lower(v.name), lower(v.place)) AS position, l.lanes, l.filled
                       FROM courses c JOIN venues v ON v.id = c.venue_id
                       CROSS JOIN LATERAL (SELECT count(*) AS lanes, count(*) FILTER (WHERE image_id IS NOT NULL OR runs <> '[]' OR target <> '[]' OR drawing <> '[]' OR notes <> '') AS filled
                                           FROM lanes WHERE course_id = c.id) l
                       WHERE %s::int IS NULL OR v.id = %s""", (vid, vid))
    return sorted(map(named, found), key=lambda c: (c["position"], c["label"].lower(), c["id"]))


def report(cid, what="geändert"):
    """Den anderen im Tenant melden. Mehrere Änderungen an einem Plan bleiben eine Nachricht, bis sie gelesen ist."""
    if g.tenant:
        c = named(db.row("SELECT c.*, v.name AS venue, v.place FROM courses c JOIN venues v ON v.id = c.venue_id WHERE c.id = %s", (cid,)))
        inbox.news("plaene", f"hat den Pistenplan „{c['title']}“ {what}.", url_for("pistenplaene.course", cid=cid), f"plan:{cid}:{what}")


def load_lanes(c, nr=None):
    """Bahnen samt Hintergrund (height, tee, hole, ring, file) und Abschlagfeld (field)."""
    found = db.rows("""SELECT l.*, i.height AS image_height, u.name AS changed_name FROM lanes l LEFT JOIN plan_images i ON i.id = l.image_id
                       LEFT JOIN users u ON u.id = l.changed_by WHERE l.course_id = %s AND (%s::int IS NULL OR l.nr = %s) ORDER BY l.nr""", (c["id"], nr, nr))
    found = [{**b, **plan.background(b["art"], b["image_height"])} for b in found]
    return [{**b, "field": plan.tee_field(c["system"], b["art"], b["ring"])} for b in found]


def load_lane(c, nr):
    found = load_lanes(c, nr) if nr <= MAX_LANES else None
    return found[0] if found else abort(404)


def save_lane(cid, nr, notes, drawing, runs, target, image_id, art, remark="", version=None, tell=True):
    """Neuer Stand einer Bahn, zugleich eine Fassung. Mit version nur, wenn niemand schneller war; sonst False."""
    done = db.run("""UPDATE lanes SET notes = %s, drawing = %s, runs = %s, target = %s, image_id = %s, art = %s, version = version + 1, changed = now(), changed_by = %s
                     WHERE course_id = %s AND nr = %s AND (%s::text IS NULL OR version::text = %s)""",
                  (notes, Jsonb(drawing), Jsonb(runs), Jsonb(target), image_id, art, g.user["id"], cid, nr, version, version)).rowcount
    if not done:
        return False
    db.run("INSERT INTO lane_versions (course_id, nr, author, remark, notes, drawing, runs, target, image_id, art) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
           (cid, nr, g.user["name"], remark, notes, Jsonb(drawing), Jsonb(runs), Jsonb(target), image_id, art))
    db.run("""DELETE FROM lane_versions WHERE course_id = %s AND nr = %s
              AND id NOT IN (SELECT id FROM lane_versions WHERE course_id = %s AND nr = %s ORDER BY id DESC LIMIT %s)""", (cid, nr, cid, nr, KEEP_VERSIONS))
    drop_unused_images()
    if tell:
        report(cid)
    return True


def add_image(file):
    photo, thumb, height = plan.read_photo(file)
    return db.value("INSERT INTO plan_images (photo, thumb, height) VALUES (%s, %s, %s) RETURNING id", (photo, thumb, height)), height


def drop_unused_images():
    with db.unscoped():                                             # Kopien anderer Nutzer können dasselbe Bild zeigen
        db.run("""DELETE FROM plan_images i WHERE NOT EXISTS (SELECT 1 FROM lanes WHERE image_id = i.id)
                  AND NOT EXISTS (SELECT 1 FROM lane_versions WHERE image_id = i.id) AND NOT EXISTS (SELECT 1 FROM courses WHERE map_id = i.id)""")


@bp.get("/bild/<int:iid>")
@requires("pistenplaene")
def image(iid):
    data = db.value(f"SELECT {'thumb' if request.args.get('klein') else 'photo'} FROM plan_images WHERE id = %s", (iid,)) or abort(404)
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# --- Pistenpläne ---------------------------------------------------------------------------------------

@bp.get("/")
@requires("pistenplaene")
def index():
    return render_template("pistenplaene/index.html", plans=on_side(plans_of()), others=db.value(f"SELECT EXISTS (SELECT 1 FROM courses WHERE NOT {OWN})"))


@bp.get("/<int:cid>")
@requires("pistenplaene")
def course(cid):
    c = load_course(cid)
    lanes = load_lanes(c)
    return render_template("pistenplaene/course.html", c=c, lanes=lanes, map=plan.course_map(c, lanes))


@bp.get("/<int:cid>/pdf")
@requires("pistenplaene")
def course_pdf(cid):
    c = load_course(cid)
    lanes = load_lanes(c)
    data = pdf.build(c, lanes, lambda i: db.value("SELECT photo FROM plan_images WHERE id = %s", (i,)), datetime.now(BERLIN))
    name = unicodedata.normalize("NFKD", c["title"].replace("ß", "ss")).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "Anlage"
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f'attachment; filename="Pistenplan-{name}.pdf"'})


def venue_choices():
    return [(str(v["id"]), ", ".join(t for t in (v["name"], v["place"]) if t)) for v in db.rows(f"SELECT id, name, place FROM venues WHERE {USABLE_VENUE} ORDER BY lower(name), lower(place)")]


@bp.route("/neu", methods=["GET", "POST"], defaults={"cid": None})
@bp.route("/<int:cid>/bearbeiten", methods=["GET", "POST"])
@requires("pistenplaene")
def course_edit(cid):
    if not can("pistenplaene", "bearbeiten" if cid else "anlegen"):
        abort(403)
    c = load_course(cid) if cid else {"name": "", "venue_id": request.args.get("anlage", ""), "system": "beton", "notes": "", "source": ""}
    lanes = db.rows("SELECT nr, name FROM lanes WHERE course_id = %s ORDER BY nr", (cid,))
    venues = venue_choices()
    f = request.form
    if request.method == "POST":
        try:
            name, venue, system, count = " ".join(f.get("name", "").split())[:80], f.get("venue"), f.get("system"), f.get("count", "").strip()
            notes, source = (f.get(k, "").replace("\r\n", "\n").strip()[:4000] for k in ("notes", "source"))
            if venue not in dict(venues):
                raise Invalid("Bitte wähle die Anlage aus.")
            if system not in SYSTEMS:
                raise Invalid("Bitte wähle die Art der Anlage.")
            if not (count.isdecimal() and len(count) < 3 and 1 <= int(count) <= MAX_LANES):
                raise Invalid(f"Ein Pistenplan hat 1 bis {MAX_LANES} Bahnen.")
            count = int(count)
            if cid:
                full = db.value("""SELECT max(nr) FROM lanes WHERE course_id = %s AND nr > %s
                                   AND (image_id IS NOT NULL OR runs <> '[]' OR target <> '[]' OR drawing <> '[]' OR notes <> '')""", (cid, count))
                if full:
                    raise Invalid(f"Bahn {full} hat schon einen Plan und würde wegfallen. Leere sie zuerst.")
                db.run("UPDATE courses SET name = %s, venue_id = %s, system = %s, notes = %s, source = %s WHERE id = %s", (name, venue, system, notes, source, cid))
                db.run("DELETE FROM lanes WHERE course_id = %s AND nr > %s", (cid, count))
                drop_unused_images()
            else:
                cid = db.value("INSERT INTO courses (name, venue_id, system) VALUES (%s, %s, %s) RETURNING id", (name, venue, system))
            db.run("INSERT INTO lanes (course_id, nr) SELECT %s, generate_series(1, %s) ON CONFLICT DO NOTHING", (cid, count))
            for b in db.rows("SELECT nr FROM lanes WHERE course_id = %s AND nr > %s AND runs = '[]' AND target = '[]' AND drawing = '[]'", (cid, len(lanes) if system == c["system"] else 0)):
                db.run("UPDATE lanes SET art = %s WHERE course_id = %s AND nr = %s", (plan.standard_art(system, b["nr"]), cid, b["nr"]))     # nur Bahnen ohne Linien
            for nr in range(1, count + 1):
                if f"lane_{nr}" in f:
                    db.run("UPDATE lanes SET name = %s WHERE course_id = %s AND nr = %s", (" ".join(f[f"lane_{nr}"].split())[:60], cid, nr))
            report(cid, "geändert" if c.get("id") else "angelegt")
            if system != c["system"] or not c.get("id"):
                if plan.arts_of(system) and not plan.standard_art(system, 1):                     # freie Reihenfolge: gleich zur Auswahl
                    flash("Pistenplan gespeichert. Wähle jetzt die Grafiken der Bahnen.", "ok")
                    return redirect(url_for(".arts", cid=cid))
            flash("Pistenplan gespeichert.", "ok")
            return redirect(url_for(".course", cid=cid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("pistenplaene/course_edit.html", c=c, cid=cid, f=f, lanes=lanes, venues=venues, SYSTEMS=SYSTEMS, MAX_LANES=MAX_LANES)


@bp.post("/<int:cid>/duplizieren")
@requires("pistenplaene", "anlegen")
def course_copy(cid):
    new = duplicate(cid, name=f"{load_course(cid)['label'][:72]} (Kopie)")
    report(new, "angelegt")
    if can("pistenplaene", "bearbeiten"):
        flash("Pistenplan dupliziert. Hier kannst du der Kopie einen Namen geben oder sie einer anderen Anlage zuordnen.", "ok")
        return redirect(url_for(".course_edit", cid=new))
    flash("Pistenplan dupliziert.", "ok")
    return redirect(url_for(".course", cid=new))


def duplicate(cid, **changed):
    """Eigenständige Kopie mit allen Bahnen und dem Lageplan. Bilder ändern sich nie, beide Pläne teilen sie sich; die Fassungen beginnen mit der Kopie neu."""
    new = db.clone("courses", cid, **changed)
    db.run("""INSERT INTO lanes (course_id, nr, name, notes, drawing, runs, target, image_id, art, map_x, map_y, changed, changed_by)
              SELECT %s, nr, name, notes, drawing, runs, target, image_id, art, map_x, map_y, CASE WHEN changed IS NOT NULL THEN now() END, CASE WHEN changed IS NOT NULL THEN %s::int END
              FROM lanes WHERE course_id = %s""", (new, g.user["id"], cid))
    db.run("""INSERT INTO lane_versions (course_id, nr, author, remark, notes, drawing, runs, target, image_id, art)
              SELECT course_id, nr, %s, 'kopiert', notes, drawing, runs, target, image_id, art FROM lanes WHERE course_id = %s AND changed IS NOT NULL""", (g.user["name"], new))
    return new


def own_images(cid):
    """Eigene Kopien der Bilder für einen Plan in einem anderen Arbeitsbereich; dort wären die des Originals nicht sichtbar."""
    for r in db.rows("SELECT image_id AS id FROM lanes WHERE course_id = %(c)s AND image_id IS NOT NULL UNION SELECT map_id FROM courses WHERE id = %(c)s AND map_id IS NOT NULL", {"c": cid}):
        ids = (db.clone("plan_images", r["id"]), cid, r["id"])
        db.run("UPDATE lanes SET image_id = %s WHERE course_id = %s AND image_id = %s", ids)
        db.run("UPDATE lane_versions SET image_id = %s WHERE course_id = %s AND image_id = %s", ids)
        db.run("UPDATE courses SET map_id = %s WHERE id = %s AND map_id = %s", ids)


@bp.post("/<int:cid>/loeschen")
@requires("pistenplaene", "loeschen")
def course_delete(cid):
    c = load_course(cid)
    db.run("DELETE FROM courses WHERE id = %s", (cid,))
    drop_unused_images()
    inbox.news("plaene", f"hat den Pistenplan „{c['title']}“ gelöscht.")
    flash(f"Pistenplan „{c['title']}“ gelöscht.", "ok")
    return redirect(url_for(".index"))


# --- Importieren -----------------------------------------------------------------------------------------

def new_course(venue, system, name, count, notes="", source=""):
    cid = db.value("INSERT INTO courses (name, venue_id, system, notes, source) VALUES (%s, %s, %s, %s, %s) RETURNING id", (name, venue, system, notes, source))
    for nr in range(1, count + 1):
        db.run("INSERT INTO lanes (course_id, nr, art) VALUES (%s, %s, %s)", (cid, nr, plan.standard_art(system, nr)))
    return cid


def take_over(venue, c):
    """Plan aus einem Cockpit-PDF (lesen.unpack) anlegen; liefert die ID."""
    cid = new_course(venue, c["system"], c["name"], len(c["lanes"]), c["notes"], c["source"])
    if c["map"]:
        db.run("UPDATE courses SET map_id = %s WHERE id = %s", (add_image(c["map"])[0], cid))
    for b in c["lanes"]:
        db.run("UPDATE lanes SET name = %s, art = %s, map_x = %s, map_y = %s WHERE course_id = %s AND nr = %s", (b["name"], b["art"], b["map_x"], b["map_y"], cid, b["nr"]))
        iid, height = add_image(b["image"]) if b["image"] else (None, None)
        height = plan.background(b["art"], height)["height"]
        drawing, runs, target = plan.clean_drawing(b["drawing"], height), plan.clean_runs(b["runs"], height), plan.clean_runs(b["target"], height, True)
        if iid or drawing or runs or target or b["notes"]:
            save_lane(cid, b["nr"], b["notes"], drawing, runs, target, iid, b["art"], "aus PDF", tell=False)
    return cid


@bp.route("/import", methods=["GET", "POST"])
@requires("pistenplaene", "anlegen")
def pdf_import():
    """Ein Cockpit-PDF wird sofort zum Plan, bei jedem anderen markiert man danach die Bahnen."""
    request.max_content_length = MAX_PDF                            # vor dem ersten Zugriff auf das Formular
    venues, f = venue_choices(), request.form
    if request.method == "POST":
        try:
            if f.get("venue") not in dict(venues):
                raise Invalid("Bitte wähle die Anlage aus.")
            file = request.files.get("file")
            if not file or not file.filename:
                raise Invalid("Bitte wähle zuerst ein PDF aus.")
            data = file.read()
            found = lesen.unpack(data, SYSTEMS, MAX_LANES)
            if found:
                with db.conn().transaction():                       # bei einem Fehler bleibt kein halber Plan
                    cid = take_over(f["venue"], found)
                report(cid, "angelegt")
                flash("Pistenplan importiert, mit allen Läufen und Hinweisen.", "ok")
                return redirect(url_for(".course", cid=cid))
            heights = lesen.heights(data)
            db.run("DELETE FROM plan_imports WHERE user_id = %s OR created < now() - interval '1 day'", (g.user["id"],))
            iid = db.value("INSERT INTO plan_imports (user_id, venue_id, heights, file) VALUES (%s, %s, %s, %s) RETURNING id", (g.user["id"], f["venue"], heights, data))
            return redirect(url_for(".pdf_lanes", iid=iid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("pistenplaene/import.html", venues=venues, f=f)


TEXT_EXAMPLE = "Bahn 1: Pyramiden\nLauf: Links\nBall: Turnierball 20\nTemperatur: 22 °C\nÜber die linke Bande ins Loch.\nHinweis: Bahn ist morgens feucht\n\nBahn 2: Gerade mittig anspielen"


@bp.route("/import/text", methods=["GET", "POST"])
@requires("pistenplaene", "anlegen")
def text_import():
    """Tabelle oder Text, als Datei oder eingefügt. Welches von beiden es ist, erkennt schreiben.read()."""
    venues, f = venue_choices(), request.form
    if request.method == "POST":
        try:
            if f.get("venue") not in dict(venues):
                raise Invalid("Bitte wähle die Anlage aus.")
            if f.get("system") not in SYSTEMS:
                raise Invalid("Bitte wähle die Art der Anlage.")
            file, text = request.files.get("file"), f.get("text", "")
            if bool(file and file.filename) == bool(text.strip()):
                raise Invalid("Bitte wähle entweder eine Datei oder füge den Text ein." if text.strip() else "Bitte wähle eine Datei aus oder füge einen Text ein.")
            found = schreiben.read(text if text.strip() else file.read(), MAX_LANES)
            if len(found["notes"]) > 4000:
                raise Invalid("Vor der ersten Bahn steht zu viel Text (höchstens 4000 Zeichen).")
            with db.conn().transaction():                           # bei einem Fehler bleibt kein halber Plan
                cid = new_course(f["venue"], f["system"], " ".join(f.get("name", "").split())[:80], max(found["lanes"]), found["notes"])
                for nr, b in found["lanes"].items():
                    art = plan.standard_art(f["system"], nr)
                    back = plan.background(art, None)
                    runs = schreiben.runs_for(nr, b, back, plan.tee_field(f["system"], art, back["ring"]))
                    db.run("UPDATE lanes SET name = %s WHERE course_id = %s AND nr = %s", (b["name"], cid, nr))
                    if runs or b["notes"]:
                        save_lane(cid, nr, b["notes"], [], runs, [], None, art, "importiert", tell=False)
            report(cid, "angelegt")
            n, count = len(found["lanes"]), sum(len(b["runs"]) for b in found["lanes"].values())
            flash(f"Pistenplan importiert: {n} {'Bahn' if n == 1 else 'Bahnen'}, {count} {'Lauf' if count == 1 else 'Läufe'}. Sieh kurz nach, ob alles an der richtigen Stelle steht.", "ok")
            return redirect(url_for(".course", cid=cid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("pistenplaene/import_text.html", venues=venues, f=f, SYSTEMS=SYSTEMS, COLUMNS=schreiben.COLUMNS, EXAMPLE=TEXT_EXAMPLE)


@bp.get("/import/vorlage.csv")
@requires("pistenplaene", "anlegen")
def import_template():
    """Leere Tabelle mit den Überschriften; das BOM sagt Excel, dass es UTF-8 ist."""
    return Response("\ufeff" + ";".join(schreiben.COLUMNS) + "\r\n", mimetype="text/csv", headers={"Content-Disposition": 'attachment; filename="Pistenplan-Vorlage.csv"'})


def load_import(iid, columns):
    return db.row(f"SELECT {columns} FROM plan_imports p JOIN venues v ON v.id = p.venue_id WHERE p.id = %s AND p.user_id = %s AND v.id IN (SELECT id FROM venues WHERE {USABLE_VENUE})",
                  (iid, g.user["id"])) or abort(404)


@bp.get("/import/<int:iid>/seite/<int:nr>")
@requires("pistenplaene", "anlegen")
def pdf_page(iid, nr):
    p = load_import(iid, "p.file, p.heights")
    turn = request.args.get("gedreht", 0, int)
    if not 1 <= nr <= len(p["heights"]) or turn not in range(4):
        abort(404)
    return Response(lesen.render(p["file"], nr - 1, 1200, turn=turn), mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


def clean_turns(text, count):
    """Vierteldrehungen je Seite."""
    try:
        turns = json.loads(text) if text else [0] * count
        if len(turns) != count or not all(type(t) is int and 0 <= t < 4 for t in turns):
            raise ValueError
        return turns
    except plan.BROKEN:
        abort(400)


def clean_areas(text, heights):
    """Markierte Bahnen: {Nummer: (Seite, [x, y, Breite, Höhe])}, in Tausendsteln der Seitenbreite."""
    out = {}
    try:
        for page, nr, x, y, w, h in json.loads(text or "[]"):
            if type(page) is not int or not 0 <= page < len(heights):
                raise ValueError
            if type(nr) is not int or not 1 <= nr <= MAX_LANES:
                raise Invalid(f"Die Nummer einer Bahn liegt zwischen 1 und {MAX_LANES}.")
            if nr in out:
                raise Invalid(f"Bahn {nr} ist zweimal markiert. Jede Nummer darf nur einmal vorkommen.")
            x, y = plan.number(x, 0, 990), plan.number(y, 0, heights[page] - 10)
            out[nr] = page, [x, y, plan.number(w, 10, 1000 - x), plan.number(h, 10, heights[page] - y)]
    except plan.BROKEN:
        abort(400)
    if not out:
        raise Invalid("Markiere zuerst mindestens eine Bahn.")
    return out


@bp.route("/import/<int:iid>", methods=["GET", "POST"])
@requires("pistenplaene", "anlegen")
def pdf_lanes(iid):
    f = request.form
    p = load_import(iid, "p.id, p.heights, p.venue_id, v.name AS venue" + (", p.file" if f else ""))
    turns = clean_turns(f.get("turns"), len(p["heights"]))
    heights = [lesen.turned(h, t) for h, t in zip(p["heights"], turns)]
    if request.method == "POST":
        try:
            name, system = " ".join(f.get("name", "").split())[:80], f.get("system")
            if system not in SYSTEMS:
                raise Invalid("Bitte wähle die Art der Anlage.")
            areas = clean_areas(f.get("areas"), heights)
            with db.conn().transaction():
                cid = new_course(p["venue_id"], system, name, max(areas))
                for nr, (page, (x, y, w, h)) in areas.items():
                    high = heights[page]
                    if not 1 / 4 <= w / h <= 4:
                        raise Invalid(f"Bahn {nr} ist zu schmal oder zu breit markiert. Erlaubt ist höchstens 4:1.")
                    image, _ = add_image(FileStorage(io.BytesIO(lesen.render(p["file"], page, 1600, (x / 1000, y / high, w / 1000, h / high), turns[page])), "bahn.jpg"))
                    save_lane(cid, nr, "", [], [], [], image, plan.standard_art(system, nr), "aus PDF", tell=False)
            db.run("DELETE FROM plan_imports WHERE id = %s", (iid,))
            report(cid, "angelegt")
            flash("Pistenplan importiert. Öffne eine Bahn, um Läufe darauf zu zeichnen.", "ok")
            return redirect(url_for(".course", cid=cid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("pistenplaene/import_lanes.html", p=p, f=f, turns=turns, heights=heights, SYSTEMS=SYSTEMS, MAX_LANES=MAX_LANES)


# --- Eigener Lageplan: ein Bild, auf dem die Bahnnummern liegen ------------------------------------------

@bp.route("/<int:cid>/lageplan", methods=["GET", "POST"])
@requires("pistenplaene", "bearbeiten")
def course_map(cid):
    c = load_course(cid)
    if request.method == "POST":
        try:
            places = json.loads(request.form.get("places") or "{}")
            places = {int(nr): (round(plan.number(x, 0, 1000)), round(plan.number(y, 0, c["map_height"] or 0))) for nr, (x, y) in places.items()}
        except plan.BROKEN:
            abort(400)
        db.run("UPDATE lanes SET map_x = NULL, map_y = NULL WHERE course_id = %s", (cid,))
        for nr, (x, y) in list(places.items())[:MAX_LANES]:
            if 0 < nr <= MAX_LANES:
                db.run("UPDATE lanes SET map_x = %s, map_y = %s WHERE course_id = %s AND nr = %s", (x, y, cid, nr))
        report(cid)
        flash("Lageplan gespeichert.", "ok")
        return redirect(url_for(".course", cid=cid))
    lanes = load_lanes(c)
    return render_template("pistenplaene/map.html", c=c, lanes=lanes, map=plan.course_map(c, lanes),
                           places={b["nr"]: [b["map_x"], b["map_y"]] for b in lanes if b["map_x"] is not None})


@bp.post("/<int:cid>/lageplan/bild")
@requires("pistenplaene", "bearbeiten")
def map_image(cid):
    """Bild hochladen oder (mit remove) entfernen. Die Nummern passen nur zum alten Bild und werden neu gesetzt."""
    load_course(cid)
    request.max_content_length = MAX_UPLOAD
    try:
        iid = None if request.form.get("remove") else add_image(request.files.get("photo"))[0]
        db.run("UPDATE courses SET map_id = %s WHERE id = %s", (iid, cid))
        db.run("UPDATE lanes SET map_x = NULL, map_y = NULL WHERE course_id = %s", (cid,))
        drop_unused_images()
        report(cid)
        flash("Lageplan gespeichert. Tippe jetzt der Reihe nach auf die Bahnen." if iid else "Lageplan entfernt.", "ok")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(url_for(".course_map", cid=cid))


# --- Bahnen ---------------------------------------------------------------------------------------------

@bp.get("/<int:cid>/bahn/<int:nr>")
@requires("pistenplaene")
def lane(cid, nr):
    c = load_course(cid)
    return render_template("pistenplaene/lane.html", c=c, b=load_lane(c, nr), last=db.value("SELECT max(nr) FROM lanes WHERE course_id = %s", (cid,)))


@bp.route("/<int:cid>/bahn/<int:nr>/bearbeiten", methods=["GET", "POST"])
@requires("pistenplaene", "bearbeiten")
def lane_edit(cid, nr):
    c = load_course(cid)
    b = load_lane(c, nr)
    f = request.form
    if request.method == "POST":
        try:
            b["notes"] = f.get("notes", "").replace("\r\n", "\n").strip()
            b["name"] = " ".join(f.get("lane_name", b["name"]).split())[:60]
            if len(b["notes"]) > 4000:
                raise Invalid("Die Hinweise sind zu lang (höchstens 4000 Zeichen).")
            b["drawing"] = plan.clean_drawing(f.get("drawing"), b["height"])
            b["runs"] = plan.clean_runs(f.get("runs"), b["height"])
            if "target" in f:                                       # fehlt nur auf Seiten, die vor dem Lochplan geöffnet wurden
                b["target"] = plan.clean_runs(f["target"], b["height"], True)
            if not save_lane(cid, nr, b["notes"], b["drawing"], b["runs"], b["target"], b["image_id"], b["art"], version=f.get("version", "")):
                raise Invalid("Jemand anderes hat diese Bahn inzwischen geändert. Wenn du noch einmal speicherst, gilt dein Stand.")     # der eigene bleibt im Formular
            db.run("UPDATE lanes SET name = %s WHERE course_id = %s AND nr = %s", (b["name"], cid, nr))
            flash(f"Bahn {nr} gespeichert.", "ok")
            return redirect(url_for(".lane_edit", cid=cid, nr=nr + 1) if f.get("next") else url_for(".lane", cid=cid, nr=nr))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("pistenplaene/lane_edit.html", c=c, b=b, balls=baelle.lines() if can("baelle") else [], arts=art_choices(c, [b]), last=db.value("SELECT max(nr) FROM lanes WHERE course_id = %s", (cid,)))


def art_choices(c, lanes):
    """Auswahl der Grafiken: die der Anlagenart und was die Bahnen schon haben."""
    keys = {*plan.arts_of(c["system"]), *(b["art"] for b in lanes)}
    return [("", plan.SHAPE["name"])] + [(k, a["name"]) for k, a in plan.ARTS.items() if k in keys]


def restart(b, art, height):
    """Texte der Läufe bleiben, die Linien beginnen auf dem neuen Hintergrund von vorn."""
    back = plan.background(art, height)
    field = plan.tee_field(db.value("SELECT system FROM courses WHERE id = %s", (b["course_id"],)), art, back["ring"])
    return [{**r, "p": plan.first_line(back, field, r["abl"])} for r in b["runs"]]


@bp.post("/<int:cid>/bahn/<int:nr>/foto")
@requires("pistenplaene", "bearbeiten")
def photo(cid, nr):
    """Foto als Hintergrund (oder mit remove zurück zur Grafik). Linien und Skizze passen nur zum alten."""
    b = load_lane(load_course(cid), nr)
    request.max_content_length = MAX_UPLOAD
    try:
        iid, height = (None, None) if request.form.get("remove") else add_image(request.files.get("photo"))
        save_lane(cid, nr, b["notes"], [], restart(b, b["art"], height), [], iid, b["art"], "neues Foto" if iid else "Foto entfernt")
        flash("Foto gespeichert. Jetzt kannst du darauf zeichnen." if iid else "Foto entfernt.", "ok")
    except Invalid as e:
        flash(str(e), "error")
    return redirect(url_for(".lane_edit", cid=cid, nr=nr))


@bp.post("/<int:cid>/bahn/<int:nr>/grafik")
@requires("pistenplaene", "bearbeiten")
def art(cid, nr):
    """Andere Bahngrafik. Beim Spiegeln wandern Linien und Skizze mit, sonst beginnen sie von vorn."""
    b = load_lane(load_course(cid), nr)
    key = request.form.get("art") or None
    if key and key not in plan.ARTS:
        abort(400)
    if key == b["art"] and not b["image_id"]:
        flash("Diese Grafik ist schon ausgewählt.", "ok")
    else:
        flash("Bahn gespiegelt." if change_art(b, key) else "Grafik übernommen.", "ok")
    return redirect(url_for(".lane_edit", cid=cid, nr=nr))


def change_art(b, key):
    """Andere Grafik für eine Bahn; True, wenn es nur die gespiegelte ist."""
    if key and key == plan.mirrored(b["art"]) and not b["image_id"]:
        runs, drawing = plan.mirror(b["runs"], b["drawing"], b["height"])
        target, _ = plan.mirror(b["target"], [], b["height"])
        save_lane(b["course_id"], b["nr"], b["notes"], drawing, runs, target, None, key, "gespiegelt")
        return True
    save_lane(b["course_id"], b["nr"], b["notes"], [], restart(b, key, None), [], None, key, "andere Grafik")
    return False


@bp.route("/<int:cid>/grafiken", methods=["GET", "POST"])
@requires("pistenplaene", "bearbeiten")
def arts(cid):
    """Grafiken aller Bahnen auf einmal. Fotos bleiben; was jemand anderes inzwischen geändert hat, auch."""
    c = load_course(cid)
    lanes = load_lanes(c)
    f = request.form
    if request.method == "POST":
        wanted = {}
        for b in lanes:
            key, seen = f.get(f"art_{b['nr']}"), f.get(f"seen_{b['nr']}", "")
            if key and key not in plan.ARTS:
                abort(400)
            if key is not None and key != seen.partition(" ")[2] and key != (b["art"] or ""):         # hier wurde etwas anderes gewählt
                wanted[b["nr"]] = key or None, b, seen == f"{b['version']} {b['art'] or ''}" and not b["image_id"]
        done, late = [nr for nr, w in wanted.items() if w[2]], [str(nr) for nr, w in wanted.items() if not w[2]]
        for nr in done:
            change_art(wanted[nr][1], wanted[nr][0])
        if done:
            flash("Grafik für eine Bahn übernommen." if len(done) == 1 else f"Grafiken für {len(done)} Bahnen übernommen.", "ok")
        elif not late:
            flash("Keine Grafik geändert.", "ok")
        if late:
            flash(f"Bahn {', '.join(late)} hat inzwischen jemand anderes geändert. Bitte sieh nach und wähle dort noch einmal.", "error")
        return redirect(url_for(".arts" if late else ".course", cid=cid))
    choices = art_choices(c, lanes)
    return render_template("pistenplaene/arts.html", c=c, lanes=lanes, choices=choices, heights={k: plan.ARTS[k]["height"] for k, _ in choices if k},
                           shape={**plan.background(None, None), "runs": [], "target": [], "drawing": [], "image_id": None})


@bp.get("/<int:cid>/bahn/<int:nr>/fassungen")
@requires("pistenplaene", "bearbeiten")
def versions(cid, nr):
    c = load_course(cid)
    b = load_lane(c, nr)
    found = db.rows("SELECT v.*, i.height AS image_height FROM lane_versions v LEFT JOIN plan_images i ON i.id = v.image_id WHERE v.course_id = %s AND v.nr = %s ORDER BY v.id DESC", (cid, nr))
    return render_template("pistenplaene/versions.html", c=c, b=b, versions=[{**v, **plan.background(v["art"], v["image_height"])} for v in found])


@bp.post("/<int:cid>/bahn/<int:nr>/fassungen/<int:vid>")
@requires("pistenplaene", "bearbeiten")
def restore(cid, nr, vid):
    v = db.row("SELECT * FROM lane_versions WHERE course_id = %s AND nr = %s AND id = %s", (cid, nr, vid)) or abort(404)
    save_lane(cid, nr, v["notes"], v["drawing"], v["runs"], v["target"], v["image_id"], v["art"], f"zurückgeholt vom {v['at'].astimezone(BERLIN):%d.%m.%Y, %H:%M} Uhr")
    flash("Fassung zurückgeholt.", "ok")
    return redirect(url_for(".lane", cid=cid, nr=nr))
