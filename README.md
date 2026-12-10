# hausnummer-bot

Postet freigegebene Beiträge des Instagram-Kanals **Hausnummer** automatisch, kostenlos über GitHub Actions.

## So funktioniert es

1. Claude produziert Reel und Karussell, legt die Dateien im privaten Repo `hausnummer-media` unter `queue/<Content-ID>-v<Version>/` ab (z. B. `queue/GRU-002-K-v1.3/`) und setzt den Eintrag in Notion auf „Review“.
2. Nik prüft, trägt die **Freigegebene Version** ein und setzt den Status auf **Veröffentlichungsbereit**.
3. Alle 15 Minuten prüft der Bot Notion. Ist ein Beitrag fällig und die freigegebene Version gleich der aktuellen Version, wird er gepostet. Sonst passiert nichts.
   Weil GitHub geplante Läufe oft um bis zu zwei Stunden verzögert, startet zusätzlich um 04:07 und 05:07 sowie 16:07 und 17:07 (Winterzeit) ein Warte-Lauf. Er wartet bis zur Slot-Zeit und postet dann minutengenau. Die Freigabe prüft er erst zur Slot-Zeit.
4. Nach dem Posten setzt der Bot den Status auf **Veröffentlicht** und trägt den Instagram-Link ein.

Für die Dauer des Postens liegen die Dateien unter `tmp/` in diesem öffentlichen Repo, weil Instagram Medien von einer öffentlichen Adresse lädt. Danach werden sie wieder gelöscht. Nicht freigegebene Inhalte kommen nie hierher.

## Secrets (Settings → Secrets and variables → Actions)

| Name | Inhalt |
|---|---|
| `NOTION_TOKEN` | Secret der Notion-Integration „Hausnummer Bot“ |
| `IG_TOKEN` | Langfristiger Instagram-Token (wird montags automatisch verlängert) |
| `MEDIA_TOKEN` | GitHub-Token: Lesezugriff auf `hausnummer-media`, Schreibzugriff auf die Secrets dieses Repos |

## Von Hand starten (Actions → Hausnummer posten → Run workflow)

| Modus | Wirkung |
|---|---|
| `check` | prüft alle Zugänge und zeigt die nächsten Slots |
| `dry-run` | wie posten, aber ohne zu veröffentlichen |
| `test` | baut für einen Ordner aus der Warteschlange einen Instagram-Container, ohne zu posten |
| `post` | postet alle fälligen, freigegebenen Beiträge |
| `refresh-token` | verlängert den Instagram-Token |

## Wenn etwas schiefgeht

GitHub schickt bei einem Fehler eine E-Mail. Der Beitrag bleibt dann in Notion auf „Veröffentlichungsbereit“. Liegt der Slot mehr als 3 Stunden zurück, postet der Bot ihn nicht mehr automatisch: dann von Hand posten oder einen neuen Slot setzen.
