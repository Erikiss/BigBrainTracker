# BigBrainTracker 🧠

[![Täglicher Publikations-Check](https://github.com/Erikiss/BigBrainTracker/actions/workflows/daily-check.yml/badge.svg)](https://github.com/Erikiss/BigBrainTracker/actions/workflows/daily-check.yml)
[![CI](https://github.com/Erikiss/BigBrainTracker/actions/workflows/ci.yml/badge.svg)](https://github.com/Erikiss/BigBrainTracker/actions/workflows/ci.yml)

BigBrainTracker sucht täglich über **Google-Websuche** nach neu gefundenen Veröffentlichungen von 169 aktiven Personen. Der letzte Report zeigt bestätigte Paper, ungeklärte Kandidaten und den Stand der Abfragen. Bei bestätigten Neufunden erstellt der Tracker ein GitHub-Issue mit dem Label `publikationen`. [Letzter Report](LATEST.md) · [Beobachtete Personen](researchers.yaml)

## GitHub Actions einrichten

Unter **Settings → Secrets and variables → Actions** einen der beiden Anbieter einrichten. `SEARCH_PROVIDER` ist eine Repository-Variable. Der zugehörige Schlüssel gehört in ein Repository-Secret. Für den Betrieb genügt das Secret des gewählten Anbieters.

| `SEARCH_PROVIDER` | Benötigtes Secret | Google-Zeitfilter für 24 Stunden | Pagination |
| --- | --- | --- | --- |
| `serpapi` (Standard) | `SERPAPI_API_KEY` | `tbs=qdr:d` | `start` ab 0 |
| `searchapi` | `SEARCHAPI_API_KEY` | `time_period=last_day` | `page` ab 1 |

Beide Adapter verwenden `engine=google`. Der gewählte Anbieter liefert organische Treffer in Seiten variabler Größe. SearchApi.io bietet für verschlüsselte Zielverweise eine separate Auflösung per `google_resolve`. Der Zeitfilter bleibt bei SearchApi.io durch Weglassen von `verbatim` aktiv. [SerpApi](https://serpapi.com/search-api) · [SerpApi-Pagination](https://serpapi.com/pagination) · [SearchApi.io](https://www.searchapi.io/docs/google) · [Google Resolve API](https://www.searchapi.io/docs/google-resolve-api)

Der Zeitplan läuft auf dem Default-Branch täglich um **05:30 UTC**. Der Workflow braucht Schreibzugriff auf Repository-Inhalte für Report und Zustand sowie auf Issues für Fundmeldungen. Benachrichtigungen lassen sich über **Watch → Custom → Issues** einschalten. [Täglicher Workflow](.github/workflows/daily-check.yml)

## Suche und Zuordnung

Für Yoshua Bengio lauten die Standardabfragen `"Yoshua Bengio" site:arxiv.org` und `"Yoshua Bengio"`. Für Namen mit Aliasen oder abweichender ASCII-Schreibweise stehen die Varianten in derselben Abfrage mit `OR`. Der Tageslauf verwendet Googles Filter für die letzten 24 Stunden. Auch arXiv- oder Verlagsseiten erreicht der Tracker über Google.

Zur Bestätigung prüft der Tracker explizite Autorenangaben auf der verlinkten Abstract- oder Publikationsseite. Eine Nennung im Snippet oder Literaturverzeichnis genügt dafür nicht. Nachrichten, Social-Media-Erwähnungen und AI Overviews gelten nicht als Autorennachweis. Bei Namensgleichheit helfen hinterlegte Namensvarianten, Fachgebiete, Affiliations und Koautoren. So bleiben „Fei Li“ und „Fei-yang Li“ von „Fei-Fei Li“ unterscheidbar. Blockierte oder mehrdeutige Publikationskandidaten bleiben mit dem Grund im Zustand und stehen im Report getrennt von bestätigten Arbeiten.

**Google-Datumsangabe**, **Publikationsdatum** aus den Metadaten und **Entdeckungszeitpunkt** haben unterschiedliche Bedeutungen. „Vor 9 Stunden“ kann auch bei einer älteren Arbeit stehen. Der Tracker meldet eine Arbeit bei ihrer ersten bestätigten Entdeckung. Google kann Seiten auch verspätet indexieren oder auslassen.

Gemeinsame Arbeiten stehen einmal im Report mit allen zugeordneten beobachteten Personen. Zur Wiedererkennung dienen die arXiv-Basis-ID, die DOI und die kanonische URL. Abstract-, HTML-, PDF- und Versionslinks derselben arXiv-Arbeit führen so zu einem Eintrag. Der Tracker übernimmt die vorhandene Historie und verwendet sie auch nach einem Anbieterwechsel. [Dauerhafter Zustand](data/seen.json)

## Suchvorlagen, Zeitfenster und Budget

Diese Einstellungen gelten lokal als Umgebungsvariablen und im Workflow als Repository-Variablen. Für einen einzelnen manuellen Lauf lassen sich Suchfenster und Budgets im Formular überschreiben.

| Variable | Standard | Bedeutung |
| --- | --- | --- |
| `SEARCH_QUERY_TEMPLATES` | `["\"{name}\" site:{domain}", "\"{name}\""]` | JSON-Liste von Google-Abfragen. `"{name}"` steht für die Namen der Person. Eine Vorlage mit `{domain}` wird pro konfigurierte Domain eingesetzt. |
| `SEARCH_DOMAINS` | `["arxiv.org"]` | JSON-Liste von Domainnamen für `{domain}`. Die zusätzliche freie Suche behält ihre eigene Vorlage. |
| `LOOKBACK_DAYS` | `1` | `1` verwendet Googles rollenden 24-Stunden-Filter. Größere Werte suchen ab dem ersten der angegebenen UTC-Kalendertage bis einschließlich heute. |
| `SEARCH_REQUEST_BUDGET` | `1000` | Obergrenze für Anbieter-HTTP-Aufrufe pro Lauf einschließlich Pagination, Wiederholungen und Linkauflösung. HTML-Abfragen zur Verifikation sind separat. |
| `SEARCH_PAGE_BUDGET` | `3` | Höchstzahl erfolgreicher Ergebnisseiten je Suchabfrage und Lauf. Bei weiterer Seite bleibt die Abfrage offen. |
| `SEARCH_RETRIES` | `2` | Zusätzliche Versuche bei vorübergehenden Fehlern. Der Adapter berücksichtigt Backoff und `Retry-After`. |

Beispielsweise erweitert `SEARCH_DOMAINS='["arxiv.org", "openreview.net"]'` die erste Vorlage auf zwei Domains. Mehr Vorlagen oder Domains erhöhen den Verbrauch. Bei 169 Personen und den zwei Standardabfragen benötigt ein vollständiger Tagesplan bereits 338 Abrufe für die jeweils erste Seite. Das Request-Budget lässt sich auf das verfügbare Anbieter-Kontingent abstimmen. Für eine SearchApi.io-Seite mit verschlüsselten Links muss es sowohl für den Suchaufruf als auch für die zusätzlich nötigen Resolve-Aufrufe reichen. Bei einem Teilfehler verarbeitet der Tracker die direkten Treffer und lässt die Seite für einen erneuten Versuch offen.

## Nachholen und Betriebsstatus

Unter **Actions → Täglicher Publikations-Check → Run workflow** den Branch wählen und den Lauf starten. Ein größerer Wert für `lookback_days` holt mehrere Tage nach. Für einen festen Zeitraum `start_date` und `end_date` zusammen als `YYYY-MM-DD` eingeben, jeweils einschließlich. Das Feld `only` begrenzt die Abfrage auf eine kommagetrennte Auswahl beobachteter Namen.

Der Zustand speichert Suchperson, Suchtext, Zeitfenster, Anbieter und Seitenfortschritt. Erledigte Tagesabfragen werden bei einem erneuten Lauf desselben Tages übersprungen. Offene Abfragen haben Vorrang. Bei der Fortsetzung eines offenen rollenden Fensters setzt der Tracker einmalig auf Seite eins zurück und verwendet die beim Planen gespeicherten UTC-Kalendertage. Das gilt auch bei einer Fortsetzung am selben Tag, weil der rollende Filter mit der Uhrzeit wandert. Diese Überlappung ergibt sich aus der Tagesgenauigkeit der historischen Google-Filter. Bei einem Anbieterwechsel beginnt eine offene Abfrage ebenfalls auf der ersten Seite. Bereits gemeldete Arbeiten bleiben bekannt.

`LATEST.md` wird auch bei null bestätigten Funden aktualisiert. Der Report zählt erfolgreich geprüfte und geplante Personen, offene und fehlgeschlagene Abfragen, erreichte Seitenlimits und API-Aufrufe. Eine erfolgreich abgeschlossene Abfrage kann leer sein. Bei ausgeschöpftem Budget bleibt der Fortschritt für den nächsten Lauf erhalten. Nach 320 Minuten fordert die Action den Tracker zum Beenden auf. Für den Teilreport und offene Seiten bleiben so vor dem Runner-Zeitlimit fünf Minuten Zeit. Bei einem API-Fehler sichert die Action ebenfalls den Teilstand, veröffentlicht vorhandene bestätigte Funde und kennzeichnet den Lauf als fehlgeschlagen. „Alle geplanten Abfragen abgeschlossen“ beschreibt die ausgeführten Abfragen. Die Abdeckung des Google-Index bleibt offen.

Scheitert nur die Issue-Erstellung, lässt sich im betroffenen Actions-Lauf der Job `publish` separat wiederholen. Er verwendet den gespeicherten Report des Laufs. Zur manuellen Wiederherstellung das Artefakt `publikationsreport-<Versuch>` aus der Laufübersicht herunterladen, entpacken und nach Prüfung der vorhandenen Issues im entpackten Verzeichnis den folgenden Befehl ausführen.

```bash
gh issue create --repo Erikiss/BigBrainTracker --label publikationen \
  --title "$(cat report_title.txt)" --body-file report.md
```

## Lokal ausführen und testen

```bash
python -m pip install -r requirements.txt
python -m tracker --check-config
python -m unittest discover -s tests -v
```

Konfigurationsprüfung und Tests laufen offline ohne Schlüssel. Für eine Live-Suche den Schlüssel des gewählten Anbieters in der lokalen Umgebung bereitstellen. `--dry-run` zeigt den Report auf der Konsole und lässt Dateien unverändert. Die Abfragen verbrauchen auch im Probelauf Anbieter-Kontingent.

```bash
export SEARCH_PROVIDER=searchapi
python -m tracker --dry-run --only 'Yoshua Bengio'
python -m tracker --lookback-days 7 --only 'Yann LeCun, Karl Friston'
```

Für einen historischen Positivtest eignet sich der Zeitraum vom 2. bis 4. Dezember 2026. Ein neuer temporärer Zustand macht den Test unabhängig von bereits erledigten Abfragen und gemeldeten Funden.

```bash
testdir=$(mktemp -d)
python -m tracker --dry-run --state "$testdir/seen.json" --only 'Yoshua Bengio' \
  --start-date 2026-12-02 --end-date 2026-12-04
```

Der Referenztreffer heißt *Reward Optimization Favors Undetected Violations and Motivated Reasoning* von Yoshua Bengio, Tony Metger und Kevin Baum. Ob Google den Treffer bei der historischen Suche liefert, hängt vom Index des Anbieters ab. [arXiv:2612.04113](https://arxiv.org/abs/2612.04113)

## Personen pflegen

`researchers.yaml` enthält Namen, Aliasse, Report-Kategorien und pausierte Einträge. `sources: [arxiv]` und `arxiv_categories` bewahren bestehende Zuordnungsbeschränkungen für häufige Namen. Die Google-Suche benötigt keine OpenAlex-ID. Der Goodfire-Tag kennzeichnet belegte Forschungsbeiträge einschließlich früherer Zugehörigkeiten. [Personenliste](researchers.yaml) · [Goodfire-Quellen und Auswahlkriterien](docs/goodfire-researchers.md)

```yaml
researchers:
  - name: Quoc Le
    aliases: [Quoc V. Le]
    categories: [foundation-models]
  - name: Satinder Singh
    sources: [arxiv]
    arxiv_categories: ["cs.", "stat."]
  - name: Fei-Fei Li
    aliases: [Li Fei-Fei]
    affiliations: [Stanford, World Labs]
    coauthors: [Jia Deng]
  - name: Pausierte Person
    enabled: false
```

Der Teameintrag „Anthropic (Interpretability Team)“ sowie David Marr, David MacKay und Ian Hacking sind deaktiviert. Zum Eintrag „Timothy Michael Bennett“ ist „Michael Timothy Bennett“ als Alias hinterlegt. Bei „Ian Gertz“ ist die Identität in der Liste ungeklärt.
