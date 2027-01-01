# ToolTrace Timeline

## 0.9.6 - 2027-01-01

### Geaendert

* Kurven werden jetzt als eigene stueckweise kubische B-Splines mit variabler Kraemmung aufgebaut und direkt als exakte Kontrollpunkte/Knoten an SolidCraft uebergeben.
* Adaptive Kurvenanpassung prueft die maximale Abweichung in beide Richtungen zur urspruenglichen Kontur (inklusive langer gerader Kanten) und verfeinert die Stuetzpunkte bis maximal 0,2 mm Abweichung.
* Lange gerade Abschnitte werden als exakte Liniensegmente in die B-Spline-Kontur integriert; scharfe Ecken bleiben erhalten.
* Falls SolidCraft eine Spline-Extrusion wegen eines entarteten Konturdetails ablehnt, wird automatisch eine robuste Linienkontur als Fallback verwendet.

## 0.9.5 - 2027-01-01

### Geaendert

* Spline-Kurven werden jetzt durch die urspruenglichen, dichten Konturpunkte gefuehrt statt nur durch eine vereinfachte Punktfolge.
* Die Vereinfachung dient nur noch der Eckenerkennung; Kurventoleranz standardmaessig 0,1 mm, maximale Ausweichtoleranz 0,2 mm.
* Die tatsaechlich erreichte Spline-Abweichung wird nach dem Erzeugen geprueft; bei zu grosser Abweichung wird die Toleranz nur begrenzt angehoben bzw. die Erzeugung abgebrochen.

## 0.9.4 - 2027-01-01

### Geaendert

* Zusaetzlich zur 180-Grad-Drehung stehen jetzt `Kontur um 90° drehen` sowie `Spiegeln vertikal` (links/rechts) und `Spiegeln horizontal` (oben/unten) zur Verfuegung.
* Alle Transformationen erzeugen eine neue Konturversion und koennen mit UNDO zurueckgenommen werden.

## 0.9.3 - 2027-01-01

### Geaendert

* STEP-Erzeugung nutzt fuer gekruemmte Konturabschnitte echte Spline-Kurven (`sketch.spline.fit_tolerance`) statt vieler einzelner Liniensegmente.
* Gerade Kanten und scharfe Ecken bleiben als Linien erhalten; gekruemmte Bereiche werden als B-Spline-Flaechen extrudiert.
* Konturen werden vor der Kurvenanalyse leicht geglaettet bzw. vereinfacht, damit feine Riffelungen die Kurvenfindung nicht stoeren.

## 0.9.2 - 2027-01-01

### Behoben

* SVG-Import unterstuetzt jetzt von Inkscape gespeicherte Dateien mit mehreren einzelnen Pfad-Elementen, Bogenbefehlen (A/a), Transformationen und einheitenlosen Pixelgroessen.
* Die Pfadsegmente werden vor der Konturuebernahme zu einem geschlossenen Umriss zusammengesetzt; Marker- und Defs-Elemente werden ignoriert.

## 0.9.1 - 2027-01-01

### Geaendert

* Neuer Button `SVG-Dateien neu generieren` nach einer Maskenaenderung.
* Erzeugt die SVG-Dateien aller aktiven Ansichtskonturen neu und aktualisiert bereits vorhandene SVG-Exportdateien derselben Ansichten.
* Beim Laden extern bearbeiteter SVG-Korrekturen wird die zuletzt gespeicherte SVG-Datei der Ansicht verwendet.

## 0.9.0 - 2027-01-01

### Geaendert

