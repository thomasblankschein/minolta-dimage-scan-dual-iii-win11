# dimage-dual3: Minolta Dimage Scan Dual III unter Windows 11

Ein Scan-Programm für den Filmscanner **Minolta Dimage Scan Dual III**
(USB-ID `0686:400d`, SCSI-Kennung `MINOLTA FS-V3`) unter Windows 11 x64.
Es ist eine Portierung des Dual-III-Pfads aus dem SANE-Backend `avision`
(`backend/avision.c`, GPL-2.0-or-later) nach Python.

Es ist **kein Kernel-Treiber**. Windows bindet den Scanner an den
mitgelieferten Microsoft-Treiber **WinUSB**, und das Programm spricht über
libusb direkt mit dem Gerät, genau wie SANE unter Linux.

> **Status: auf echter Hardware ungetestet.** Das Protokoll stammt aus dem
> SANE-Backend, in dem der Dual III als „good“ geführt wird. Die
> Datenroutinen (Kalibrierung, Gammatabelle, Motor-Beschleunigungstabelle,
> SET-WINDOW-Block) sind per Test byte-genau gegen den originalen C-Code
> geprüft. Der Gesamtablauf läuft gegen einen simulierten Scanner. Ob der
> echte Scanner so antwortet, zeigt erst der Testablauf unten.

## Was geht

| Funktion | Quelle | Status |
|---|---|---|
| Erkennung, Initialisierung, Lampe | SANE (`attach`, `sane_open`, `wait_4_light`) | portiert |
| Kalibrierung (Dunkel-/Weißabgleich) beim Start | SANE (`normal_calibration`) | portiert, gegen C geprüft |
| Bild anfahren (Filmstreifen 1–6, Dias 1–4) | SANE (`set_frame`) | portiert |
| Filmhalter auswerfen | SANE (`set_frame(0xff)`), Ersatz `OBJECT POSITION 0x00` | portiert, für den Dual III in SANE nicht als Option freigeschaltet |
| Belichtung 0–1000 % | SANE (Fensterfeld) | portiert; je Kanal getrennt ist eine Erweiterung |
| Scan 8/16 bit Farbe oder Graustufen, beliebige dpi bis 2820, Ausschnitt | SANE (`set_window`, `reader_process`) | portiert |
| Gamma, Helligkeit, Kontrast | SANE (`send_gamma`) | portiert, gegen C geprüft |
| Speichern als TIFF (16 bit, mit dpi) | neu | getestet (Simulator) |
| Alle Bilder eines Halters nacheinander | neu | getestet (Simulator) |
| Fokus manuell, Autofokus | Dual-IV-Befehl `SEND 0x88` aus SANE | **experimentell**, in SANE nur für den Dual IV |
| Mehrfachabtastung | SANE-Fensterbit | ungetestet |

Nicht enthalten: Infrarot/ICE (hat der Dual III nicht), TWAIN/WIA-Treiber,
grafische Oberfläche, Negativ-Umkehr mit Maskenkorrektur (`--invert` ist
nur eine einfache Umkehrung).

## Installation unter Windows 11

### 1. WinUSB-Treiber installieren (einmalig, mit Zadig)

1. Scanner anschließen und einschalten, **ohne Filmhalter**.
2. Zadig von der offiziellen Seite <https://zadig.akeo.ie> laden und starten.
3. Menü **Options → List All Devices** anhaken.
4. In der Liste den Scanner wählen. Er heißt „Dimage Scan Dual III“ oder
   ähnlich; maßgeblich ist die **USB ID `0686 400D`**.
5. Als Ziel-Treiber **WinUSB** wählen und **Install Driver** (oder
   **Replace Driver**) klicken.

Danach erscheint der Scanner im Geräte-Manager unter
„Universal Serial Bus devices“. Die alte Minolta-Software funktioniert dann
nicht mehr mit dem Gerät. Rückgängig: Geräte-Manager, Gerät rechts anklicken,
**Gerät deinstallieren** mit „Treiber entfernen“, Scanner neu anstecken.

