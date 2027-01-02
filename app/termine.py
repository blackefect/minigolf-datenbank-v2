"""Modul Termine: Trainingstage und Turniere eines Tenants planen und fragen, wer dabei ist. Gefragt sind immer alle jetzigen Mitglieder."""
from datetime import date, time

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from app import db, inbox
from app.access import can, requires
from app.accounts import Invalid, clean_name
from app.ergebnisse import clean_note, today

bp = Blueprint("termine", __name__, url_prefix="/termine")

KINDS = {"training": "Trainingstag", "turnier": "Turnier"}
ANSWERS = {"ja": "Zusagen", "vielleicht": "Vielleicht", "nein": "Absagen"}
REPLIED = {"ja": "Zugesagt", "vielleicht": "Vielleicht", "nein": "Abgesagt"}
OPEN = "(NOT e.cancelled AND e.last_day >= %(today)s AND (e.reply_by IS NULL OR e.reply_by >= %(today)s))"      # nimmt noch Rückmeldungen an
# Termine aus allen meinen Tenants, in denen das Modul an ist, mit meiner Antwort
EVENTS = f"""SELECT e.*, t.name AS tenant, u.name AS creator, r.answer, r.note AS reply_note, {OPEN} AS open,
                    (SELECT count(*) FROM event_replies x JOIN tenant_members USING (user_id) WHERE x.event_id = e.id AND tenant_id = e.tenant_id AND x.answer = 'ja') AS coming
             FROM events e JOIN tenants t ON t.id = e.tenant_id JOIN tenant_members m ON m.tenant_id = t.id AND m.user_id = %(me)s
             LEFT JOIN event_replies r ON r.event_id = e.id AND r.user_id = %(me)s LEFT JOIN users u ON u.id = e.created_by WHERE NOT 'termine' = ANY(t.modules_off)"""


def args(**more):
    return {"me": g.user["id"], "today": today(), **more}


def when(e):
    days = f"{e['day']:%d.%m.%Y}" if e["day"] == e["last_day"] else f"{e['day']:%d.%m.} bis {e['last_day']:%d.%m.%Y}" if e["day"].year == e["last_day"].year else f"{e['day']:%d.%m.%Y} bis {e['last_day']:%d.%m.%Y}"
    return f"{('Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So')[e['day'].weekday()]}, {days}" + (f", {e['starts']:%H:%M} Uhr" if e["starts"] else "")


bp.add_app_template_filter(when, "wann")
bp.app_context_processor(lambda: {"EVENT_KINDS": KINDS, "ANSWERS": ANSWERS, "REPLIED": REPLIED})


def waiting():
    """Zahl der Abfragen, auf die ich noch nicht geantwortet habe."""
    return db.value(f"SELECT count(*) FROM ({EVENTS}) x WHERE open AND answer IS NULL", args())


def mine():
    """Was kommt, für die Inbox: offene Fragen zuerst."""
    return db.rows(f"SELECT * FROM ({EVENTS}) x WHERE NOT cancelled AND last_day >= %(today)s ORDER BY open AND answer IS NULL DESC, day, starts NULLS FIRST, id", args())


def load(eid):
    return db.row(EVENTS + " AND e.id = %(id)s AND e.tenant_id = %(tenant)s", args(id=eid, tenant=g.tenant["id"])) or abort(404)


def reply(eid, f):
    """Meine Antwort, aus der Inbox auch für einen anderen Tenant als den jetzigen. Die Bemerkung bleibt, wenn das Formular keine hat."""
    e = db.row(EVENTS + " AND e.id = %(id)s", args(id=eid)) or abort(404)
    answer = f.get("answer")
    if answer not in ANSWERS:
        abort(400)
    try:
        if not e["open"]:
            raise Invalid("Für diesen Termin ist keine Rückmeldung mehr möglich.")
        note = clean_note(f["note"]) if "note" in f else e["reply_note"] or ""
        db.run("INSERT INTO event_replies (event_id, answer, note) VALUES (%s, %s, %s) ON CONFLICT (event_id, user_id) DO UPDATE SET answer = EXCLUDED.answer, note = EXCLUDED.note, at = now()", (eid, answer, note))
        flash(f"{REPLIED[answer]}: „{e['title']}“.", "ok")
    except Invalid as error:
        flash(str(error), "error")


@bp.get("/")
@requires("termine")
def index():
    found = db.rows(EVENTS + " AND e.tenant_id = %(tenant)s ORDER BY e.day, e.starts NULLS FIRST, e.id", args(tenant=g.tenant["id"]))
    return render_template("termine/index.html", coming=[e for e in found if e["last_day"] >= today()], past=[e for e in reversed(found) if e["last_day"] < today()][:50])


@bp.get("/<int:eid>")
@requires("termine")
def event(eid):
    people = db.rows("""SELECT u.id, u.name, r.answer, r.note FROM tenant_members m JOIN users u ON u.id = m.user_id LEFT JOIN event_replies r ON r.event_id = %s AND r.user_id = u.id
                        WHERE m.tenant_id = %s ORDER BY lower(u.name), u.id""", (eid, g.tenant["id"]))
    lists = [(label, [p for p in people if p["answer"] == a]) for a, label in (("ja", "Dabei"), ("vielleicht", "Vielleicht"), ("nein", "Nicht dabei"), (None, "Noch keine Antwort"))]
    return render_template("termine/event.html", e=load(eid), lists=lists)


