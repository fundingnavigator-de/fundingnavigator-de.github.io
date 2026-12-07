"""
Wochenüberblick Forschungsförderung – Prototyp

Ablauf:
  1. RSS-Feeds aus config/quellen.json einlesen (nur Meldungen der letzten 7 Tage)
  2. Einmal pro Woche alle Meldungen mit einem Sprachmodell (Standard: Groq,
     umschaltbar auf Gemini oder OpenRouter, jeweils Gratiskontingent) einordnen: Themen, "Was / Warum wichtig / Was heißt
     das für mich", Hintergrund für neue Kolleginnen und Kollegen, Trend der Woche
  3. Für jedes Profil aus config/profile.json einen eigenen Digest zusammensetzen
     (nach Themen und Bundesland gefiltert)
  4. Digest als HTML-Datei in den Ordner "ausgabe" schreiben und, falls
     eingerichtet, per Telegram verschicken

Ohne API-Schlüssel läuft das Skript trotzdem: Es listet die Meldungen dann ohne
KI-Zusammenfassung auf. So lässt sich alles kostenlos und risikolos testen.

Umgebungsvariablen (bei GitHub unter Settings > Secrets eintragen):
  LLM_ANBIETER        groq (Standard), gemini oder openrouter
  GROQ_API_KEY        Schlüssel für Groq        (bei LLM_ANBIETER=groq)
  GEMINI_API_KEY      Schlüssel für Gemini      (bei LLM_ANBIETER=gemini)
  OPENROUTER_API_KEY  Schlüssel für OpenRouter  (bei LLM_ANBIETER=openrouter)
  LLM_MODELL          anderes Modell als der Standard des Anbieters (optional)
  TELEGRAM_BOT_TOKEN  Token des Telegram-Bots (optional)
  TAGE                Zeitraum in Tagen, Standard: 7
"""

import calendar
import html
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests
import re
from html.parser import HTMLParser

BASIS = Path(__file__).resolve().parent
CONFIG = BASIS / "config"
AUSGABE = BASIS / "ausgabe"

TAGE = int(os.environ.get("TAGE", "7"))
MAX_MELDUNGEN = 80  # Obergrenze, damit die Woche im Gratiskontingent bleibt
EBENEN_REIHENFOLGE = ["EU", "Bund", "Land", "Stiftung"]


# ---------------------------------------------------------------------------
# 1. Feeds einlesen
# ---------------------------------------------------------------------------

def lade_json(name):
    with open(CONFIG / name, encoding="utf-8") as f:
        return json.load(f)


def sammle_meldungen(quellen):
    grenze = time.time() - TAGE * 86400
    meldungen, gesehen = [], set()

    for quelle in quellen:
        try:
            feed = feedparser.parse(
                quelle["url"],
                request_headers={"User-Agent": "Mozilla/5.0 (Digest-Prototyp)"},
            )
        except Exception as fehler:  # ein kaputter Feed soll nicht alles stoppen
            print(f"  ! {quelle['name']}: {fehler}")
            continue

        if feed.bozo and not feed.entries:
            print(f"  ! {quelle['name']}: Feed nicht lesbar ({feed.bozo_exception})")
            continue

        anzahl = 0
        for eintrag in feed.entries:
            link = eintrag.get("link", "")
            if not link or link in gesehen:
                continue
            datum = eintrag.get("published_parsed") or eintrag.get("updated_parsed")
            zeitpunkt = calendar.timegm(datum) if datum else None
            if zeitpunkt and zeitpunkt < grenze:
                continue
            gesehen.add(link)
            meldungen.append({
                "titel": eintrag.get("title", "(ohne Titel)").strip(),
                "link": link,
                "text": bereinige(eintrag.get("summary", ""))[:900],
                "datum": datetime.fromtimestamp(zeitpunkt, timezone.utc).strftime("%d.%m.%Y") if zeitpunkt else "",
                "zeitpunkt": zeitpunkt or 0,
                "quelle": quelle["name"],
                "ebene": quelle["ebene"],
                "bundeslaender": quelle.get("bundeslaender", []),
                "standard_thema": quelle.get("standard_thema", "strategie"),
                "kurzname": quelle.get("kurzname", quelle["name"]),
                "standard_art": quelle.get("standard_art", "inhalt"),
            })
            anzahl += 1
        print(f"  {quelle['name']}: {anzahl} neue Meldungen")

    meldungen.sort(key=lambda m: m["zeitpunkt"], reverse=True)
    return entferne_dubletten(meldungen)[:MAX_MELDUNGEN]


def entferne_dubletten(meldungen):
    """Dieselbe Nachricht aus zwei Feeds (z. B. DFG-Pressemitteilung und DFG-Informationen) nur einmal.
    Erkannt über stark überlappende Titelwörter beim selben Absender."""
    def woerter(t):
        return {w for w in re.findall(r"\w{6,}", t.lower())}
    behalten = []
    for m in meldungen:
        w = woerter(m["titel"])
        doppelt = False
        for b in behalten:
            if b.get("kurzname") != m.get("kurzname"):
                continue
            wb = woerter(b["titel"])
            gemeinsam = len(w & wb)
            nah = abs(m.get("zeitpunkt", 0) - b.get("zeitpunkt", 0)) <= 3 * 86400
            if nah and gemeinsam >= 2 and gemeinsam / min(len(w), len(wb)) >= 0.5:
                if len(m["text"]) > len(b["text"]):  # die ausführlichere Fassung behalten
                    b.update(m)
                doppelt = True
                break
        if not doppelt:
            behalten.append(m)
    return behalten


def bereinige(text):
    """Entfernt HTML-Tags aus Feed-Texten."""
    import re
    text = re.sub(r"<[^>]+>", " ", text or "")
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


VOLLTEXT_ZEICHEN = int(os.environ.get("VOLLTEXT_ZEICHEN", "2500"))  # passt in die Gratisgrenzen


class _Haupttext(HTMLParser):
    """Sammelt den Fließtext einer Webseite: Absätze, Listenpunkte, Zwischenüberschriften.
    Navigation, Kopf- und Fußbereich, Skripte und Seitenleisten werden übersprungen."""
    UEBERSPRINGEN = {"script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg"}
    TEXTBLOECKE = {"p", "li", "h1", "h2", "h3", "h4", "td", "dd", "blockquote"}

    def __init__(self):
        super().__init__()
        self.tiefe_aus = 0
        self.im_block = 0
        self.bloecke, self.aktuell = [], []

    def handle_starttag(self, tag, attrs):
        if tag in self.UEBERSPRINGEN:
            self.tiefe_aus += 1
        elif tag in self.TEXTBLOECKE:
            self.im_block += 1

    def handle_endtag(self, tag):
        if tag in self.UEBERSPRINGEN and self.tiefe_aus:
            self.tiefe_aus -= 1
        elif tag in self.TEXTBLOECKE and self.im_block:
            self.im_block -= 1
            if not self.im_block:
                text = re.sub(r"\s+", " ", " ".join(self.aktuell)).strip()
                if len(text) >= 40:
                    self.bloecke.append(text)
                self.aktuell = []

    def handle_data(self, data):
        if self.im_block and not self.tiefe_aus:
            self.aktuell.append(data)


def lade_volltext(url):
    """Liest den Haupttext der verlinkten Originalseite. Leerer Text, wenn das nicht klappt."""
    try:
        antwort = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (Wochenueberblick-Prototyp)"})
        if antwort.status_code != 200 or "html" not in antwort.headers.get("Content-Type", ""):
            return ""
        leser = _Haupttext()
        leser.feed(antwort.text)
        gesehen, teile = set(), []
        for b in leser.bloecke:  # doppelte Bausteine (z. B. Cookie-Hinweise) nur einmal
            if b not in gesehen:
                gesehen.add(b)
                teile.append(b)
        text = " ".join(teile)[:VOLLTEXT_ZEICHEN]
        # Schutzseiten gegen Bots (Browser-Prüfung, Captcha) sind kein Inhalt
        if re.search(r"verifying your browser|just a moment|enable javascript|captcha|access denied", text[:300], re.I):
            return ""
        return text
    except Exception:
        return ""


def lade_volltexte(meldungen):
    erfolg = 0
    for m in meldungen:
        m["volltext"] = lade_volltext(m["link"])
        erfolg += bool(m["volltext"])
    print(f"   Originalseite gelesen bei {erfolg} von {len(meldungen)} Meldungen")


def quelltext(m):
    """Alles, was als Beleg zählt: Titel, Feed-Text und Text der Originalseite."""
    return " ".join([m.get("titel", ""), m.get("text", ""), m.get("volltext", "")])


# ---------------------------------------------------------------------------
# 2. Einordnen – mit KI oder einfach nach Quelle
# ---------------------------------------------------------------------------

def einfache_analyse(meldungen):
    return {
        "top": [],
        "trend_punkte": [],
        "meldungen": [
            {"index": i, "themen": [m["standard_thema"]], "relevant": True, "art": m["standard_art"]}
            for i, m in enumerate(meldungen)
        ],
    }