`driver/dimage_dual3_winusb.inf` ist dieselbe Bindung als INF-Datei, für
alle, die Treiberpakete selbst signieren. Ohne Signatur lehnt Windows 11 x64
sie ab; Zadig erledigt das Signieren automatisch.

### 2. Programm installieren

1. Python 3.9 oder neuer von <https://www.python.org/downloads/windows/>
   installieren (beim Setup „Add python.exe to PATH“ ankreuzen).
2. Diesen Ordner irgendwohin entpacken, z. B. `C:\dimage-dual3`.
3. `windows\install.bat` doppelklicken. Es legt eine eigene Umgebung `.venv`
   an und installiert `pyusb`, `libusb-package` (bringt `libusb-1.0.dll`
   mit), `numpy` und `tifffile`.

Aufruf danach in einer Eingabeaufforderung im Ordner:

```
windows\dimage-dual3.bat --help
```

## Benutzung

```
windows\dimage-dual3.bat info
windows\dimage-dual3.bat scan --frame 1 -o bild1.tif
windows\dimage-dual3.bat scan --frame 3 -r 2820 -m color16 --gamma 1.0 -o bild3.tif
windows\dimage-dual3.bat scan --all-frames -m color16 -o streifen-{frame}.tif
windows\dimage-dual3.bat scan --frame 2 --exposure 150 -o hell.tif
windows\dimage-dual3.bat scan --frame 2 --area 2,2,22,34 -r 1410 -o ausschnitt.tif
windows\dimage-dual3.bat frame 4
windows\dimage-dual3.bat eject
```

Wichtige Optionen von `scan`:

* `-r/--resolution`: dpi, Standard ist die optische Auflösung (2820).
* `-m/--mode`: `color` (8 bit), `color16`, `gray`, `gray16`, je nachdem was
  der Scanner meldet (`info` zeigt die Liste).
* `--frame N` oder `--all-frames`.
* `--exposure P` (0–1000 %, Standard 100) oder `--exposure-rgb R G B`.
* `--gamma`: Standard 2.22 wie SANE; für Weiterverarbeitung von Negativen
  ist `--gamma 1.0` (linear) mit `-m color16` meist besser.
* `--invert`: einfache Umkehrung für Negative.
* `--compress`: verlustfreie TIFF-Kompression.
* `--focus N` / `--autofocus`: **experimentell**, siehe unten.

Bei jedem Start kalibriert das Programm wie SANE (`--no-calibrate`
überspringt das). Ein eingelegter Filmhalter erzeugt eine Warnung; wenn die
Scans Streifen oder Farbstiche haben, ohne Halter starten und ihn erst
einlegen, wenn „Kalibrierung ...“ durch ist.

Globale Optionen stehen **vor** dem Befehl:
`--log datei.txt` schreibt den kompletten USB-Mitschnitt mit,
`--debug` zeigt mehr Meldungen, `--simulate` läuft ohne Hardware.

## Testablauf für die erste Inbetriebnahme

Bei jedem Schritt mit `--log` arbeiten und das Log bei Problemen aufheben.

1. **Ohne Scanner**: `windows\dimage-dual3.bat --simulate scan --frame 2 -r 300 -o sim.tif`
   muss eine TIFF-Datei mit einem Testbild erzeugen. Dann ist die
   Python-Seite in Ordnung.
2. **Erkennung** (Scanner an, ohne Halter, WinUSB installiert):
   `windows\dimage-dual3.bat --log 1-info.txt info`.
   Erwartet: `MINOLTA FS-V3`, 2820 dpi, Filmhalter „empty“.
   Bei „not found“: Zadig-Schritt prüfen.
3. **Kalibrierung**: `windows\dimage-dual3.bat --log 2-calib.txt calibrate`.
   Der Scanner sollte hörbar arbeiten und ohne Fehler zurückkehren.
