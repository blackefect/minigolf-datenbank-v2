# Minigolf-Cockpit

Web-App für den Minigolfverein. Dies ist die Grundlage: Konten, Rechte, Einstellungen und ein einheitliches Design. Fachliche Funktionen kommen als Module dazu; bisher die Anlagen, ihre Pistenpläne, das Ergebnismanagement und die Ballverwaltung.

## Starten

Nötig ist nur Docker mit Compose.

    ./init-env.sh                    # legt .env mit zufälligen Geheimnissen an
    docker compose up -d --build
    grep SETUP_CODE .env             # Code für die Einrichtung

Dann `http://<server>:8080` öffnen und das Administratorkonto anlegen. Aktualisieren: neuen Stand holen und `docker compose up -d --build`; Änderungen an der Datenbank laufen beim Start.

`.env` gut aufheben: Ohne `SECRET_KEY` muss das SMTP-Passwort neu eingegeben werden. Hinter einem HTTPS-Proxy `TRUST_PROXY=1` setzen (nur dann, sonst ließe sich die Absenderadresse fälschen).

## Konten

| Art | Entsteht durch | Passwort |
|---|---|---|
| Lokal | Administration → Konto anlegen | Startpasswort, beim ersten Anmelden zu ändern |
| Eingeladen | Administration → Per E-Mail einladen | setzt die Person über den Link |
| Registriert | Seite „Registrieren“, wenn erlaubt | setzt die Person über den Link; danach auf Wunsch Freischaltung |

Einladung, Registrierung und „Passwort vergessen“ brauchen den E-Mail-Versand: Administration → E-Mail. Dort steht auch das Protokoll der letzten Test-E-Mail (Gespräch mit dem Mailserver, ohne Zugangsdaten).

Unter „Mein Konto“ wählt jeder sein **Design**: Helligkeit (wie das Gerät, hell, dunkel) und Hauptfarbe. Es gilt nur für das eigene Konto, auf allen Geräten (`users.design_mode`, `users.design_color`). Eine weitere Farbe braucht einen Eintrag in `COLORS` (`app/accounts.py`) und ihre Werte in `static/app.css`.

## Rechte

- **Rolle**: Bündel aus Ansehen, Anlegen, Bearbeiten, Löschen.
- **Gruppe**: hat Mitglieder und bekommt je **Modul** eine Rolle. Rechte aus mehreren Gruppen gelten zusammen.
- **Administrator**: darf alles, auch Einstellungen, Gruppen und Rollen.

Wer in der Benutzerverwaltung bearbeiten darf, kann fremde Passwörter neu setzen, außer die von Administratoren. Diese Rolle also nur an Vertraute geben.

## Anlagen

Jede Minigolfanlage steht einmal in der App: Name, Ort, Bundesland, Adresse, Website, Notizen. Die Liste lässt sich nach Bundesland filtern. Andere Module verknüpfen ihre Daten damit, zuerst die Pistenpläne. Auf der Seite der Anlage stehen ihre Pläne, und solange es welche gibt, lässt sie sich nicht löschen. In den Tabellen heißt die Anlage `venues`, der Pistenplan `courses`.

## Pistenpläne

Ein Pistenplan gehört zu genau einer Anlage; eine Anlage kann mehrere haben, zum Beispiel für Beton und Filz. Er hat 1 bis 36 Bahnen, und jede Bahn hat genau einen Plan, den alle gemeinsam nutzen. Auf der Grafik der Bahn liegen beliebig viele **Läufe** (Linie, Farbe, Beschreibung, Bälle und ihre Temperatur, Richtung, Ablegen, eigene Angaben), dazu Hinweise.