@bp.post("/<int:eid>/antwort")
@requires("termine")
def answer(eid):
    load(eid)
    reply(eid, request.form)
    return redirect(url_for(".event", eid=eid))


def clean_date(text, label):
    try:
        return date.fromisoformat(text or "")
    except ValueError:
        raise Invalid(f"{label} fehlt oder ist kein Datum.") from None


def clean(f):
    day = clean_date(f.get("day"), "Der Tag")
    last = clean_date(f["last_day"], "Der letzte Tag") if f.get("last_day") else day
    by = clean_date(f["reply_by"], "Die Frist für Rückmeldungen") if f.get("reply_by") else None
    try:
        starts = time.fromisoformat(f["starts"]).replace(second=0, microsecond=0, tzinfo=None) if f.get("starts") else None
    except ValueError:
        raise Invalid("Diese Uhrzeit gibt es nicht.") from None
    if f.get("kind") not in KINDS:
        raise Invalid("Bitte wähle die Art des Termins.")
    if last < day:
        raise Invalid("Der letzte Tag liegt vor dem ersten.")
    if by and by > day:
        raise Invalid("Die Frist für Rückmeldungen liegt nach dem Termin.")
    return {"kind": f["kind"], "title": clean_name(f.get("title")), "day": day, "last_day": last, "starts": starts, "place": " ".join(f.get("place", "").split())[:120],
            "notes": f.get("notes", "").replace("\r\n", "\n").strip()[:4000], "reply_by": by}


@bp.route("/neu", methods=["GET", "POST"], defaults={"eid": None})
@bp.route("/<int:eid>/bearbeiten", methods=["GET", "POST"])
@requires("termine")
def edit(eid):
    e, f = load(eid) if eid else {"kind": "training"}, request.form
    if request.method == "POST":
        try:
            new = clean(f)
            moved = not eid or any(new[k] != e[k] for k in ("day", "last_day", "starts"))
            if moved and new["last_day"] < today():
                raise Invalid("Dieser Tag ist schon vorbei.")
            if eid:
                db.run("UPDATE events SET kind = %(kind)s, title = %(title)s, day = %(day)s, last_day = %(last_day)s, starts = %(starts)s, place = %(place)s, notes = %(notes)s, reply_by = %(reply_by)s WHERE id = %(id)s", {**new, "id": eid})
                if moved:                                               # die Antworten galten dem alten Tag
                    db.run("DELETE FROM event_replies WHERE event_id = %s", (eid,))
                inbox.news("termine", f"hat den Termin „{new['title']}“ verschoben: {when(new)}. Bitte antworte noch einmal." if moved else f"hat den Termin „{new['title']}“ geändert.", url_for(".event", eid=eid), f"termin:{eid}:{moved}")
                flash("Termin verschoben. Alle werden neu gefragt." if moved else "Termin gespeichert.", "ok")
            else:
                eid = db.value("INSERT INTO events (kind, title, day, last_day, starts, place, notes, reply_by) VALUES (%(kind)s, %(title)s, %(day)s, %(last_day)s, %(starts)s, %(place)s, %(notes)s, %(reply_by)s) RETURNING id", new)
                inbox.write(inbox.others(g.tenant["id"]), "termine", f"{g.user['name']} hat den Termin „{new['title']}“ angelegt: {when(new)}. Bist du dabei?", url_for(".event", eid=eid), g.tenant["id"])      # in der Inbox steht er schon unter „Termine“
                flash("Termin angelegt. Alle Mitglieder sehen die Abfrage in ihrer Inbox.", "ok")
            return redirect(url_for(".event", eid=eid))
        except Invalid as error:
            flash(str(error), "error")
    places = db.rows("SELECT DISTINCT concat_ws(', ', name, nullif(place, '')) AS name FROM venues ORDER BY 1") if can("anlagen") else []
    return render_template("termine/edit.html", e=e, eid=eid, f=f, places=[p["name"] for p in places])


@bp.post("/<int:eid>/absagen")
@requires("termine")
def cancel(eid):
    """Absagen oder die Absage zurücknehmen; die Antworten bleiben."""
    e = load(eid)
    off = request.form.get("cancelled") == "1"
    if off != e["cancelled"]:
        db.run("UPDATE events SET cancelled = %s WHERE id = %s", (off, eid))
        inbox.news("termine", f"hat den Termin „{e['title']}“ am {e['day']:%d.%m.%Y} abgesagt." if off else f"hat die Absage zurückgenommen: „{e['title']}“ am {e['day']:%d.%m.%Y} findet statt.", url_for(".event", eid=eid), f"termin:{eid}:absage")
    flash("Termin abgesagt. Alle sehen das in ihrer Inbox." if off else "Der Termin findet wieder statt.", "ok")
    return redirect(url_for(".event", eid=eid))


@bp.post("/<int:eid>/loeschen")
@requires("termine", "loeschen")
def delete(eid):
    e = load(eid)
    db.run("DELETE FROM events WHERE id = %s", (eid,))
    if e["last_day"] >= today() and not e["cancelled"]:
        inbox.news("termine", f"hat den Termin „{e['title']}“ am {e['day']:%d.%m.%Y} gelöscht.")
    flash(f"Termin „{e['title']}“ gelöscht.", "ok")
    return redirect(url_for(".index"))