4. **Filmhalter**: Streifenhalter einlegen, dann
   `windows\dimage-dual3.bat --log 3-info.txt --no-calibrate info`.
   Erwartet: „Film holder (35mm strip), Bild 1 von 6“.
   Danach `... --no-calibrate frame 3`: der Halter muss sich bewegen.
5. **Vorschau-Scan**: `windows\dimage-dual3.bat --log 4-scan.txt scan --frame 1 -r 300 -o test300.tif`.
   Das Bild prüfen: richtig ausgerichtet, keine Streifen, Farben plausibel.
6. **Voller Scan**: `... scan --frame 1 -m color16 -o test-full.tif`
   (2820 dpi, 16 bit, dauert einige Minuten, Datei etwa 60 MB).
7. **Belichtung**: zwei Scans mit `--exposure 70` und `--exposure 200`
   müssen deutlich verschieden hell sein.
8. **Auswerfen**: `... --no-calibrate eject`.
9. **Experimentell, zuletzt**: `... --no-calibrate focus 0`, dann
   `... --no-calibrate focus 60`. Meldet der Scanner „ILLEGAL REQUEST“,
   kennt der Dual III den Fokusbefehl nicht und die Fokusfunktionen
   bleiben aus. Sonst `scan --frame 1 -r 300 --autofocus -o af.tif`
   (dauert mehrere Minuten, es werden rund 30 kleine Testscans gemacht).

Wenn ein Schritt hängt: Strg+C, Scanner aus- und wieder einschalten.

## Bekannte Risiken

* Der Dual III wurde nur über SANE beschrieben; die Windows-Software von
  Minolta lädt laut einer anderen Analyse (hjr555/minolta-scanner-driver)
  beim Start eine Firmware ins RAM. SANE tut das für den Dual III nicht und
  meldet trotzdem „good“. Falls der Scanner auf Scan-Befehle nicht reagiert,
  ist das die erste Spur; das Log aus Schritt 2–5 zeigt es.
* Auswerfen und Fokus sind in SANE für den Dual III nicht freigeschaltet.
* SANE-Eigenheiten in der Kalibrierung sind bewusst beibehalten (z. B. das
  byteweise Abziehen des Dunkelwerts), weil genau dieser Code mit dem Gerät
  funktioniert.

## Aufbau

```
dimage_dual3/transport.py   USB-Transport (avision_cmd, Status, REQUEST SENSE)
dimage_dual3/algorithms.py  Kalibrierung, Gamma, Motortabelle, SET WINDOW
dimage_dual3/scanner.py     Geräteablauf (Öffnen, Kalibrieren, Bild, Scan, Fokus)
dimage_dual3/cli.py         Kommandozeile, TIFF-Ausgabe
dimage_dual3/simulator.py   simulierter Scanner für Tests
tests/                      pytest; test_against_c.py vergleicht mit dem C-Original
driver/                     WinUSB-INF
windows/                    install.bat, dimage-dual3.bat
```

Tests: `python -m pytest tests` (der C-Vergleich braucht `gcc`).

## Mögliche nächste Schritte

* Eine kleine grafische Oberfläche mit Vorschau und Bildauswahl.
* Eine eigenständige `.exe` (PyInstaller), damit kein Python nötig ist.
* Ein TWAIN- oder WIA-Treiber, damit Photoshop, GIMP & Co. direkt scannen
  können. Das ist deutlich mehr Arbeit (WIA-Minitreiber in C++ mit
  signiertem Paket); sinnvoll erst, wenn dieses Tool auf der Hardware läuft.

## Lizenz

GPL-2.0-or-later, siehe `COPYING`. Abgeleitet von `backend/avision.c` aus
SANE (Copyright 1999–2015 René Rebe, Meino Christian Cramer, Jose Paulo
Moitinho de Almeida, Mike Kelly und weitere SANE-Beitragende). Die
SANE-Linking-Ausnahme gilt für dieses eigenständige Programm nicht.