# Welches Sprachmodell? Alle Anbieter unten sprechen dieselbe Schnittstelle
# ("OpenAI-kompatibel"). Ein Wechsel braucht nur LLM_ANBIETER und den passenden Schlüssel.
ANBIETER = {
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "modell": "openai/gpt-oss-120b",
        "schluessel": "GROQ_API_KEY",
        "pause": 25,   # Gratisgrenze: wenige tausend Wörter pro Minute
    },
    "claude": {       # Anthropic, kostenpflichtig (Guthaben in der Anthropic Console)
        "url": "https://api.anthropic.com/v1/messages",
        "modell": "auto:sonnet",   # jeweils neuestes aktives Sonnet-Modell (aus der Modellliste von Anthropic)
        "ersatz": "claude-sonnet-5-5",
        "schluessel": "ANTHROPIC_API_KEY",
        "pause": 2,
    },
    "claude-haiku": {  # Anthropic, kleineres und deutlich günstigeres Modell
        "url": "https://api.anthropic.com/v1/messages",
        "modell": "auto:haiku",    # jeweils neuestes aktives Haiku-Modell
        "ersatz": "claude-haiku-5-5",
        "schluessel": "ANTHROPIC_API_KEY",
        "pause": 2,
    },
    "mistral": {      # Mistral AI, Paris; Server in der EU
        "url": "https://api.mistral.ai/v1/chat/completions",
        "modell": "mistral-medium-latest",
        "schluessel": "MISTRAL_API_KEY",
        "pause": 3,    # Gratisstufe: 1 Anfrage pro Sekunde, sehr großes Volumen
    },
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "modell": "gemini-flash-latest",   # Sammelname von Google: zeigt immer auf das neueste Flash-Modell
        "pause": 15,
        "schluessel": "GEMINI_API_KEY",
    },
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "modell": "openai/gpt-oss-120b:free",
        "schluessel": "OPENROUTER_API_KEY",
    },
}
PORTION = int(os.environ.get("LLM_PORTION", "4"))      # Meldungen pro Anfrage
_STANDARD_PAUSE = ANBIETER.get(os.environ.get("LLM_ANBIETER", "groq").strip().lower(), {}).get("pause", 25)
PAUSE = int(os.environ.get("LLM_PAUSE", "") or _STANDARD_PAUSE)  # Sekunden zwischen Anfragen (Gratisgrenzen)


FEHLENDES_SECRET = ""


def llm_einstellungen():
    """Liefert (url, modell, schluessel) oder None, wenn kein Schlüssel hinterlegt ist."""
    name = os.environ.get("LLM_ANBIETER", "groq").strip().lower()
    a = ANBIETER.get(name)
    if not a:
        print(f"   ! Unbekannter Anbieter '{name}', erlaubt: {', '.join(ANBIETER)}")
        return None
    schluessel = os.environ.get(a["schluessel"], "").strip()
    if not schluessel:
        global FEHLENDES_SECRET
        FEHLENDES_SECRET = a["schluessel"]
        print(f"   ! Das GitHub-Secret {a['schluessel']} ist leer oder fehlt (Anbieter: {name})")
        return None
    modell = os.environ.get("LLM_MODELL", "").strip() or a["modell"]
    if modell.startswith("auto:"):
        modell = neuestes_claude_modell(modell[5:], schluessel) or a.get("ersatz", modell[5:])
    return a["url"], modell, schluessel


def neuestes_claude_modell(linie, schluessel):
    """Fragt bei Anthropic die Modellliste ab (neueste zuerst) und nimmt das erste aktive Modell
    der gewünschten Linie (sonnet, haiku, opus). Klappt das nicht, gilt das Ersatzmodell."""
    try:
        antwort = requests.get("https://api.anthropic.com/v1/models", params={"limit": 100}, timeout=30,
                               headers={"x-api-key": schluessel, "anthropic-version": "2023-06-01"})
        antwort.raise_for_status()
        for m in antwort.json().get("data", []):
            if m.get("line") == linie and m.get("lifecycle", "active") == "active":
                print(f"   Neuestes {linie}-Modell laut Anthropic: {m['id']}")
                return m["id"]
    except Exception as fehler:
        print(f"   ! Modellliste nicht abrufbar ({fehler}), nehme Ersatzmodell")
    return None


ABGELEHNT = {}  # Modell -> Einstellungen, die es ablehnt (z. B. "temperature")
GRENZ_TREFFER = [0]  # wie oft im ganzen Lauf eine Mengengrenze (429) kam
GENUTZTE_MODELLE = set()  # welche Modelle tatsächlich geantwortet haben (für den Prüfbericht)
VERBRAUCH = {}            # Modell -> [Eingabe-Tokens, Ausgabe-Tokens, Anfragen]

# US-Dollar je 1 Million Tokens (Eingabe, Ausgabe). Quelle: Preisliste von Anthropic, Stand Dez. 2026.
# Gilt für die ganze Modelllinie; ändert Anthropic die Preise, hier anpassen.
# Dritter Wert: Faktor für Lesen aus dem Zwischenspeicher. Speichern kostet das 1,25-Fache der Eingabe.
PREISE = {
    "claude-opus": (4.00, 20.00, 0.10),
    "claude-sonnet": (2.00, 10.00, 0.05),
    "claude-haiku": (0.10, 0.50, 0.10),   # bis 100.000 Tokens pro Anfrage; unsere Anfragen liegen weit darunter
}
PREISSTAND = "Preisliste Anthropic, Stand Dez. 2026"


def tausender(n):
    return f"{n:,}".replace(",", ".")


def dezimal(x):
    return f"{x:.2f}".replace(".", ",")


def kosten_text():
    """Kurze Zeile für den Prüfbericht: Anfragen, Tokens und geschätzte Kosten des Laufs."""
    if not VERBRAUCH:
        return ""
    teile, summe, bekannt = [], 0.0, True
    gespart = 0.0
    for modell, werte in sorted(VERBRAUCH.items()):
        ein, aus, n, schreiben, lesen = (list(werte) + [0, 0])[:5]
        preis = next((p for k, p in PREISE.items() if modell.startswith(k)), None)
        if preis:
            summe += (ein + schreiben * 1.25 + lesen * preis[2]) / 1e6 * preis[0] + aus / 1e6 * preis[1]
            gespart += lesen * (1 - preis[2]) / 1e6 * preis[0] - schreiben * 0.25 / 1e6 * preis[0]
        elif modell.startswith(("claude", "gpt-4", "gpt-5", "o1", "o3")):
            bekannt = False  # kostenpflichtig, aber kein Preis hinterlegt
        ein += schreiben + lesen
        teile.append(f"{n} Anfragen, {tausender(ein)} Tokens Eingabe, {tausender(aus)} Tokens Ausgabe")
    if not bekannt:
        kosten = "Kosten unbekannt (kein Preis hinterlegt)"
    elif summe == 0:
        kosten = "Kosten: 0 US-Dollar (kostenlose Stufe)"
    else:
        monat = summe * 52 / 12
        kosten = (f"Kosten dieses Laufs: ca. {dezimal(summe)} US-Dollar, bei wöchentlichem Lauf ca. {dezimal(monat)} "
                  f"US-Dollar im Monat ({PREISSTAND})")
        if gespart > 0.005:
            kosten += f". Durch Zwischenspeicher gespart: ca. {dezimal(gespart)} US-Dollar"
    return "; ".join(teile) + ". " + kosten


TRENNER = "<<<WECHSELND>>>"  # alles davor ist bei jeder Anfrage gleich und kann zwischengespeichert werden


class AnbieterGesperrt(RuntimeError):
    """Schlüssel ungültig, kein Tarif/Guthaben oder Modell unbekannt: Wiederholen ist zwecklos."""


