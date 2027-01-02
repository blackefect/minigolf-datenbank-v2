# Design

Alle Bausteine zeigt die App unter Administration → Design.

- **Werte** (Farben, Abstände, Größen) stehen nur am Anfang von `app/static/app.css`. Farben immer als Paar für hell und dunkel. Jedes Konto wählt Helligkeit und Hauptfarbe selbst (`data-mode`, `data-color` am `<html>`); Seiten nehmen deshalb immer `--primary` und nie einen festen Grünton.
- **Bausteine** stehen in `app/templates/ui.html`: `head`, `crumbs`, `field`, `select`, `choice`, `dot`, `check`, `score`, `keypad`, `scorecard`, `icon`, `button`, `link`, `badge`, `status`, `confirm`. `score` mit `player` steht in der Tabelle `.sheet.team` (Spielzettel für mehrere, Spalte je Spieler). Seiten schreiben keine eigenen Felder oder Knöpfe und kein `style=`.
- **Fehlt ein Baustein**, kommt er in `ui.html`, `app.css` und auf die Design-Seite.
- **Schrift** Geist und **Zeichen** von Lucide liegen im Projekt (`static/fonts/`, `templates/icons.html`). Zeichen nur in der Navigation, bei Meldungen und an Knöpfen ohne Platz für Text.
- **Abstände** im 8-Punkt-Raster mit halben Schritten (`--s1` bis `--s7`).
- **Abschnitte stehen frei auf der Seite.** Eine weiße Fläche bekommen nur Listen, Tabellen und einzelne Gegenstände (`card flush`).
- **Tabelle** (`data`), wenn Zahlen verglichen werden, sonst **Liste** (`list`). Breite Tabellen mit `fold` werden am Handy zu Zeilen, damit nichts abgeschnitten wird.
- **Sand** ist der Akzent für Asse und Hinweise, nie Textfarbe.
- **Marken** nur für Zustände, auf die man achten soll; alles andere ist ruhiger Nebentext.
- **Je Bereich eine Hauptaktion** in der Hauptfarbe (Standard Waldgrün). Löschen immer mit `confirm`.
- **Knöpfe sagen, was passiert** („Gruppe speichern“), Meldungen sagen, wie es weitergeht.
- **Kein JavaScript**, solange es ohne geht. Ausnahmen bisher: der Wartezustand abgeschickter Knöpfe (`ui.js`), schnelle Eingabe, Einfügen, Summe, Entwurf und Tastenfeld am Handy im Spielzettel (`ergebnisse.js`) sowie Zeichnen, Lageplan, Markieren beim PDF-Import, rollender Ball und Vorschau der Bahngrafiken in den Pistenplänen (`plan-*.js`). So funktionieren Zurück, Neuladen und Lesezeichen von selbst.
