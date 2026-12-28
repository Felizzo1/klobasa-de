# Klobása-Planer DE – Grundsätze und offene Punkte

Überblick über Skripte und Ablauf: `README.md`. Diese Datei hält fest, nach welchen Grundsätzen Daten aufbereitet und
dargestellt werden und was noch offen ist.

## Grundsätze

### Verortung und Europlan-Zuordnung (`scripts/venues.py`)

- **Lieber ehrlich ungefähr als genau falsch.** Ein als „ungefähr“ markierter Straßen- oder PLZ-Punkt ist besser als ein
  präziser Pin auf dem falschen Platz.
- **Einen Europlan-Treffer nur verwerfen, wenn es eine bessere Alternative gibt.** Straßenpunkte langer Straßen sind
  ungenau (Beispiel: Delbrück, Boker Str.).
- **Einzelfälle von Hand korrigieren**, in `zuordnung_manuell.json` (liegt außerhalb des Repos), keine Sonderregeln für
  einzelne Orte.

### Spieldaten

- **Die zuletzt abgerufene Zeit- oder Ortsangabe gewinnt** (Verlegungen).
- **Ligennamen:** Ein führendes Kürzel nur durch die eindeutige Spielklasse aus dem Menü ersetzen. Regionalkürzel
  (KL, DOB …) bleiben. Bei KOL gewinnt der Name.

### Testspiele

- Eigene Tabellen (`testspiel_listen`, `testspiele`) und eigene Pakete (`<AGS>-test`), damit Ligadaten, Ligaebenen und
  Europlan-Zuordnung unberührt bleiben. Die Seite lädt sie nur bei eingeschaltetem Knopf (Standard: aus).
- Zwei Quellen: Testspiel-Listen je Kreis/Bezirk/Land für die nächsten 30 Tage über die Druckansicht (der normale
  Spielplan zeigt dort nur 30 Spiele) und die ohnehin geholten Vereinsspielpläne für später.
- Hallenspiele und Turniere werden erst in `preprocess.py` aussortiert, Turniernamen nur ohne Team-ID („HT 16“ ist ein Verein).
- Bayern: fussball.de nennt für viele Testspiele keinen Ort.

### Design-Entscheidungen, die bleiben

- Die gemeinsame Seite (Deutschland und Tschechien) heißt Klobása-Planer.
- Logo 5E.
- Kein Schwarz-Rot-Gold als Farbschema.
- Option zum Ausblenden von Spielen, die vor mehr als 60 Minuten begonnen haben (nicht umgekehrt).
- Kleinfeld und 7er ausgeblendet.
- Liga-Positivliste (`scripts/ligatyp.py`, Ausnahmen in `data/ligatyp_freigabe.json`).

## Offene Punkte

1. **DB-Kopien `klobasa.sqlite.vor-*` löschen** (etwa 700 MB, außerhalb des Repos), nur nach Rückfrage. Behalten wird
   `klobasa.sqlite.vor-variante-b`; Voraussetzung: die Tagesläufe vom 18. bis 20.12.2026 laufen ohne Auffälligkeiten.
2. **Weiterleitung `/fotbal/` auf die gemeinsame Seite** nur nach ausdrücklichem OK.
3. **Bauplan Phase 6:** Pokale, Umkreis-Auswertung.
4. **Ligaebenen-Entwurf** (`ligaebenen_entwurf.json`, außerhalb des Repos): 855 ungeprüfte Einträge.
5. **33 nicht behobene Mehrfach-Koordinatenpunkte** (gezählt am 17.12.2026, vor Variante B), vor allem
   Spielgemeinschaften mit Plätzen 1,0–1,4 km von der Straße. Nur angehen, wenn sie auf der Karte auffallen.
6. **Hennstedt Platz 2** steht ohne angesetztes Spiel auf dem PLZ-Mittelpunkt. Nachsehen, sobald dort wieder Spiele
   angesetzt sind.
