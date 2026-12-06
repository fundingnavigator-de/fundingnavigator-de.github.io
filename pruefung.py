"""
Qualitätsprüfung für den Wochenüberblick

Drei Stufen:
  1. Feste Regeln im Code (zuverlässig, weil kein Sprachmodell beteiligt):
     Begriffe wie "Uni" oder "Universitäten" allein werden korrigiert, Mischwörter markiert.
  2. Zweiter Prüfdurchgang mit dem Sprachmodell: Jede Zusammenfassung wird gegen ihre
     Quelle gelesen. Nicht belegte Aussagen werden gestrichen oder korrigiert, unpassende
     "Mehr dazu"-Links entfernt.
  3. Prüfbericht: Alles, was geändert oder markiert wurde, steht in ausgabe/pruefbericht.html.
     Den Bericht überfliegt man vor der Freigabe.
"""

import html
import re
import time

FELDER = ["titel_de", "was", "warum", "bedeutung", "hintergrund"]

# (Muster, Ersatz, Erklärung) – feste Korrekturen
ERSETZUNGEN = [
    (r"\bUni-Forschende\b", "Forschende an Universitäten und Hochschulen", "„Uni-Forschende“ ersetzt"),
    (r"\bUni-Partner\b", "Partner an Universitäten und Hochschulen", "„Uni-Partner“ ersetzt"),
    (r"\bUnis\b", "Universitäten und Hochschulen", "„Unis“ ersetzt"),
    (r"\bUni\b", "Universität", "„Uni“ ersetzt"),
    (r"\bGene-Tech\b", "Gentechnik", "„Gene-Tech“ ersetzt"),
    # "Universitäten" ohne "und Hochschulen" direkt dahinter
    (r"\bUniversitäten\b(?! und Hochschulen)(?!\s*,\s*Hochschulen)", "Universitäten und Hochschulen",
     "„Universitäten“ zu „Universitäten und Hochschulen“ ergänzt"),
]
# Nur markieren, nicht automatisch ändern
WARNUNGEN = [
    (r"(?<!Universitäten und )\bHochschulen\b", "„Hochschulen“ ohne „Universitäten“ – prüfen"),
    (r"\b(profitieren|erhalten Zugang|zusätzliche Fördermittel|können sich beteiligen|können mitwirken)\b",
     "Mögliche Folgenbehauptung – prüfen, ob die Quelle das hergibt"),
]


def regel_korrekturen(meldungen, analyse):
    """Stufe 1. Ändert die Analyse direkt und gibt die Einträge für den Prüfbericht zurück."""
    bericht = []
    for a in analyse.get("meldungen", []):
        for feld in FELDER:
            text = a.get(feld)
            if not text:
                continue
            for muster, ersatz, erklaerung in ERSETZUNGEN:
                neu = re.sub(muster, ersatz, text)
                if neu != text:
                    bericht.append((a.get("index"), feld, "korrigiert", erklaerung))
                    text = neu
            a[feld] = text
            for muster, erklaerung in WARNUNGEN:
                if re.search(muster, text):
                    bericht.append((a.get("index"), feld, "markiert", erklaerung))
    for p in analyse.get("trend_punkte", []) or []:
        if isinstance(p, dict) and p.get("text"):
            for muster, ersatz, erklaerung in ERSETZUNGEN:
                neu = re.sub(muster, ersatz, p["text"])
                if neu != p["text"]:
                    bericht.append((None, "trend", "korrigiert", erklaerung))
                    p["text"] = neu
    return bericht


