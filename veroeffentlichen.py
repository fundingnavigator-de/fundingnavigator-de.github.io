"""
Freigabe: veröffentlicht den zuletzt erzeugten Entwurf.

Wird vom Ablauf "Wochenüberblick veröffentlichen" gestartet, nachdem man Entwurf und
Prüfbericht angesehen hat. Erst dann
  - landen die Seiten im Ordner "wochenueberblick" der Webseite (GitHub Pages),
  - gehen Telegram-Nachrichten raus (falls Bot und Chat-IDs eingerichtet sind).

Unsichere Sätze sind im Entwurf schon vorsichtshalber gestrichen. Feld "Sätze behalten"
(Umgebungsvariable BEHALTEN, z. B. "1, 3"): Diese Satz-Nummern aus dem Prüfbericht werden wieder
aufgenommen und die Entwürfe neu erzeugt, bevor sie veröffentlicht werden.
"""

import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from digest import sende_telegram, erstelle_entwuerfe

BASIS = Path(__file__).resolve().parent
ENTWURF = BASIS / "ausgabe"
ZIEL = BASIS / "wochenueberblick"


RUECKMELDUNG = []  # erscheint nach dem Lauf direkt auf der Seite des Laufs


def melde(text):
    print(text)
    RUECKMELDUNG.append(text)


def behalte_saetze(eingabe):
    """Holt vorsichtshalber gestrichene Sätze zurück, deren Nummer im Feld „Sätze behalten“ steht."""
    nummern = {int(n) for n in re.findall(r"\d+", eingabe or "")}
    if not nummern:
        melde("- Vorsichtshalber gestrichene Sätze bleiben gestrichen.")
        return
    punkte = json.loads((ENTWURF / "pruefpunkte.json").read_text(encoding="utf-8"))
    daten = json.loads((ENTWURF / "analyse.json").read_text(encoding="utf-8"))
    nach_index = {a.get("index"): a for a in daten["analyse"]["meldungen"]}
    for p in punkte:
        if p["nr"] in nummern and p["index"] in nach_index:
            nach_index[p["index"]][p["feld"]] = p["satz"]
            melde(f"- Satz Nr. {p['nr']} wieder aufgenommen: „{p['satz']}“")
            nummern.discard(p["nr"])
    for n in sorted(nummern):
        melde(f"- ⚠️ Satz Nr. {n} gibt es im Prüfbericht nicht. Diese Nummer wurde ignoriert.")
    erstelle_entwuerfe(daten["meldungen"], daten["analyse"], daten.get("kw", ""))


def main():
    behalte_saetze(os.environ.get("BEHALTEN", ""))
    seiten = sorted(ENTWURF.glob("wochenueberblick_*.html"))
    if not seiten:
        print("! Kein Entwurf gefunden. Erst den Ablauf 'Wochen-Digest' laufen lassen.")
        return 1

    ZIEL.mkdir(exist_ok=True)
    profile = json.loads((BASIS / "config" / "profile.json").read_text(encoding="utf-8"))["profile"]
    namen = {"".join(c if c.isalnum() else "_" for c in p["name"]): p["name"] for p in profile}
    links = []
    for seite in seiten:
        shutil.copy(seite, ZIEL / seite.name)
        kurz = seite.stem.replace("wochenueberblick_", "")
        links.append(f'<li><a href="{seite.name}">{namen.get(kurz, kurz.replace("_", " "))}</a></li>')
    stand = datetime.now().strftime("%d.%m.%Y")
    (ZIEL / "index.html").write_text(
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'><title>Wochenüberblick</title>"
        "<link rel='stylesheet' href='https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap'>"
        "<style>:root{--bg:#fbfaf7;--ink:#222;--leise:#4a4a4a;--link:#0a4a8f}"
        "@media (prefers-color-scheme:dark){:root{--bg:#121417;--ink:#ececec;--leise:#c8c8c8;--link:#9cc8ff}}"
        "body{font:18px/1.6 'Atkinson Hyperlegible',Verdana,Arial,sans-serif;color:var(--ink);background:var(--bg);"
        "max-width:38rem;margin:0 auto;padding:32px 20px}a{color:var(--link)}.leise{color:var(--leise)}"
        "li{margin-bottom:.5rem}</style></head><body>"
        "<h1>Wochenüberblick Forschungsförderung</h1>"
        "<p>Jede Woche das Wichtigste aus Forschungs- und Förderpolitik: von DFG, Bund, EU, Ländern und Stiftungen, "
        "kurz zusammengefasst und eingeordnet.</p>"
        f"<p class='leise'>Neueste Ausgabe vom {stand}.</p>"
        "<h2>Welche Auswahl möchtest du lesen?</h2>"
        "<p>Jede Auswahl zeigt nur die Meldungen für bestimmte Ebenen, Bundesländer und Themen.</p>"
        f"<ul>{''.join(links)}</ul></body></html>", encoding="utf-8")
    melde(f"- {len(seiten)} Wochenüberblicke veröffentlicht. In etwa 2 Minuten sichtbar unter "
          "https://fundingnavigator-de.github.io/wochenueberblick/")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    fehler = 0
    for datei in sorted(ENTWURF.glob("telegram_*.json")):
        daten = json.loads(datei.read_text(encoding="utf-8"))
        if token and daten.get("chat_id"):
            try:
                sende_telegram(token, daten["chat_id"], daten["zeilen"])
                melde(f"- Telegram verschickt: {datei.stem}")
            except Exception as f:
                melde(f"- ⚠️ Telegram-Fehler bei {datei.stem}: {f}")
                fehler += 1
    if not token:
        melde("- Telegram noch nicht eingerichtet, daher nichts verschickt.")
    ziel = os.environ.get("GITHUB_STEP_SUMMARY")
    if ziel:
        with open(ziel, "a", encoding="utf-8") as f:
            f.write("# ✅ Veröffentlicht\n\n" + "\n".join(RUECKMELDUNG) + "\n")
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
