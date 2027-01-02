"""Modul Ergebnismanagement: Runden Bahn für Bahn, Turniere mit Rangliste und Statistik. Gespielt wird auf einer Anlage in einer Art, Spieler sind die Konten.
Jeder trägt nur eigene Runden ein, im Tenant auch die anderer Mitglieder, von Hand oder über den Link zu einer Ergebnisseite des Verbands (arena.py)."""
from datetime import date, datetime
from itertools import groupby

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from app import BERLIN, arena, db, inbox
from app.access import can, requires
from app.accounts import Invalid, clean_name
from app.modus import OWN, USABLE_TOURNAMENT, USABLE_VENUE, editable, on_side, side
from app.pistenplaene import MAX_LANES, SYSTEMS, named

bp = Blueprint("ergebnisse", __name__, url_prefix="/ergebnisse")

KINDS = {"training": "Training", "turnier": "Turnier"}
MAX_ROUNDS = 20
MAX_PLAYERS = 8                 # auf einem Spielzettel; mehr Spalten passen nicht aufs Handy
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
ROUNDS = """SELECT r.*, u.name AS player, cardinality(r.strokes) AS lanes, v.name AS venue, v.place, t.name AS tournament, x.total, x.aces
            FROM rounds r JOIN users u ON u.id = r.player_id JOIN venues v ON v.id = r.venue_id LEFT JOIN tournaments t ON t.id = r.tournament_id
            CROSS JOIN LATERAL (SELECT sum(s)::int AS total, count(*) FILTER (WHERE s = 1) AS aces FROM unnest(r.strokes) s) x"""

bp.add_app_template_filter(lambda d: d.strftime("%d.%m.%Y"), "tag")
bp.add_app_template_filter(lambda v: f"{v:.2f}".replace(".", ","), "schnitt")


# --- Laden und Prüfen ----------------------------------------------------------------------

def today():
    return datetime.now(BERLIN).date()


def titled(r):
    """Titel „Anlage · Art“, bei ungewöhnlicher Bahnzahl mit dieser."""
    title = named({**r, "name": ""})["title"]
    return {**r, "title": title if r["lanes"] == 18 else f"{title} · {r['lanes']} {'Bahn' if r['lanes'] == 1 else 'Bahnen'}"}


def find_rounds(where="", args=()):
    return [titled(r) for r in db.rows(f"{ROUNDS} {where} ORDER BY r.played_on DESC, r.id DESC", args)]


def load_round(rid):
    return (find_rounds("WHERE r.id = %s", (rid,)) or abort(404))[0]


def venues(where=USABLE_VENUE):
    """Anlagen zur Auswahl, ohne Angabe die für eigene Einträge."""
    return [(v["id"], ", ".join(t for t in (v["name"], v["place"]) if t)) for v in db.rows(f"SELECT id, name, place FROM venues WHERE {where} ORDER BY lower(name), lower(place)")]


def clean_place(f):
    """Wo gespielt wird: (Anlage, Art, Zahl der Bahnen)."""
    count = f.get("lanes", "").strip()
    if f.get("venue_id") not in {str(v) for v, _ in venues()}:
        raise Invalid("Bitte wähle die Anlage aus.")
    if f.get("system") not in SYSTEMS:
        raise Invalid("Bitte wähle die Art der Anlage.")
    if count not in {str(n) for n in range(1, MAX_LANES + 1)}:
        raise Invalid(f"Eine Runde hat 1 bis {MAX_LANES} Bahnen.")
    return int(f["venue_id"]), f["system"], int(count)


def clean_day(text, label="Das Datum"):
    try:
        day = date.fromisoformat(text or "")
    except ValueError:
        raise Invalid(f"{label} fehlt oder ist ungültig.") from None
    if day.year < 1950:
        raise Invalid(f"{label} liegt vor 1950.")
    return day


def clean_note(text):
    return (text or "").replace("\r\n", "\n").strip()[:500]


def clean_strokes(f, count, key="s_", who=""):
    out = []
    for nr in range(1, count + 1):
        value = f.get(f"{key}{nr}", "").strip()
        if value not in tuple("1234567"):
            raise Invalid(f"{who}Bahn {nr}: Bitte 1 bis 7 Schläge eintragen.")
        out.append(int(value))
    return out


def own(r):
    return r["player_id"] == g.user["id"]


def changeable(r):
    """Jeder ändert nur eigene Runden. In einem Tenant ändern Mitglieder alle gemeinsamen Daten."""
    return own(r) or bool(g.tenant)


bp.add_app_template_test(own, "own")
bp.add_app_template_test(changeable, "changeable")


def clean_played(f, t):
    """Spieltag: nicht in der Zukunft und im Turnier nur an seinen Tagen."""
    day = clean_day(f.get("played_on"))
    if day > today():
        raise Invalid("Das Datum liegt in der Zukunft.")
    if t and t["id"] and not t["start_on"] <= day <= t["end_on"]:
        raise Invalid("An diesem Tag findet das Turnier nicht statt. Ändere das Datum hier oder den Zeitraum beim Turnier.")
    return day


