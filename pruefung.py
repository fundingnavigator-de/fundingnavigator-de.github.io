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
import os
import re
import time

FELDER = ["titel_de", "was", "warum", "bedeutung", "hintergrund"]

# (Muster, Ersatz, Erklärung) – feste Korrekturen
ERSETZUNGEN = [
    (r"\bUni-Forschende\b", "Forschende an Universitäten und Hochschulen", "„Uni-Forschende“ durch „Forschende an Universitäten und Hochschulen“ ersetzt"),
    (r"\bUni-Partner\b", "Partner an Universitäten und Hochschulen", "„Uni-Partner“ durch „Partner an Universitäten und Hochschulen“ ersetzt"),
    (r"\bUnis\b", "Universitäten und Hochschulen", "„Unis“ durch „Universitäten und Hochschulen“ ersetzt"),
    (r"\bUni\b", "Universität", "„Uni“ durch „Universität“ ersetzt"),
    (r"\bGene-Tech\b", "Gentechnik", "„Gene-Tech“ durch „Gentechnik“ ersetzt"),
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


BELEGFELDER = ["was", "warum", "bedeutung"]

ABKUERZUNG = re.compile(r"(?:\b(?:bzw|ca|Nr|Abs|Art|bspw|ggf|inkl|vgl|evtl|Mio|Mrd|Prof|Dr|Hrsg)\.|\b[A-Za-z]\.)$")


def saetze(text):
    """Zerlegt Text in Sätze, ohne bei Abkürzungen wie „z. B.“ oder „u. a.“ zu trennen."""
    teile, aktuell = [], ""
    for stueck in re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ„\"(0-9])", (text or "").strip()):
        aktuell = f"{aktuell} {stueck}".strip() if aktuell else stueck
        if not ABKUERZUNG.search(aktuell):
            teile.append(aktuell)
            aktuell = ""
    if aktuell:
        teile.append(aktuell)
    return [s for s in teile if s]


def _normal(text):
    """Vereinheitlicht Text für den wörtlichen Vergleich: Kleinschreibung, Leerzeichen,
    Anführungszeichen, Bindestriche und weiche Trennzeichen."""
    text = (text or "").lower().replace("\u00ad", "")
    for alt, neu in (("„", '"'), ("“", '"'), ("”", '"'), ("‚", "'"), ("‘", "'"), ("’", "'"),
                     ("–", "-"), ("—", "-"), ("‑", "-"), ("\u00a0", " ")):
        text = text.replace(alt, neu)
    return re.sub(r"\s+", " ", text).strip()


def zitat_gefunden(zitat, quelle):
    """True, wenn das Zitat wörtlich in der Quelle steht. Auslassungen ("...") sind erlaubt:
    dann muss jedes Teilstück (mindestens 15 Zeichen) für sich in der Quelle stehen."""
    zitat = _normal(zitat).strip(' "\'')
    if len(zitat) < 20:
        return False
    quelle = _normal(quelle)
    teile = [t.strip(' "\'.,;:') for t in re.split(r"\.\.\.|…", zitat)]
    teile = [t for t in teile if t]
    return bool(teile) and all(len(t) >= 15 and t in quelle for t in teile)


def pruefe_belege(meldungen, analyse, quelltext):
    """Stufe 1a, mechanisch: Jede Aussage in "was", "warum" und "bedeutung" braucht ein Zitat,
    das wörtlich in der Quelle steht. Sonst wird die Aussage gelöscht."""
    bericht = []
    for a in analyse.get("meldungen", []):
        i = a.get("index")
        if not isinstance(i, int) or not 0 <= i < len(meldungen):
            continue
        quelle = quelltext(meldungen[i])
        belege = a.get("belege") if isinstance(a.get("belege"), dict) else {}
        for feld in BELEGFELDER:
            if a.get(feld) and not zitat_gefunden(belege.get(feld, ""), quelle):
                bericht.append((i, feld, "gestrichen", f"vorher: „{a[feld]}“"))
                a[feld] = ""
    return bericht


ZIELGRUPPENWOERTER = r"(universit|hochschul|antragsberechtigt|richtet sich an|können sich bewerben|können anträge)"


