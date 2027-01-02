"""Betriebsmodus der ganzen App und Freigaben zwischen Konten. Wer was sieht, setzt die Datenbank durch (migrations/015_betriebsmodus.sql, 016_freigaben.sql, 017_einzelfreigaben.sql, db.py)."""
from contextlib import contextmanager

from flask import abort, g, request, url_for

from app import db, inbox, settings
from app.access import MODULES, can
from app.accounts import Invalid

MODES = {"personal": "Personal Mode", "shared": "Shared Mode"}
# Tabellen mit Besitzer (make_owned) und wie ihre Einträge heißen. Ein neues Modul trägt seine hier ein, und zwar hinter denen, auf die es verweist
OWNED = {"venues": "Anlagen", "courses": "Pistenpläne", "tournaments": "Turniere", "rounds": "Runden", "ball_finishes": "Lackierungen", "balls": "Bälle"}


OWN = "app_sees(owner_id, private) IS TRUE"           # wie editable(), in SQL
# Woran eigene Einträge hängen dürfen. Nur Freigegebenes ist lesbar, aber nicht wählbar: sonst könnte der Besitzer es nicht mehr ändern
USABLE_VENUE = "(app_sees(owner_id, private) OR uses_venue(id))"
USABLE_TOURNAMENT = "(app_sees(owner_id, private) OR uses_tournament(id))"


def shared():
    """Gilt hier der Shared Mode? In einem Tenant nie, dort gehört alles allen Mitgliedern."""
    return not g.get("tenant") and settings.get("mode") == "shared"


def enter():
    """Der Datenbank Nutzer, Modus und Arbeitsbereich dieser Anfrage nennen; nach einem Rollback noch einmal. Die Mitgliedschaft hat tenants.enter() geprüft."""
    user, tenant = g.get("user"), g.get("tenant")
    db.scope(user and user["id"], "shared" if shared() else "personal", tenant and tenant["id"])


@contextmanager
def inside(tid):
    """In einen anderen Arbeitsbereich schreiben, ohne Zugriffsregeln: Mitgliedschaft und Quelle vorher prüfen und jede Abfrage selbst auf tenant_id einschränken."""
    with db.conn().transaction(), db.unscoped():                # scheitert etwas, setzt das Zurückrollen auch Rolle und Arbeitsbereich zurück
        db.scope(g.user["id"], "personal", tid)
        yield
        enter()


def editable(row):
    """Einträge anderer sind lesbar, wenn sie freigegeben sind oder eigene daran hängen, aber nicht änderbar."""
    return row["owner_id"] == g.user["id"] or not (shared() or row["private"])


def unassigned():
    """{Tabelle: Zahl} der Einträge ohne Besitzer. Lackierungen ohne Besitzer sind die gemeinsame Auswahl."""
    with db.unscoped():
        found = {t: db.value(f"SELECT count(*) FROM {t} WHERE owner_id IS NULL AND tenant_id IS NULL") for t in OWNED if t != "ball_finishes"}
    return {t: n for t, n in found.items() if n}


def blocks_deletion(uid):
    """Gehören dem Konto Einträge, die ohne es niemand mehr sähe?"""
    with db.unscoped():
        return any(db.value(f"SELECT EXISTS (SELECT 1 FROM {t} WHERE owner_id = %s AND tenant_id IS NULL AND (private OR %s))", (uid, settings.get("mode") == "shared")) for t in OWNED)


def switch(to, owners):
    """Modus wechseln. Vor dem Shared Mode braucht jeder Eintrag einen Besitzer: owners = {Tabelle: Konto}."""
    with db.unscoped():
        if to == "shared":
            db.run(f"LOCK TABLE users, {', '.join(OWNED)} IN SHARE ROW EXCLUSIVE MODE")
            for t in unassigned():
                if not db.value("SELECT EXISTS (SELECT 1 FROM users WHERE id::text = %s)", (owners.get(t) or "",)):
                    raise Invalid(f"Bitte wähle, wem die {OWNED[t]} ohne Zuordnung gehören sollen.")
                db.run(f"UPDATE {t} SET owner_id = %s WHERE owner_id IS NULL AND tenant_id IS NULL", (int(owners[t]),))
        settings.save(mode=to)


def private_entries():
    """{Name: Zahl} meiner Einträge, die im Personal Mode nur ich sehe."""
    found = {name: db.value(f"SELECT count(*) FROM {t} WHERE owner_id = %s AND private", (g.user["id"],)) for t, name in OWNED.items()}
    return {} if shared() else {name: n for name, n in found.items() if n}


def release():
    for t in OWNED:
        db.run(f"UPDATE {t} SET private = false WHERE owner_id = %s AND private", (g.user["id"],))


# --- Freigaben: eigene Einträge eines Moduls für ein anderes Konto zum Lesen ---------------

def shareable():
    return {} if g.tenant else {m.key: m.name for m in MODULES.values() if not m.admin and can(m.key)}


def shares(given=True):
    """[(Konto, Name, Module)]: was ich freigebe oder mir freigegeben ist."""
    mine, other = ("owner_id", "user_id") if given else ("user_id", "owner_id")
    single = "" if given else "UNION SELECT owner_id, user_id, 'einzeln' FROM item_shares"            # eigene einzelne stehen in shared_items()
    found = db.rows(f"""SELECT u.id, u.name, array_agg(s.module) AS modules FROM (SELECT owner_id, user_id, module FROM shares {single}) s JOIN users u ON u.id = s.{other}
                        WHERE s.{mine} = %s GROUP BY u.id ORDER BY lower(u.name), u.id""", (g.user["id"],))
    return [(r["id"], r["name"], [m.name for m in MODULES.values() if m.key in r["modules"]] + ["einzelne Einträge"] * ("einzeln" in r["modules"])) for r in found]


