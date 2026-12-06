"""
Freigabe: veröffentlicht den zuletzt erzeugten Entwurf.

Wird vom Ablauf "Wochenüberblick veröffentlichen" gestartet, nachdem man Entwurf und
Prüfbericht angesehen hat. Erst dann
  - landen die Seiten im Ordner "wochenueberblick" der Webseite (GitHub Pages),
  - gehen Telegram-Nachrichten raus (falls Bot und Chat-IDs eingerichtet sind).
"""

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from digest import sende_telegram

BASIS = Path(__file__).resolve().parent
ENTWURF = BASIS / "ausgabe"
ZIEL = BASIS / "wochenueberblick"


def main():
    seiten = sorted(ENTWURF.glob("wochenueberblick_*.html"))
    if not seiten:
        print("! Kein Entwurf gefunden. Erst den Ablauf 'Wochen-Digest' laufen lassen.")
        return 1

    ZIEL.mkdir(exist_ok=True)
    links = []
    for seite in seiten:
        shutil.copy(seite, ZIEL / seite.name)
        name = seite.stem.replace("wochenueberblick_", "").replace("_", " ")
        links.append(f'<li><a href="{seite.name}">{name}</a></li>')
    stand = datetime.now().strftime("%d.%m.%Y")
    (ZIEL / "index.html").write_text(
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'><title>Wochenüberblick</title>"
        "<style>body{font:18px/1.6 Verdana,Arial,sans-serif;color:#222;background:#fbfaf7;max-width:38rem;"
        "margin:0 auto;padding:32px 20px}a{color:#0a4a8f}</style></head><body>"
        f"<h1>Wochenüberblick Forschungsförderung</h1><p>Stand: {stand}. Profil wählen:</p><ul>{''.join(links)}</ul>"
        "</body></html>", encoding="utf-8")
    print(f"{len(seiten)} Seiten nach wochenueberblick/ kopiert")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    fehler = 0
    for datei in sorted(ENTWURF.glob("telegram_*.json")):
        daten = json.loads(datei.read_text(encoding="utf-8"))
        if token and daten.get("chat_id"):
            try:
                sende_telegram(token, daten["chat_id"], daten["zeilen"])
                print(f"   Telegram verschickt: {datei.stem}")
            except Exception as f:
                print(f"   ! Telegram-Fehler bei {datei.stem}: {f}")
                fehler += 1
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