def pruefe_hintergrund(meldungen, analyse, quelltext):
    """Stufe 1b, mechanisch: Der Hintergrund darf allgemein erklären, aber keine konkreten Angaben
    erfinden. Ein Satz fliegt raus, wenn er
      - eine Zahl enthält, die nicht in der Quelle steht, oder
      - eine Zielgruppe nennt (z. B. Universitäten, antragsberechtigt), die in der Quelle nicht vorkommt."""
    bericht = []
    for a in analyse.get("meldungen", []):
        i = a.get("index")
        if not isinstance(i, int) or not 0 <= i < len(meldungen) or not a.get("hintergrund"):
            continue
        quelle = _normal(quelltext(meldungen[i]))
        quelle_ziffern = re.sub(r"[.\s]", "", quelle)
        behalten = []
        for satz in saetze(a["hintergrund"]):
            n = _normal(satz)
            zahlen = [z.replace(".", "") for z in re.findall(r"\d[\d.]*\d|\d", n)]
            fremde_zahl = any(z not in quelle_ziffern for z in zahlen)
            treffer = re.findall(ZIELGRUPPENWOERTER, n)
            fremde_gruppe = any(w not in quelle for w in treffer)
            if fremde_zahl or fremde_gruppe:
                grund = "eine Zahl" if fremde_zahl else "eine Zielgruppe"
                bericht.append((i, "hintergrund", "gestrichen", f"vorher: „{satz}“"))
            else:
                behalten.append(satz)
        a["hintergrund"] = " ".join(behalten)
    return bericht


# Grundbegriffe, die Forschungsreferent:innen kennen: Erklärsätze dazu haben keinen Mehrwert
GRUNDBEGRIFFE = [  # nur allgemein Bekanntes; Begriffe der EU- bzw. nationalen Ebene dürfen erklärt werden
    "DFG", "Deutsche Forschungsgemeinschaft", "Deutschen Forschungsgemeinschaft",
    "EU-Kommission", "Europäische Kommission", "Kommission", "BMFTR", "Bundesministerium",
    "Förderrichtlinie", "Richtlinie", "Bekanntmachung", "Aktionsplan", "Start-ups", "Start-up", "Initiative",
]
_GRUND = "|".join(sorted((re.escape(b) for b in GRUNDBEGRIFFE), key=len, reverse=True))
ERKLAERSATZ = re.compile(
    rf"^(?:(?:Der|Die|Das|Ein|Eine)\s+)?(?:[\wÄÖÜäöüß-]+\s+){{0,3}}?(?:{_GRUND})\b(?:\s*\([^)]*\))?"
    rf"(?:\s+[\wÄÖÜäöüß-]+){{0,5}}?\s+"
    rf"(ist|sind|fördert|fördern|bündelt|bezeichnet|meint|steht für|legt|berät|beraten)\b")
FOLGESATZ = re.compile(r"^(Er|Sie|Es)\s+(ist|sind|gehört|fördert)\b")


def entferne_grundwissen(analyse):
    """Stufe 1c, mechanisch: Sätze im Hintergrund, die nur einen Grundbegriff erklären
    (z. B. „Die DFG ist die größte Forschungsförderorganisation …“), werden gestrichen.
    Bleibt nichts übrig, entfällt der Hintergrund ganz."""
    bericht = []
    for a in analyse.get("meldungen", []):
        if not a.get("hintergrund"):
            continue
        behalten, vorher_gestrichen = [], False
        for satz in saetze(a["hintergrund"]):
            gestrichen = bool(ERKLAERSATZ.search(satz)) or (vorher_gestrichen and bool(FOLGESATZ.search(satz)))
            vorher_gestrichen = gestrichen
            if gestrichen:
                bericht.append((a.get("index"), "hintergrund", "gestrichen",
                                f"Grundwissen ohne Mehrwert gelöscht: „{satz}“"))
            else:
                behalten.append(satz)
        a["hintergrund"] = " ".join(behalten)
    return bericht


VORSATZ = re.compile(r"^(?:Ziele?|Zweck|Grund|Kern|Hintergrund|Fazit|Folge|Bedeutung|Inhalt)\s*:\s*", re.I)


