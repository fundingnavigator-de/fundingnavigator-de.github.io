# Funding Navigator

Wöchentlicher, kostenloser Digest zur Forschungsförderung für Forschungsreferentinnen und -referenten (Prototyp).

- `digest.py` – liest die Feeds, ordnet sie mit einem Sprachmodell ein und erstellt pro Profil einen Digest
- `config/quellen.json` – RSS-Feeds
- `config/themen.json` – Themen zum Auswählen
- `config/profile.json` – Beispielprofile
- `dashboard/strategielandkarte.html` – Entwurf der Strategielandkarte
- `.github/workflows/wochen-digest.yml` – startet den Digest jeden Montag automatisch
