# BigBrainTracker 🧠

[![Täglicher Publikations-Check](https://github.com/Erikiss/BigBrainTracker/actions/workflows/daily-check.yml/badge.svg)](https://github.com/Erikiss/BigBrainTracker/actions/workflows/daily-check.yml)
[![CI](https://github.com/Erikiss/BigBrainTracker/actions/workflows/ci.yml/badge.svg)](https://github.com/Erikiss/BigBrainTracker/actions/workflows/ci.yml)

Fragt **dreimal täglich** ab, ob eine der beobachteten Personen aus der
BigBrains-Liste ([`researchers.yaml`](researchers.yaml), zurzeit 169 aktive
Einträge) etwas Neues publiziert hat – und meldet Funde als **GitHub-Issue**.

## Wie es funktioniert

1. Eine GitHub Action ([`daily-check.yml`](.github/workflows/daily-check.yml))
   läuft täglich um **04:07, 07:37 und 12:07 Uhr** deutscher Zeit (Sommerzeit
   inklusive). GitHub startet geplante Läufe oft deutlich später.
2. Für jede aktive Person werden zwei Quellen abgefragt:
   - **arXiv** (Autorensuche, Suchfenster 14 Tage) – deckt Preprints ab, wo
     fast alle Personen der Liste publizieren.
   - **OpenAlex** (Suchfenster 45 Tage, wegen Indexierungsverzug) – deckt
     zusätzlich Journal- und Konferenzveröffentlichungen ab.
3. Bereits gemeldete Publikationen stehen in [`data/seen.json`](data/seen.json) und
   werden übersprungen; Duplikate derselben Arbeit über beide Quellen hinweg
   werden zusammengeführt (arXiv-ID/DOI + Titelabgleich). Auch wenn mehrere
   beobachtete Personen an einer Arbeit beteiligt sind, erscheint sie im Report
   **nur einmal**, bei der ersten zugeordneten Person in alphabetischer
   Report-Reihenfolge. Leere Personenabschnitte entfallen; die Gesamtzahl zählt
   eindeutige Arbeiten. Die Zuordnung bezeichnet keine Erstautorenschaft.
   Der gespeicherte Sichtungsstand wird weiterhin für alle gefundenen
   beteiligten Personen aktualisiert.
4. Gibt es Neues, passiert dreierlei:
   - ein **Issue** mit dem Label `publikationen` wird erstellt (Titel z. B.
     „🧠 Neue Publikationen (7) – 2026-07-15“),
   - [`LATEST.md`](LATEST.md) wird mit demselben Report aktualisiert,
   - der neue Stand wird nach `data/seen.json` committet.

   Reihenfolge: erst Stand samt fertigem Report committen, dann das Issue
   erstellen, dann die Meldung als erledigt committen. Scheitert das Issue,
   bleibt der Report in der Warteschlange und der nächste Lauf holt ihn nach.

**Benachrichtigungen:** Oben rechts im Repo **Watch → Custom → Issues**
aktivieren, dann kommt bei jedem Fund eine E-Mail bzw. Push-Benachrichtigung
(GitHub-App). Wer keine Issues möchte, kann stattdessen nur `LATEST.md`
bzw. die Commits verfolgen.

> **Wichtig:** Der Zeitplan (`schedule`) läuft nur auf dem Default-Branch
> (`main`). Nach dem Merge dieses Branches ist der Tracker aktiv. Der
> allererste Lauf meldet als Startbestand alles aus dem Suchfenster
> (ca. die letzten zwei Wochen), danach nur noch wirklich Neues.
> GitHub deaktiviert geplante Workflows nach 60 Tagen ohne Repo-Aktivität –
> die täglichen State-Commits verhindern das nebenbei.

## Manuell starten

Unter **Actions → Täglicher Publikations-Check → Run workflow** lässt sich der
Check jederzeit von Hand anstoßen (optional mit größerem Suchfenster).

## Personen pflegen

Einträge in [`researchers.yaml`](researchers.yaml) ergänzen oder anpassen –
mehr braucht es nicht. Die Goodfire-Erweiterung vom 15.11.2026 umfasst
66 zusätzliche Personen mit belegten Interpretability-Forschungsbeiträgen.
[Quellen und Auswahlkriterien](docs/goodfire-researchers.md) dokumentieren
jeden Eintrag, Namensvarianten sowie den zeitlichen Goodfire-Bezug.

Minimalform ist nur der Name:

```yaml
researchers:
  - name: Ada Lovelace                # einfachster Fall
  - name: Quoc Le
    aliases: [Quoc V. Le]             # weitere Schreibweisen (Suche + Abgleich)
    categories: [foundation-models]   # nur fürs Gruppieren im Report
  - name: Satinder Singh
    sources: [arxiv]                  # sehr häufiger Name: nur arXiv abfragen …
    arxiv_categories: ["cs.", "stat."]  # … und nur ML-nahe Kategorien akzeptieren
  - name: Beispiel Person
    openalex_id: A5012345678          # exakte Zuordnung statt Namenssuche
  - name: Pausierte Person
    enabled: false
```

Die OpenAlex-Autoren-ID (`openalex_id`) findet man über
`https://api.openalex.org/authors?search=Vorname+Nachname` – sie ist der
zuverlässigste Weg, Personen mit häufigen Namen sauber zu treffen.

## Genauigkeit & Grenzen

- **Namensabgleich:** Diakritika werden normalisiert (Łukasz ≙ Lukasz),
  mittlere Namen/Initialen ignoriert („Quoc V. Le“ ≙ „Quoc Le“), abgekürzte
  Vornamen („J. Wei“) bewusst **nicht** akzeptiert. Trotzdem kann reine
  Namenssuche bei Allerweltsnamen Fehltreffer liefern → `openalex_id`,
  `arxiv_categories` oder `sources` nutzen (bei David Silver, Satinder Singh
  und Tom Brown bereits voreingestellt).
- **Deaktivierte Einträge:** „Anthropic (Interpretability Team)“ ist eine
  Organisation (Mitglieder wie Chris Olah und Samuel Marks sind einzeln
  gelistet); David Marr (†1980), David MacKay (†2016) und Ian Hacking (†2023)
  sind historisch. Alle stehen mit `enabled: false` in der Liste.
- **Hinweise zur Liste:** „Timothy Michael Bennett“ ist vermutlich Michael
  Timothy Bennett (ANU, AGI-Theorie) – als Alias hinterlegt. Zu „Ian Gertz“
  ist keine eindeutige Person auffindbar – ggf. Schreibweise korrigieren oder
  `openalex_id` ergänzen.
- **Goodfire-Blogs:** Die Personenliste erweitert die Autorensuche auf arXiv
  und OpenAlex. Goodfires Website wird nicht direkt abgefragt; reine
  Forschungs-Blogposts können deshalb fehlen.
- **Latenz:** arXiv listet neue Einreichungen meist binnen 1–2 Werktagen,
  OpenAlex indexiert Journals teils mit Wochen Verzug (daher das größere
  Suchfenster dort).

## Lokal ausführen

```bash
pip install -r requirements.txt
python -m tracker --dry-run --only "Yann LeCun, Karl Friston"  # Probelauf, schreibt nichts
python -m tracker --check-config                               # nur YAML validieren
python -m unittest discover -s tests                           # Tests
```

Die Dauer eines vollen Laufs (`python -m tracker`) wächst mit der Zahl der
Personen (arXiv: 1 Anfrage / 3 s; Namensvarianten werden gemeinsam gesucht).

**Teilfortschritt und Wiederaufnahme** (alles in `data/seen.json`):

- Nach jeder Person werden Funde, Sichtungen und Cursor gemeinsam gespeichert.
  Der Workflow committet sie auch, wenn der Lauf fehlschlägt oder abbricht.
- Bei einem Rate-Limit setzt die Quelle bei genau der Person fort, deren Abruf
  abgewiesen wurde. Andere Fehler bekommen im nächsten Lauf einen Zweitversuch,
  danach ist die Person regulär wieder an der Reihe.
- `Retry-After` wird je Quelle als `paused_until` gespeichert. Bis dahin fragen
  weitere Läufe nur die andere Quelle ab. Ohne Angabe gelten 30 Minuten (arXiv)
  bzw. 60 Minuten (OpenAlex). `--ignore-pause` hebt die Wartezeit auf.
- Exit-Code 1 heißt: einzelne Abrufe sind fehlgeschlagen, der Rest ist gespeichert.
  Ein Rate-Limit allein macht den Lauf nicht rot.

Ein Lauf schreibt `report.md`,
`report_title.txt` (beide git-ignoriert), `LATEST.md` und `data/seen.json`.

### Konfiguration

| Variable                 | Standard | Bedeutung                                   |
| ------------------------ | -------- | ------------------------------------------- |
| `LOOKBACK_DAYS`          | `14`     | Suchfenster arXiv in Tagen                  |
| `OPENALEX_LOOKBACK_DAYS` | `45`     | Suchfenster OpenAlex in Tagen               |
| `OPENALEX_API_KEY`       | –        | Kostenloser OpenAlex-Schlüssel, als Secret im Repo empfohlen: 1 $ statt 0,10 $ Tagesbudget. Ohne Schlüssel endet die Abfrage nach rund 100 Anfragen, ein voller Durchgang braucht etwa 210 |
| `OPENALEX_MAILTO`        | –        | Kontaktadresse für OpenAlex; erhöht das Budget nicht |
| `IGNORE_PAUSE`           | `false`  | `true` ignoriert gespeicherte Wartezeiten |

## Projektstruktur

```
researchers.yaml            # die beobachtete Personenliste (hier pflegen!)
tracker/                    # Python-Paket
  __main__.py               #   Ablaufsteuerung (python -m tracker)
  arxiv.py, openalex.py     #   Quellen-Clients
  names.py                  #   Namensnormalisierung & -abgleich
  config.py, state.py       #   YAML-Konfiguration, seen.json-Zustand
  report.py                 #   Markdown-Report (Issue + LATEST.md)
  publish.py                #   offene Reports als Issues erstellen
data/seen.json              # bereits gemeldete Publikationen (vom Bot gepflegt)
LATEST.md                   # letzter Report mit Funden
.github/workflows/
  daily-check.yml           # täglicher Check (Cron + manuell)
  ci.yml                    # Tests & Konfig-Validierung bei jedem Push
```