def regel_korrekturen(meldungen, analyse):
    """Stufe 1. Ändert die Analyse direkt und gibt die Einträge für den Prüfbericht zurück."""
    bericht = []
    # Eigene Vorsätze wie „Ziel:“ entfernen: Das Feld hat schon eine Überschrift („Warum wichtig:“)
    for a in analyse.get("meldungen", []):
        for feld in ("was", "warum", "bedeutung", "hintergrund"):
            text = a.get(feld) or ""
            neu = VORSATZ.sub("", text)
            if neu != text and neu:
                a[feld] = neu[0].upper() + neu[1:]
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
    for a in analyse.get("meldungen", []):
        for feld in ("warum", "bedeutung"):
            text = a.get(feld) or ""
            if text and len(re.findall(r"\w+", text)) < 4:
                bericht.append((a.get("index"), feld, "gestrichen", f"Zu kurz und ohne Aussage gelöscht: „{text}“"))
                a[feld] = ""
    for p in analyse.get("trend_punkte", []) or []:
        if isinstance(p, dict) and p.get("text"):
            for muster, ersatz, erklaerung in ERSETZUNGEN:
                neu = re.sub(muster, ersatz, p["text"])
                if neu != p["text"]:
                    bericht.append((None, "trend", "korrigiert", erklaerung))
                    p["text"] = neu
    return bericht


def ki_pruefung(meldungen, analyse, einstellungen, frage_llm, weiterlesen, portion=4, pause=25):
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
            original = f"\nOriginalseite: {m['volltext']}" if m.get("volltext") else ""
            bloecke.append(f"[{a['index']}] QUELLE – Titel: {m['titel']}\nText: {m['text']}{original}\n"
                           f"ZUSAMMENFASSUNG:\n{felder}\n  Mehr-dazu-Links: {links}")
        prompt = f"""Du bist Faktenprüfer für einen Wochenüberblick zur Forschungsförderung.
Prüfe jede Zusammenfassung streng gegen ihre Quelle (nur Titel und Text der Quelle zählen).

Die Quelle ist oft nur ein kurzer Anrisstext. Prüfe deshalb je Feld unterschiedlich streng:
- "titel_de" und "was": streng. Nur Fakten aus der Quelle (Zahlen, Fristen, wer antragsberechtigt ist,
  Laufzeit). Nicht belegte Fakten streichen.
- "bedeutung": Muss eine konkrete Folge für Universitäten, Hochschulen oder Forschende sein. Ein Argument
  oder eine Begründung des Absenders ist keine Folge: dann streichen. Konkrete Folgen nur, wenn die Quelle sie nennt (z. B. "zusätzliche Mittel",
  "profitieren", "können teilnehmen", "antragsberechtigt"). Sonst NICHT leer lassen, sondern vorsichtig
  umformulieren: "Auswirkungen noch offen; beobachten, ob ..." oder "Relevant für ..., falls ...".
- "warum": Einordnung in den größeren Zusammenhang ist erwünscht. Behalten, wenn sie allgemein
  bekannt und sachlich richtig ist (z. B. Ziel eines EU-Programms). Nur Falsches oder erfundene
  Zahlen streichen oder korrigieren.
- "hintergrund": Allgemeinwissen für Neulinge ist ausdrücklich erwünscht. Nur streichen oder
  korrigieren, was sachlich falsch ist oder der Quelle widerspricht.
- Nur kürzen, korrigieren oder streichen. Keine neuen Aussagen hinzufügen.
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

<<<WECHSELND>>>{chr(10).join(bloecke)}"""
        try:
            from digest import liste_aus_antwort, lies_index
            ergebnis = liste_aus_antwort(frage_llm(einstellungen, prompt), "pruefung")
            for p in ergebnis:
                if isinstance(p, dict):
                    p["index"] = lies_index(p.get("index"))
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


ABSCHNITT = {"titel_de": "Überschrift", "was": "Was", "warum": "Warum wichtig", "bedeutung": "Für die Praxis",
             "hintergrund": "Hintergrund", "trend": "Trend der Woche"}
# Für jede Warnung eine einfache Ja/Nein-Frage an die prüfende Person
PRUEFFRAGEN = {
    WARNUNGEN[0][1]: "Meint die Quelle hier wirklich nur Hochschulen, ohne Universitäten?",
    WARNUNGEN[1][1]: "Steht diese Folge so in der Originalquelle?",
}


def streiche_unsichere(bericht, analyse):
    """Sätze, bei denen die Prüfung unsicher bleibt, werden vorsichtshalber gestrichen.
    Gibt sie nummeriert zurück; beim Veröffentlichen kann man einzelne per Nummer zurückholen."""
    jetzt = {a.get("index"): a for a in analyse.get("meldungen", [])}
    punkte = []
    for index, feld, art, text in dict.fromkeys(bericht):
        if art != "markiert" or feld not in FELDER or index not in jetzt:
            continue
        satz = jetzt[index].get(feld, "")
        muster = next((m for m, erkl in WARNUNGEN if erkl == text), None)
        if not satz or (muster and not re.search(muster, satz)):
            continue
        if any(p["index"] == index and p["feld"] == feld for p in punkte):
            continue
        punkte.append({"nr": len(punkte) + 1, "index": index, "feld": feld, "satz": satz,
                       "frage": PRUEFFRAGEN.get(text, "Stimmt dieser Satz?")})
        jetzt[index][feld] = ""
    return punkte