def kind_options(vid, system, lanes):
    """Auswahl „Art“ im Spielzettel: Training, ein Turnier, das hier gespielt wird, oder ein neues. So gibt es keine Turnierrunde ohne Turnier."""
    here = db.rows(f"SELECT id, name, start_on FROM tournaments WHERE {USABLE_TOURNAMENT} AND venue_id = %s AND system = %s AND lanes = %s AND start_on <= %s ORDER BY start_on DESC, id DESC", (vid, system, lanes, today()))
    return [("training", "Training")] + ([("neu", "Neues Turnier")] if can("ergebnisse", "anlegen") else []) + [(str(t["id"]), f"Turnier: {t['name']}, {t['start_on']:%d.%m.%Y}") for t in here]


def chosen_tournament(f, options):
    """Turnier zur gewählten Art: None beim Training, ein neues hat nur einen Namen."""
    kind = f.get("kind")
    if kind not in dict(options):
        raise Invalid("Bitte wähle Training oder das Turnier.")
    if kind == "neu":
        return {"id": None, "name": clean_name(f.get("tournament_name"), "Der Name des Turniers")}
    return None if kind == "training" else load_tournament(int(kind))


def join(tid, player):
    """Teilnehmer wird man durch Anlegen des Turniers oder mit der ersten Runde."""
    db.run("INSERT INTO tournament_players (tournament_id, player_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tid, player))


def grow(t, rounds, end):
    """Kommen Runden oder Tage dazu, wächst das Turnier mit. Ein fremdes (Shared Mode) bleibt, wie es ist."""
    if editable(t):
        db.run("UPDATE tournaments SET rounds = greatest(rounds, %s), end_on = greatest(end_on, %s) WHERE id = %s", (rounds, end, t["id"]))
    elif rounds > t["rounds"]:
        raise Invalid(f"Das Turnier „{t['name']}“ hat jemand anderes mit {t['rounds']} Runden angelegt. Lege für weitere Runden ein eigenes an.")


def new_tournament(tid, name):
    inbox.news("turniere", f"hat das Turnier „{name}“ angelegt.", url_for("ergebnisse.tournament", tid=tid))


def join_tournament(t, vid, system, lanes, day, player):
    """Die nächste freie Runde des Spielers im Turnier: (Turnier, Runde). Ein neues wird für diesen Tag angelegt, außer jemand war schneller."""
    tid = t["id"]
    if not tid:
        new = (t["name"], vid, system, lanes, day)
        tid = db.value(f"SELECT id FROM tournaments WHERE {USABLE_TOURNAMENT} AND lower(name) = lower(%s) AND venue_id = %s AND system = %s AND lanes = %s AND %s BETWEEN start_on AND end_on ORDER BY id LIMIT 1", new)
        if not tid:
            tid = db.value("INSERT INTO tournaments (name, venue_id, system, lanes, start_on, end_on, rounds) VALUES (%s, %s, %s, %s, %s, %s, 1) RETURNING id", (*new, day))
            new_tournament(tid, t["name"])
    join(tid, player)
    t = load_tournament(tid)
    turn = min(missing(t, player), default=t["rounds"] + 1)
    if turn > MAX_ROUNDS:
        raise Invalid(f"Ein Turnier hat höchstens {MAX_ROUNDS} Runden.")
    grow(t, turn, t["end_on"])
    return tid, turn


def filtered():
    """Runden nach den Filtern in der Adresse; Unbrauchbares wird gemeldet und übergangen. Liefert (Filter, Runden)."""
    a = {k: request.args.get(k, type=int) or "" for k in ("player", "venue", "tournament")}
    a["system"] = request.args.get("system") if request.args.get("system") in SYSTEMS else ""
    a["kind"] = request.args.get("kind") if request.args.get("kind") in KINDS else ""
    for k, label in (("from", "„Von“"), ("to", "„Bis“")):
        try:
            a[k] = clean_day(request.args[k], label) if request.args.get(k) else ""
        except Invalid as e:
            flash(str(e), "error")
            a[k] = ""
    cond = [f"{sql} %({k})s" for k, sql in (("player", "r.player_id ="), ("venue", "r.venue_id ="), ("system", "r.system ="), ("tournament", "r.tournament_id ="), ("kind", "r.kind ="),
                                            ("from", "r.played_on >="), ("to", "r.played_on <=")) if a[k]]
    return a, on_side(find_rounds("WHERE " + " AND ".join(cond) if cond else "", a))


def others():
    """Teilt jemand Runden oder Turniere mit mir?"""
    return db.value(f"SELECT EXISTS (SELECT 1 FROM rounds WHERE NOT {OWN}) OR EXISTS (SELECT 1 FROM tournaments WHERE {USABLE_TOURNAMENT} IS NOT TRUE)")


def filter_options():
    """Auswahl für die Filter im gewählten Reiter."""
    here = f"NOT {OWN}" if side() else OWN
    shared = lambda key: f"id IN (SELECT {key} FROM rounds WHERE {here})"
    return {"others": others(), "players": [(p["id"], p["name"]) for p in db.rows(f"SELECT id, name FROM users WHERE {shared('player_id')} ORDER BY lower(name), id")],
            "venues": venues(shared("venue_id") if side() else USABLE_VENUE), "SYSTEMS": SYSTEMS, "tournaments": [(t["id"], t["name"]) for t in db.rows(f"SELECT id, name FROM tournaments WHERE {shared('tournament_id') if side() else USABLE_TOURNAMENT} ORDER BY start_on DESC, id DESC")], "KINDS": KINDS}


# --- Runden ---------------------------------------------------------------------------------

@bp.get("/")
@requires("ergebnisse")
def index():
    a, found = filtered()
    return render_template("ergebnisse/index.html", rounds=found, a=a, shared_tournaments=load_tournaments(f"{USABLE_TOURNAMENT} IS NOT TRUE") if side() else [], **filter_options())


@bp.get("/<int:rid>")
@requires("ergebnisse")
def round_(rid):
    """Eine Runde, eingeordnet unter den vergleichbaren Runden: gleiche Anlage, Art, Bahnzahl und Training oder Turnier."""
    r = load_round(rid)
    same = find_rounds("WHERE r.venue_id = %s AND r.system = %s AND cardinality(r.strokes) = %s AND r.kind = %s", (r["venue_id"], r["system"], r["lanes"], r["kind"]))
    own = [x for x in same if x["player_id"] == r["player_id"]]
    mates = [x for x in same if x["player_id"] != r["player_id"] and all(x[k] == r[k] for k in ("played_on", "tournament_id", "tournament_round"))]
    lanes = [{"nr": i + 1, "strokes": s, "average": sum(x["strokes"][i] for x in own) / len(own)} for i, s in enumerate(r["strokes"])]
    return render_template("ergebnisse/round.html", r=r, lanes=lanes, mates=sorted(mates, key=lambda x: (x["total"], x["player"].lower())), runs=len(own),
                           place=1 + sum(x["total"] < r["total"] for x in own), best=min(x["total"] for x in own), record=min(x["total"] for x in same if editable(x) == editable(r)), KINDS=KINDS)


def team():
    """Mitglieder des Tenants, für die man Runden erfassen kann: {ID: Name}. Außerhalb eines Tenants leer."""
    return {u["id"]: u["name"] for u in db.rows("""SELECT u.id, u.name FROM tenant_members m JOIN users u ON u.id = m.user_id
                                                   WHERE m.tenant_id = %s AND u.status = 'active' ORDER BY lower(u.name), u.id""", (g.tenant["id"],))} if g.tenant else {}


def chosen_players(members):
    """Spieler aus der Adresse (player=…), ohne Angabe nur ich. Andere gibt es nur im Tenant."""
    wanted = request.args.getlist("player")
    if not wanted:
        return [g.user["id"]]
    if not members:
        abort(403)
    if not set(wanted) <= {str(m) for m in members}:
        abort(404)
    players = [m for m in members if str(m) in wanted]
    if len(players) > MAX_PLAYERS:
        flash(f"Auf einen Spielzettel passen höchstens {MAX_PLAYERS} Spieler. Erfasse die übrigen danach.", "error")
    return players[:MAX_PLAYERS]


def columns(players, members):
    """Spalten des gemeinsamen Spielzettels: (ID, Name, Kurzname), der Vorname genügt, solange er eindeutig ist."""
    first = [members[p].split()[0] for p in players]
    return [(p, members[p], n if first.count(n) == 1 else members[p]) for p, n in zip(players, first)]


@bp.route("/neu", methods=["GET", "POST"])
@requires("ergebnisse", "anlegen")
def entry():
    """Spielzettel für eine eigene Runde, im Tenant auch für mehrere Mitglieder zugleich (player=…). Anlage, Art und Bahnen stehen in der Adresse, im Turnier Turnier und Runde. Ohne Angabe gilt der Ort der letzten Runde."""
    me, members = g.user["id"], team()
    players = chosen_players(members)
    several = players != [me]
    if request.method == "POST":
        db.run("SELECT pg_advisory_xact_lock(4712)")                    # doppelt abgeschickt: die zweite Anfrage sieht die Runde der ersten
    tid, turn = request.args.get("tournament", type=int), request.args.get("round", type=int)
    t = load_tournament(tid) if tid else None
    if t:
        if several or turn is None:                                     # jeder bekommt seine nächste freie Runde
            turn = min(missing(t), default=0)
        elif not 1 <= turn <= t["rounds"]:
            abort(404)
        if not usable(t):
            abort(404)
        if several:
            full = [members[p] for p in players if not missing(t, p)]
            if full:
                flash(f"Alle Runden sind schon erfasst für {', '.join(full)}.", "error")
                return redirect(url_for(".tournament", tid=tid))
        elif not turn:
            flash("Deine Runden sind schon alle erfasst.", "error")
            return redirect(url_for(".tournament", tid=tid))
        elif turn not in missing(t):
            flash(f"Deine Runde {turn} ist schon erfasst.", "error")
            return redirect(url_for(".tournament", tid=tid))
        vid, system, lanes = t["venue_id"], t["system"], t["lanes"]
    else:
        last = db.row("SELECT venue_id, system, cardinality(strokes) AS lanes FROM rounds WHERE player_id = %s ORDER BY id DESC LIMIT 1", (me,))
        if last and not request.args:
            return redirect(url_for(".entry", **last))
        try:
            vid, system, lanes = clean_place(request.args)
        except Invalid as e:
            if "go" in request.args:
                flash(str(e), "error")
            return render_template("ergebnisse/choose.html", venues=venues(), SYSTEMS=SYSTEMS, MAX_LANES=MAX_LANES)
    title = titled(db.row("SELECT name AS venue, place, %s AS system, %s::int AS lanes FROM venues WHERE id = %s", (system, lanes, vid)))["title"]
    f, repeated, options = request.form, False, kind_options(vid, system, lanes)
    if request.method == "POST":
        try:
            played = t or chosen_tournament(f, options)
            day, note = clean_played(f, played), clean_note(f.get("note"))
            sheets = {p: clean_strokes(f, lanes, f"s_{p}_", f"{members[p]}, ") for p in players} if several else {me: clean_strokes(f, lanes)}
            before = find_rounds("WHERE r.player_id = ANY(%s) AND r.venue_id = %s AND r.system = %s AND r.played_on = %s", (players, vid, system, day))
            # im Turnier enden Runden oft gleich, dort zählt erst Bahn für Bahn dasselbe
            repeated = sorted({x["player"] for x in before if x["strokes"] == sheets[x["player_id"]]
                               or x["total"] == sum(sheets[x["player_id"]]) and not (played and played["id"] and x["tournament_id"] == played["id"])})
            with db.conn().transaction():                               # alle Runden oder keine
                for p, strokes in sheets.items() if not repeated or f.get("again") else ():
                    if t and not several:
                        join(tid, me)
                    elif played:
                        tid, turn = join_tournament(played, vid, system, lanes, day, p)
                    rid = db.value("""INSERT INTO rounds (player_id, venue_id, system, played_on, kind, strokes, note, tournament_id, tournament_round)
                                      VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""", (p, vid, system, day, "turnier" if played else "training", strokes, note, tid, turn if played else None))
                    if p != me:
                        inbox.tell([p], "runden", f"{g.user['name']} hat eine Runde für dich erfasst: {title}, {sum(strokes)} Schläge.", url_for(".round_", rid=rid), tenant_id=g.tenant["id"])
            if not repeated or f.get("again"):
                if several:
                    flash("Runde gespeichert." if len(players) == 1 else f"{len(players)} Runden gespeichert.", "ok")
                    return redirect(url_for(".tournament", tid=tid) if played else url_for(".index"))
                flash(f"Als Runde {turn} gespeichert." if played else "Runde gespeichert.", "ok")
                return redirect(url_for(".tournament", tid=tid) if played else url_for(".round_", rid=rid))
        except Invalid as e:
            flash(str(e), "error")
    # Der Entwurf im Browser gilt, bis hier eine neue Runde gespeichert ist
    last = db.value("SELECT max(id) FROM rounds WHERE player_id = ANY(%s) AND venue_id = %s", (players, vid))
    day = min(max(today(), t["start_on"]), t["end_on"]) if t else today()
    return render_template("ergebnisse/sheet.html", title=title, lanes=lanes, t=t, turn=turn, f=f, repeated=repeated, old={"played_on": day, "kind": "training"}, r=None,
                           today=today(), options=options, members=members, players=players, columns=columns(players, members) if several else [], draft=f"runde-{me}-{last}-{request.query_string.decode()}")


@bp.route("/<int:rid>/bearbeiten", methods=["GET", "POST"])
@requires("ergebnisse", "bearbeiten")
def edit(rid):
    r, f = load_round(rid), request.form
    if not changeable(r):
        abort(403)
    t, options = load_tournament(r["tournament_id"]) if r["tournament_id"] else None, kind_options(r["venue_id"], r["system"], r["lanes"])
    if request.method == "POST":
        try:
            db.run("SELECT pg_advisory_xact_lock(4712)")
            played = t or chosen_tournament(f, options)
            day, note, strokes = clean_played(f, played), clean_note(f.get("note")), clean_strokes(f, r["lanes"])
            tid, turn = (t["id"], r["tournament_round"]) if t else join_tournament(played, r["venue_id"], r["system"], r["lanes"], day, r["player_id"]) if played else (None, None)
            db.run("UPDATE rounds SET played_on = %s, kind = %s, strokes = %s, note = %s, tournament_id = %s, tournament_round = %s WHERE id = %s",
                   (day, "turnier" if played else "training", strokes, note, tid, turn, rid))
            if g.tenant:
                inbox.tell([r["player_id"]], "runden", f"{g.user['name']} hat deine Runde vom {r['played_on']:%d.%m.%Y} geändert.", url_for(".round_", rid=rid), f"runde:{rid}", g.tenant["id"])
            flash("Runde gespeichert.", "ok")
            return redirect(url_for(".round_", rid=rid))
        except Invalid as e:
            flash(str(e), "error")
    if r["kind"] == "turnier":                                          # Turnier inzwischen gelöscht: neu zuordnen
        options = [("", "Bitte wählen")] + options
    old = {**r, "kind": "" if r["kind"] == "turnier" else "training", **{f"s_{nr}": s for nr, s in enumerate(r["strokes"], 1)}}
    return render_template("ergebnisse/sheet.html", title=r["title"], lanes=r["lanes"], t=t, turn=r["tournament_round"], f=f, old=old, r=r,
                           today=today(), options=options)


@bp.post("/<int:rid>/loeschen")
@requires("ergebnisse", "loeschen")
def delete(rid):
    r = load_round(rid)
    if not editable(r) or not changeable(r) and not g.user["is_admin"]:
        abort(403)
    db.run("DELETE FROM rounds WHERE id = %s", (rid,))
    inbox.tell([r["player_id"]], "runden", f"{g.user['name']} hat deine Runde vom {r['played_on']:%d.%m.%Y} gelöscht.", tenant_id=g.tenant and g.tenant["id"])
    flash(f"Runde von {r['player']} gelöscht.", "ok")
    return redirect(url_for(".tournament", tid=r["tournament_id"]) if r["tournament_id"] else url_for(".index"))


# --- Turniere -------------------------------------------------------------------------------

def load_tournament(tid):
    """Turnier mit Teilnehmern (players), Runden (results) und Rangliste (standings)."""
    t = db.row("SELECT t.*, v.name AS venue, v.place FROM tournaments t JOIN venues v ON v.id = t.venue_id WHERE t.id = %s", (tid,)) or abort(404)
    t = {**titled(t), "results": find_rounds("WHERE r.tournament_id = %s", (tid,)),
         "players": [(p["id"], p["name"]) for p in db.rows("""SELECT u.id, u.name FROM tournament_players tp JOIN users u ON u.id = tp.player_id
                                                              WHERE tp.tournament_id = %s ORDER BY lower(u.name), u.id""", (tid,))]}
    return {**t, "standings": standings(t)}


def usable(t):
    """Darf ich in diesem Turnier Runden erfassen? In einem nur freigegebenen nicht."""
    return editable(t) or g.user["id"] in dict(t["players"])


def missing(t, player=None):
    """Nummern der Runden, die mir (oder player) in diesem Turnier noch fehlen."""
    player = player or g.user["id"]
    return sorted(set(range(1, t["rounds"] + 1)) - {r["tournament_round"] for r in t["results"] if r["player_id"] == player})


def standings(t):
    """Rangfolge: mehr gespielte Runden vor weniger (nach einem Cut), dann weniger Schläge, dann mehr Asse. Gleichstand teilt sich den Platz."""
    table = []
    for p, name in t["players"]:
        mine = sorted((r for r in t["results"] if r["player_id"] == p), key=lambda r: r["tournament_round"])
        table.append({"player_id": p, "player": name, "rounds": mine, "played": {r["tournament_round"]: r["total"] for r in mine}, "total": sum(r["total"] for r in mine), "aces": sum(r["aces"] for r in mine)})
    order = lambda x: (-len(x["rounds"]), x["total"], -x["aces"])
    table.sort(key=order)
    for i, x in enumerate(table):
        x["place"] = None if not x["rounds"] else table[i - 1]["place"] if i and order(x) == order(table[i - 1]) else i + 1
    return table


def load_tournaments(where):
    return [load_tournament(t["id"]) for t in db.rows(f"SELECT id FROM tournaments WHERE {where} ORDER BY start_on DESC, id DESC")]


@bp.get("/turniere/")
@requires("ergebnisse")
def tournaments():
    return render_template("ergebnisse/tournaments.html", tournaments=load_tournaments(USABLE_TOURNAMENT), venues=venues(), others=others())


@bp.get("/turniere/<int:tid>")
@requires("ergebnisse")
def tournament(tid):
    t = load_tournament(tid)
    open, members = missing(t) if usable(t) else [], team()
    return render_template("ergebnisse/tournament.html", t=t, mine=usable(t), team=[p for p, _ in t["players"] if p in members and missing(t, p)][:MAX_PLAYERS] or [g.user["id"]] if len(members) > 1 else [], open=open if g.user["id"] in dict(t["players"]) else open[:1])


@bp.route("/turniere/neu", methods=["GET", "POST"], defaults={"tid": None})
@bp.route("/turniere/<int:tid>/bearbeiten", methods=["GET", "POST"])
@requires("ergebnisse")
def tournament_edit(tid):
    if not can("ergebnisse", "bearbeiten" if tid else "anlegen"):
        abort(403)
    t = load_tournament(tid) if tid else {"name": "", "venue_id": "", "system": "", "lanes": 18, "start_on": today(), "end_on": "", "rounds": 3, "note": "", "results": []}
    if tid and not editable(t):
        abort(403)
    f = request.form
    if request.method == "POST":
        try:
            start = clean_day(f.get("start_on"), "Der erste Tag")
            end = clean_day(f["end_on"], "Der letzte Tag") if f.get("end_on") else start
            count = f.get("rounds", "")
            vid, system, lanes = clean_place(f)
            if end < start:
                raise Invalid("Der letzte Tag liegt vor dem ersten.")
            if count not in {str(n) for n in range(1, MAX_ROUNDS + 1)}:
                raise Invalid(f"Ein Turnier hat 1 bis {MAX_ROUNDS} Runden.")
            new = {"name": clean_name(f.get("name")), "venue": vid, "system": system, "lanes": lanes, "start": start, "end": end, "rounds": int(count), "note": clean_note(f.get("note")), "id": tid}
            if t["results"]:
                check_results(t, new)
            if tid:
                if t["start_on"] == t["end_on"] and start == end:        # eintägig bleibt eintägig: die Runden ziehen mit um
                    db.run("UPDATE rounds SET played_on = %s WHERE tournament_id = %s", (start, tid))
                db.run("UPDATE tournaments SET name = %(name)s, venue_id = %(venue)s, system = %(system)s, lanes = %(lanes)s, start_on = %(start)s, end_on = %(end)s, rounds = %(rounds)s, note = %(note)s WHERE id = %(id)s", new)
                inbox.news("turniere", f"hat das Turnier „{new['name']}“ geändert.", url_for(".tournament", tid=tid), f"turnier:{tid}")
            else:
                tid = db.value("INSERT INTO tournaments (name, venue_id, system, lanes, start_on, end_on, rounds, note) VALUES (%(name)s, %(venue)s, %(system)s, %(lanes)s, %(start)s, %(end)s, %(rounds)s, %(note)s) RETURNING id", new)
                join(tid, g.user["id"])
                new_tournament(tid, new["name"])
            flash(f"Turnier „{new['name']}“ gespeichert.", "ok")
            return redirect(url_for(".tournament", tid=tid))
        except Invalid as e:
            flash(str(e), "error")
    return render_template("ergebnisse/tournament_edit.html", t=t, tid=tid, f=f, venues=venues(), SYSTEMS=SYSTEMS, MAX_LANES=MAX_LANES, MAX_ROUNDS=MAX_ROUNDS)


def check_results(t, new):
    """Was sich nicht mehr ändern lässt, sobald es Ergebnisse gibt."""
    if (new["venue"], new["system"], new["lanes"]) != (t["venue_id"], t["system"], t["lanes"]):
        raise Invalid("Es gibt schon Ergebnisse, deshalb bleiben Anlage, Art und Zahl der Bahnen.")
    if new["rounds"] < max(r["tournament_round"] for r in t["results"]):
        raise Invalid("Für spätere Runden gibt es schon Ergebnisse.")
    one_day = t["start_on"] == t["end_on"] and new["start"] == new["end"]
    if one_day and new["start"] > today():
        raise Invalid("Es gibt schon Ergebnisse, deshalb kann das Turnier nicht in der Zukunft liegen.")
    if not one_day and any(not new["start"] <= r["played_on"] <= new["end"] for r in t["results"]):
        raise Invalid("Es gibt schon Runden außerhalb des neuen Zeitraums.")


@bp.post("/turniere/<int:tid>/loeschen")
@requires("ergebnisse", "loeschen")
def tournament_delete(tid):
    """Die Runden bleiben als Turnierrunden ohne Turnier erhalten."""
    t = load_tournament(tid)
    if not editable(t):
        abort(403)
    db.run("UPDATE rounds SET tournament_id = NULL, tournament_round = NULL WHERE tournament_id = %s", (tid,))
    db.run("DELETE FROM tournaments WHERE id = %s", (tid,))
    inbox.news("turniere", f"hat das Turnier „{t['name']}“ gelöscht.")
    flash(f"Turnier „{t['name']}“ gelöscht.", "ok")
    return redirect(url_for(".tournaments"))


# --- Ergebnisseite des Verbands ------------------------------------------------------------

def match_venue(source_place):
    """Anlage zu ihrer Bezeichnung auf der Ergebnisseite: wie beim letzten Mal, sonst die eine, deren Name darin vorkommt."""
    known = db.value(f"SELECT venue_id FROM tournaments WHERE source_place = %s AND {USABLE_TOURNAMENT} ORDER BY id DESC LIMIT 1", (source_place,))
    if known or not source_place:
        return known
    there = arena.words(source_place)
    found = [v for v in db.rows(f"SELECT id, name, place FROM venues WHERE {USABLE_VENUE}") if arena.words(v["name"]) and arena.words(v["name"]) <= there]
    closest = [v for v in found if v["place"] and arena.words(v["place"]) <= there]
    return closest[0]["id"] if len(closest) == 1 else found[0]["id"] if len(found) == 1 else None


def new_venue(name):
    return (db.value(f"SELECT id FROM venues WHERE lower(name) = lower(%s) AND place = '' AND {USABLE_VENUE} ORDER BY id LIMIT 1", (name,))
            or db.value("INSERT INTO venues (name) VALUES (%s) RETURNING id", (name,)))


def save_result(page, part, vid, system):
    """Meine Runden eines Abschnitts der Ergebnisseite speichern, das Turnier bei Bedarf anlegen. Liefert (Turnier, Zahl neuer Runden)."""
    me, rounds = g.user["id"], part["rounds"]
    name = page["name"] if len(page["parts"]) == 1 else f"{page['name'][:80 - len(SYSTEMS[system]) - 2]}, {SYSTEMS[system]}"
    new = {"name": name[:80].strip() or "Turnier", "venue": vid, "system": system, "lanes": part["lanes"], "start": page["start"], "end": page["end"], "rounds": max(rounds),
           "source": page["source"], "place": part["place"]}
    t = (db.row(f"SELECT * FROM tournaments WHERE source = %(source)s AND source_place = %(place)s AND {USABLE_TOURNAMENT} ORDER BY id LIMIT 1", new)
         or db.row(f"SELECT * FROM tournaments WHERE {USABLE_TOURNAMENT} AND source = '' AND lower(name) = lower(%(name)s) AND start_on = %(start)s AND system = %(system)s AND venue_id = %(venue)s ORDER BY id LIMIT 1", new))
    if t and t["lanes"] != part["lanes"]:
        raise Invalid(f"Das Turnier „{t['name']}“ gibt es hier schon mit {t['lanes']} Bahnen, auf der Ergebnisseite sind es {part['lanes']}.")
    if t:
        tid, vid, system = t["id"], t["venue_id"], t["system"]
        grow(t, new["rounds"], new["end"])
        if editable(t):
            db.run("UPDATE tournaments SET source = %(source)s, source_place = %(place)s WHERE id = %(id)s", {**new, "id": tid})
    else:
        tid = db.value("""INSERT INTO tournaments (name, venue_id, system, lanes, start_on, end_on, rounds, source, source_place)
                          VALUES (%(name)s, %(venue)s, %(system)s, %(lanes)s, %(start)s, %(end)s, %(rounds)s, %(source)s, %(place)s) RETURNING id""", new)
        new_tournament(tid, new["name"])
    join(tid, me)
    done, added = {r["n"] for r in db.rows("SELECT tournament_round AS n FROM rounds WHERE tournament_id = %s AND player_id = %s", (tid, me))}, 0
    for n, strokes in rounds.items():
        if n in done:
            continue
        row = {"me": me, "venue": vid, "system": system, "day": page["start"], "end": page["end"], "strokes": strokes, "tid": tid, "n": n}
        # schon einzeln eingetragen: diese Runde gehört jetzt zum Turnier
        rid = db.value("""SELECT id FROM rounds WHERE player_id = %(me)s AND venue_id = %(venue)s AND system = %(system)s AND strokes = %(strokes)s::smallint[]
                          AND tournament_id IS NULL AND played_on BETWEEN %(day)s AND %(end)s ORDER BY id LIMIT 1""", row)
        if rid:
            db.run("UPDATE rounds SET kind = 'turnier', tournament_id = %(tid)s, tournament_round = %(n)s WHERE id = %(id)s", {**row, "id": rid})
        else:
            db.run("""INSERT INTO rounds (player_id, venue_id, system, played_on, kind, strokes, tournament_id, tournament_round)
                      VALUES (%(me)s, %(venue)s, %(system)s, %(day)s, 'turnier', %(strokes)s, %(tid)s, %(n)s)""", row)
        added += 1
    return tid, added


@bp.route("/link", methods=["GET", "POST"])
@requires("ergebnisse", "anlegen")
def link():
    """Link zur Ergebnisseite: speichert sofort, wenn Spieler, Anlage und Art feststehen, und fragt sonst nur nach dem, was fehlt."""
    f, page, people, suggested, mine, asked = request.form, None, [], "", False, []
    if request.method == "POST":
        try:
            me, page = arena.words(g.user["name"]), arena.read(f.get("url"))
            if "players" in page:
                same = [u for u, name in page["players"] if arena.words(name) == me]
                if len(same) == 1:
                    page = arena.read(same[0])
                else:
                    near = [u for u, name in page["players"] if me & arena.words(name)]
                    people, page, suggested = page["players"], None, near[0] if len(near) == 1 else ""
            if page:
                mine = arena.words(page["player"]) == me or bool(f.get("mine"))
                if not page["parts"]:
                    raise Invalid("Auf dieser Seite ist noch keine vollständig gespielte Runde eingetragen. Versuche es nach der Runde noch einmal.")
                if any(p["lanes"] > MAX_LANES or max(p["rounds"]) > MAX_ROUNDS for p in page["parts"]):
                    raise Invalid(f"Das Turnier ist zu groß: höchstens {MAX_LANES} Bahnen und {MAX_ROUNDS} Runden.")
                options = venues()
                for i, p in enumerate(page["parts"]):
                    chosen, system = f.get(f"venue_{i}", ""), f.get(f"system_{i}") or arena.SYSTEMS.get(p["code"], "")
                    new = chosen == "neu" and can("anlagen", "anlegen")
                    if not new:
                        chosen = int(chosen) if chosen in {str(v) for v, _ in options} else match_venue(p["place"]) or ""
                    asked.append({**p, "bare": arena.bare(p["place"])[:80], "venue": chosen, "system": system if system in SYSTEMS else "", "fixed": p["code"] in arena.SYSTEMS})
                if mine and all(p["venue"] and p["system"] for p in asked):
                    db.run("SELECT pg_advisory_xact_lock(4712)")
                    saved = [save_result(page, p, new_venue(p["bare"] or page["name"][:80]) if p["venue"] == "neu" else p["venue"], p["system"]) for p in asked]
                    added, still = sum(n for _, n in saved), sorted({n for p in asked for n in p["open"]})
                    flash((f"„{page['name']}“ mit {added} {'neuer Runde' if added == 1 else 'neuen Runden'} übernommen." if added else f"Alle deine Runden aus „{page['name']}“ sind schon erfasst.")
                          + (f" Noch nicht vollständig: Runde {', '.join(map(str, still))}." if still else ""), "ok")
                    return redirect(url_for(".tournament", tid=saved[0][0]) if len(saved) == 1 else url_for(".tournaments"))
                if f.get("confirm"):
                    flash("Bitte beantworte noch die offenen Fragen.", "error")
        except Invalid as e:
            page = None
            flash(str(e), "error")
    return render_template("ergebnisse/link.html", f=f, page=page, people=people, suggested=suggested, mine=mine, asked=asked, venues=venues(), SYSTEMS=SYSTEMS)


# --- Statistik ------------------------------------------------------------------------------

def figures(rounds):
    holes, aces = sum(len(r["strokes"]) for r in rounds), sum(r["aces"] for r in rounds)
    return {"rounds": len(rounds), "average": sum(r["total"] for r in rounds) / holes, "aces": aces, "rate": round(100 * aces / holes), "best": min(r["total"] for r in rounds)}


def grouped(rounds, *keys):
    """[(erste Runde, Kennzahlen)] je Gruppe."""
    key = lambda r: tuple(r[k] for k in keys)
    groups = [list(rs) for _, rs in groupby(sorted(rounds, key=key), key)]
    return [(rs[0], figures(rs)) for rs in groups]


@bp.get("/statistik")
@requires("ergebnisse")
def stats():
    # shortcut: rechnet über alle geladenen Runden; ab einigen zehntausend Runden besser in SQL zusammenfassen
    a, found = filtered()
    found = [{**r, "month": r["played_on"].replace(day=1)} for r in found]
    records = []
    where = ("venue_id", "system", "lanes")
    for first, numbers in grouped(found, *where, "kind"):
        best = [r for r in reversed(found) if all(r[k] == first[k] for k in (*where, "kind")) and r["total"] == numbers["best"]]
        records.append({**best[0], "holders": list(dict.fromkeys(r["player"] for r in best))})         # die älteste Rekordrunde zuerst
    lanes = []
    if a["venue"] and a["system"]:
        for i in range(max((r["lanes"] for r in found), default=0)):
            strokes = [r["strokes"][i] for r in found if r["lanes"] > i]
            lanes.append({"nr": i + 1, "average": sum(strokes) / len(strokes), "aces": strokes.count(1), "rate": round(100 * strokes.count(1) / len(strokes)), "worst": max(strokes)})
    return render_template("ergebnisse/stats.html", a=a, found=found, lanes=lanes, records=sorted(records, key=lambda r: (r["title"].lower(), r["kind"])), MONTHS=MONTHS,
                           totals=[(n, figures(rs)) for n, rs in (("Alle Runden", found), *((n, [r for r in found if r["kind"] == k]) for k, n in KINDS.items())) if rs],
                           by_player=sorted(grouped(found, "player_id"), key=lambda x: x[1]["average"]), by_place=sorted(grouped(found, *where), key=lambda x: -x[1]["rounds"]),
                           by_month=grouped(found, "month")[::-1], **filter_options())