* UNDO-Funktion fuer Konturaenderungen: die aktive Kontur kann schrittweise zur vorherigen Version zurueckgenommen werden.
* Werkzeugmaske und Aussenkontur-Bild koennen im konfigurierten Grafikprogramm geoeffnet werden; nach dem Speichern werden die Korrekturen in ToolTrace geladen.
* Beim Neuladen einer korrigierten Werkzeugmaske wird die Aussenkontur aus der bearbeiteten Maske neu berechnet und als neue Konturversion gespeichert.
* SVG-Konturen koennen im konfigurierten Vektorzeichenprogramm bearbeitet, gespeichert und anschliessend wieder als Konturversion importiert werden.
* In den Einstellungen koennen Grafikprogramm und Vektorzeichenprogramm konfiguriert werden; ohne Angabe werden GIMP/Krita bzw. Inkscape automatisch erkannt.
* Neue Migration fuer die Konfiguration externer Programme.

## 0.8.2 - 2027-01-01

### Geaendert

* Web-GUI merkt sich beim Absenden von POST-Formularen die aktuelle Scrollposition und stellt sie nach dem Redirect auf dieselbe Seite wieder her.
* Funktionen wie Kontur glaetten, Riffelungen glaetten, Symmetrie, Begradigen, Umriss-Editor und 3D-Erstellung springen daher nicht mehr an den Seitenanfang.

## 0.8.1 - 2027-01-01

### Behoben

* STEP-Erzeugung bildet die Schnittmenge der Ansichtsmodelle jetzt sequenziell: Draufsicht-Modell mit Vorderansicht schneiden und das Ergebnis anschliessend mit der Seitenansicht schneiden.
* Ein einzelner Combine mit mehreren Werkzeugen hatte bei SolidCraft nicht die echte Schnittmenge aller Ansichten geliefert, wodurch STEP-Koerper zusaetzliche Strukturen (z. B. kreuzfoermige Erhebungen) enthielten.
* Regressionstest prueft, dass STL- und STEP-Volumen der Schnittmenge entsprechen.

## 0.8.0 - 2027-01-01

### Geaendert

* 3D-Erstellung arbeitet explizit mit einem extrudierten Modell je Ansicht und bildet daraus die Schnittmenge der zwei oder drei Ansichten.
* Neue Konturbereinigung: feine Riffelungen glaetten, Umrisse vertikal/horizontal symmetrisch machen und Kanten bzw. Flaechen durch Toleranz begradigen.
* Neuer SVG-Umriss-Editor auf der Werkzeugdetailseite: Punkte ziehen, Punkte per Doppelklick auf Kanten einfuegen, Punkte loeschen, zuruecksetzen und als neue Konturversion speichern.
* Hochgeladene Bilder koennen pro Ansicht geloescht werden; zugehoerige Verarbeitungsauftraege, Vorschauen und Konturen werden mit entfernt, um korrigierte Bilder hochzuladen.

## 0.7.0 - 2026-12-31

### Geaendert

* 3D-Koerper koennen bereits aus zwei Ansichten erzeugt werden: Draufsicht + Vorderansicht, Draufsicht + Seitenansicht oder Vorderansicht + Seitenansicht.
* Die dritte Ansicht ist optional und praezisiert den Koerper, wenn sie ebenfalls eine aktive Kontur besitzt.
* STL- und STEP-Erzeugung sowie die CAD-Uebergabe funktionieren entsprechend mit zwei oder drei Ansichten.

## 0.6.3 - 2026-12-31

### Geaendert

* Bei der Uebergabe des 3D-Koerpers an das konfigurierte CAD kann zwischen STL (Mesh) und STEP (Solid) gewaehlt werden.
* Die Auswahl steht direkt neben dem Button `3D-Koerper an CAD uebergeben` bereit; STEP ist vorausgewaehlt, wenn eine STEP-Datei erzeugt wurde.
* MitCad, SolidCraft und benutzerdefiniertes CAD erhalten die jeweils gewaehlte Datei (STL oder STEP).

## 0.6.2 - 2026-12-31

### Geaendert

* Der aus drei Ansichten berechnete 3D-Koerper wird zusaetzlich als STEP-Datei (B-Rep-Festkoerper) erzeugt.
* STEP-Download auf der Werkzeugdetailseite neben dem STL-Download.
* STEP-Erzeugung ueber SolidCraft-CLI mit drei extrudierten Ansichtsskizzen und anschliessendem Schnitt-Combine.

