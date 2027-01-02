# Changelog

## 1.0.22

- **Derselbe Scan wird erkannt**, auch wenn er als andere Datei gespeichert ist. Die Meldung nennt den vorhandenen Bon, und nach einem Import werden Händler, Datum und Summe angezeigt.
- **Bonsumme bei Scans**: Ist die Summe verlesen, zählen Kartenbeleg und Steuertabelle, wenn sie zu den Artikeln passen. Abweichungen werden jetzt ab 1 Cent gemeldet.
- **Rossmann-Scans**: Striche um Artikelnummer und Name stören nicht mehr. Facelle und Toilettenpapier (`TOPA`) zählen fest zu Drogerie & Hygiene.

## 1.0.21

- **Fix: Alte Oberfläche nach Updates**: Der Browser lädt Skript und Gestaltung nach jedem Update automatisch neu. Strg + F5 ist nicht mehr nötig.

## 1.0.20

- **Anzahl im Preisverlauf**: Einzelpreis, Anzahl und Gesamtpreis stehen jetzt im Preisverlauf und im Bon in derselben Reihenfolge.

## 1.0.19

- **Neue Kategorien**: Haushaltswaren & Geschirr, Pflanzen & Blumen sowie Freizeit, Spielzeug & Schreibwaren.
- **Weniger „Sonstiges“**: Viele abgekürzte Artikelnamen werden erkannt. „Alle neu kategorisieren“ ordnet damit auch vorhandene Artikel aus „Sonstiges“ ein.
- **Treuerabatt zählt zum Artikel**: Die Rabattzeile bekommt Kategorie und Gruppe des Artikels darüber. Ein Glas für 20,95 € mit 19,95 € Treuerabatt zählt also mit 1,00 €.

## 1.0.18

- **Fix: Steuersatz als Menge, Kilopreis als Artikelpreis**: Gingen Artikel und Bonsumme nicht auf, wurden alle Zahlen der KI übernommen. Jetzt gelten die vom Bon gelesenen Mengen und Preise, und die KI ergänzt nur fehlende Artikel.
- **ALDI-Scans**: Lesefehler wie `3,7/9 €` und `2,65 € Z` werden korrigiert.
- **Hinweis bei Abweichungen**: Ergeben die Artikel nicht die Bonsumme, steht das jetzt im Bon und in der Liste.
- **„Mengen & Preise nachrechnen“** (Regeln & Kategorien): Berichtigt vorhandene Bons aus dem gespeicherten Text, ohne KI und ohne Kategorien zu ändern. Geändert wird nur, was genau die Bonsumme ergibt; vorher wird die Datenbank gesichert.
- **REWE**: `LEERG.` zählt als Leergut statt als Rabatt und bekommt seine Menge; die „Summe“ der Rabattübersicht wird nicht mehr als Bonsumme gelesen.

## 1.0.17

- **Doppelte Bons**: Gleicher Händler, gleiches Datum und gleicher Betrag werden mit „⚠ Doppelt?“ markiert. Im Bon kann man den anderen öffnen, löschen oder „Kein Duplikat“ wählen.
- **Preistrend je Artikel**: Verglichen wird nur noch derselbe Artikel beim selben Händler. Der Trend einer Produktgruppe ist der nach Ausgaben gewichtete Schnitt ihrer Artikel, und im Preisverlauf lässt sich der Artikel auswählen.
- **Faire Monatswerte**: Der laufende Monat wird mit denselben Tagen des Vormonats verglichen, und in Durchschnitten zählen laufende Woche und laufender Monat nur anteilig. Neues Sensor-Attribut `vormonat_bis_heute`.
- **Fix: Jahresdurchschnitt halbierte sich zum Jahreswechsel**, sobald 12 Monate Daten zwei Kalenderjahre berühren.
- **Einheitliche Produktgruppen**: Varianten der KI wie „Dessert“ oder „Pudding & Dessert“ werden zusammengeführt. „Alle neu kategorisieren“ berichtigt vorhandene Bons.

## 1.0.16

- **Fix: App während eines Uploads nicht erreichbar**: Das Auslesen von Scans blockierte alle anderen Anfragen. Es läuft jetzt im Hintergrund, und der Hinweis bleibt bis zum Ergebnis stehen.

