# Hinweise für Agenten

Minigolf-Cockpit ist eine Web-App für einen Minigolfverein: Flask, Jinja, psycopg 3, PostgreSQL 17, Docker. Echte Nutzer arbeiten damit. Der Vorgänger wurde verworfen, weil er zu komplex geworden war; **einfach halten** ist deshalb die oberste Regel: Baue genau das Verlangte mit dem, was schon da ist, und nenne weitere Ideen nur im Bericht.

## Zuerst lesen

- `README.md`: was jedes Modul tut, welche Tabellen es hat, wie Rechte wirken. Vor jeder Änderung den Abschnitt des Moduls lesen.
- `docs/DESIGN.md`: vor jeder Änderung an einer Seite.
- README, „Neues Modul“: vor einem neuen Modul. Kleines Muster zum Abschauen: `app/anlagen.py` mit `app/templates/anlagen/`.

## Sprache

Oberfläche, Kommentare, Doku und Antworten an den Betreiber sind deutsch, in der App per Du. Bezeichner im Code sind englisch, Modulschlüssel und Aktionen deutsch (`pistenplaene`, `bearbeiten`). Commits: englisch, Conventional Commits (`feat: …`, `fix: …`).

Die Tabellen heißen anders als die Oberfläche: Anlage = `venues`, Pistenplan = `courses`, Bahn = `lanes`, Runde = `rounds`, Ball = `balls`, Spieler = `users`.

## Fallstricke

- **Transaktion je Anfrage:** `app/db.py` speichert am Ende der Anfrage, bei Status ab 400 wird alles zurückgerollt. Kein eigenes `commit`.
- **Eingabefehler:** im View `Invalid` (aus `app/accounts.py`) werfen und fangen, mit `flash(str(e), "error")` melden und das Formular mit den Eingaben erneut zeigen.
- **Rechte doppelt:** `@requires` schützt die Seite, `can()` blendet im Template Knöpfe und Links aus, auch Links in andere Module. Dient ein View zum Anlegen und Bearbeiten, prüft er die Aktion zusätzlich selbst mit `can()` und `abort(403)`.
- **Löschen über Module hinweg:** Verweist eine neue Tabelle auf `venues`, `courses` oder `users`, entscheide bewusst über `ON DELETE` und ergänze die Prüfung mit verständlicher Meldung dort, wo gelöscht wird (`app/anlagen.py`, `app/pistenplaene/__init__.py`, `app/admin.py`).
- **Betriebsmodus:** Die Datenbank filtert Zeilen nach Besitzer (README, „Betriebsmodus“). Ein `UPDATE` oder `DELETE` auf fremde Zeilen trifft still null Zeilen; deshalb vorher `editable()` prüfen, denn freigegebene Einträge anderer sind lesbar. Als Ziel neuer Verknüpfungen nur `USABLE_VENUE` und `USABLE_TOURNAMENT` anbieten. `db.unscoped()` umgeht die Regeln und ist nur für Aufräumen und Verwaltung da.
- **Tenants:** Adressen nur mit `url_for()`, sonst fehlt der Vorsatz des Arbeitsbereichs (README, „Tenants“). Eindeutige Indizes auf Tabellen mit Besitzer brauchen `tenant_id`. Innerhalb von `modus.inside()` und `db.unscoped()` schränkt jede Abfrage selbst auf `tenant_id` ein.
- **Inbox:** Ändert ein Modul gemeinsame Einträge, meldet es das mit `inbox.news()` und einer Art aus `inbox.TOPICS` (danach richten sich die E-Mails); mit `key`, wenn mehrere Änderungen eine Nachricht bleiben sollen.
- **Migrationen** laufen beim Start auf echten Daten. Stellt eine Migration vorhandene Zeilen um, probiere sie mit gefüllten Tabellen: Die Tests beginnen immer mit leeren.
- **Content-Security-Policy:** Skripte und Stile nur als Datei unter `app/static/`, Daten für Skripte über `data-`Attribute.
- **Jinja:** Ein Makro in einer `base.html` verdeckt gleichnamige Variablen der Seiten darunter. `zip` und `int()` gibt es im Template nicht; so etwas in Python vorbereiten.
- **Container** ist schreibgeschützt; Dateien von Nutzern liegen in der Datenbank.
- **Zeit:** „Heute“ ist `datetime.now(BERLIN).date()`, der Container läuft in UTC.
- **Bahngrafiken** unter `app/static/bahnen/` und `app/pistenplaene/bahnen.json` erzeugt `tools/bahnen.py`; ändere das Werkzeug und erzeuge sie neu.

## Arbeitsablauf

1. Eigener Branch von `main`.
2. Ändern, dazu Servertest in `tests/test_<modul>.py`. Neue Seiten zusätzlich in `test_all_pages` (`tests/test_app.py`) und in `pages` (`tests/browser.py`) eintragen.
3. README-Abschnitt anpassen, wenn sich Verhalten, Tabellen oder Bedienung ändern.
4. Servertests und Browsertest in Chromium und WebKit laufen lassen: README, „Tests“. Fertig ist die Arbeit, wenn alle bestehen und du die Bildschirmfotos der geänderten Seiten angesehen hast, hell, dunkel und am Handy.
5. Committen und kurz berichten: was sich für Nutzer ändert, Testergebnis, was ungeprüft ist.
6. `main`, GitHub und den Live-Server erst nach ausdrücklicher Zustimmung des Betreibers ändern, jedes Mal neu.

## Einspielen

Adresse und Zugang nennt der Betreiber. Das Repository ist öffentlich: Adressen, Zugänge, Passwörter und Daten von Nutzern gehören weder in Dateien noch in Commits.

1. Datenbank sichern und mit `pg_restore -l` prüfen, dass die Sicherung lesbar ist: `docker compose exec -T db pg_dump -Fc -U cockpit cockpit > vor-<thema>.dump`
2. Laufendes Image als Rückweg markieren: `docker tag cockpit-app:latest cockpit-app:vor-<thema>`
3. Stand von `main` auf den Server bringen (`git archive main`, dort entpacken). Im Repository gelöschte Dateien dort von Hand löschen; `.env` bleibt.
4. `docker compose up -d --build --wait`
5. Prüfen: `/healthz` antwortet mit 200, Protokoll ohne Fehler, Zeilenzahlen der Tabellen wie vorher.

Eine Sicherung auf einem neuen Datenbankserver zurückspielen: `pg_restore` meldet dann, dass die Rolle `cockpit_app` fehlt. Das ist harmlos, die App legt sie beim Start samt Rechten an.

Tests auf demselben Server immer unter eigenem Projektnamen (`docker compose -p …`), sonst überschreiben sie Image oder Datenbank der laufenden App.