def schreibe_bericht(pfad, meldungen, bericht, kw, analyse=None, pruefpunkte=None):
    """Stufe 3. Prüfbericht, so einfach wie möglich:
    1. Ampel: veröffentlichen ja/nein. 2. Nummerierte Sätze zum Lesen, je mit einer Ja/Nein-Frage.
    3. Was automatisch geändert wurde, in ganzen Sätzen (eingeklappt).
    Gibt die nummerierten Prüfpunkte zurück; beim Veröffentlichen kann man sie per Nummer streichen."""
    def e(t):
        return html.escape(str(t or ""))
    bericht = list(dict.fromkeys(bericht))
    jetzt = {a.get("index"): a for a in (analyse or {}).get("meldungen", [])}

    def titel(index):
        if not isinstance(index, int) or not 0 <= index < len(meldungen):
            return "Ganzer Wochenüberblick"
        return jetzt.get(index, {}).get("titel_de") or meldungen[index]["titel"]

    pruefpunkte = pruefpunkte or []

    ki_ausfall = any(f == "KI" and not isinstance(i, int) for i, f, a, _ in bericht if a == "fehler")
    leer = next((x for i, f, a, x in bericht if f == "LEER"), None)

    # --- 2. Was wurde automatisch geändert? In ganzen Sätzen ---
    aenderungen = {}
    for index, feld, art, text in bericht:
        if art in ("markiert", "hinweis") or (feld in ("KI", "LEER") and not isinstance(index, int)):
            continue
        ort = f"im Abschnitt „{ABSCHNITT[feld]}“" if feld in ABSCHNITT else ""
        text = str(text)
        if feld == "weiterlesen":
            satz = text.replace("passte nicht", "entfernt, weil er nicht zum Thema passte.")
        elif feld == "KI":
            satz = "Keine Zusammenfassung erstellt, die Meldung erscheint nur mit Titel. Veröffentlichen ist trotzdem möglich."
        elif art == "fehler":
            satz = f"Technischer Fehler: {text}"
        elif text.startswith("vorher: ") and art == "gestrichen":
            satz = f"Satz {ort} gelöscht, weil er sich nicht mit der Quelle belegen ließ: {text[8:]}"
        elif text.startswith("vorher: "):
            satz = f"Satz {ort} umformuliert, damit er zur Quelle passt. Vorher stand dort: {text[8:]}"
        else:
            satz = f"{text} {ort}."
        aenderungen.setdefault(titel(index), []).append(satz.strip())

    # Übersetzungen je Meldung zu einer Zeile zusammenfassen
    for k, saetze in aenderungen.items():
        orte = [s_[len("Ins Deutsche übersetzt im Abschnitt "):-1] for s_ in saetze if s_.startswith("Ins Deutsche übersetzt im Abschnitt")]
        if len(orte) > 1:
            rest = [s_ for s_ in saetze if not s_.startswith("Ins Deutsche übersetzt im Abschnitt")]
            aenderungen[k] = [f"Ins Deutsche übersetzt: {', '.join(orte)}."] + rest

    # Rückmeldung: Was nicht im Überblick steht, und warum
    eingeordnet = set()
    for x in (analyse or {}).get("meldungen", []):
        if isinstance(x.get("index"), int):
            eingeordnet.add(x["index"])
            if not x.get("relevant", True):
                aenderungen.setdefault(titel(x["index"]), []).append(
                    "Nicht in den Überblick aufgenommen: Die KI hat die Meldung als nicht relevant für "
                    "Forschungsförderung eingestuft (z. B. Veranstaltungsbericht, Personalie).")
    for i, m in enumerate(meldungen):
        if analyse and i not in eingeordnet:
            aenderungen.setdefault(m["titel"], []).append("Nicht in den Überblick aufgenommen: Die KI hat diese Meldung nicht eingeordnet.")

    modelle = (analyse or {}).get("modelle") or []
    kosten = (analyse or {}).get("kosten") or ""
    modellzeile_html = (f"<p style='color:var(--grau);font-size:.9rem;margin-top:2rem'>Sprachmodell dieses Laufs: "
                        f"{e(', '.join(modelle))}" + (f"<br>{e(kosten)}" if kosten else "") + "</p>") if modelle else ""

    # --- 3. Seite zusammensetzen ---
    n = len(pruefpunkte)
    if leer and not ki_ausfall:
        ampel = ("stopp", "⛔", "Nicht veröffentlichen. Der Entwurf ist leer.",
                 f"{leer} Das ist vermutlich ein Fehler, keine ruhige Woche. "
                 "Bitte den Ablauf „Wochen-Digest“ noch einmal starten. Bleibt es leer, Claude Bescheid geben.")
        ki_ausfall = True  # keine Veröffentlichungsanleitung zeigen
    elif ki_ausfall:
        grund = next((str(x) for i, f, art_, x in bericht if f == "KI" and not isinstance(i, int)), "")
        grund = grund.split("Grund: ", 1)[-1].split(". Nicht veröffentlichen")[0] if "Grund: " in grund else ""
        ampel = ("stopp", "⛔", "Nicht veröffentlichen.",
                 "Die KI hat in diesem Lauf nicht geantwortet. Der Entwurf enthält nur Überschriften."
                 + (f" Grund: {grund}." if grund else "")
                 + " Ist der Grund ein Schlüssel- oder Tarifproblem, erst das beheben, sonst den Lauf später neu starten.")
    elif n:
        ampel = ("ok", "✅", "Du kannst veröffentlichen.",
                 ("Ein unsicherer Satz wurde vorsichtshalber gestrichen. Du musst nur etwas tun, wenn er doch stimmt."
                  if n == 1 else
                  f"{n} unsichere Sätze wurden vorsichtshalber gestrichen. Du musst nur etwas tun, wenn einer davon doch stimmt."))
    else:
        ampel = ("ok", "✅", "Du kannst veröffentlichen.", "Die Prüfung hat nichts gefunden, was du ansehen musst.")
    teile = [f"<div class='ampel {ampel[0]}'><span class='symbol' aria-hidden='true'>{ampel[1]}</span>"
             f"<div><p class='gross'>{ampel[2]}</p><p>{ampel[3]}</p></div></div>"]

    if not ki_ausfall:
        teile.append(
            "<h2>So veröffentlichst du</h2><p>In GitHub oben auf <b>Actions</b>, links auf "
            "<b>Wochenüberblick veröffentlichen</b>, rechts auf <b>Run workflow</b>, dann auf den grünen Knopf "
            "<b>Run workflow</b>.</p>")
    if n and not ki_ausfall:
        teile.append("<h2>" + ("Dieser Satz wurde vorsichtshalber gestrichen" if n == 1
                               else "Diese Sätze wurden vorsichtshalber gestrichen") + "</h2>"
                     "<p>Grund: Die Prüfung konnte nicht sicher erkennen, ob die Quelle das so sagt.</p>")
        for p in pruefpunkte:
            m = meldungen[p["index"]] if isinstance(p["index"], int) else {}
            link = f" <a href='{e(m.get('link'))}'>Quelle öffnen</a>" if m.get("link") else ""
            teile.append(
                f"<section class='satz'><p class='nr'>Satz Nr. {p['nr']}</p>"
                f"<blockquote>{e(p['satz'])}</blockquote>"
                f"<p class='herkunft'>Aus der Meldung „{e(titel(p['index']))}“, Abschnitt „{e(ABSCHNITT.get(p['feld'], p['feld']))}“</p>"
                f"<p class='frage'><b>Stimmt der Satz doch?</b>{link}<br>Dann beim Veröffentlichen ins Feld "
                f"<b>Sätze behalten</b> die Nummer <b>{p['nr']}</b> eintragen. Sonst nichts tun.</p>"
                "</section>")

    if aenderungen:
        anzahl = sum(len(v) for v in aenderungen.values())
        teile.append(f"<details><summary>Was die Prüfung schon selbst korrigiert hat ({anzahl}). "
                     "Nur zur Info, du musst nichts tun.</summary>")
        for t, saetze in aenderungen.items():
            teile.append(f"<h3>{e(t)}</h3><ul>" + "".join(f"<li>{e(x)}</li>" for x in saetze) + "</ul>")
        teile.append("</details>")

    stil = """
:root{--bg:#fbfaf7;--text:#1f1f1f;--grau:#5a5a5a;--karte:#fff;--linie:#dedad2;--blau:#0a4a8f;--blau-bg:#eef4fb;--gelb-bg:#fff4e0;--stopp-bg:#f6e8e8}
@media (prefers-color-scheme:dark){:root{--bg:#1b1b1d;--text:#ececec;--grau:#b5b5b5;--karte:#252528;--linie:#3a3a3e;--blau:#8cb8f0;--blau-bg:#1e2a3a;--gelb-bg:#3a2e14;--stopp-bg:#3a2222}}
body{font:18px/1.6 "Atkinson Hyperlegible",Verdana,Arial,sans-serif;color:var(--text);background:var(--bg);max-width:40rem;margin:0 auto;padding:28px 16px}
h1{font-size:1.5rem;margin:0 0 1rem}h2{font-size:1.2rem;margin:2rem 0 .7rem}h3{font-size:1rem;margin:1.2rem 0 .3rem}
a{color:var(--blau)}
.ampel{display:flex;gap:14px;align-items:flex-start;padding:16px 18px;border-radius:12px}
.ampel.ok{background:var(--blau-bg)}.ampel.lesen{background:var(--gelb-bg)}.ampel.stopp{background:var(--stopp-bg)}
.ampel p{margin:0}.ampel .gross{font-size:1.25rem;font-weight:700;margin-bottom:.2rem}.symbol{font-size:1.8rem;line-height:1}
.schritte{padding-left:1.4rem}.schritte li{margin-bottom:.5rem}
.satz{background:var(--karte);border:1px solid var(--linie);border-radius:12px;padding:14px 18px;margin:0 0 14px}
.nr{margin:0;font-weight:700;color:var(--grau);font-size:.9rem}
blockquote{margin:.4rem 0 .6rem;font-size:1.15rem;font-weight:700}
.frage{margin:.6rem 0 0}.herkunft{margin:0;color:var(--grau);font-size:.9rem}
.intro{color:var(--grau);margin:-.4rem 0 1.2rem}
.wahl{display:flex;flex-wrap:wrap;gap:8px;margin-top:.8rem}
.wahl p{flex:1 1 13rem;margin:0;padding:8px 12px;border:1px solid var(--linie);border-radius:8px;font-size:.95rem}
.satz .nr{display:inline-block;background:var(--gelb-bg);color:var(--text);padding:2px 10px;border-radius:99px}
details{margin-top:2rem;border-top:1px solid var(--linie);padding-top:.8rem}summary{cursor:pointer;font-weight:700}
details li{margin-bottom:.4rem;color:var(--grau)}
"""
    pfad.write_text(
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>Prüfbericht KW {kw}</title>"
        "<link href='https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap' rel='stylesheet'>"
        f"<style>{stil}</style></head><body><h1>Prüfbericht Wochenüberblick, KW {kw}</h1>"
        "<p class='intro'>Die KI hat den Wochenüberblick geschrieben und danach selbst geprüft. "
        "Diese Seite zeigt dir, ob du veröffentlichen kannst und was die Prüfung geändert hat.</p>"
        + "".join(teile) + modellzeile_html + "</body></html>",
        encoding="utf-8")

    kurz = [f"# {ampel[1]} {ampel[2]}", "", ampel[3], ""]
    if modelle:
        kurz += [f"Sprachmodell: {', '.join(modelle)}  ", (analyse or {}).get("kosten") or "", ""]
    if not ki_ausfall:
        kurz += ["**So veröffentlichst du:** oben auf *Actions*, links auf *Wochenüberblick veröffentlichen*, "
                 "rechts auf *Run workflow*, dann auf den grünen Knopf *Run workflow*.", ""]
    if n and not ki_ausfall:
        kurz += ["## " + ("Vorsichtshalber gestrichen" ), ""]
        for p in pruefpunkte:
            m = meldungen[p["index"]] if isinstance(p["index"], int) else {}
            kurz += [f"**Satz Nr. {p['nr']}:** {p['satz']}  ",
                     f"Aus: „{titel(p['index'])}“ ({ABSCHNITT.get(p['feld'], p['feld'])}) · [Quelle öffnen]({m.get('link', '')})", ""]
        kurz += ["Stimmt ein Satz doch, beim Veröffentlichen seine Nummer ins Feld „Sätze behalten“ eintragen. Sonst nichts tun.", ""]
    kurz += ["Vollständiger Prüfbericht und Entwürfe: unten auf dieser Seite unter „Artifacts“ → „entwurf“."]
    zusammenfassung = os.environ.get("GITHUB_STEP_SUMMARY")
    if zusammenfassung:
        with open(zusammenfassung, "a", encoding="utf-8") as f:
            f.write("\n".join(kurz) + "\n")
    return pruefpunkte