## 0.6.1 - 2026-12-31

### Behoben

* Automatische Konturnormalisierung kanonisiert den Winkel der laengsten Kante auf [0, 180), damit gleichartig ausgerichtete Ansichten nicht mehr willkuerlich um 180° gegeneinander verdreht werden.
* Neue Aktion `180° drehen` pro Ansicht erzeugt eine neue Konturversion und korrigiert bereits vorhandene 180°-Verdrehungen, ohne andere Ansichten zu beeinflussen.
* Die 3D-Ansichten-Uebersicht bietet die 180°-Korrektur direkt pro Ansicht an.

## 0.6.0 - 2026-12-31

### Geaendert

* Werkzeuge koennen nun in drei Ansichten gefuehrt werden: Draufsicht (X/Y), Vorderansicht (X/Z) und Seitenansicht (Y/Z).
* Jede Ansicht besitzt eigene Bilder, Verarbeitungsauftraege und Konturversionen mit denselben Bearbeitungsfunktionen wie bisher (Hintergrunderkennung, Perspektivkorrektur, Maske, Kontur, manuelle Ausrichtung, Glaettung, Versatz, SVG-Export und Load to CAD).
* Die Werkzeugdetailseite zeigt Ansichts-Tabs sowie eine Uebersicht, welche Ansichten bereits eine aktive Kontur besitzen.
* Aus den drei aktiven Ansichtskonturen wird durch Schnitt der drei extrudierten Silhouetten ein 3D-Koerper berechnet.
* Der 3D-Koerper kann als STL heruntergeladen und direkt an das konfigurierte CAD uebergeben werden.
* MitCad erhaelt den 3D-Koerper als Mesh-Body ueber die lokale MCP-Verbindung oder als importiertes Design; SolidCraft und benutzerdefiniertes CAD erhalten die STL-Datei als Argument.

## 0.5.8 - 2026-12-31

### Geaendert

* Werkzeugdetailseite bietet neben `Download SVG` den Button `Load to CAD`.
* In den Einstellungen kann ein Ziel-CAD (MitCad, SolidCraft oder benutzerdefiniertes CAD) samt optionalem Programmpfad konfiguriert werden.
* MitCad wird bevorzugt direkt ueber die lokale MCP-Verbindung angesteuert und legt die Kontur als neue Skizze in einem neuen Dokument an; ohne laufende Instanz wird ein MitCad-Design erzeugt und geoeffnet.
* SolidCraft und benutzerdefinierte CAD-Programme erhalten die erzeugte SVG-Kontur direkt als Dateiargument.
* CAD-Importe werden als Export-Datensatz mit CAD-System und Importmodus protokolliert.

## 0.5.7 - 2026-07-05

### Geaendert

* Werkzeugdetailseiten bieten fuer aktive Konturen einen Button `Download SVG`.
* SVG-Export nutzt die aktive Konturzeichnung aus der manuellen Ausrichtungsansicht.
* Ist eine Versatzkontur aktiv, wird genau diese Versatzkontur gruen ohne Fuellung exportiert.
* SVG-Downloads werden als Export-Datensatz gespeichert und unter dem Werkzeugordner abgelegt.

## 0.5.6 - 2026-07-05

### Geaendert

* Aktive Konturen koennen als neue Versatzkontur nach aussen erweitert werden.
* Der User waehlt den Versatz in Millimetern ueber eine Auswahlbox auf der Werkzeugdetailseite.
* Versatzkonturen werden als neue aktive Konturversion gespeichert.
* Die Versatzkontur wird als gruene Linie ohne Fuellung gerendert und als Bibliotheksvorschau verwendet.

## 0.5.5 - 2026-07-05

### Geaendert