def recipient(ident):
    ident = (ident or "").strip().lower()
    other = db.row("SELECT id, name, email, mail_topics FROM users WHERE (username = %(i)s OR email = %(i)s) AND status = 'active'", {"i": ident})
    if not other:
        raise Invalid("Es gibt kein aktives Konto mit diesem Benutzernamen oder dieser E-Mail-Adresse.")
    if other["id"] == g.user["id"]:
        raise Invalid("Das ist dein eigenes Konto.")
    return other


def share(ident, modules):
    """Freigabe für ein Konto setzen; eine frühere wird ersetzt. Liefert den Namen."""
    other = recipient(ident)
    modules = [m for m in shareable() if m in modules]
    if not modules:
        raise Invalid("Bitte wähle aus, was du freigeben möchtest.")
    unshare(other["id"])
    for m in modules:
        db.run("INSERT INTO shares (owner_id, user_id, module) VALUES (%s, %s, %s)", (g.user["id"], other["id"], m))
    inbox.tell([other["id"]], "teilen", f"{g.user['name']} teilt mit dir: {', '.join(MODULES[m].name for m in modules)}.", url_for(MODULES[modules[0]].endpoint, geteilt=1), f"teilt:{g.user['id']}")
    return other["name"]


def unshare(uid):
    db.run("DELETE FROM shares WHERE owner_id = %s AND user_id = %s", (g.user["id"], uid))


# Einzeln teilbar: Art in der Adresse: (Spalte in item_shares, Tabelle, Modul, Seite, deren Parameter)
ITEMS = {"plan": ("course_id", "courses", "pistenplaene", "pistenplaene.course", "cid"), "runde": ("round_id", "rounds", "ergebnisse", "ergebnisse.round_", "rid")}


def shared_with(kind, row):
    """[(Konto, Name)], die diesen Eintrag einzeln sehen. None, wenn es nichts zu teilen gibt: nicht meiner oder ohnehin für alle sichtbar."""
    if row["owner_id"] != g.user["id"] or not (shared() or row["private"]):
        return None
    return [(r["id"], r["name"]) for r in db.rows(f"SELECT u.id, u.name FROM item_shares s JOIN users u ON u.id = s.user_id WHERE s.{ITEMS[kind][0]} = %s ORDER BY lower(u.name), u.id", (row["id"],))]


def own_item(kind, iid):
    """Spalte und Seite eines eigenen Eintrags; alles andere gibt es hier nicht."""
    column, table, module, page, key = ITEMS.get(kind) or abort(404)
    if g.tenant or not can(module) or not db.value(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE id = %s AND owner_id = %s)", (iid, g.user["id"])):
        abort(404)
    return column, (page, {key: iid})


def share_item(column, iid, ident):
    other = recipient(ident)
    db.run(f"INSERT INTO item_shares (user_id, {column}) VALUES (%s, %s) ON CONFLICT DO NOTHING", (other["id"], iid))
    page, key = next(i[3:] for i in ITEMS.values() if i[0] == column)
    what = "einen Pistenplan" if column == "course_id" else "eine Runde"
    inbox.tell([other["id"]], "teilen", f"{g.user['name']} teilt {what} mit dir.", url_for(page, **{key: iid}), f"teilt:{column}:{iid}")
    return other["name"]


def unshare_item(column, iid, uid):
    db.run(f"DELETE FROM item_shares WHERE owner_id = %s AND user_id = %s AND {column} = %s", (g.user["id"], uid, iid))


def shared_items():
    """Was ich einzeln freigebe, für die Übersicht im Konto."""
    return db.rows("""SELECT u.id AS uid, u.name, coalesce(s.course_id, s.round_id) AS id, CASE WHEN s.round_id IS NULL THEN 'plan' ELSE 'runde' END AS kind,
                             CASE WHEN s.round_id IS NULL THEN concat_ws(' · ', 'Pistenplan ' || v.name, nullif(c.name, '')) ELSE 'Runde vom ' || to_char(r.played_on, 'DD.MM.YYYY') || ' · ' || v.name END AS title
                      FROM item_shares s JOIN users u ON u.id = s.user_id LEFT JOIN courses c ON c.id = s.course_id LEFT JOIN rounds r ON r.id = s.round_id JOIN venues v ON v.id = coalesce(c.venue_id, r.venue_id)
                      WHERE s.owner_id = %s ORDER BY lower(u.name), u.id, kind, title, id""", (g.user["id"],))


def from_other(row):
    """„von Ada“ bei freigegebenen Einträgen anderer, sonst leer."""
    if editable(row):
        return ""
    if "sharers" not in g:
        g.sharers = {uid: name for uid, name, _ in shares(False)}
    return f"von {g.sharers[row['owner_id']]}" if row["owner_id"] in g.sharers else ""


# Listen zeigen Geteiltes getrennt vom eigenen Bestand: im Reiter „Mit dir Geteilt“, in der Adresse ?geteilt=1

def side():
    """Der gewählte Reiter als Teil der Adresse."""
    return {"geteilt": 1} if "geteilt" in request.args else {}


def side_of(row):
    """Der Reiter, in dem dieser Eintrag steht."""
    return {} if editable(row) else {"geteilt": 1}


def on_side(rows):
    return [r for r in rows if side_of(r) == side()]