- **Grafik**: Bei Beton bekommt jede Bahn von 1 bis 18 gleich ihre Normbahn. Wo die Norm es erlaubt, lässt sie sich spiegeln. Bei Miniaturgolf (alle 30 Normbahnen), Filz (alle 32), Klein- und Großcobigolf (je 18) wählt man die Grafiken nach dem Anlegen auf einer Seite für alle Bahnen aus, weil die Reihenfolge frei ist. Ein eigenes Foto geht immer.
- **Fassungen**: Jedes Speichern bleibt erhalten (die letzten 50 je Bahn) und lässt sich zurückholen.
- **Lageplan**: eigenes Bild, auf dem die Bahnnummern liegen.
- **Duplizieren**: legt eine eigenständige Kopie mit allen Bahnen, Läufen, Fotos und dem Lageplan an. Ihre Fassungen beginnen neu.
- **PDF**: der ganze Plan zum Drucken, erzeugt auf dem Server. Als Anhang trägt es den Plan samt Fotos in sich, damit es sich wieder importieren lässt; wer das PDF weitergibt, gibt also auch den bearbeitbaren Plan weiter, aber keine Konten und keine Fassungen.
- **CSV oder Text importieren** (`schreiben.py`): legt einen neuen Plan an, aus einer Datei oder eingefügt. Steht in der ersten Zeile eine Spalte „Bahn“, ist es eine Tabelle mit einer Zeile je Lauf (Vorlage in der App; eine leere Bahnnummer heißt: noch ein Lauf derselben Bahn). Sonst ist es Text: „Bahn 1“ (oder nur „1.“) beginnt eine Bahn, „Lauf“ einen weiteren Lauf, „Ball: …“ füllt ein Feld. Unbekannte Spalten und Wörter werden eigene Angaben, freier Text die Beschreibung, Text vor der ersten Bahn die Notizen zum Plan. Die Linien der Läufe beginnen wie neue im Editor.
- **PDF importieren** (`lesen.py`): legt aus einem PDF einen neuen Plan an. Ein Cockpit-PDF wird sofort zum vollständigen Plan, sein Anhang wird dabei geprüft wie eine Eingabe im Browser. In jedem anderen PDF (höchstens 50 MB, 60 Seiten) markiert man die Bahnen, als ganze Seite oder als Ausschnitt; quer liegende Seiten lassen sich vorher drehen; jede Markierung wird zum Foto ihrer Bahn. Linien und Texte darin erkennt die App nicht. Bis dahin liegt die Datei in `plan_imports` (`019_pdf_import.sql`), je Konto eine, und nach einem Tag räumt der nächste Import sie weg.