* Konturen koennen auf der Detailseite als neue Version geglaettet und vereinfacht werden.
* Glaettung nutzt eine einstellbare Staerke, Vereinfachung eine Millimeter-Toleranz.
* Fuer bearbeitete Konturen wird eine neue Vorschau erzeugt und in der Bibliothek bevorzugt angezeigt.
* Glaettung und Vereinfachung koennen per Reset bis zur urspruenglichen nicht geglaetteten Konturversion zurueckgenommen werden.

## 0.5.4 - 2026-07-05

### Geaendert

* Nach manueller Kantenausrichtung wird eine eigene Konturvorschau erzeugt und gespeichert.
* Die Werkzeugbibliothek verwendet die manuell ausgerichtete Konturvorschau bevorzugt als Thumbnail.

## 0.5.3 - 2026-07-05

### Geaendert

* Werkzeugkonturen koennen auf der Detailseite manuell ueber eine vom User gewaehlte Kante ausgerichtet werden.
* Die manuelle Ausrichtung erzeugt eine neue aktive Kontur-Version und berechnet die Bounding Box danach neu.
* Optionales Rastermass wird als gerundete Raster-Bounding-Box in den Konturdaten gespeichert.

## 0.5.2 - 2026-07-05

### Geaendert

* Hintergrunderkennung erkennt Leuchttisch-Fotos robuster ueber die grosse helle Flaeche im unterbelichteten Umfeld.
* Bestehende Kantenkontur-Erkennung bleibt als Fallback fuer normale Hintergrundfotos erhalten.
* Regressionstest fuer unterbelichtete Leuchttischaufnahme mit heller Hintergrundflaeche ergaenzt.

## 0.5.1 - 2026-07-05

### Geaendert

* User koennen in den Einstellungen die Masse fuer Leuchttisch-Hintergruende A3, A4 und A5 pflegen.
* Foto-Uploads enthalten eine Auswahlbox fuer die Hintergrundgroesse.
* Blatterkennung, Perspektivkorrektur und Millimeterskalierung verwenden die beim Upload gewaehlten Hintergrundmasse.
* Bildlisten zeigen den beim Upload verwendeten Hintergrund mit Groesse an.

## 0.5.0 - 2026-07-04

### Geaendert

* Erkannte Aussenkontur wird in ein eigenes Werkzeug-Koordinatensystem ueberfuehrt.
* Kontur wird ueber die minimale rotierte Bounding Box ausgerichtet, die lange Achse liegt parallel zur X-Achse.
* Ursprung der Konturgeometrie liegt links unten; alle gespeicherten Koordinaten sind positive Millimeterwerte.
* Originale Pixelkontur bleibt als Quellreferenz in den Geometriedaten erhalten.

## 0.4.0 - 2026-07-04

### Geaendert

* Konturerkennung fuer die aeussere Werkzeugkontur umgesetzt.
* Erkannte Aussenkontur wird als rot gefuellte Flaeche mit 30% Transparenz im Werkzeugbild angezeigt.
* Innere Artefakte innerhalb der Aussenkontur werden bei der Konturvorschau ignoriert.
* Verarbeitungspipeline speichert das Kontur-Overlay und einen aktiven Konturdatensatz.

## 0.3.3 - 2026-07-04

### Geaendert

* Randartefakte am DIN-A4-Blatt werden vor der Konturermittlung aus der Werkzeugmaske entfernt.
* Regressionstest fuer schmale Artefakte am Blattrand ergaenzt.

## 0.3.2 - 2026-07-04

### Geaendert

* OpenCV-Segmentierung reduziert den Einfluss weicher Schatten um Werkzeuge.
* Dunkle Werkzeugbereiche werden nach Beleuchtungskorrektur ueber lokale Kantenunterstuetzung wieder aufgenommen.
* Regressionstest fuer Schraubendreher mit seitlichem Schatten ergaenzt.

## 0.3.1 - 2026-07-04

### Geaendert