## 1.0.15

- **Gleicher Artikel, gleiche Kategorie**: Neue Bons übernehmen die bisherige Einordnung desselben Artikelnamens, statt dass die KI jedes Mal neu entscheidet. Manuelle Korrekturen haben dabei Vorrang.
- **Feste Zuordnungen**: Ehrmann Grand Dessert (`GR. DESSERT …`, `GD CHOCOLATE`) → Milchprodukte, Zimtos & Co. → Müsli & Cerealien, Russisch Brot → Kekse.
- **„Alle neu kategorisieren“** berichtigt damit auch bereits eingelesene Bons.

## 1.0.14

- **Einzelpreis als eigene, bearbeitbare Spalte im Bon**: Ein geänderter Einzelpreis passt den Gesamtpreis an; eine geänderte Menge oder ein geänderter Gesamtpreis passt den Einzelpreis an. Bei gewogener Ware steht die Einheit darunter (`pro kg`).

## 1.0.13

- **Klarere Anzeige im Bon**: Die Spalte heißt jetzt „Gesamtpreis“, und bei Mengen ungleich 1 steht darunter der Stückpreis (`2 × 3,35 €`).
- **Fix: Stückpreis nach manueller Korrektur**: Ändert man Menge oder Gesamtpreis, wird der Stückpreis für den Preisverlauf mit angepasst. Früher korrigierte Artikel werden beim nächsten Speichern (✓) berichtigt.

## 1.0.12

- **Fix: Küchentücher als Käse**: Eindeutige Drogerie-Marken und Abkürzungen (`KÜTU`, Alouette, Meridol, Domol, Denkmit) werden fest zugeordnet und nicht mehr von der KI überschrieben.
- **Weniger „Sonstiges“**: Verkürzte Kategorienamen der KI („Drogerie“) und passende Produktgruppen („Zahnpflege“) werden erkannt, und leicht verlesene Artikelnamen werden der KI-Antwort zugeordnet.
- **Fix: Menge bei Rossmann-Scans**: `_ 2X 4068… NAME 3,35` wird trotz Schmutzzeichen als 2 × 3,35 € gelesen.

## 1.0.11

- **Fix: KI-Kategorien gingen beim Anwenden von Regeln verloren**: Das Speichern einer Regel setzte alle KI-kategorisierten Artikel auf die eingebauten Regeln zurück. Jetzt ändern dort nur eigene Regeln etwas.
- **Fix: Manuelle Kategorien überleben „Neu auslesen“**, und das Bon-Datum bleibt erhalten, wenn im PDF keines steht.
- **Fix: Regex-Regeln gelten auch bei aktivierter KI**, und „Sonstiges“ von der KI ersetzt keine lokal erkannte Kategorie mehr.
- **Sensoren: Durchschnitte über die letzten 12 Kalendermonate** statt seit dem ersten Bon.
- **Schneller: Speichern in der Oberfläche** wartet nicht mehr auf die Sensor-Veröffentlichung.
- **Fix: Schwer lesbare Scans mit KI**: Die aus mehreren Lesungen ermittelten Preise und der Prüfhinweis werden nicht mehr von der KI überschrieben.
- **Umzug vom Original-Add-on**: Backup nach `/share/kassenbon_import/` legen, dann werden Bons, PDFs, Regeln und Korrekturen beim ersten Start übernommen.
- **Unlesbare Uploads werden gemeldet** statt als leerer 0-€-Bon gespeichert.

## 1.0.10

- **Fix: Handy-Scans liefen in den Timeout** (`pdftoppm … timed out after 45 seconds`): Seiten werden jetzt auf eine feste Pixelgröße statt mit festen 250 dpi gerendert.
- **Bessere Texterkennung bei fotografierten Bons**: Seitenrand abschneiden, gewölbte oder leicht schiefe Zeilen begradigen, Kontrast anheben. Durchscheinender Rückseitendruck (z. B. ALDI) wird entfernt. Ergeben die Artikel nicht die Bonsumme, wird der Bon bis zu sechsmal unterschiedlich gelesen und die Lesungen werden zusammengeführt; so ermittelte Preise sind mit einem Hinweis gekennzeichnet.
- **Rossmann-Bons**: `€` vor dem Preis, Artikelnummer vor dem Namen, Stückpreis hinter dem Namen und Coupons als Rabatt werden erkannt.
- **Fix: Uhrzeit** `01:00` durch die Zeitzone in TSE-Zeitstempeln (`+01:00`) oder durch Öffnungszeiten (`7:00 - 21:00 Uhr`).