def ki_pruefung(meldungen, analyse, einstellungen, frage_llm, weiterlesen, portion=6, pause=25):
    """Stufe 2. Lässt jede Zusammenfassung gegen ihre Quelle prüfen."""
    bericht = []
    nach_id = {w["id"]: w for w in weiterlesen}
    zu_pruefen = [a for a in analyse.get("meldungen", [])
                  if isinstance(a.get("index"), int) and 0 <= a["index"] < len(meldungen) and a.get("relevant", True)]

    for start in range(0, len(zu_pruefen), portion):
        if start:
            time.sleep(pause)
        teil = zu_pruefen[start:start + portion]
        bloecke = []
        for a in teil:
            m = meldungen[a["index"]]
            links = "; ".join(f"{i}: {nach_id[i]['titel']}" for i in a.get("weiterlesen", []) if i in nach_id) or "keine"
            felder = "\n".join(f"  {f}: {a.get(f, '')}" for f in FELDER if a.get(f))
            bloecke.append(f"[{a['index']}] QUELLE – Titel: {m['titel']}\nText: {m['text']}\n"
                           f"ZUSAMMENFASSUNG:\n{felder}\n  Mehr-dazu-Links: {links}")
        prompt = f"""Du bist Faktenprüfer für einen Wochenüberblick zur Forschungsförderung.
Prüfe jede Zusammenfassung streng gegen ihre Quelle (nur Titel und Text der Quelle zählen).

Regeln:
- Aussagen, die die Quelle nicht hergibt, streichen oder so korrigieren, dass sie belegt sind.
  Das gilt besonders für behauptete Folgen ("profitieren", "zusätzliche Mittel", "können mitwirken").
- Allgemeines Hintergrundwissen im Feld "hintergrund" ist erlaubt, wenn es sicher stimmt.
- Stil und Länge beibehalten. Immer "Universitäten und Hochschulen", nie "Uni".
- Mehr-dazu-Links: nur behalten, wenn die verlinkte Seite genau das Thema der Meldung vertieft.
  Eine allgemeine Übersichtsseite zu einer Meldung über ein Einzelthema ist NICHT passend.
  Im Zweifel streichen.

Antworte nur mit JSON:
{{"pruefung": [{{
  "index": <Nummer>,
  "korrekturen": {{"<feld>": "<neuer Text, oder leerer Text zum Streichen>"}},
  "links_behalten": ["ids"],
  "hinweis": "kurz, was geändert wurde oder was unsicher ist; leer, wenn alles stimmt"
}}]}}
Nur Felder in "korrekturen" aufnehmen, die sich ändern.

{chr(10).join(bloecke)}"""
        try:
            ergebnis = frage_llm(einstellungen, prompt).get("pruefung", [])
        except Exception as fehler:
            bericht.append((None, "prüfung", "fehler", f"Prüfdurchgang für eine Portion fehlgeschlagen: {fehler}"))
            continue

        nach_index = {a["index"]: a for a in teil}
        for p in ergebnis:
            a = nach_index.get(p.get("index"))
            if not a:
                continue
            for feld, neu in (p.get("korrekturen") or {}).items():
                if feld in FELDER and neu != a.get(feld):
                    alt = a.get(feld, "")
                    a[feld] = neu
                    bericht.append((a["index"], feld, "gestrichen" if not neu else "korrigiert",
                                    f"vorher: „{alt}“"))
            if "links_behalten" in p:
                behalten = [i for i in a.get("weiterlesen", []) if i in (p.get("links_behalten") or [])]
                for i in a.get("weiterlesen", []):
                    if i not in behalten:
                        bericht.append((a["index"], "weiterlesen", "gestrichen",
                                        f"Link „{nach_id.get(i, {}).get('titel', i)}“ passte nicht"))
                a["weiterlesen"] = behalten
            if p.get("hinweis"):
                bericht.append((a["index"], "gesamt", "hinweis", p["hinweis"]))
        print(f"   Prüfung {start + 1}-{start + len(teil)} abgeschlossen")
    return bericht


def schreibe_bericht(pfad, meldungen, bericht, kw):
    """Stufe 3. Prüfbericht als HTML-Seite."""
    def e(t):
        return html.escape(str(t or ""))
    bericht = list(dict.fromkeys(bericht))  # doppelte Einträge (zweiter Regeldurchlauf) nur einmal
    farben = {"korrigiert": "#0a4a8f", "gestrichen": "#6b3f00", "markiert": "#6b3f00", "hinweis": "#4a4a4a", "fehler": "#8a0000"}
    zeilen = []
    for index, feld, art, text in bericht:
        titel = meldungen[index]["titel"] if isinstance(index, int) and 0 <= index < len(meldungen) else "–"
        zeilen.append(f"<tr><td>{e(titel)}</td><td>{e(feld)}</td>"
                      f"<td style='color:{farben.get(art, '#222')};font-weight:700'>{e(art)}</td><td>{e(text)}</td></tr>")
    markiert = sum(1 for b in bericht if b[2] in ("markiert", "fehler"))
    kopf = (f"<p><strong>{len(bericht)} Einträge</strong>, davon <strong>{markiert}</strong> zum Nachsehen "
            "(markiert oder Fehler). Korrekturen und Streichungen sind bereits im Entwurf umgesetzt.</p>")
    inhalt = ("<table><tr><th>Meldung</th><th>Feld</th><th>Art</th><th>Details</th></tr>" + "".join(zeilen) + "</table>"
              if zeilen else "<p>Keine Auffälligkeiten.</p>")
    pfad.write_text(
        "<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>Prüfbericht KW {kw}</title><style>body{{font:16px/1.5 Verdana,Arial,sans-serif;color:#222;background:#fbfaf7;"
        "max-width:60rem;margin:0 auto;padding:24px 16px}}table{{border-collapse:collapse;width:100%}}"
        "td,th{{border-bottom:1px solid #ccc;padding:6px;text-align:left;vertical-align:top}}</style></head>"
        f"<body><h1>Prüfbericht Wochenüberblick, KW {kw}</h1>{kopf}{inhalt}</body></html>",
        encoding="utf-8")