Aufbau: `plan.py` prüft und rechnet, `pdf.py` zeichnet das PDF, `lesen.py` liest eines ein (pypdfium2), `static/plan-*.js` die Bedienung im Browser. Beton-, Miniaturgolf-, Filz- und Großcobigolfbahnen zeichnet `python3 tools/bahnen.py` nach den Normungsbestimmungen S 11, S 12, S 13 und S 15 des DMV; Maße, Abschlag und Loch stehen in `bahnen.json`. Editor und Kleincobigolf-Grafiken (Schlüssel `cobigolf`) stammen aus [cobigolf-pistenplan](https://github.com/blackefect/cobigolf-pistenplan). Die Kurven rechnen Python und JavaScript getrennt; ein Browsertest vergleicht beide. Fotos werden verkleinert, von Metadaten befreit und in der Datenbank gespeichert. Die Schrift Nunito steht unter der SIL Open Font License (`app/pistenplaene/fonts/`).

## Ergebnismanagement

Runden Bahn für Bahn (1 bis 7 Schläge), dazu Turniere mit Rangliste und eine Statistik mit Rekorden. Im Spielzettel springt die Eingabe von selbst weiter, und eine ganze Runde lässt sich als Zahlenfolge einfügen. Am Handy ersetzt ein eigenes Tastenfeld die Bildschirmtastatur. Eine Turnierrunde braucht immer ihr Turnier: Bei „Art“ stehen die Turniere dieser Anlage und „Neues Turnier“; die Runde wird dort die nächste freie. Eine Runde gehört zu einer Anlage und ihrer Art (Beton, Miniaturgolf …) mit 1 bis 36 Bahnen; ein Pistenplan ist dafür nicht nötig. Rekorde und Ränge vergleichen nur Runden mit gleicher Anlage, Art und Bahnzahl. Spieler sind die freigeschalteten Konten. Wer das Modul ansehen darf, sieht alle Ergebnisse; wer anlegen darf, trägt seine eigenen Runden ein. Nur in einem Tenant lassen sich Runden auch für andere Mitglieder erfassen, bis zu acht Spieler auf einem Spielzettel (`player=…` in der Adresse); im Turnier bekommt jeder seine nächste freie Runde, und wer eine Runde eingetragen bekommt, erfährt es in der Inbox. Ein Turnier legt man nur mit sich selbst an, alle anderen kommen mit ihrer ersten Runde dazu. Runden anderer ändert niemand, löschen kann sie ein Administrator; in einem Tenant dürfen Mitglieder beides. Anlagen und Konten mit Ergebnissen lassen sich nicht löschen, Konten aber sperren. Tabellen: `rounds`, `tournaments`, `tournament_players`.

**Ergebnis per Link** übernimmt Turnier und eigene Runden von den Seiten der Turniersoftware Bangolf Arena (`ba.minigolfsport.de`, `minigolf-live.com`; `app/arena.py`). Stimmt der Name des Kontos mit dem auf der Seite überein und ist die Anlage bekannt, wird sofort gespeichert, sonst fragt eine Seite nach. Derselbe Link noch einmal ergänzt neue Runden. Kombi-Turniere werden je Art ein Turnier; alle Runden tragen das Datum des ersten Turniertags, weil die Seite keines je Runde nennt. Der Server braucht dafür Zugang zum Internet.

Vorbild ist [minigolf-datenbank](https://github.com/blackefect/minigolf-datenbank).

## Ballverwaltung

Alle Bälle im Besitz, ein gemeinsamer Bestand für alle mit Zugriff. Der Einstieg geht wie in einem Katalog über Hersteller und Serie zu den Bällen, die Suche filtert nach Eigenschaften. Pflicht sind Hersteller und Ballname. Beim Bearbeiten einer Bahn lassen sich Bälle in einen Lauf einfügen; dort stehen sie als Text und ändern sich später nicht mit. Die Auswahl der Lackierungen ergänzt man in der App unter Ballverwaltung → Lackierungen. Tabellen: `balls` und `ball_finishes`.

**CSV-Import**: Die erste Zeile enthält die Überschriften (Vorlage in der App), Trennzeichen sind Semikolon, Komma oder Tabulator. Ist eine Zeile fehlerhaft, wird nichts übernommen und die App nennt die Zeilen. Genau gleiche Bälle, die es schon gibt, werden übersprungen; neue Lackierungen legt an, wer Bälle bearbeiten darf.

## Betriebsmodus

Administratoren wählen unter Administration → Betriebsmodus zwischen zwei Modi (Einstellung `mode`, Code in `app/modus.py`):

- **Personal Mode** (Standard): ein gemeinsamer Bestand, Zugriff regeln Gruppen und Rollen.
- **Shared Mode**: Jeder sieht und ändert nur seine eigenen Einträge, auch Administratoren. Gruppen und Rollen gelten zusätzlich.

Die Trennung setzt PostgreSQL mit Row Level Security durch (`015_betriebsmodus.sql`). Anfragen laufen als Rolle `cockpit_app`; `db.scope()` nennt der Datenbank den angemeldeten Nutzer und den Modus, ohne beides ist nichts sichtbar. Jede Tabelle mit Besitzer hat `owner_id` und `private`, beides füllt die Datenbank selbst.

- **Zum Shared Mode**: Einträge ohne Besitzer (vor der Migration angelegt oder von gelöschten Konten) ordnet der Administrator vorher zu. Anlagen und Turniere anderer bleiben lesbar, solange eigene Einträge daran hängen; dann ändert sie niemand.
- **Zurück**: Was im Shared Mode entstanden ist oder geändert wurde, trägt `private` und bleibt beim Besitzer, bis er es unter „Mein Konto“ freigibt.
- **Freigaben**: Unter „Mein Konto“ gibt jeder seine Einträge je Modul für einzelne Konten zum Lesen frei (Tabelle `shares`, `016_freigaben.sql`). Einzelne Pistenpläne und Runden teilt man auf deren Seite (`item_shares`, `017_einzelfreigaben.sql`). Ändern, Fassungen und neue eigene Einträge daran gibt es dabei nicht; das andere Konto braucht im Modul selbst das Recht „ansehen“. Listen zeigen Geteiltes nur im Reiter „Mit dir Geteilt“ (`?geteilt=1`, `on_side()` und `_sides.html`).
- Lackierungen ohne Besitzer sind die gemeinsame Auswahl für alle.

## Tenants

Ein Tenant ist ein eigener Arbeitsbereich neben dem bisherigen Bestand, zum Beispiel für eine Mannschaft. Jeder kann beliebig viele anlegen und in beliebig vielen Mitglied sein, unabhängig vom Betriebsmodus. Code in `app/tenants.py`, Tabellen `tenants`, `tenant_members`, `tenant_invites` (`018_tenants.sql`).

- **Rechte**: Im Tenant nutzt jedes Mitglied alle Module und sieht, ändert und löscht alles; Gruppen und Rollen der App zählen dort nicht. Ergebnisse trägt auch hier jeder nur für sich ein. Tenant-Admins bearbeiten Angaben, Mitglieder und Admins und können den Tenant löschen. Administratoren der App haben ohne Mitgliedschaft keinen Zugriff. Solange jemand Mitglied ist, gibt es einen Admin; wird das Konto des letzten gelöscht, rückt das älteste Mitglied nach (Trigger in der Datenbank).
- **Arbeitsbereich**: steht in der Adresse, `/tenant/5/baelle/` statt `/baelle/`. Jeder Browser-Tab behält so seinen Bereich, und `url_for()` setzt den Vorsatz von selbst. Ganze Adressen deshalb nie von Hand schreiben, außer für den Wechsel (`tenants.home()`). Die Startseite merkt sich den gewählten Bereich im Konto (`users.workspace`).
- **Trennung**: Jede Tabelle mit Besitzer hat `tenant_id` (leer: bisheriger Bestand), und eine einschränkende Regel der Datenbank zeigt nur Zeilen des Bereichs der Anfrage. Bahnen, Fassungen und Teilnehmer folgen ihrem Plan oder Turnier. Im Tenant gilt intern der Personal Mode, deshalb brauchen die Module keinen eigenen Code dafür.
- **Einladungen** gehen an bestehende Konten, gelten 14 Tage und erscheinen in der App, bei eingerichtetem Versand auch per E-Mail. Der Link ist signiert und gilt nur für das eingeladene Konto.
- **Kopieren**: „In Tenant kopieren“ auf der Seite von Anlage, Pistenplan, Ball, Turnier und Runde (`app/kopieren.py`). Die Kopie ist unabhängig, auch ihre Bilder. Anlage, Lackierung und Turnier finden sich dort am Namen wieder oder kommen mit, ohne ihre Notizen. Runden nur die eigenen, und nur was man selbst ändern dürfte.
- **Bereinigung**: Hat ein Tenant höchstens ein Mitglied, fragt die App nach 30 Tagen, ob er noch gebraucht wird, und löscht ihn 30 Tage später ohne Antwort. „Behalten“ und jeder Wechsel auf höchstens ein Mitglied beginnen die Frist neu, ein zweites Mitglied hebt sie auf. Ohne Mitglieder wird der Ersteller gefragt; behält er, ist er wieder dabei. Wird der Ersteller entfernt, geht diese Aufgabe an den Admin über, der ihn entfernt hat. Ein Hintergrundprozess prüft stündlich (`tenants.sweep()`, gestartet von `serve()`).

- **Tenant-Verwaltung**: Seite des Tenants, für Admins in der Seitenleiste: Mitglieder, Einladungen, Angaben, Löschen und die **Module**. Ausgeschaltete stehen in `tenants.modules_off`; `can()` verneint sie dort für alle, die Daten bleiben.

## Auf dem Handy als App

`/app.webmanifest` (Name aus den Einstellungen) und die Zeichen `static/app-*.png` (aus `logo.svg`) machen das Cockpit auf dem Startbildschirm zur App ohne Browserleiste; die Anleitung steht unter „Mein Konto“. Android installiert nur über HTTPS, über HTTP legt Chrome bloß ein Lesezeichen an. Es gibt keinen Service Worker, ohne Verbindung geht also nichts.

## Termine

Trainingstage und Turniere planen und fragen, wer dabei ist. Das Modul gibt es nur in Tenants (`tenant_only` in `access.py`), denn gefragt sind deren jetzige Mitglieder. Jedes Mitglied kann Termine anlegen, ändern, absagen und löschen und für sich selbst zusagen, „vielleicht“ sagen oder absagen, mit Bemerkung. Nach „Antwort bis“ und nach dem letzten Tag nimmt ein Termin keine Antworten mehr an. Ändern sich Tag oder Beginn, beginnen die Antworten neu. Ein geplantes Turnier ist noch kein Turnier im Ergebnismanagement. Code in `app/termine.py`, Tabellen `events` und `event_replies` (`020_inbox_termine.sql`); sichtbar sind sie nach Mitgliedschaft statt nach Arbeitsbereich, damit die Inbox alle meine Tenants zeigt.

## Inbox

Je Konto eine, über alle Arbeitsbereiche, mit drei Reitern (`app/inbox.py`):

- **Änderungen** (Tabelle `notices`): was andere in meinen Tenants an Anlagen, Pistenplänen, Turnieren, Terminen, Modulen und Mitgliedern ändern, was jemand an meinen Runden ändert und was mir jemand freigibt; dazu die Frage, ob ein Tenant noch gebraucht wird. Mehrere Änderungen an einem Eintrag bleiben eine Nachricht, bis sie gelesen ist. Ansehen heißt gelesen, nach 90 Tagen verschwinden Nachrichten.
- **Einladungen** in Tenants.
- **Termine**: alle kommenden aus meinen Tenants, offene Abfragen zuerst, mit Zusage und Absage an Ort und Stelle.

Wartet ein selbst registriertes Konto auf die Freischaltung, steht das bei allen in der Inbox, die Konten freischalten dürfen. Ist es entschieden, verschwindet die Nachricht.

**Per E-Mail**: Unter „Mein Konto“ wählt jeder, welche Arten von Nachrichten zusätzlich per E-Mail kommen (`TOPICS` in `app/inbox.py`, `users.mail_topics`, `022_benachrichtigungen.sql`). Anfangs sind es nur Einladungen und neue Konten. Nötig sind ein eingerichteter Versand und eine E-Mail-Adresse am Konto. E-Mails gehen erst raus, wenn die Anfrage gespeichert ist, und dieselbe Meldung zum selben Eintrag erst nach einer Stunde Ruhe wieder. Immer per E-Mail kommen Links zum Passwort, die eigene Freischaltung und die Frage, ob ein Tenant noch gebraucht wird.

Module melden Änderungen mit `inbox.news(art, …)` an die anderen Mitglieder des Tenants, `inbox.tell(konten, art, …)` schreibt an bestimmte Konten.

## Neues Modul

1. In `app/access.py` in `MODULES` eintragen, mit einem Zeichen aus `app/templates/icons.html`.
2. Datei nach dem Muster von `app/pistenplaene/__init__.py` anlegen, jede Seite mit `@requires("modul", "aktion")` schützen und in `app/__init__.py` registrieren.
3. Tabellen in eine neue Datei `app/migrations/NNN_name.sql`. Vorhandene Dateien nie ändern. Gehören die Zeilen einem Nutzer: dort `CALL make_owned('tabelle')` und `CALL make_shareable('tabelle', 'modul')` und die Tabelle in `OWNED` (`app/modus.py`) eintragen, hinter denen, auf die sie verweist. Damit ist sie auch nach Tenants getrennt und wird mit ihnen gelöscht. Soll sich ein Eintrag in Tenants kopieren lassen, kommt er in `KINDS` (`app/kopieren.py`). Vor dem Ändern `editable()` prüfen; Abfragen bleiben ohne Benutzerfilter. Abhängige Tabellen bekommen eine Policy wie `lanes`.
4. Seiten aus den Bausteinen bauen: `docs/DESIGN.md`.

## Tests

    docker compose -f compose.test.yaml up --build --abort-on-container-exit --exit-code-from test
    docker compose -f compose.test.yaml down -v

`tests/browser.py` prüft im echten Browser gegen eine frische, noch nicht eingerichtete Umgebung, für `chromium` und `webkit` je einmal. Bildschirmfotos aller Seiten landen in `out/`; am Ende steht `chromium OK`.

    . ./.env; ENG=chromium; export APP_PORT=127.0.0.1:18091; mkdir -p out; chmod 777 out
    docker compose -p cockpit-e2e-$ENG up -d --build --wait
    docker run --rm -u 0 -v $PWD/out:/o cockpit-e2e-$ENG-app python -c "from PIL import Image; Image.new('RGB', (1500, 2000), 'green').save('/o/photo.jpg')"
    docker run --rm --network host -v $PWD/tests/browser.py:/e2e.py:ro -v $PWD/out/photo.jpg:/photo.jpg:ro -v $PWD/out:/out \
      -e URL=http://127.0.0.1:18091 -e CODE=$SETUP_CODE -e ENG=$ENG mcr.microsoft.com/playwright/python:v1.55.0-noble \
      sh -c 'pip install -q playwright==1.55.0; python /e2e.py'
    docker compose -p cockpit-e2e-$ENG down -v --rmi local

Für beide Browser gleichzeitig je einen eigenen Port nehmen.