## 1.0.9

- **Fix: Netto- statt Bruttobetrag als Bonsumme**: Bei Bons mit MwSt-Tabelle (z. B. REWE: `Gesamtbetrag 23,81 2,70 26,51`) übernahm der lokale Parser den Nettobetrag. Jetzt zählt die Zeile `SUMME`, ersatzweise der Bruttobetrag der Tabelle. Bereits importierte, lokal gelesene Bons bitte einmal über *Details → ↻ Neu auslesen* aktualisieren.
- **Fix: OpenAI ohne weitere Anpassung nutzbar**: Mit `ai_provider: openai` werden die vorbelegten Werte für Ollama (`http://localhost:11434`) und Gemini (`gemini-2.5-flash`) ignoriert und durch `https://api.openai.com/v1` und `gpt-4o-mini` ersetzt (bisher: `Connection refused`). Bei `ollama` wird statt des Gemini-Modells `llama3.2` verwendet.
- **Fix: Falsche Artikelpreise durch die KI**: Mengenzeilen wie `3 Stk x 3,69` wurden teils doppelt multipliziert oder als eigener Artikel gezählt. Ergeben die lokal gelesenen Preise genau die Bonsumme, werden sie jetzt beibehalten, und die KI liefert nur Kategorie und Produktgruppe.
- **Fix: Artikel mit `A *`** (REWE: nicht rabattfähig, z. B. Pfand) wurden vom lokalen Parser übersprungen.
- **Fix: Uhrzeit** aus TSE-Zeitstempeln: `2026-09-24T07:20:58` ergab `20:58` statt `07:20`.
- **Einheitliche Händlernamen**: Von der KI gelieferte Filial- und Firmennamen wie `REWE Markt GmbH` werden der Kette (`REWE`) zugeordnet. Bestehende Einträge werden beim Start automatisch zusammengeführt.

## 1.0.8

- **Vorgebaute Multi-Arch-Container-Images (`ghcr.io`)**: Installation und Updates in Home Assistant laden jetzt direkt das fertige Image (`amd64`, `arm64`, `armv7`) statt lokal auf dem Gerät zu bauen – deutlich schneller und ressourcenschonender bei identischem Funktionsumfang.

## 1.0.7

- **Optionaler PDF-Archivordner (`archive_folder`)**: Alle per IMAP, Web-Upload oder Ordner importierten Original-PDFs können jetzt zusätzlich nach Jahr sortiert (`<Archivordner>/<YYYY>/<Datum>_<Händler>_<Hash>_<Dateiname>.pdf`) z. B. in `/share/kassenbons/archiv` oder `/media/kassenbons` gespiegelt werden – direkt über Samba erreichbar.
- **Ein-Klick-Nacharchivierung (`🗂 Archiv füllen`)**: Bestehende PDFs aus `/data/pdfs` lassen sich im Tab *Sync & HA-Sensoren* nachträglich ins Archiv kopieren. Liegt `archive_folder` innerhalb von `watch_folder`, wird er beim Scan automatisch übersprungen.
- **Projekt-Website (GitHub Pages)** unter `docs/` hinzugefügt.

## 1.0.6

- **Neues eigenes App-Logo & Icon**:
  - `icon.png` (256×256) für den Home Assistant Add-on Store & die App-Übersicht.
  - `logo.png` für die Home Assistant App-Info-Seite, die Dokumentation (`DOCS.md`) und das GitHub-`README.md`.
  - Neues Icon auch direkt im Header und als Favicon der Web-Oberfläche eingebunden.

## 1.0.5

- **Zeitraum & Ansicht dauerhaft speichern**: Der gewählte Zeitraum (`Gesamter Zeitraum`, `30 Tage`, `90 Tage`, `Dieses Jahr`, `12 Monate` oder benutzerdefiniertes Start-/Enddatum) sowie die Verlaufsansicht (`Wöchentlich`/`Monatlich`/`Jährlich` und `Gesamt`/`Kategorien`) werden jetzt dauerhaft im Backend (SQLite) und im Browser gespeichert und bleiben beim Neuaufruf – auch geräteübergreifend zwischen PC und Home Assistant App – erhalten.