* OpenCV-Segmentierung fuer realistische Schraubendreherfotos nachjustiert.
* Hintergrund wird robuster aus dem A4-Blatt geschaetzt, statt mit einem festen Helligkeitswert zu arbeiten.
* Maskenbereinigung erhaelt duenne Werkzeugbereiche besser und filtert Randartefakte staerker aus.

## 0.3.0 - 2026-07-04

### Geaendert

* Erste OpenCV-basierte Werkzeugsegmentierung auf dem perspektivisch entzerrten DIN-A4-Bild umgesetzt.
* Bereinigte Werkzeugmaske wird im Werkzeugordner unter `masks/` gespeichert.
* Pipeline aktualisiert Job-Status, Segmentierungs-Score und erzeugt eine Maskenvorschau.
* Werkzeugdetailseite zeigt die bereinigte Werkzeugmaske an.

## 0.2.3 - 2026-07-04

### Geaendert

* Perspektivkorrektur fuer erkannte DIN-A4-Blaetter umgesetzt.
* Entzerrtes DIN-A4-Bild wird in konfigurierter Pixel-pro-Millimeter-Skalierung gespeichert.
* Werkzeugdetailseite zeigt die perspektivisch korrigierte Vorschau an.

## 0.2.2 - 2026-07-04

### Geaendert

* Erkannte DIN-A4-Fläche in der Verarbeitungsvorschau mit transparenter gruener Flaechenmarkierung hervorgehoben; Deckkraft auf 30 Prozent gesetzt.

## 0.2.1 - 2026-07-04

### Geaendert

* Loeschbutton fuer Werkzeuge in Bibliothek und Detailseite ergaenzt.
* Werkzeugloeschung entfernt neben dem Datensatz auch Uploads, verarbeitete Bilder und weitere Dateien aus dem Werkzeugordner.
* Loeschaktion prueft weiterhin den angemeldeten Besitzer des Werkzeugs.

## 0.2.0 - 2026-07-04

### Geaendert

* Erste OpenCV-basierte DIN-A4-Erkennung fuer hochgeladene Werkzeugbilder umgesetzt.
* Verarbeitungspipeline fuehrt die Blatterkennung nach dem Upload synchron aus.
* Vorschau mit markierter Blattkontur und Eckpunkten wird unter `processed/` gespeichert.
* Werkzeugdetailseite zeigt den aktuellen Status und Score der DIN-A4-Erkennung an.
* Geschuetzte Route fuer verarbeitete Vorschaubilder ergaenzt.
* OpenCV und NumPy als Bildverarbeitungsabhaengigkeiten aufgenommen.

## 0.1.1 - 2026-07-04

### Geaendert

* Thumbnails fuer hochgeladene Werkzeugbilder in Werkzeugbibliothek und Werkzeugdetailseite ergaenzt.
* Geschuetzte Bildroute fuer eigene Werkzeugbilder angelegt.

## 0.1.0 - 2026-07-04

Erste technische Grundversion von ToolTrace.

### Geaendert

* Flask-Anwendung mit Application Factory angelegt.
* Blueprints fuer Authentifizierung, Dashboard, Werkzeuge, API, Layouts, Exporte und Administration angelegt.
* SQLAlchemy-Modelle und Alembic-Initialmigration erstellt.
* Registrierung, Anmeldung und Abmeldung umgesetzt.
* Werkzeugbibliothek und Werkzeuganlage umgesetzt.
* Bild-Upload mit Metadatenspeicherung vorbereitet.
* Platzhalter fuer Processing-Pipeline, Kontur-, Layout- und Exportservices erstellt.
* Footer mit ToolTrace-Version, Impressum und Datenschutz ergaenzt.
* Version zentral in `version.py` gespeichert.
* Automatisierte Basistests eingerichtet.
* Upload-Validierung angepasst: kleine Bilder werden gespeichert und als Warnung markiert, statt den Upload hart abzubrechen.
* Werkzeuganlage vereinfacht: nur das Foto ist Pflichtfeld, alle anderen Metadaten sind optional und koennen spaeter ergaenzt werden.