def frage_llm(einstellungen, prompt):
    """Fragt das Sprachmodell und liefert die JSON-Antwort als Python-Daten.
    Bis zu 4 Versuche. Gründe für Wiederholung:
      429 = Gratisgrenze erreicht (warten), 400 = Antwort des Modells war kein gültiges JSON
      (beim Anbieter geprüft), kaputtes JSON beim Einlesen. Ab dem 3. Versuch ohne die strenge
      JSON-Prüfung des Anbieters; dann prüfen wir selbst."""
    url, modell, schluessel = einstellungen
    letzter_fehler = ""
    anthropic = "api.anthropic.com" in url  # eigene Schnittstelle, nicht OpenAI-kompatibel
    weglassen = ABGELEHNT.setdefault(modell, set())  # vom Modell abgelehnte Einstellungen, gilt für den ganzen Lauf
    voriger_400 = ""
    for versuch in range(5):
        fest, _, wechselnd = prompt.partition(TRENNER) if TRENNER in prompt else ("", "", prompt)
        if anthropic and fest:
            # Prompt-Caching: der feste Anfangsteil wird 5 Minuten bei Anthropic gespeichert und
            # bei jeder weiteren Anfrage für einen Bruchteil des Preises wiederverwendet.
            inhalt = [{"type": "text", "text": fest, "cache_control": {"type": "ephemeral"}},
                      {"type": "text", "text": wechselnd}]
        else:
            inhalt = fest + wechselnd
        daten = {
            "model": modell,
            "messages": [{"role": "user", "content": inhalt}],
            "temperature": 0.2 if versuch == 0 else 0.4,
        }
        if anthropic:
            daten["max_tokens"] = 8000
            daten["system"] = "Antworte ausschließlich mit einem gültigen JSON-Objekt, ohne Text davor oder danach."
            kopf = {"x-api-key": schluessel, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        else:
            if versuch < 2:
                daten["response_format"] = {"type": "json_object"}
            kopf = {"Authorization": f"Bearer {schluessel}", "Content-Type": "application/json"}
        for name in weglassen:
            daten.pop(name, None)
        try:
            antwort = requests.post(url, headers=kopf, json=daten, timeout=300)
        except requests.RequestException as fehler:
            letzter_fehler = f"Verbindung: {fehler}"
            time.sleep(20)
            continue
        if antwort.status_code in (429, 529):  # Grenze erreicht oder überlastet
            letzter_fehler = f"{antwort.status_code}: {antwort.text[:300]}"
            print(f"   ! Anbieter-Grenze erreicht (Versuch {versuch + 1}): {antwort.text[:200]}")
            # Tageskontingent aufgebraucht: Warten hilft heute nicht mehr
            if re.search(r"per day|PerDay|daily|quota", antwort.text, re.I) and "minute" not in antwort.text.lower():
                raise AnbieterGesperrt(f"Tageskontingent des Anbieters aufgebraucht, morgen erneut versuchen ({letzter_fehler})")
            GRENZ_TREFFER[0] += 1
            if GRENZ_TREFFER[0] > 8:  # insgesamt zu oft an der Grenze: abbrechen statt stundenlang warten
                raise AnbieterGesperrt(f"Anbieter lehnt wegen Mengengrenze dauerhaft ab ({letzter_fehler})")
            warten = antwort.headers.get("retry-after", "") if hasattr(antwort, "headers") else ""
            time.sleep(min(int(float(warten)), 120) if warten.replace(".", "", 1).isdigit() else 60)
            continue
        if antwort.status_code >= 400:
            letzter_fehler = f"{antwort.status_code}: {antwort.text[:300]}"
            print(f"   ! Anbieter-Fehler (Versuch {versuch + 1}): {letzter_fehler}")
            if antwort.status_code == 400:
                # Lehnt das Modell eine Einstellung ab, ohne sie erneut versuchen
                abgelehnt = [n for n in ("temperature", "response_format", "max_tokens", "system")
                             if n in antwort.text and n in daten and n not in weglassen]
                if abgelehnt:
                    weglassen.update(abgelehnt)
                    print(f"   ! Modell lehnt {', '.join(abgelehnt)} ab, versuche ohne")
                    continue
                # Derselbe Formfehler zweimal hintereinander: Wiederholen ist zwecklos
                if "json_validate_failed" not in antwort.text and antwort.text == voriger_400:
                    raise AnbieterGesperrt(f"Anfrage wird abgelehnt ({letzter_fehler})")
                voriger_400 = antwort.text
            # Modell abgeschaltet, aber der Anbieter nennt einen Nachfolger: einmal damit versuchen
            nachfolger = re.search(r"use (?:models/)?([A-Za-z0-9][\w.\-]+)", antwort.text) if antwort.status_code == 404 else None
            if nachfolger and nachfolger.group(1) != modell:
                print(f"   ! Modell {modell} nicht mehr verfügbar, nehme den vom Anbieter genannten Nachfolger {nachfolger.group(1)}")
                modell = nachfolger.group(1)
                continue
            if antwort.status_code in (401, 402, 403, 404):  # Schlüssel, Tarif oder Modell: Wiederholen hilft nicht
                grund = {401: "Schlüssel ungültig", 402: "kein Tarif oder Guthaben beim Anbieter aktiv",
                         403: "Zugriff verweigert", 404: "Modell oder Adresse unbekannt"}[antwort.status_code]
                raise AnbieterGesperrt(f"{grund} ({letzter_fehler})")
            time.sleep(10)
            continue
        try:
            daten_antwort = antwort.json()
            genutzt = str(daten_antwort.get("model") or modell)
            GENUTZTE_MODELLE.add(genutzt)
            u = daten_antwort.get("usage") or {}
            v = VERBRAUCH.setdefault(genutzt, [0, 0, 0, 0, 0])
            v[0] += int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
            v[1] += int(u.get("output_tokens") or u.get("completion_tokens") or 0)
            v[2] += 1
            v[3] += int(u.get("cache_creation_input_tokens") or 0)   # neu gespeichert
            v[4] += int(u.get("cache_read_input_tokens") or 0)       # aus dem Zwischenspeicher
            if anthropic:
                text = "".join(b.get("text", "") for b in antwort.json()["content"] if b.get("type") == "text")
            else:
                text = antwort.json()["choices"][0]["message"]["content"]
            return json.loads(text[text.index("{"): text.rindex("}") + 1])
        except (ValueError, KeyError, IndexError) as fehler:
            letzter_fehler = f"Antwort nicht lesbar: {fehler}"
            print(f"   ! {letzter_fehler} (Versuch {versuch + 1})")
            time.sleep(10)
    raise RuntimeError(f"Sprachmodell nach mehreren Versuchen ohne gültige Antwort ({letzter_fehler})")


GRUNDREGELN = """Du unterstützt Forschungsreferentinnen und -referenten an deutschen Universitäten und Hochschulen.
Sie stecken oft tief im operativen Alltag. Der Wochenüberblick soll ihnen das strategische
Gesamtbild vermitteln: Was passiert in der Forschungs- und Förderpolitik, und warum ist das wichtig?
Schreibe auf Deutsch, sachlich, kurz und in einfacher Sprache. Fachbegriffe und Abkürzungen
beim ersten Auftreten kurz erklären. Erfinde nichts: Wenn der Text etwas nicht hergibt, lass es weg. Behaupte keine Folgen, die die Quelle
nicht nennt (z. B. "zusätzliche Fördermittel", "Universitäten können mitwirken"). Wenn die Folgen noch
offen sind, schreibe das so: "Auswirkungen noch offen; beobachten, ob ...".
Stil für "was", "warum" und "bedeutung": Telegrammstil. Keine eigenen Vorsätze wie "Ziel:" oder "Grund:",
die Felder haben schon Überschriften. Stichpunktartig, ohne Füllwörter,
ohne Artikel wo verzichtbar, Fakten zuerst, höchstens etwa 20 Wörter pro Feld.
Beispiel: "Laufzeit 2027-2031, 50 Mio. €; antragsberechtigt: Universitäten und Hochschulen in BW; Frist 15.03.2027."
"hintergrund" dagegen in kurzen, vollständigen Sätzen; erklärt Begriffe der jeweils anderen Ebene (EU bzw. national).
Begriffe: Orientiere dich an der Terminologie der DFG. Schreibe immer "Universitäten und Hochschulen",
nie nur "Universitäten" oder nur "Hochschulen" (Ausnahme: die Quelle meint ausdrücklich nur eine Gruppe).
Nie "Uni" oder "Uni-...". Keine englischen Mischwörter wie "Gene-Tech", sondern deutsche Fachbegriffe.
"Forschungseinrichtungen", wenn auch außeruniversitäre Einrichtungen (z. B. Helmholtz,
Fraunhofer, Max Planck, Leibniz) gemeint sind. Programmnamen genau so, wie der Fördergeber sie verwendet
(z. B. Sachbeihilfe, Sonderforschungsbereich, Graduiertenkolleg, Emmy Noether-Programm).
Antworte ausschließlich mit gültigem JSON."""


def lies_index(wert):
    """Nummer einer Meldung aus der KI-Antwort, auch wenn sie als Text kommt ("3", "[3]", "#3")."""
    try:
        return int(str(wert).strip("[]# ").split()[0])
    except (ValueError, IndexError):
        return None


def liste_aus_antwort(antwort, schluessel):
    """Findet die Ergebnisliste in der KI-Antwort, auch wenn sie anders heißt oder anders verpackt ist."""
    if isinstance(antwort, list):
        return antwort
    if not isinstance(antwort, dict):
        return []
    for k, v in antwort.items():
        if k.lower() == schluessel and isinstance(v, list):
            return v
    listen = [v for v in antwort.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
    if len(listen) == 1:
        return listen[0]
    werte = [v for v in antwort.values() if isinstance(v, dict) and "index" in v]
    if werte:  # z. B. {"0": {...}, "1": {...}}
        return werte
    return [antwort] if "index" in antwort else []


def ki_analyse(meldungen, themen, einstellungen):
    themenliste = "\n".join(f"- {t['id']}: {t['titel']} ({t['beschreibung']})" for t in themen)
    seitenliste = "\n".join(f"- {w['id']}: {w['titel']}" for w in WEITERLESEN)
    ergebnisse = []

    fehlgeschlagen = []

    def bau_prompt(teil):
        eintraege = "\n\n".join(
            f"[{i}] Quelle: {m['quelle']} | Ebene: {m['ebene']}"
            f"{' | Gilt für: ' + ', '.join(m['bundeslaender']) if m['bundeslaender'] else ''}\n"
            f"Titel: {m['titel']}\nText: {m['text']}"
            f"{chr(10) + 'Originalseite: ' + m['volltext'] if m.get('volltext') else ''}"
            for i, m in teil
        )
        prompt = f"""{GRUNDREGELN}

Ordne jede Meldung unten ein. Themen (nur diese ids verwenden):
{themenliste}

JSON-Form:
{{"meldungen": [{{
  "index": <Nummer in eckigen Klammern>,
  "themen": ["id", ...],
  "art": "foerdermassnahme" bei neuen Förderrichtlinien, Bekanntmachungen, Ausschreibungen, Calls, Programmen mit Antragsmöglichkeit; sonst "inhalt" (politische Entscheidungen, Strategien, Beschlüsse, Positionen, Berichte),
  "foerdergeber": "wer fördert oder entscheidet, kurz, z. B. BMFTR, DFG, EU-Kommission, MWK BW",
  "frist": "Einreichungsfrist als TT.MM.JJJJ, falls im Text genannt, sonst \"\"",
  "relevant": true/false (false bei reinen Personalien, Preisen ohne Förderbezug, Messen, Konferenzberichten, Veranstaltungshinweisen und Meldungen ohne erkennbaren Bezug zur Forschungsförderung in Deutschland),
  "titel_de": "Titel auf Deutsch, sachlich, höchstens 15 Wörter; bei deutschem Titel diesen kürzen oder übernehmen",
  "was": "Telegrammstil, nur Fakten, die NICHT schon im Titel stehen: wer genau, wie viel Geld, Laufzeit, Fristen, wer antragsberechtigt ist, was konkret geplant ist. Den Titel nicht umformulieren. Gibt der Text keine zusätzlichen Fakten her, leerer Text \"\".",
  "warum": "Telegrammstil: Warum wichtig, welcher größere Zusammenhang? Nur, was die Quelle selbst als Ziel oder Grund nennt; sonst \"\".",
  "bedeutung": "Telegrammstil: Was heißt das konkret für Universitäten, Hochschulen oder Forschende (wer kann was nutzen, beantragen, muss was tun)? NUR ausfüllen, wenn die Quelle das selbst nennt. Argumente oder Begründungen des Absenders gehören NICHT hierher. Sonst \"\". Nie vermuten.",
  "belege": {{"was": "wörtliches Zitat aus Titel, Text oder Originalseite, das die Angaben in \"was\" stützt", "warum": "wörtliches Zitat für \"warum\"", "bedeutung": "wörtliches Zitat für \"bedeutung\""}},
  "hintergrund": "0 bis 3 kurze Sätze (aufklappbar, wird nur bei Bedarf gelesen). Erkläre Fachbegriffe der jeweils ANDEREN Ebene, weil Leser:innen meist nur auf einer Ebene zu Hause sind: EU-Begriffe (z. B. ERC, EIC, ERA/Europäischer Forschungsraum, Widening, Partnerschaften wie EP PerMed, Horizon-Europe-Instrumente) kurz für national tätige Forschungsreferent:innen; nationale Begriffe (z. B. ZIM, IraSME, Exzellenzstrategie, Graduiertenkolleg, Projektträger, Bundesanzeiger) kurz für EU-Referent:innen. Ebenso Spezialbegriffe wie ITER oder Sicherheitsstufe S1. NICHT erklären: allgemein Bekanntes wie DFG, EU-Kommission, Ministerium, Förderrichtlinie, Start-up, Aktionsplan. Hat ein Hintergrund keinen Mehrwert, leer lassen (\"\"). KEINE Angaben zu dieser konkreten Maßnahme: keine Zielgruppen, Antragsberechtigten, Beträge, Fristen oder Daten, die nicht wörtlich in der Quelle stehen.",
  "weiterlesen": [bis zu 2 ids aus der Liste "Weiterlesen", die den Hintergrund vertiefen; keine passende: []]
}}]}}

SPRACHE: Alle Felder außer "belege" immer auf Deutsch, auch bei englischen Quellen ("titel_de" ist
die deutsche Übersetzung des Titels). Nur die Zitate in "belege" bleiben in der Originalsprache.

BELEGPFLICHT: Zu "was", "warum" und "bedeutung" gehört je ein Zitat in "belege": ein zusammenhängender
Satzteil von mindestens 5 Wörtern, Zeichen für Zeichen aus der Quelle kopiert, in der Originalsprache
(also bei englischen Quellen englisch). Nicht übersetzen, nicht umformulieren, nicht kürzen innerhalb des Zitats.
Ein Programm sucht jedes Zitat wörtlich in der Quelle. Findet es das Zitat nicht, wird der Satz gelöscht.
Gibt es kein passendes Zitat, das Feld leer lassen ("").

Weiterlesen (nur diese ids verwenden, keine eigenen Links):
{seitenliste}

Meldungen:
<<<WECHSELND>>>{eintraege}"""
        return prompt

    # Schritt A: Meldungen portionsweise einordnen (passt in die Gratisgrenzen).
    # Scheitert eine Portion, wird sie halbiert und neu versucht. Scheitert eine einzelne
    # Meldung, bekommt nur sie die einfache Einordnung; der Rest behält die KI-Texte.
    warteschlange = [list(enumerate(meldungen))[s:s + PORTION] for s in range(0, len(meldungen), PORTION)]
    erste = True
    while warteschlange:
        teil = warteschlange.pop(0)
        if not erste:
            time.sleep(PAUSE)
        erste = False
        try:
            antwort = frage_llm(einstellungen, bau_prompt(teil))
            erwartet = {i for i, _ in teil}
            brauchbar = []
            for eintrag in liste_aus_antwort(antwort, "meldungen"):
                if isinstance(eintrag, dict) and lies_index(eintrag.get("index")) in erwartet:
                    eintrag["index"] = lies_index(eintrag["index"])
                    if isinstance(eintrag.get("relevant"), str):
                        eintrag["relevant"] = eintrag["relevant"].strip().lower() not in ("false", "nein", "no", "0")
                    brauchbar.append(eintrag)
            if not brauchbar:  # nie stillschweigend verwerfen
                raise RuntimeError(f"Antwort ohne zuordenbare Meldungen: {json.dumps(antwort, ensure_ascii=False)[:300]}")
            ergebnisse += brauchbar
            print(f"   Meldungen {teil[0][0] + 1}-{teil[-1][0] + 1} eingeordnet ({len(brauchbar)} zugeordnet)")
            gefunden = {x["index"] for x in brauchbar}
            fehlend = [(i, m) for i, m in teil if i not in gefunden]
            if fehlend:  # von der KI ausgelassen: einzeln noch einmal fragen
                print(f"   ! {len(fehlend)} Meldung(en) ausgelassen, frage einzeln nach")
                warteschlange[:0] = [[x] for x in fehlend]
        except AnbieterGesperrt:
            raise  # sofort abbrechen, statt jede Meldung einzeln zu versuchen
        except Exception as fehler:
            if len(teil) > 1:
                mitte = len(teil) // 2
                print(f"   ! Portion {teil[0][0] + 1}-{teil[-1][0] + 1} gescheitert, versuche kleinere Portionen")
                warteschlange[:0] = [teil[:mitte], teil[mitte:]]
            else:
                i, m = teil[0]
                print(f"   ! Meldung {i + 1} nicht eingeordnet: {fehler}")
                fehlgeschlagen.append((i, str(fehler)[:300]))
                ergebnisse.append({"index": i, "themen": [m["standard_thema"]], "relevant": True,
                                   "art": m["standard_art"]})
    if len(fehlgeschlagen) == len(meldungen):
        raise RuntimeError(fehlgeschlagen[0][1])

    # Schritt B: Wichtigste Meldungen und Trend der Woche aus den Kurzfassungen
    kurz = "\n".join(
        f"[{e['index']}] {meldungen[e['index']]['titel']}: {e.get('was', '')}"
        for e in ergebnisse
        if isinstance(e.get("index"), int) and 0 <= e["index"] < len(meldungen) and e.get("relevant", True)
    )
    gesamt = {"top": [], "trend_punkte": [], "trend_fazit": ""}
    if kurz:
        time.sleep(PAUSE)
        prompt = f"""{GRUNDREGELN}

Hier sind die Meldungen der Woche als Kurzfassung. JSON-Form:
{{"top": [bis zu 3 Indizes der strategisch wichtigsten Meldungen; Ausschreibungen und Förderrichtlinien nur, wenn es sich um den Start eines großen, strategisch bedeutsamen neuen Programms handelt],
  "trend_punkte": [0 bis 3 Einträge der Form {{"text": "Telegrammstil, mit Pfeil für den Zusammenhang, z. B. Gesundheitsforschung → BMFTR startet zwei Richtlinien zu Therapien", "quellen": [Indizes von MINDESTENS ZWEI Meldungen, die diesen Zusammenhang zeigen]}}],
  "trend_fazit": "1 ganzer, kurzer Satz für Forschungsreferent:innen: Was folgt KONKRET aus den Trendpunkten für die Arbeit? Muss mindestens ein Programm, einen Betrag, eine Frist oder einen Fördergeber aus den Trendpunkten nennen. Beispiel: \"Zwei BMFTR-Richtlinien zur Gesundheitsforschung mit Fristen im Januar und Februar 2027: medizinische Arbeitsgruppen jetzt gezielt ansprechen.\" KEINE Allgemeinplätze wie \"setzen neue Schwerpunkte\", \"stärken die Forschung\", \"Zusammenarbeit wird wichtiger\". Leer lassen, wenn es nichts Konkretes zu sagen gibt."}}
Ein Trendpunkt beschreibt eine Gemeinsamkeit MEHRERER Meldungen (gleiches Thema, gleiche Richtung), keine
Wiederholung einer einzelnen Meldung. Ebenen nicht vermischen: EU, Bund, DFG und Länder nur zusammenfassen,
wenn die Meldungen wirklich dasselbe Thema haben. Keine Folgen behaupten, die in den Meldungen nicht stehen.
Gibt es keine echte Gemeinsamkeit, dann "trend_punkte": [] und "trend_fazit": "".

{kurz}"""
        try:
            gesamt.update(frage_llm(einstellungen, prompt))
        except Exception as fehler:  # ohne Trend weitermachen, statt alles zu verlieren
            print(f"   ! Trend der Woche nicht erstellt: {fehler}")
            fehlgeschlagen.append((None, f"Trend der Woche: {str(fehler)[:300]}"))
    gesamt["top"] = [i for i in (lies_index(x) for x in gesamt.get("top") or []) if i is not None]

    gueltig = {t["id"] for t in themen}
    for x in ergebnisse:
        m = meldungen[x["index"]]
        # nur bekannte Themen; sonst das Standardthema der Quelle, damit keine Meldung durchs Raster fällt
        x["themen"] = [t for t in (x.get("themen") or []) if t in gueltig] or [m["standard_thema"]]
        # amtliche Ausschreibungen und Richtlinien sind für Forschungsreferent:innen immer relevant
        if m["standard_art"] == "foerdermassnahme":
            x["relevant"] = True
    return {**gesamt, "meldungen": ergebnisse, "ki_fehler": fehlgeschlagen}


# ---------------------------------------------------------------------------
# 3. Digest pro Profil zusammensetzen
# ---------------------------------------------------------------------------

def auswahl_fuer_profil(meldungen, analyse, profil):
    gewuenscht = set(profil["themen"])
    ebenen = set(profil.get("ebenen", EBENEN_REIHENFOLGE))
    auswahl = []
    for a in analyse["meldungen"]:
        i = a.get("index")
        if not isinstance(i, int) or not 0 <= i < len(meldungen) or not a.get("relevant", True):
            continue
        m = meldungen[i]
        if m["ebene"] not in ebenen:
            continue
        # Regionale Quellen (Land, regionale Stiftungen) nur für Profile aus diesen Ländern
        if m["bundeslaender"] and profil.get("bundesland") not in m["bundeslaender"]:
            continue
        if not gewuenscht.intersection(a.get("themen", [])):
            continue
        auswahl.append({**m, **a})
    return auswahl


# Eingebaute Grundliste geprüfter Seiten. Liegt config/weiterlesen.json vor, gilt diese Datei.
WEITERLESEN_STANDARD = [
    {
        "id": "era-act",
        "titel": "EU-Kommission: European Research Area (ERA) Act",
        "url": "https://research-and-innovation.ec.europa.eu/strategy/support-policy-making/shaping-eu-research-and-innovation-policy/european-research-area-era-act_en",
        "stichworte": [
            "ERA Act",
            "ERA-Act",
            "ERA-Gesetz",
            "European Research Area Act"
        ]
    },
    {
        "id": "era",
        "titel": "EU-Kommission: Was ist der Europäische Forschungsraum (ERA)?",
        "url": "https://research-and-innovation.ec.europa.eu/strategy/strategy-research-and-innovation/our-digital-future/european-research-area_en",
        "stichworte": [
            "European Research Area",
            "Europäischer Forschungsraum",
            "Europäischen Forschungsraum"
        ]
    },
    {
        "id": "dfg-programme",
        "titel": "DFG: Übersicht aller Förderprogramme",
        "url": "https://dfg.de/en/research_funding/programmes",
        "stichworte": [
            "Sachbeihilfe",
            "Sonderforschungsbereich",
            "Graduiertenkolleg",
            "Emmy Noether",
            "Heisenberg",
            "Forschungsgruppe",
            "Schwerpunktprogramm"
        ]
    },
    {
        "id": "exzellenzstrategie-dfg",
        "titel": "DFG: Exzellenzstrategie",
        "url": "https://www.dfg.de/excellence_strategy",
        "stichworte": [
            "Exzellenzstrategie",
            "Exzellenzcluster",
            "Exzellenzuniversität"
        ]
    },
    {
        "id": "exzellenzstrategie-bmftr",
        "titel": "BMFTR: Exzellenzstrategie",
        "url": "https://www.bmftr.bund.de/EN/Research/ScienceSystem/HigherEducationInstitutions/ExcellenceStrategy/excellencestrategy.html",
        "stichworte": [
            "Exzellenzstrategie",
            "GWK"
        ]
    },
    {
        "id": "horizon-europe",
        "titel": "EU-Kommission: Was ist Horizon Europe?",
        "url": "https://research-and-innovation.ec.europa.eu/funding/funding-opportunities/funding-programmes-and-open-calls/horizon-europe_en",
        "stichworte": [
            "Horizon Europe",
            "ERC",
            "MSCA",
            "Rahmenprogramm",
            "FP10",
            "EIC"
        ]
    },
    {
        "id": "eu-programme",
        "titel": "EU-Kommission: Förderprogramme und offene Ausschreibungen",
        "url": "https://research-and-innovation.ec.europa.eu/funding/funding-opportunities/funding-programmes-and-open-calls_en",
        "stichworte": []
    },
    {
        "id": "wisszeitvg",
        "titel": "BMFTR: Wissenschaftszeitvertragsgesetz",
        "url": "https://www.bmftr.bund.de/wisszeitvg",
        "stichworte": [
            "Wissenschaftszeitvertragsgesetz",
            "WissZeitVG",
            "Befristung"
        ]
    },
    {
        "id": "programmpauschale",
        "titel": "BMFTR: DFG-Programmpauschale",
        "url": "https://bmbf.de/EN/Research/ScienceSystem/ResearchOrganizations/DFGOverheadAllowance/dfgoverheadallowance_node.html",
        "stichworte": [
            "Programmpauschale",
            "Overhead",
            "indirekte Kosten"
        ]
    },
    {
        "id": "foerderinfo",
        "titel": "Förderberatung des Bundes: Förderprogramme und Beratung",
        "url": "https://www.foerderinfo.bund.de",
        "stichworte": []
    },
    {
        "id": "gwk",
        "titel": "Gemeinsame Wissenschaftskonferenz (GWK)",
        "url": "http://www.gwk-bonn.de",
        "stichworte": [
            "GWK",
            "Bund-Länder",
            "Zukunftsvertrag"
        ]
    },
    {
        "id": "kowi",
        "titel": "KoWi: EU-Förderberatung der Wissenschaftsorganisationen",
        "url": "https://www.kowi.de",
        "stichworte": [
            "KoWi",
            "Horizon Europe"
        ]
    }
]


def lade_weiterlesen():
    try:
        return lade_json("weiterlesen.json")["seiten"]
    except (FileNotFoundError, KeyError, ValueError):
        return WEITERLESEN_STANDARD


WEITERLESEN = lade_weiterlesen()


def weiterlesen_fuer(m):
    """Geprüfte Seiten zum Vertiefen: erst die Wahl der KI, sonst Treffer über Stichworte."""
    nach_id = {w["id"]: w for w in WEITERLESEN}
    if "weiterlesen" in m:  # nach KI-Einordnung und Prüfung gilt nur noch diese Auswahl
        return [nach_id[i] for i in m["weiterlesen"] or [] if i in nach_id][:2]
    gewaehlt = []
    if not gewaehlt:
        text = " ".join([m.get("titel", ""), m.get("text", ""), m.get("hintergrund", "")]).lower()
        gewaehlt = [w for w in WEITERLESEN if any(st.lower() in text for st in w.get("stichworte", []))]
    return gewaehlt[:2]


def e(text):
    return html.escape(text or "")


ALLGEMEINPLAETZE = re.compile(
    r"(neue Schwerpunkte|stärk\w* (die )?(Forschung|Wissenschaft|Innovation)|zunehmend|gewinnt an Bedeutung|"
    r"wird wichtiger|immer wichtiger|im Fokus|rückt in den Fokus|setzt auf|setzen auf|Zusammenarbeit)", re.I)


def fazit_ist_konkret(fazit):
    """Ein Fazit muss etwas Greifbares nennen: eine Zahl (Betrag, Frist, Anzahl) oder einen Eigennamen
    wie BMFTR, ERC, ZIM. Allgemeine Floskeln ohne solchen Anker gelten als zu allgemein."""
    anker = re.search(r"\d", fazit) or re.search(r"\b(?!EU\b)[A-ZÄÖÜ]{3,}[a-z]*\b", fazit)
    return bool(anker) and not (ALLGEMEINPLAETZE.search(fazit) and not re.search(r"\d", fazit))


def trend_daten(meldungen, analyse):
    """Liefert die belegten Trend-Punkte mit fortlaufend nummerierten Quellen und das Fazit.
    Quellenpflicht: Punkte ohne gültige Quelle fallen weg; ohne Punkte kein Fazit."""
    nummer, punkte = {}, []
    for p in analyse.get("trend_punkte", []) or []:
        if not isinstance(p, dict) or not p.get("text"):
            continue
        belege = []
        quellen = [lies_index(i) for i in p.get("quellen", []) or []]
        quellen = list(dict.fromkeys(i for i in quellen if i is not None))
        if len(quellen) < 2:  # ein Trend verbindet mehrere Meldungen; eine allein ist kein Trend
            continue
        for i in quellen:
            if 0 <= i < len(meldungen):
                nummer.setdefault(i, len(nummer) + 1)
                belege.append((nummer[i], meldungen[i]))
        if belege:
            punkte.append((p["text"], belege))
    fazit = (analyse.get("trend_fazit") or "").strip() if punkte else ""
    if fazit and not fazit_ist_konkret(fazit):
        print(f"   Fazit zu allgemein, weggelassen: {fazit}")
        fazit = ""
    return punkte, fazit


# Barrierearme Gestaltung (orientiert an WCAG 2.2, Stufe AA):
# - alle Textfarben mit Kontrast von mindestens 7:1 auf dem Hintergrund (AA verlangt 4,5:1)
# - Bedeutung nie nur über Farbe: Links sind unterstrichen, Abschnitte haben Textüberschriften
# - keine Rot-Grün-Unterscheidungen; Akzentfarbe Dunkelblau
# - Grundschrift 18 px, Zeilenabstand 1,6, Zeilen höchstens ca. 70 Zeichen breit
# - klare Überschriften-Hierarchie (h1 > h2 > h3) für Screenreader
# - dunkler Modus, wenn das Gerät ihn verwendet
STIL = """
:root{--bg:#fbfaf7;--ink:#222222;--leise:#4a4a4a;--link:#0a4a8f;--linie:#8a8a8a;--kasten:#eeeeec;--akzent:#0a4a8f}
@media (prefers-color-scheme: dark){:root{--bg:#121417;--ink:#ececec;--leise:#c8c8c8;--link:#9cc8ff;--linie:#7a7a7a;--kasten:#24272c;--akzent:#9cc8ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:18px/1.6 "Atkinson Hyperlegible",Verdana,Arial,sans-serif;text-align:left;hyphens:manual;letter-spacing:.01em;word-spacing:.05em}
main{max-width:38rem;margin:0 auto;padding:32px 20px 48px}
p,li,dd{max-width:65ch}
em,i{font-style:normal;font-weight:700}
h1{font-size:2.1rem;line-height:1.2;margin:0 0 8px;font-weight:700}
.meta{color:var(--leise);margin:0 0 32px;font-size:1rem}
h2{font-size:1.45rem;line-height:1.3;margin:44px 0 16px;padding-bottom:6px;border-bottom:3px solid var(--akzent)}
article{margin:0 0 30px}
h3{font-size:1.15rem;line-height:1.4;margin:0 0 4px}
a{color:var(--link);text-decoration:underline;text-underline-offset:3px}
a:focus{outline:3px solid var(--akzent);outline-offset:2px}
.quelle{color:var(--leise);font-size:.95rem;margin:0 0 8px}
.punkt{margin:0 0 6px}
.punkt strong{display:inline}
details.hintergrund{background:var(--kasten);border-radius:8px;padding:8px 16px;margin:12px -16px 0;max-width:none;font-size:.92rem;color:var(--leise)}
details.hintergrund summary{cursor:pointer;font-weight:700;color:var(--ink);text-decoration:none}
details.hintergrund p{margin:6px 0 4px}
.belege{color:var(--leise);font-size:.95rem}
.belege a{white-space:nowrap;margin-right:6px}
ul.trend{margin:0;padding-left:1.2em}
ul.trend li{margin:0 0 10px}
ul.trend .belege{margin-left:4px}
.fazit{margin:14px 0 0;padding:4px 0 4px 14px;border-left:4px solid var(--akzent)}
.einleitung{margin:0 0 16px}
ul.trend .belege a{margin-right:0}
nav.inhalt{background:var(--kasten);border-radius:8px;padding:10px 16px;margin:0 -16px 8px;font-size:1rem}
h2.massnahmen{margin-top:56px;border-bottom-style:double;border-bottom-width:5px}
h3.ebene{margin:24px 0 8px}
ul.liste{margin:0;padding-left:1.2em}
ul.liste li{margin:0 0 12px}
details{margin:4px 0 0}
summary{cursor:pointer;color:var(--link);text-decoration:underline}
.mehr{display:block;margin-top:6px;font-size:.95rem}
footer{color:var(--leise);font-size:.95rem;margin-top:48px;padding-top:12px;border-top:1px solid var(--linie)}
"""


MAX_MASSNAHMEN = 6  # Fördermaßnahmen pro Ebene, die direkt sichtbar sind
EBENEN_NAMEN = {"EU": "EU", "Bund": "Bund", "Land": "Land", "Stiftung": "Stiftungen"}


def ist_massnahme(m):
    return (m.get("art") or m.get("standard_art")) == "foerdermassnahme"


KURZNAMEN = {
    "deutsche forschungsgemeinschaft": "DFG",
    "european commission": "EU-Kommission", "europäische kommission": "EU-Kommission", "eu commission": "EU-Kommission",
    "bundesministerium für forschung, technologie und raumfahrt": "BMFTR",
    "bundesumweltministerium": "BMUKN",
    "bundesministerium für umwelt, klimaschutz, naturschutz und nukleare sicherheit": "BMUKN",
    "hochschulrektorenkonferenz": "HRK", "wissenschaftsrat": "Wissenschaftsrat",
}


def absender(m):
    """Wer fördert oder entscheidet: lieber der Fördergeber als der Name des Feeds.
    Immer in derselben Kurzform, z. B. "DFG" statt "Deutsche Forschungsgemeinschaft (DFG)"."""
    name = (m.get("foerdergeber") or "").strip() or m.get("kurzname") or m["quelle"]
    klammer = re.search(r"\(([A-ZÄÖÜ][A-Za-zÄÖÜäöü-]{1,12})\)\s*$", name)
    if klammer:
        return klammer.group(1)
    return KURZNAMEN.get(name.lower(), name)


def sortiere_massnahmen(liste, profil):
    gewuenscht = set(profil["themen"])
    return sorted(liste, key=lambda m: (-len(gewuenscht.intersection(m.get("themen", []))),
                                        0 if m.get("frist") else 1, -m.get("zeitpunkt", 0)))


def gliedere(auswahl, analyse, profil):
    """Teilt die Auswahl in: wichtigste Entwicklungen, inhaltliche Meldungen, Fördermaßnahmen."""
    nach_index = {m["index"]: m for m in auswahl}
    top = [nach_index[i] for i in analyse.get("top", []) if i in nach_index]
    top_ids = {m["index"] for m in top}
    inhalte, massnahmen = {}, {}
    for m in auswahl:
        if m["index"] in top_ids:
            continue
        ziel = massnahmen if ist_massnahme(m) else inhalte
        ziel.setdefault(m["ebene"], []).append(m)
    for ebene in massnahmen:
        massnahmen[ebene] = sortiere_massnahmen(massnahmen[ebene], profil)
    return top, inhalte, massnahmen


def baue_html(profil, auswahl, analyse, themen_titel, kw, meldungen_alle):
    erkl = profil.get("mit_erklaerungen", False)
    top, inhalte, massnahmen = gliedere(auswahl, analyse, profil)

    def block(m):
        themen = ", ".join(themen_titel.get(t, t) for t in m.get("themen", []))
        titel = m.get("titel_de") or m["titel"]
        teile = [f'<article><h3><a href="{e(m["link"])}" title="Originalmeldung öffnen: {e(m["titel"])}">{e(titel)}</a></h3>'
                 f'<p class="quelle">{e(absender(m))}{" · " + m["datum"] if m["datum"] else ""}'
                 f'{" · " + e(themen) if themen else ""}'
                 f'{" · <strong>Frist " + e(m["frist"]) + "</strong>" if m.get("frist") else ""}</p>']
        if m.get("was"):
            teile.append(f'<p class="punkt"><strong>Was:</strong> {e(m["was"])}</p>')
        if m.get("warum"):
            teile.append(f'<p class="punkt"><strong>Warum wichtig:</strong> {e(m["warum"])}</p>')
        if m.get("bedeutung"):
            teile.append(f'<p class="punkt"><strong>Für die Praxis:</strong> {e(m["bedeutung"])}</p>')
        if erkl:
            if m.get("hintergrund"):  # aufklappbar: nur wer mehr wissen will, klickt
                teile.append('<details class="hintergrund"><summary>Hintergrund</summary>'
                             f'<p>{e(m["hintergrund"])}</p></details>')
            mehr = weiterlesen_fuer(m)
            if mehr:
                teile.append('<p class="mehr">Mehr dazu: '
                             + ", ".join(f'<a href="{e(w["url"])}">{e(w["titel"])}</a>' for w in mehr) + "</p>")
        return "".join(teile) + "</article>"

    def zeile(m):
        frist = f' · <strong>Frist {e(m["frist"])}</strong>' if m.get("frist") else ""
        return (f'<li><a href="{e(m["link"])}" title="Originalmeldung öffnen: {e(m["titel"])}">{e(m.get("titel_de") or m["titel"])}</a>'
                f'<br><span class="quelle">{e(absender(m))}{" · " + m["datum"] if m["datum"] else ""}{frist}</span></li>')

    heute = datetime.now()
    von, bis = (heute - timedelta(days=TAGE)).strftime("%d.%m."), (heute - timedelta(days=1)).strftime("%d.%m.%Y")
    filter_teile = [f'Ebenen: {", ".join(EBENEN_NAMEN.get(x, x) for x in profil.get("ebenen", EBENEN_REIHENFOLGE))}']
    if profil.get("bundesland"):
        filter_teile.append(f'Bundesland: {profil["bundesland"]}')
    filter_teile.append(f'Themen: {", ".join(themen_titel.get(t, t) for t in profil.get("themen", []))}')
    teile = [f'<h1>Wochenüberblick Forschungsförderung</h1>'
             f'<p class="meta">Kalenderwoche {kw} · Meldungen vom {von} bis {bis}</p>']

    if not auswahl:
        teile.append("<p>Diese Woche gab es zu deinen Themen keine neuen Meldungen.</p>")
    else:
        punkte, fazit = trend_daten(meldungen_alle, analyse)
        n_inhalt = len(top) + sum(len(v) for v in inhalte.values())
        n_mass = sum(len(v) for v in massnahmen.values())
        def anzahl(n, eins, mehr):
            return f"{n} {eins if n == 1 else mehr}"
        n_top = len(top)
        n_weitere = n_inhalt - n_top
        verzeichnis = []
        if n_top:
            verzeichnis.append(f'<a href="#entwicklungen">Die wichtigsten Entwicklungen ({n_top})</a>')
        if n_weitere:
            verzeichnis.append(f'<a href="#weitere">Weitere Meldungen ({n_weitere})</a>')
        if punkte:
            verzeichnis.append('<a href="#trend">Trend der Woche</a>')
        verzeichnis.append(f'<a href="#massnahmen">Neue Fördermaßnahmen ({n_mass})</a>')
        teile.append('<nav class="inhalt" aria-label="Inhalt"><strong>Auf dieser Seite:</strong> '
                     + " · ".join(verzeichnis) + "</nav>")

        # Teil 1: strategisches Bild
        if top:
            teile.append('<h2 id="entwicklungen">Die wichtigsten Entwicklungen</h2>')
            teile += [block(m) for m in top]
        if n_weitere:
            teile.append('<h2 id="weitere">Weitere Meldungen</h2>')
            for ebene in EBENEN_REIHENFOLGE:
                if inhalte.get(ebene):
                    teile.append(f'<h3 class="ebene">{EBENEN_NAMEN.get(ebene, ebene)}</h3>')
                    teile += [block(m) for m in inhalte[ebene]]
        if punkte:  # Quellenpflicht: nur belegte Punkte
            titel_de = {x.get("index"): x.get("titel_de") for x in analyse.get("meldungen", [])}

            def kurztitel(m):
                """Kurzer, unterscheidbarer Linktext statt „Bekanntmachung des Bundes, Bekanntmachung des Bundes“."""
                t = titel_de.get(meldungen_alle.index(m)) if m in meldungen_alle else None
                t = (t or m["titel"]).split(" | ")[0]
                return t if len(t) <= 60 else t[:60].rsplit(" ", 1)[0] + " …"

            li = "".join(
                f'<li>{e(text)} <span class="belege">({"Quelle" if len(belege) == 1 else "Quellen"}: '
                + ", ".join(f'<a href="{e(m["link"])}" title="{e(m["titel"])}">{e(kurztitel(m))}</a>' for n, m in belege)
                + ")</span></li>" for text, belege in punkte)
            teile.append(f'<h2 id="trend">Trend der Woche</h2>'
                         '<p class="meta">Themen, zu denen es diese Woche mehrere Meldungen gab.</p>'
                         f'<ul class="trend">{li}</ul>'
                         + (f'<p class="fazit"><strong>Fazit:</strong> {e(fazit)}</p>' if fazit else ""))

        # Teil 2: neue Fördermaßnahmen als kompakte Liste
        teile.append('<h2 class="massnahmen" id="massnahmen">Neue Fördermaßnahmen</h2>')
        if not any(massnahmen.values()):
            teile.append('<p>Diese Woche gab es keine neuen Fördermaßnahmen zu deinem Profil.</p>')
        else:
            teile.append('<p class="meta">Neue Richtlinien, Bekanntmachungen und Ausschreibungen dieser Woche, '
                         'passend zu deinem Profil.</p>')
            for ebene in EBENEN_REIHENFOLGE:
                liste = massnahmen.get(ebene, [])
                if not liste:
                    continue
                teile.append(f'<h3 class="ebene">{EBENEN_NAMEN.get(ebene, ebene)} ({len(liste)})</h3>'
                             '<ul class="liste">' + "".join(zeile(m) for m in liste[:MAX_MASSNAHMEN]) + "</ul>")
                rest = liste[MAX_MASSNAHMEN:]
                if rest:
                    teile.append(f'<details><summary>Weitere {len(rest)} anzeigen</summary>'
                                 '<ul class="liste">' + "".join(zeile(m) for m in rest) + "</ul></details>")

    teile.append('<footer>KI-gestützt erstellt. Maßgeblich ist die Originalquelle.</footer>')
    return ('<!doctype html><html lang="de"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Atkinson+Hyperlegible:wght@400;700&display=swap">'
            f'<title>Wochenüberblick KW {kw}</title><style>{STIL}</style></head>'
            '<body><main>' + "".join(teile) + "</main></body></html>")


def baue_telegram(profil, auswahl, analyse, kw, meldungen_alle):
    """Kurzfassung für Telegram: erst Inhalte, dann Fördermaßnahmen als Liste."""
    top, inhalte, massnahmen = gliedere(auswahl, analyse, profil)
    zeilen = [f"<b>Wochenüberblick Forschungsförderung – KW {kw}</b>"]
    if top:
        zeilen.append("\n<b>Die wichtigsten Entwicklungen</b>")
        zeilen += [f'• <a href="{e(m["link"])}">{e(m.get("titel_de") or m["titel"])}</a>' + (f"\n{e(m['was'])}" if m.get("was") else "") for m in top]
    for ebene in EBENEN_REIHENFOLGE:
        if inhalte.get(ebene):
            zeilen.append(f"\n<b>{EBENEN_NAMEN.get(ebene, ebene)}</b>")
            zeilen += [f'• <a href="{e(m["link"])}">{e(m.get("titel_de") or m["titel"])}</a>' + (f"\n{e(m['was'])}" if m.get("was") else "")
                       for m in inhalte[ebene]]
    punkte, fazit = trend_daten(meldungen_alle, analyse)
    if punkte:
        zeilen.append("\n<b>Trend der Woche</b>")
        zeilen += ["• " + e(text) + " " + " ".join(f'<a href="{e(m["link"])}">[{n}]</a>' for n, m in belege)
                   for text, belege in punkte]
        if fazit:
            zeilen.append(f"<b>Fazit:</b> {e(fazit)}")
    if any(massnahmen.values()):
        zeilen.append("\n<b>Neue Fördermaßnahmen</b>")
        for ebene in EBENEN_REIHENFOLGE:
            liste = massnahmen.get(ebene, [])
            if liste:
                zeilen.append(f"<b>{EBENEN_NAMEN.get(ebene, ebene)}</b>")
                zeilen += [f'• <a href="{e(m["link"])}">{e(m["titel"])}</a> ({e(absender(m))}'
                           + (f", Frist {e(m['frist'])}" if m.get("frist") else "") + ")" for m in liste[:MAX_MASSNAHMEN]]
                if len(liste) > MAX_MASSNAHMEN:
                    zeilen.append(f"… und {len(liste) - MAX_MASSNAHMEN} weitere")
    if len(zeilen) == 1:
        zeilen.append("Diese Woche keine neuen Meldungen zu deinen Themen.")
    return zeilen


def sende_telegram(token, chat_id, zeilen):
    # Telegram erlaubt max. 4096 Zeichen pro Nachricht, daher in Stücke teilen
    stuecke, aktuell = [], ""
    for z in zeilen:
        if len(aktuell) + len(z) + 1 > 3900:
            stuecke.append(aktuell)
            aktuell = ""
        aktuell += z + "\n"
    stuecke.append(aktuell)
    for s in stuecke:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": s, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=30,
        )
        r.raise_for_status()


# ---------------------------------------------------------------------------
# Hauptprogramm
# ---------------------------------------------------------------------------

EN_WOERTER = {"the", "and", "of", "to", "for", "is", "are", "with", "which", "from", "will", "by", "on",
              "its", "has", "have", "be", "this", "that", "into", "new", "first", "could", "their", "more"}
DE_WOERTER = {"der", "die", "das", "und", "für", "mit", "von", "zu", "ist", "sind", "im", "den", "dem",
              "ein", "eine", "auf", "bei", "als", "des", "nicht", "wird", "werden", "zur", "zum"}


def ist_englisch(text):
    woerter = re.findall(r"[a-zäöüß]+", (text or "").lower())
    en = sum(w in EN_WOERTER for w in woerter) + sum(w.endswith("ing") and len(w) > 5 for w in woerter)
    de = sum(w in DE_WOERTER for w in woerter)
    return (en >= 2 and en > de) or (en >= 1 and de == 0 and len(woerter) >= 3)


def uebersetze_englisches(analyse, einstellungen):
    """Felder, die die KI versehentlich englisch geschrieben hat, in einem Schritt übersetzen lassen."""
    felder = ["titel_de", "was", "warum", "bedeutung", "hintergrund"]
    auftraege = [(a["index"], f, a[f]) for a in analyse.get("meldungen", [])
                 if isinstance(a.get("index"), int) for f in felder if a.get(f) and ist_englisch(a[f])]
    if not auftraege:
        return []
    liste = "\n".join(f'{{"index": {i}, "feld": "{f}", "text": {json.dumps(t, ensure_ascii=False)}}}' for i, f, t in auftraege)
    prompt = f"""Übersetze die folgenden Texte ins Deutsche. Stil und Länge beibehalten (Telegrammstil bleibt
Telegrammstil, Überschriften bleiben kurz). Nichts hinzufügen, nichts weglassen. Eigennamen von Programmen
(z. B. Horizon Europe, Choose Europe for Science, Widening) bleiben unverändert.
Antworte nur mit JSON: {{"uebersetzungen": [{{"index": <Nummer>, "feld": "<feld>", "text": "<deutscher Text>"}}]}}

{liste}"""
    bericht = []
    try:
        ergebnis = liste_aus_antwort(frage_llm(einstellungen, prompt), "uebersetzungen")
    except Exception as fehler:
        print(f"   ! Übersetzung fehlgeschlagen: {fehler}")
        return [(None, "prüfung", "fehler", f"Übersetzung ins Deutsche fehlgeschlagen: {fehler}")]
    nach_index = {a["index"]: a for a in analyse["meldungen"] if isinstance(a.get("index"), int)}
    for u in ergebnis:
        a = nach_index.get(lies_index(u.get("index")) if isinstance(u, dict) else None)
        if a and u.get("feld") in felder and u.get("text"):
            a[u["feld"]] = u["text"]
            bericht.append((a["index"], u["feld"], "korrigiert", "Ins Deutsche übersetzt"))
    print(f"   {len(bericht)} englische Texte ins Deutsche übersetzt")
    return bericht


def kandidaten_weiterlesen(meldungen, analyse):
    """Wo die KI keinen Link gewählt hat, Kandidaten über Stichworte vorschlagen.
    Ob sie passen, entscheidet danach der Prüfdurchgang."""
    for a in analyse.get("meldungen", []):
        i = a.get("index")
        if not isinstance(i, int) or not 0 <= i < len(meldungen):
            continue
        a["weiterlesen"] = [w for w in (a.get("weiterlesen") or []) if w in {x["id"] for x in WEITERLESEN}]
        if not a.get("weiterlesen"):
            probe = {**meldungen[i], **{k: v for k, v in a.items() if k != "weiterlesen"}}
            a["weiterlesen"] = [w["id"] for w in weiterlesen_fuer(probe)]


def erstelle_entwuerfe(meldungen, analyse, kw):
    """Schreibt pro Profil den Wochenüberblick (HTML) und die Telegram-Fassung (JSON) nach ausgabe/.
    Wird auch beim Veröffentlichen aufgerufen, wenn dort Sätze gestrichen wurden."""
    themen = lade_json("themen.json")["themen"]
    profile = lade_json("profile.json")["profile"]
    themen_titel = {t["id"]: t["titel"] for t in themen}
    AUSGABE.mkdir(exist_ok=True)
    for profil in profile:
        auswahl = auswahl_fuer_profil(meldungen, analyse, profil)
        kurz = "".join(c if c.isalnum() else "_" for c in profil["name"])
        (AUSGABE / f"wochenueberblick_{kurz}.html").write_text(
            baue_html(profil, auswahl, analyse, themen_titel, kw, meldungen), encoding="utf-8")
        with open(AUSGABE / f"telegram_{kurz}.json", "w", encoding="utf-8") as f:
            json.dump({"chat_id": str(profil.get("telegram_chat_id", "")).strip(),
                       "zeilen": baue_telegram(profil, auswahl, analyse, kw, meldungen)}, f, ensure_ascii=False)
        print(f"   {profil['name']}: {len(auswahl)} Meldungen")


def main():
    import pruefung

    quellen = lade_json("quellen.json")["quellen"]
    themen = lade_json("themen.json")["themen"]
    profile = lade_json("profile.json")["profile"]
    themen_titel = {t["id"]: t["titel"] for t in themen}
    kw = datetime.now().isocalendar()[1]

    print(f"1. Feeds einlesen (letzte {TAGE} Tage)")
    meldungen = sammle_meldungen(quellen)
    print(f"   {len(meldungen)} Meldungen insgesamt")
    lade_volltexte(meldungen)

    print("2. Einordnen")
    einstellungen = llm_einstellungen()
    analyse, mit_ki, ki_fehler = None, False, ""
    if einstellungen and meldungen:
        try:
            analyse = ki_analyse(meldungen, themen, einstellungen)
            mit_ki = True
            print(f"   mit KI eingeordnet (angefragt: {einstellungen[1]})")
        except Exception as fehler:
            ki_fehler = str(fehler)[:500]
            print(f"   ! KI nicht erreichbar ({fehler}), nutze einfache Einordnung")
    if analyse is None:
        analyse = einfache_analyse(meldungen)
        if not einstellungen:
            print("   ohne KI (kein API-Schlüssel hinterlegt)")

    print("3. Qualitätsprüfung")
    bericht = []
    if not mit_ki:
        grund = ki_fehler or ((f"das GitHub-Secret {FEHLENDES_SECRET} ist leer oder fehlt. Unter Settings → Secrets and variables → Actions prüfen, "
                           "ob es genau so heißt" if FEHLENDES_SECRET else "kein API-Schlüssel hinterlegt")
                          if not einstellungen else "keine Meldungen")
        bericht.append((None, "KI", "fehler",
                        f"Keine KI-Einordnung und keine Prüfung. Entwurf enthält nur Titel. Grund: {grund}. "
                        "Nicht veröffentlichen, sondern den Lauf später neu starten."))
    if mit_ki:
        for i, grund in analyse.get("ki_fehler", []):
            bericht.append((i, "KI", "fehler", f"Nur einfache Einordnung (nur Titel). Grund: {grund}"))
        kandidaten_weiterlesen(meldungen, analyse)
        bericht += pruefung.pruefe_belege(meldungen, analyse, quelltext)  # Zitat muss wörtlich in der Quelle stehen
        bericht += pruefung.pruefe_hintergrund(meldungen, analyse, quelltext)  # keine erfundenen Zahlen/Zielgruppen
        bericht += pruefung.entferne_grundwissen(analyse)  # keine Erklärungen von Grundbegriffen
        bericht += pruefung.regel_korrekturen(meldungen, analyse)
        time.sleep(PAUSE)
        bericht += pruefung.ki_pruefung(meldungen, analyse, einstellungen, frage_llm, WEITERLESEN, pause=PAUSE)
        time.sleep(PAUSE)
        bericht += uebersetze_englisches(analyse, einstellungen)
        bericht += pruefung.regel_korrekturen(meldungen, analyse)  # auch die Korrekturen der Prüfung nachprüfen
    print(f"   {len(bericht)} Einträge im Prüfbericht")

    # Plausibilitätsprüfung: Ein leerer Entwurf darf nie als "in Ordnung" durchgehen
    eingeordnet = [x for x in analyse.get("meldungen", []) if isinstance(x.get("index"), int)]
    relevant = [x for x in eingeordnet if x.get("relevant", True)]
    print(f"   Diagnose: {len(meldungen)} Meldungen, {len(eingeordnet)} eingeordnet, {len(relevant)} relevant")
    for x in eingeordnet:
        print(f"     [{x['index']}] relevant={x.get('relevant', True)} themen={x.get('themen')} "
              f"art={x.get('art')} | {meldungen[x['index']]['titel'][:70] if x['index'] < len(meldungen) else '?'}")
    if mit_ki and meldungen and not relevant:
        bericht.append((None, "LEER", "fehler",
                        f"Von {len(meldungen)} Meldungen hat die KI {len(eingeordnet)} eingeordnet und keine als relevant markiert."))

    analyse["modelle"] = sorted(GENUTZTE_MODELLE)
    analyse["kosten"] = kosten_text()
    if GENUTZTE_MODELLE:
        print(f"   Geantwortet hat: {', '.join(sorted(GENUTZTE_MODELLE))}")
        print(f"   Verbrauch: {analyse['kosten']}")
    pruefpunkte = pruefung.streiche_unsichere(bericht, analyse) if mit_ki else []
    print(f"   {len(pruefpunkte)} unsichere Sätze vorsichtshalber gestrichen")

    AUSGABE.mkdir(exist_ok=True)
    with open(AUSGABE / "analyse.json", "w", encoding="utf-8") as f:
        json.dump({"kw": kw, "meldungen": meldungen, "analyse": analyse}, f, ensure_ascii=False, indent=2)
    pruefung.schreibe_bericht(AUSGABE / "pruefbericht.html", meldungen, bericht, kw, analyse, pruefpunkte)
    with open(AUSGABE / "pruefpunkte.json", "w", encoding="utf-8") as f:
        json.dump(pruefpunkte, f, ensure_ascii=False, indent=2)

    print("4. Entwürfe erstellen (Versand erst nach Freigabe)")
    erstelle_entwuerfe(meldungen, analyse, kw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