## 1.0.4

- **Fix für Home Assistant Sensoren (`sensor.kassenbon_*`)**:
  - `SUPERVISOR_TOKEN` wird nun zuverlässig auch unter Home Assistants S6-Overlay (`with-contenv` + `/run/s6/container_environment/SUPERVISOR_TOKEN`) geladen.
  - **Neu: Automatische MQTT Auto-Discovery** (`services: [mqtt:want]`): Ist der Mosquitto MQTT Broker in Home Assistant installiert, legt die App automatisch ein echtes **Gerät „Kassenbon Tracker“** mit allen 8 Sensoren (inkl. `unique_id` und `default_entity_id`) unter *Einstellungen → Geräte & Dienste → MQTT* an.
  - **Automatischer Fallback auf Supervisor REST API** (wenn kein MQTT installiert ist) inkl. periodischer Aktualisierung alle 15 Minuten (überlebt Home-Assistant-Neustarts) und korrigierter `state_class` für `device_class: monetary`.
  - Live-Status im Tab **Sync & HA-Sensoren** zeigt nun exakt an, ob `MQTT Auto-Discovery` oder `Supervisor REST API` aktiv ist und wie viele Sensoren (`8/8`) übertragen wurden.

## 1.0.3

- Fix bei der Händler-Erkennung: Das Wort **„Netto“** aus der deutschen MwSt-Tabelle (`Steuer / Netto / Brutto`) führt nicht mehr zu einer falschen Erkennung als Supermarkt **Netto**.
- Verbesserte **Kaufland**-Erkennung (auch wenn das Kaufland-Logo im PDF-Kopf nur als Grafik vorliegt): Dateinamen werden vor dem Bon-Text geprüft, und exklusive Eigenmarken/Karten (`K-Classic`, `K-Bio`, `K-Purland`, `K-Card`) werden als Fallback erkannt.
- *Paulaner Spezi* wird nun sauber als alkoholfreies Getränk statt Bier einsortiert.

## 1.0.2

- Fix im Einkaufs-Modal: Der obere Button **Speichern** speichert jetzt sowohl die Kopfdaten als auch **alle geänderten Positionen und „Als Regel merken“-Haken** (zählt ungespeicherte Änderungen als `Alle speichern (N)` und markiert bearbeitete Zeilen).
- Verbesserte PDF-Textextraktion für EDEKA-eBons (verhindert ineinander geschobene Zeichen wie `Haferfloc0k,e8n5 € x 2`) inkl. Erkennung von Inline-Mengenangaben (`0,85 € x 2`).
- Erweiterte deutsche Kategorisierungsregeln (z. B. `*creme` wie `Handcreme`, `*brød`/`*brot`, `Haferflocken`, `Linsen`) und automatische Regel-Deduplizierung.

## 1.0.1

- Docker-Build-Fix für Home Assistant OS / Supervisor: `build.yaml` an das Supervisor-Schema angepasst und `Dockerfile` + `run.sh` sowohl für Debian (`apt-get`) als auch Alpine (`apk` / `/bin/ash`) kompatibel gemacht.

## 1.0.0

- Erstveröffentlichung des Home Assistant Add-ons **Kassenbon Tracker**.
- Automatischer täglicher/wöchentlicher PDF-Abruf über IMAP (E-Mail) und lokalen Ordner `/share/kassenbons`.
- Hybrid-PDF-Parser für deutsche Supermarkt-Kassenbons inkl. Tesseract-OCR-Fallback und optionaler KI (Gemini, OpenAI, Ollama).
- Lernfähiges Kategorie- und Produktgruppen-Regelwerk.
- Interaktives Home Assistant Ingress Dashboard mit Wochen-, Monats- und Jahresdurchschnitt, Kostenverlauf, Kategorie-/Händler-Analyse und Produkt-Preisverlauf.
- Automatische Veröffentlichung nativer Home Assistant Sensoren (`sensor.kassenbon_*`).
