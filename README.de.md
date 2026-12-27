# Smart Drink Fridge

[English](README.md) · **Deutsch** · [Beim Übersetzen helfen](translations/README.md) · [Mitwirkende](CONTRIBUTORS.md)

[![Im App Store laden](https://img.shields.io/badge/Im_App_Store_laden-0D96F6?logo=apple&logoColor=white)](https://apps.apple.com/app/smart-drink-fridge/id6799288886)
[![Aktuelle Version](https://img.shields.io/github/v/release/DerRobin99/smart-drink-fridge?display_name=tag&sort=semver)](https://github.com/DerRobin99/smart-drink-fridge/releases/latest)
[![Docker-Image](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/docker-publish.yml/badge.svg?branch=main)](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/docker-publish.yml)
[![Anwendungstests](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/app-tests.yml/badge.svg?branch=main)](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/app-tests.yml)
[![Testabdeckung](https://codecov.io/gh/DerRobin99/smart-drink-fridge/graph/badge.svg)](https://codecov.io/gh/DerRobin99/smart-drink-fridge)
[![MIT-Lizenz](https://img.shields.io/github/license/DerRobin99/smart-drink-fridge)](LICENSE)

Mit Smart Drink Fridge verwaltest du deine Getränke auf deinem eigenen Server. Wenn du eine Flasche oder Dose entnimmst, scannst du den Barcode. Die Anwendung aktualisiert den Bestand, protokolliert die Buchung und berücksichtigt sie in der Statistik und auf der Einkaufsliste.

[**Version 1.17.0**](https://github.com/DerRobin99/smart-drink-fridge/releases/tag/v1.17.0) · [Demo](https://fridge-demo.r-mueller.net/) · [Schnellstart](#schnellstart) · [Screenshots](#screenshots) · [Update-Anleitung](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates) · [Wiki](https://github.com/DerRobin99/smart-drink-fridge/wiki)

[![Startseite mit Küchenbestand, MHD-Hinweisen und Schnellbuchungen](docs/images/de/dashboard.jpg)](docs/images/de/dashboard.jpg)

## Im Browser ausprobieren

[**Live-Demo öffnen**](https://fridge-demo.r-mueller.net/)

Du kannst ohne Installation und Konto Getränke buchen oder eine Inventur ausprobieren. Alle Besucher teilen sich denselben Beispieldatenbestand. Die Demo setzt ihn jede Stunde zurück. Verwaltungsfunktionen und externe Dienste sind deaktiviert. Gib dort keine persönlichen Daten ein.

## Dein erster Pull Request? Ein Wort reicht

Viele Übersetzungen stammen ursprünglich von einer KI. Ist deine Muttersprache unter den 19 Sprachen? Dann freuen wir uns, wenn du mal drüberschaust. [Wähle deine Sprache](translations/README.md), probiere die Demo aus und korrigiere einen Text direkt auf GitHub. Den Pull Request kannst du im Browser erstellen. Nach dem Zusammenführen verlinken wir dein Profil und deinen PR unter [Mitwirkende](CONTRIBUTORS.md).

## Inventur mit oder ohne Scanner

Öffne **Einstellungen → Inventur**, wähle den Standort und trage die gezählten Mengen ein. Für ein leeres Fach gibst du eine Null ein. Bis du die Abweichungen geprüft und die Inventur abgeschlossen hast, bleiben die Werte im Entwurf.

Über **Scanner verbinden** kannst du den Raspberry Pi für 30 Minuten zum Zählen nutzen. Ein Sechserpack erhöht den Zählstand um sechs, unabhängig von der normalen Buchungsrichtung des Barcodes. Den letzten Zählschritt kannst du zurücknehmen. Ändert sich der Bestand während der Inventur, zeigt die Anwendung an, welche Produkte du erneut zählen musst. Bei Änderungen an der Produktliste oder am Standort kann ein neuer Entwurf erforderlich sein.

Unter **Einstellungen → Inventur → Abgeschlossene Inventuren** können Administratoren Berichte als PDF herunterladen oder aus dem Archiv löschen. Die Bestandskorrekturen und die Buchungshistorie bleiben erhalten. Die für den PDF-Export benötigte Schrift DejaVu Sans ist im Docker-Image enthalten. Auf Debian ohne Docker stellt sie das Paket `fonts-dejavu-core` bereit.

## Mindesthaltbarkeit und tägliche Aufgaben

Öffne **Aktionen** auf der Startseite oder die **Einstellungen**. Beispiele und Hinweise zur API findest du in der [Anleitung zur Bestandsverwaltung](docs/inventory-workflows.md).

- **Mindesthaltbarkeit** erfasst das MHD je Getränk, Standort und Teilmenge. Haben acht von zwölf Flaschen ein anderes Datum als die übrigen vier, kannst du beide Mengen getrennt eintragen. Das geht beim Wareneingang und nachträglich unter **Mengen und MHD**. Auf der Startseite siehst du, bei wie vielen Getränken das MHD bereits überschritten ist, heute oder in den nächsten sieben Tagen ansteht oder in acht bis 30 Tagen erreicht wird. Der Bestand bleibt beim Erreichen des Datums unverändert.
- **Wareneingang** übernimmt Einkäufe aus der App-Einkaufsliste. Wähle das tatsächlich gekaufte Getränk, den Zielort und die Menge. Stückpreis und MHD sind optional. Kaufst du acht von zwölf Flaschen, bleiben vier auf der Liste.
- **Nachfüllrunde** schlägt vor, wie viel du aus dem Vorrat in den Kühlschrank umlagern kannst. Übernimm die Vorschläge, passe die Mengen an oder scanne die Packungen. Bei der Umlagerung wandert das MHD mit.
- **Warenkorb** sammelt mehrere Getränke für eine gemeinsame Entnahme. Zum Scannen meldest du dich am Gerät per NFC oder PIN mit demselben Konto wie in der Getränkeausgabe an.
- **Scans prüfen** zeigt ungeklärte Barcodes und verspätete Scans mit dem jeweiligen Grund. Vergleiche den tatsächlichen Bestand mit dem Bewegungsjournal, bevor du nachbuchst.
- **Bewegungsjournal** zeigt Buchungen, Stornos, Korrekturen und Umlagerungen. Du kannst filtern und als CSV exportieren. Unter **Verluste** siehst du Mengen und Kosten nach Produkt, Standort, Grund und Währung.

## Datenbank wechseln

SQLite ist voreingestellt. Für einen Wechsel brauchst du ein aktives Administratorkonto. Öffne **Einstellungen → Datenbank → Datenbank wechseln** über HTTPS.

1. Richte auf dem PostgreSQL- oder MariaDB-Server eine leere Datenbank mit einem eigenen Benutzer ein. Für den Rückweg zu SQLite legt die Anwendung selbst eine neue Datei an.
2. Trage die Verbindungsdaten ein, bestätige mit deinem Administratorpasswort und wähle **Ziel prüfen**.
3. Vergleiche Ziel und angezeigte Mengen. Bestätige mit **Daten übertragen und wechseln**. Plane dafür eine kurze Betriebspause ein.
4. Der Server erstellt eine Sicherheitskopie, überträgt die Daten und liest alle Anwendungstabellen zum Vergleich erneut aus. Erst nach erfolgreicher Prüfung aktiviert er das Ziel. Die bisherige Datenbank bleibt erhalten.

Bewahre das Datenvolume und den ursprünglichen `SECRET_KEY` auch beim Betrieb mit PostgreSQL oder MariaDB auf. Der Raspberry Pi nutzt weiter dieselbe Serververbindung. Beim Datenbankwechsel bleiben bestehende Anmeldungen erhalten. Beim **Wiederherstellen eines Backups** enden dagegen Browser-, App- und temporäre Scanneranmeldungen. Push-Nachrichten pausieren, bis die App ihr Gerät wieder registriert.

Vor dem ersten Wechsel lies bitte die [Anleitung zur Migration und Wiederherstellung](docs/database-migration.md). Sie beschreibt die benötigten Rechte, die Zertifikatsprüfung und den Umgang mit einem abgebrochenen Wechsel.

## iPhone und Apple Watch

[**Smart Drink Fridge im App Store laden**](https://apps.apple.com/app/smart-drink-fridge/id6799288886)

Die App verbindet sich direkt mit deinem Server. Sie bietet Bestandsübersicht, Schnellbuchungen, Barcode-Scan über die Kamera, Statistiken, Einkaufslisten, Widgets, Live-Aktivitäten, Dynamic Island und Unterstützung für die Apple Watch. Mit der eingebauten Demo kannst du die App auch ohne eigenen Server ausprobieren.

## Android testen

Für Android gibt es einen geschlossenen Test über Google Play. App und Server haben jeweils eigene Versionsnummern und Veröffentlichungstermine.

[**Für den Android-Test anmelden und die Testanleitung lesen**](docs/android-testing.md)

## Auf dem Smartphone nutzen

1. Verbinde das Smartphone mit dem Netzwerk deines Servers oder deinem Tailscale-Netz.
2. Öffne die Serveradresse in Safari oder Chrome. Melde dich an, wenn Benutzerkonten aktiviert sind. Du kannst direkt im Browser buchen.
3. Wähle je nach Browser **Zum Home-Bildschirm** oder **App installieren**. In der iPhone-App trägst du dieselbe Serveradresse ein.

Für den Kamerazugriff im Browser und den Zugriff über Tailscale verwende die HTTPS-Adresse des Servers. Falls sich die Seite nicht öffnen lässt, prüfe zuerst, ob dein Smartphone den Server über das aktuelle Netzwerk erreicht.

## Einen vergessenen Scan korrigieren

Öffne das Produkt und klappe **Gezählten Bestand korrigieren** auf. Wähle den Standort und gib die tatsächlich vorhandene Stückzahl ein. In der Historie entsteht ein eigener Eintrag mit dem bisherigen und dem korrigierten Bestand. Frühere Buchungen bleiben erhalten.

## Kühlschrank und Vorrat getrennt führen

Auf der Startseite siehst du den Gesamtbestand und die Menge am gewählten Buchungsort. Über **Buchungsort auf diesem Gerät** bestimmst du, wo die Plus- und Minustasten buchen. Unter **Meine App-Geräte** lässt sich der Buchungsort pro App-Anmeldung ändern. Physische Scanner behalten ihren zugewiesenen Standort.

Wenn du Getränke aus dem Vorrat in den Kühlschrank stellst, nutze **Einstellungen → Standorte und Scanner → Bestand umlagern**. Die Menge am Quellort sinkt und die am Zielort steigt. Die Gesamtmenge bleibt gleich.

## Funktionsumfang

- Bestände, Buchungen, Preise und Verbrauchsstatistiken
- Verbrauchsprognose mit geschätzter Restlaufzeit und voraussichtlichem Leerstand
- Mehrere Barcodes pro Getränk, unterschiedliche Packungsgrößen und Produktsuche
- Raspberry Pi mit Kamera oder USB-Barcodescanner
- Mehrere Kühlschränke, Standorte und vernetzte Scanner
- Optionale Benutzerkonten mit PIN, Passwort oder NFC
- Anbindung an Home Assistant, Pushover und Tailscale
- Optionales Nextion-Display
- Docker Compose mit SQLite, PostgreSQL oder MariaDB
- Weboberfläche für Desktop und Smartphone in 19 Sprachen

## Screenshots

Die Aufnahmen zeigen Version 1.17.0 mit Beispieldaten. Wähle ein Bild aus, um es in voller Größe zu öffnen.

**Mindesthaltbarkeit und Datenbankwechsel**

<p align="center">
  <a href="docs/images/de/best-before.jpg"><img width="49%" alt="Teilmengen und MHD je Standort" src="docs/images/de/best-before.jpg"></a>
  <a href="docs/images/de/database.jpg"><img width="49%" alt="Wechsel von SQLite zu einem Datenbankserver mit TLS" src="docs/images/de/database.jpg"></a>
</p>

**Verbrauch und Nachfüllrunde**

<p align="center">
  <a href="docs/images/de/statistics.jpg"><img width="49%" alt="Täglicher Verbrauch der letzten zwei Wochen" src="docs/images/de/statistics.jpg"></a>
  <a href="docs/images/de/restock.jpg"><img width="49%" alt="Vorschläge zum Nachfüllen des Kühlschranks" src="docs/images/de/restock.jpg"></a>
</p>

**Startseite, MHD und Warenkorb auf dem Smartphone**

<p align="center">
  <a href="docs/images/de/mobile-dashboard.jpg"><img width="32%" alt="Bestand und MHD auf dem Smartphone" src="docs/images/de/mobile-dashboard.jpg"></a>
  <a href="docs/images/de/mobile-best-before.jpg"><img width="32%" alt="MHD auf dem Smartphone filtern" src="docs/images/de/mobile-best-before.jpg"></a>
  <a href="docs/images/de/mobile-checkout.jpg"><img width="32%" alt="Zwei Getränke im Warenkorb" src="docs/images/de/mobile-checkout.jpg"></a>
</p>

[Produktdetails](docs/images/de/product-details.jpg) · [Barcode hinzufügen](docs/images/de/add-barcode.jpg) · [Einstellungen](docs/images/de/settings.jpg)

## Schnellstart

Du brauchst einen Rechner mit dauerhaftem Speicher, Git, Docker mit Docker Compose und einen aktuellen Browser.

```bash
git clone https://github.com/DerRobin99/smart-drink-fridge.git
cd smart-drink-fridge
cp .env.example .env
```

Ersetze in der neuen `.env` die Platzhalter für `SECRET_KEY` und `STORNO_PASSWORT` durch zwei unterschiedliche, starke Werte. Starte dann den Server mit `docker compose up -d` und öffne `http://<server-ip>:5000` im privaten Netzwerk.

Ist die Hardware direkt am Server angeschlossen, starte die passenden Compose-Profile.

```bash
# Kamera oder USB-Scanner
docker compose --profile scanner up -d

# Scanner, NFC-Leser und Nextion-Display
docker compose --profile scanner --profile nfc --profile display up -d
```

Für einen USB-Barcodescanner setze `SCANNER_MODE=usb`. Falls die automatische Erkennung scheitert, trage bei `USB_SCANNER_DEVICE` den festen Linux-Gerätepfad unter `/dev/input/by-id` ein.

### Server und Scanner auf getrennten Geräten

Auf dem zentralen Rechner, zum Beispiel einem Debian-Server, läuft der Webdienst. Für den Raspberry Pi verwendest du eine eigene Kopie des Projekts mit eigener `.env`. Lege unter **Einstellungen → Standorte und Scanner** einen Scanner an und weise ihm den passenden Standort zu.

Trage auf dem Pi bei `SCANNER_SERVER_URL` die endgültige Serveradresse ohne Weiterleitung ein. Setze `SCANNER_ID` auf die vergebene Kennung und `SCANNER_TOKEN` auf den einmal angezeigten Token. Lass den Wert von `EDGE_DATA_VOLUME` bei späteren Updates unverändert.

Starte auf dem Pi den Scanner aus dem Projektverzeichnis.

```bash
docker compose -f docker-compose.edge.yml up -d scanner
```

Ergänze bei angeschlossener Hardware `nfc` und `display`. Die [Scanner-Anleitung](https://github.com/DerRobin99/smart-drink-fridge/wiki/Multiple-fridges-and-remote-scanners) erklärt auch die automatische Kopplung und den Offline-Betrieb.

### Bestehende Installation aktualisieren

Erstelle und prüfe eine Sicherung. Schließe offene Entwürfe ab und lass den Pi ausstehende Scans übertragen. Aktualisiere zuerst den Server und danach den Pi. Behalte beide Datenvolumes, die Zugangsdaten und den ursprünglichen `SECRET_KEY`. Aktualisiere neben den Docker-Images auch die Compose-Dateien und Übersetzungen. Vor einem Datenbankwechsel müssen alle Dienste mit direktem Zugriff auf die Datenbank auf dem neuen Stand sein. Einzelheiten stehen in der [Update-Anleitung](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates).

## Dokumentation

Die folgenden Anleitungen sind auf Englisch verfügbar.

- **[Installation](https://github.com/DerRobin99/smart-drink-fridge/wiki/Installation)**
- **[Konfiguration](https://github.com/DerRobin99/smart-drink-fridge/wiki/Configuration)**
- **[Datenbankmigration und Wiederherstellung](docs/database-migration.md)**
- **[Bestandsverwaltung und API-Beispiele](docs/inventory-workflows.md)**
- **[Mindesthaltbarkeit und Bestandsbewegungen](https://github.com/DerRobin99/smart-drink-fridge/wiki/Best-before-dates-and-stock-movements)**
- **[Scannermodi und ungeklärte Scans](https://github.com/DerRobin99/smart-drink-fridge/wiki/Scanner-modes-and-review)**
- **[Bedienung](https://github.com/DerRobin99/smart-drink-fridge/wiki/Using-the-application)**
- **[App für iPhone und Apple Watch](https://github.com/DerRobin99/smart-drink-fridge/wiki/iPhone-and-Apple-Watch-app)**
- **[Mehrere Kühlschränke und vernetzte Scanner](https://github.com/DerRobin99/smart-drink-fridge/wiki/Multiple-fridges-and-remote-scanners)**
- **[Hardware und Barcodescanner](https://github.com/DerRobin99/smart-drink-fridge/wiki/Hardware-and-barcode-scanners)**
- **[Benutzerkonten und NFC](https://github.com/DerRobin99/smart-drink-fridge/wiki/User-accounts-and-NFC)**
- **[Nextion-Display](https://github.com/DerRobin99/smart-drink-fridge/wiki/Nextion-display)**
- **[Integrationen](https://github.com/DerRobin99/smart-drink-fridge/wiki/Integrations)**
- **[Sicherungen und Daten](https://github.com/DerRobin99/smart-drink-fridge/wiki/Backups-and-data)**
- **[Sicherheit](https://github.com/DerRobin99/smart-drink-fridge/wiki/Security)**
- **[Fehlerbehebung](https://github.com/DerRobin99/smart-drink-fridge/wiki/Troubleshooting)**

## Projektstatus

Smart Drink Fridge wird aktiv weiterentwickelt. Die [Releases](https://github.com/DerRobin99/smart-drink-fridge/releases) enthalten die veröffentlichten Versionen und ihre Änderungen. Die [Roadmap](ROADMAP.md) zeigt den Stand der weiteren Planung.

Bitte reiche Änderungen aus der Community per [Pull Request](CONTRIBUTING.md) ein. Fehler kannst du als [Issue](https://github.com/DerRobin99/smart-drink-fridge/issues) melden und Ideen in den [Diskussionen](https://github.com/DerRobin99/smart-drink-fridge/discussions) vorstellen.

## Neu in 1.17.0

- Unter **Einstellungen → Sprache** bleibt die Sprachauswahl nach dem Wechsel sichtbar. Über den Link darunter kannst du die passende Übersetzung direkt auf GitHub bearbeiten. Für alle 19 Sprachen gibt es [eine Demo und einen Bearbeitungslink](translations/README.md).
- Die Weboberfläche lädt Fira Sans vom eigenen Server. Gleich breite Ziffern erleichtern den Vergleich von Beständen und Datumsangaben. Lange Beschriftungen, Barcodeformulare und Tabellen passen sich besser an kleine Bildschirme an.
- Die spanischen Texte für Bestände und Buchungen sind überarbeitet. Bei Übersetzungsänderungen prüft GitHub fehlende Einträge, doppelte Schlüssel und leere Texte.
- Beim Update von 1.16.0 ist keine Datenbankmigration nötig. Wenn du ein eigenes Übersetzungsverzeichnis einbindest, übernimm die neuen Texte und behalte deine lokalen Anpassungen. Lade danach die Oberfläche neu.

## Neu in 1.16.0

- Administratoren können zwischen SQLite, PostgreSQL und MariaDB wechseln. Die Anwendung sichert den Bestand vorab, migriert alle Anwendungstabellen und prüft das Ergebnis. Backups lassen sich unabhängig vom verwendeten Datenbanksystem übertragen.
- Eine Rücksicherung beendet alte Browser-, App- und Scanneranmeldungen. Beim normalen Datenbankwechsel bleiben die Anmeldungen erhalten. Push-Registrierungen sind der jeweiligen App-Anmeldung zugeordnet.
- Das MHD wird je Standort und Teilmenge erfasst. Wareneingang, Umlagerungen und Scannerstornos berücksichtigen die zugehörigen Daten.
- Buchungsorte pro Gerät, Warenkorb, Nachfüllrunden und Wareneingänge über die Einkaufsliste vereinfachen Sammelbuchungen. Die mobile API liefert den Bestand am gewählten Standort sowie getrennte Gesamtwerte.
- Bewegungsjournal, Verlustgründe, Auswertungen und gefilterte CSV-Exporte ergänzen die Buchungshistorie.
- Die Inventur unterstützt den Scanner und gezieltes Nachzählen. Für Nachfüllrunden und Warenkörbe lässt sich ein Scanner zeitweise zuweisen.
- Ungeklärte Scans können im Browser geprüft werden. Töne und Meldungen auf dem Nextion-Display zeigen, ob ein Scan angenommen, zwischengespeichert oder abgelehnt wurde.
- Bei Verbindungsabbrüchen bleiben Reihenfolge und Kennung der Scans erhalten. Vor dem Nachbuchen prüft der Server zwischenzeitliche Änderungen. Beschädigte Einträge verbleiben zur Prüfung auf dem Pi.
- Die Inventur benötigt weniger Schreibzugriffe. Neue Datenbankindizes beschleunigen den Abruf der Historie.
- Beim Bearbeiten eines Produkts bleiben eigene Mindest- und Sollbestände erhalten. Barcode-Formulare unterstützen Sonderzeichen und erkennen ungültige Packungsgrößen und veraltete Eingaben.
- Home Assistant und die Listen-API berücksichtigen dieselben Standorte. Der gespeicherte Token bleibt im Formular verborgen und wird beim Speichern verschlüsselt.
- Fehler bei der Rundung der Verbrauchsprognose und der Einkaufspreise, doppelte Listeneinträge und widersprüchliche Buchungswiederholungen wurden behoben.
- Sicherungsaktionen haben eigene Formulare. Vor dem Wiederherstellen prüft die Anwendung unter anderem Standortbestände, Scanner-Trigger und die für Stornos benötigten MHD-Mengen.

Beim ersten Start nach dem Update von 1.15.2 führt der Server die Datenbankmigrationen 19 bis 22 aus. Vorhandene Mengen bleiben zunächst ohne MHD. Beachte die [Hinweise zu Update und Wiederherstellung](docs/inventory-workflows.md#upgrade-and-recovery).

## Änderungen in 1.15.x

- Abgeschlossene Inventuren werden archiviert und lassen sich als PDF herunterladen.
- Fehler in Produktweiterleitungen, beim Docker-Update und beim Lesen der Protokolldaten wurden behoben.

## Änderungen in 1.14.0

- Geführte Inventur mit Abschlussprüfung, gemeinsamen Korrekturen und Erkennung zwischenzeitlicher Buchungen oder Umlagerungen.
- Öffentliche Browser-Demo mit stündlich zurückgesetzten Beispieldaten.
- Anzeige des Buchungsorts auf der Startseite und nachvollziehbare Bestandskorrekturen. Die Historie bleibt auch nach einer Änderung der Barcode-Zuordnung erhalten.
- Home Assistant aktualisiert die Einkaufsliste bei Standortänderungen und räumt alte Einträge beim Wechsel des Listenmodus auf.
- Schutz für schreibende Browseranfragen und zusätzliche Prüfungen bei der Ersteinrichtung, der mobilen Einkaufsliste und importierten Zeitstempeln.
- Schnellere Statistikabfragen bei großen Datenmengen, weniger Datenbankverbindungen beim Seitenaufbau und wiederverwendbare HTTP-Verbindungen für Scanner.

## Änderungen in 1.12.0

- Bestandskorrekturen je Standort mit eigenem Eintrag in der Historie und Schnellstart auf dem Smartphone.
- Datenbankmigrationen in Transaktionen, geprüfte Sicherungen und Schutz aktiver oder fremder Datenbanken bei der automatischen Bereinigung.
- Standortbestände als Grundlage für den Gesamtbestand. Abweichungen vor der Migration werden in `inventory_migration_discrepancies` festgehalten.
- Getrennte Scanneranmeldungen, zuverlässigere Offline-Verarbeitung, PIN-Eingabe am Nextion-Display und Wiederanlauf nach Fehlern.
- Schutz vor doppelten mobilen Buchungen bei identischer Ereigniskennung oder gleichem `Idempotency-Key`.
- Verbesserungen an Home-Assistant-Sensoren, HTTPS-Einrichtung, Docker-Builds und der Eingrenzung von Updates auf das jeweilige Compose-Projekt.

Die [Update-Anleitung](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates) beschreibt auch Installationen mit fester Versionsnummer. Alle veröffentlichten Versionen findest du unter [Releases](https://github.com/DerRobin99/smart-drink-fridge/releases).

## Unterstützung

Smart Drink Fridge ist kostenlos und quelloffen. Wenn dir das Projekt hilft, kannst du die weitere Entwicklung freiwillig über PayPal oder eine der folgenden Kryptowährungen unterstützen. Daraus entsteht kein Anspruch auf Support, bestimmte Funktionen oder bevorzugte Behandlung.

### PayPal

[paypal.me/DerRobin99](https://paypal.me/DerRobin99)

### Bitcoin (BTC)

`bc1qvmjpzz2h4wvl3z567d38p9jf2wuw3l5jegnyd9`

### Ethereum (ETH)

`0xa65cCd30AD34c2CD312de2f34409474b82b60Aab`

### Solana (SOL)

`81cWeiuwBcqSX33m83ELqxdqDbeBcke6o2MNCxeSND8p`

Auch Codebeiträge, Fehlermeldungen und Funktionsvorschläge sind willkommen.

## Sicherheit

Betreibe den Dienst in einem vertrauenswürdigen privaten Netzwerk oder über einen geschützten Zugang wie Tailscale. Stelle den Flask-Dienst nicht direkt ins öffentliche Internet. Weitere Hinweise findest du in [SECURITY.md](SECURITY.md) und im [Sicherheitsleitfaden](https://github.com/DerRobin99/smart-drink-fridge/wiki/Security).

## Lizenz

Für die Anwendung gilt die [MIT-Lizenz](LICENSE). Die mitgelieferten Schriften
von Fira Sans stehen unter der [SIL Open Font License 1.1](static/fonts/fira-sans/OFL.txt).

## Freiwillige Nutzungsstatistik

Die Nutzungsstatistik ist standardmäßig ausgeschaltet. Administratoren können sie in den Einstellungen ausdrücklich aktivieren. Dann erhält der Projektbetreiber einmal pro Woche eine Aktivitätsangabe, die Serverversion und eine zufällige Installationskennung. Getränkenamen und persönliche Buchungsdaten sind ausgeschlossen. Du kannst die Übermittlung jederzeit ausschalten. Die [Datenschutzhinweise zur Nutzungsstatistik](docs/usage-statistics.md) beschreiben die Daten und Aufbewahrungsfristen.
