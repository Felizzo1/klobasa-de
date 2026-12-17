#!/usr/bin/env python3
"""Spielstätten verorten und Europlan zuordnen. Bearbeitet nur Spielstätten ohne Zuordnung (jede nur einmal).

  .venv/bin/python scripts/venues.py [--neu-versuchen] [--ohne-nominatim]

Reihenfolge:
  1. Handkorrektur (~/klobasa-de-data/zuordnung_manuell.json)
  2. Europlan über Heimverein und Liga. Vereinsvergleich: Schlüssel gleich und Gründungsjahre/Nummern passen (08/21 ≠ 1911);
     ein Schlüssel, der nur ein Ortsname ist, gilt nur bei genau einem passenden Europlan-Verein (inkl. Rechtsform) im Umkreis von 15 km.
     Gegenprobe: 1 km vom OSM-Platz an der Adresse, sonst 2 km von der eigenen Straße, sonst 3 km von der Ortsmitte,
     sonst 15 km vom PLZ-Mittelpunkt
  Für 2 und 5: Ein Europlan-Platz über 1,5 km von der eigenen Straße (OSM-Straßenindex) gilt nicht, wenn es an der Straße
  (unter 300 m) einen Europlan-Platz oder OSM-Fußballplatz gibt; sonst bleibt er. Bis 5 km bleibt er auch, wenn alle prägenden
  Wörter seines Namens (ohne Sportplatz, Sportanlage, Stadion, Platz, Rasen, Kunstrasen, Neben-/Hauptplatz, Nummern) im
  Namen der Spielstätte stehen. Für 3 (OSM-Platz nach Namen im PLZ-Gebiet)
  gilt ein Platz über 1,5 km von der eigenen Straße nie.
  3. OSM: Fußballplatz bis 300 m von der Straße bzw. mit passendem Namen im PLZ-Gebiet
     (Flächen ab 3.000 m² bevorzugt, damit keine Bolzplätze oder Schulhöfe gewählt werden)
  4. Nominatim (Straße mit Hausnummer, höchstens 4 Anfragen pro Minute, dauerhafter Zwischenspeicher);
     liegt ein Fußballplatz bis 300 m um den Treffer, gilt dieser
  5. Europlan über Entfernung (300 m) für alles mit Koordinaten aus 3 oder 4
  5c. Europlan über Namen (ohne Platz nach 2–5): Europlan-Platz bis 5 km von der eigenen Straße, dessen prägende Wörter alle im
     Namen der Spielstätte stehen; alle Treffer müssen eine Anlage (250 m) sein. Sind die prägenden Wörter nur Ortsnamen
     (PLZ-Ort, VG250-Gemeinde oder nächster OSM-Ortsknoten von Spielstätte bzw. Europlan-Platz), höchstens 1 km von der Straße,
     und der Belag muss passen (Rasen/Kunstrasen/Hartplatz; sonst anderer Platz der Anlage mit passendem Belag oder verwerfen)
  6. Rückfall, als ungefähr markiert: Straßenmitte aus OSM, sonst PLZ-Mittelpunkt
  5b. Belagprüfung (nur Belag von fussball.de, nicht bei Handkorrektur): Hat der Europlan-Platz sicher den anderen
     Belag (Name/Link-Slug „Kunstrasen“, „KR“ …, sonst OSM-surface bis 40 m um den Punkt) – bei fussball.de-Kunstrasen
     auch, wenn sein Belag unbekannt ist –, dann
       A: Europlan-Platz derselben Anlage (unter 250 m) mit passendem Belag, an dem derselbe Verein oder gar kein Verein
          eingetragen ist (nicht, wenn dort nur ein anderer Verein steht) -> dieser Platz
       B: sonst OSM-Fußballplatz mit passendem Belag unter 250 m -> Pin dorthin, Link „Europlan (Anlage)“
       C: sonst, nur wenn der Europlan-Belag sicher widerspricht: Pin bleibt, Link wird „Europlan (Anlage)“
  7. Kein eigener Europlan-Platz, aber einer derselben Anlage (unter 250 m, genaue Koordinaten, Ortsregel):
     europlan_anlage_id, auf der Seite als eigener Link „Europlan (Anlage)“, getrennt vom Platz-Link
Ortsregel: Nennt die Spielstätte einen Ort und Europlan einen anderen, ist es kein Treffer (A); nennt nur Europlan einen
  Ort über 3 km entfernt, auch nicht (B). Kein Widerspruch, wenn beide Orte in derselben Gemeinde (OSM admin_level=8) liegen.
  Wendungen mit „An der“, „An den“, „Am“, „Zum“, „Zur“ (z. B. „An der alten Ziegelei“) zählen nie als Ortsname.
  Verworfene Treffer: ~/klobasa-de-data/logs/ortsregel_<Zeitstempel>.tsv (je Lauf eine neue Datei)
Belag: fussball.de (Text/Platzart) zuerst, sonst OSM-surface.
--neu-versuchen: Spielstätten ohne Europlan-ID noch einmal bearbeiten (z. B. nach neuem Europlan-Abruf).
--belag-pruefen: nur Schritt 5b auf die gespeicherten Europlan-Zuordnungen anwenden (sonst nichts neu berechnen).
OSM-Daten © OpenStreetMap-Mitwirkende (ODbL), Nominatim © OpenStreetMap-Mitwirkende.
"""
import argparse, json, os, re, sqlite3, sys, time
from collections import Counter, defaultdict
import requests
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geo import anzahl_vereine, club_key, fold, gleicher_verein, km, nums_passen, street_key  # noqa: E402
from sperren import vorrang_aktiv  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DATA = os.path.expanduser('~/klobasa-de-data')
DB = os.environ.get('KLOBASA_DB') or os.path.join(DATA, 'klobasa.sqlite')
OSM = os.environ.get('OSM_DIR') or os.path.join(DATA, 'osm')
VG250_GEM = os.path.join(DATA, 'vg250', 'x', 'vg250_ebenen_0101', 'VG250_GEM')   # BKG-Gemeinden (Ortsnamen-Erkennung)
ORT_NAME_MAX = 1.0     # km: Namenstreffer nur über den Ortsnamen höchstens so weit von der eigenen Straße
# Rohdaten aus Europlan/fussball.de nie ins (öffentliche) Repo: beide liegen in ~/klobasa-de-data
EP_PATH = os.path.join(DATA, 'europlan', 'europlan_de.json')
MANUAL_PATH = os.path.join(DATA, 'zuordnung_manuell.json')
UA = 'Klobasa-Planer-DE/0.1 (privates Projekt; Geokodierung von Sportplaetzen, Zwischenspeicher)'
NOMINATIM_PAUSE = 15.0  # 4 pro Minute
PLZ_RADIUS = 15.0
ORT_PLZ_RADIUS = 25.0  # km: Ort der Adresse um den PLZ-Mittelpunkt
ORT_RADIUS = 3.0        # km: Ortsregel greift nur, wenn der im Europlan-Namen genannte Ort weiter weg liegt
ORTSREGEL_LOG = os.path.join(DATA, 'logs', time.strftime('ortsregel_%Y%m%d-%H%M%S.tsv'))
ANLAGE = 0.25           # km: Plätze näher beieinander gelten als eine Anlage
EP_RADIUS = 0.30        # km: Europlan über Entfernung
PITCH_RADIUS = 0.3      # km: Fußballplatz um den Straßen- bzw. Adresspunkt
MIN_FLAECHE = 3000      # m²: kleinere Flächen nur, wenn es nichts Größeres gibt
UNGEFAEHR = ('osm_strasse', 'osm_ortsteil', 'plz')
ORTSTEIL_RADIUS = 1.5  # km: Fußballplatz um den Ortsknoten eines im Namen genannten Ortsteils
STRASSE_MAX = 1.5      # km: ein Platz weiter weg von der eigenen Straße gilt nicht, wenn es an der Straße eine Alternative gibt

ART_RE = re.compile(r'kunstrasen|kunststoff|\bkr\b|\bkrp\b|\bkura\b|artificial', re.I)
STOP = {'sportplatz', 'sportanlage', 'spa', 'spo', 'stadion', 'platz', 'rasen', 'rasenplatz', 'kunstrasen', 'kunstrasenplatz',
        'kr', 'kura', 'sportpark', 'sportzentrum', 'spz', 'sportgelaende', 'anlage', 'am', 'an', 'der', 'die', 'das', 'im',
        'in', 'str', 'strasse', 'weg', 'hauptplatz', 'nebenplatz', 'neu', 'alt', 'und', 'b', 'a', 'sp', 'sportstaette',
        'waldsportplatz', 'rasenpl', 'hartplatz', 'tenne', 'halle', 'sporthalle', 'kleinfeld', 'vereinsgelaende',
        'f', 'fussball', 'fussballplatz', 'arena', 'jahnsportplatz'}

# Allgemeine Wörter in Europlan-Platznamen (zählen nicht als prägend), dazu Artikel/Präpositionen
ALLGEMEIN = {'sportplatz', 'sportanlage', 'stadion', 'platz', 'rasen', 'kunstrasen', 'nebenplatz', 'hauptplatz', 'rasenplatz',
             'kunstrasenplatz', 'am', 'an', 'auf', 'bei', 'beim', 'der', 'die', 'das', 'dem', 'den', 'des', 'im', 'in', 'zum', 'zur',
             'und', 'vom', 'von',
             # allgemeine Anlagenwörter
             'waldsportplatz', 'sportzentrum', 'schulsportplatz', 'schulsportanlage', 'sportpark', 'sportgelaende',
             'bezirkssportanlage', 'sportstaette', 'trainingsplatz', 'hartplatz', 'tennenplatz', 'kampfbahn',
             # Vereinskürzel und Rechtsformen
             'tsg', 'djk', 'sv', 'fc', 'tsv', 'sg', 'vfb', 'vfl', 'vfr', 'sc', 'fsv', 'spvgg', 'asv', 'bsc', 'ssv', 'tus', 'tv', 'tsc',
             'sf', 'fv', 'ksv', 'esv', 'psv', 'bsg', 'spg', 'sgm', 'fsg', 'jsg', 'usv', 'lsv', 'ffc', 'sportfreunde', 'sportverein',
             'turnverein', 'ev'}
NAME_MAX = 5.0          # km: bis hierhin bleibt ein Europlan-Platz trotz Straßenregel, wenn sein Name passt

def praegend(name):
    """Prägende Wörter eines Platznamens: ohne allgemeine Wörter, Nummern, Einzelbuchstaben und Sponsorzusatz
    („Stadion Laumeskamp powered by Roessler“ -> {'laumeskamp'})."""
    n = re.sub(r'\bpowered by\b.*$', ' ', fold(name or ''))
    return {w for w in re.sub(r'[^a-z0-9]+', ' ', n).split()
            if w not in ALLGEMEIN and not re.fullmatch(r'\d+[a-z]?|[a-z]\d*', w)}

def name_passt(venue_name, ep_name):
    """Alle prägenden Wörter des Europlan-Namens stehen im Spielstätten-Namen, als ganzes Wort, Bindestrich-Teil oder
    zusammengeschrieben mit Nachbarwörtern („Laubuseschbach“ in „Weilmünster-Laubuseschbach“, „Jahn-Stadion“ in
    „Jahnstadion“, aber nicht „Neckar“ in „Neckarelz“)."""
    pw = praegend(ep_name)
    vw = set(re.sub(r'[^a-z0-9]+', ' ', fold(venue_name or '')).split())
    # zusammengeschrieben: aufeinanderfolgende Europlan-Wörter ergeben ein Wort der Spielstätte
    # („Jahn-Stadion“ = „Jahnstadion“, „Säbener Straße“ = „Säbenerstraße“), nie ein Wortteil („Neckar“ ≠ „Neckarelz“)
    ew = re.sub(r'[^a-z0-9]+', ' ', re.sub(r'\bpowered by\b.*$', ' ', fold(ep_name or ''))).split()
    drin = set(w for w in ew if w in vw)
    for i in range(len(ew)):
        for j in range(i + 2, min(len(ew), i + 4) + 1):
            if ''.join(ew[i:j]) in vw: drin.update(ew[i:j])
    return bool(pw) and pw <= drin

def toks(s):
    return {w for w in re.sub(r'[^a-z0-9]+', ' ', fold(s or '')).split() if len(w) > 2 and w not in STOP and not w.isdigit()}

def is_art(name):
    return bool(ART_RE.search(name or ''))

def osm_belag(surface):
    s = (surface or '').lower()
    if s in ('artificial_turf', 'artificial', 'astroturf', 'synthetic', 'kunstrasen'): return 'kunstrasen'
    if s in ('grass', 'grass_paver', 'natural_turf'): return 'rasen'
    return None

PLATZ_NR = re.compile(r'(?i)(?<![a-zäöüß])(?:platz|pl\.|spielfeld|feld|kunstrasenplatz|rasenplatz)\s*(?:nr\.?\s*)?(\d{1,2})(?!\d)')

def platz_nr(name):
    m = PLATZ_NR.search(name or '')
    return m.group(1) if m else None

def by_belag(cands, belag):
    """Mehrere Plätze einer Anlage: nach Belag wählen. -> Platz oder None (unentschieden)."""
    if len(cands) == 1:
        return cands[0]
    if belag == 'kunstrasen':
        a = [s for s in cands if is_art(s['name'])]
        if len(a) == 1: return a[0]
    elif belag == 'rasen':
        a = [s for s in cands if not is_art(s['name']) and not re.search(r'nebenplatz|trainingsplatz', s['name'], re.I)]
        if len(a) == 1: return a[0]
        a = [s for s in cands if not is_art(s['name'])]
        if len(a) == 1: return a[0]
    h = [s for s in cands if re.search(r'hauptplatz', s['name'], re.I)]
    return h[0] if len(h) == 1 else None

class Grid:
    def __init__(self, items, lat, lon):
        self.g = defaultdict(list); self.lat, self.lon = lat, lon
        for it in items:
            self.g[(int(lat(it) * 50), int(lon(it) * 30))].append(it)
    def near(self, la, lo, r):
        out = []
        cy, cx = int(la * 50), int(lo * 30)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for it in self.g.get((cy + dy, cx + dx), ()):
                    d = km(la, lo, self.lat(it), self.lon(it))
                    if d <= r: out.append((d, it))
        # fest sortiert: Entfernung, dann ID, dann Lage (OSM-Plätze haben keine ID); Gleichstand nie von der Einfügereihenfolge abhängig
        return sorted(out, key=lambda x: (round(x[0], 6), str(x[1].get('id') or ''), self.lat(x[1]), self.lon(x[1])))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--neu-versuchen', action='store_true')
    ap.add_argument('--nur', help='nur Spielstätten, deren Schlüssel diesen Text enthält (Diagnose, gibt Zwischenschritte aus)')
    ap.add_argument('--alle', action='store_true', help='alle Spielstätten neu bearbeiten (z. B. nach neuem OSM-Straßenindex)')
    ap.add_argument('--ohne-nominatim', action='store_true')
    ap.add_argument('--belag-pruefen', action='store_true', help='nur Schritt 5b auf gespeicherte Europlan-Zuordnungen anwenden')
    ap.add_argument('--europlan', default=EP_PATH)
    ap.add_argument('--trocken', action='store_true', help='nichts speichern (Test)')
    ap.add_argument('--ende', help='Zeitgrenze HH:MM: danach keine weiteren Spielstätten, Rest im nächsten Lauf (Code 3)')
    ap.add_argument('--nachgeben', action='store_true', help='Vorrang des täglichen Laufs beachten: anhalten, Code 4')
    a = ap.parse_args()
    ende = None
    if a.ende:
        from datetime import datetime, timedelta
        h, m = map(int, a.ende.split(':')); d = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
        ende = (d + timedelta(days=1) if d <= datetime.now() else d).timestamp()
    c = sqlite3.connect(DB)
    for col in ('osm_id TEXT', 'belag_quelle TEXT', 'bearbeitet INTEGER', 'koord_ungefaehr INTEGER', 'europlan_anlage_id INTEGER'):
        try: c.execute(f'ALTER TABLE spielstaetten ADD COLUMN {col}')
        except sqlite3.OperationalError: pass
    c.execute('CREATE TABLE IF NOT EXISTS nominatim (anfrage TEXT PRIMARY KEY, antwort TEXT, geholt INTEGER)')
    c.execute("UPDATE spielstaetten SET belag_quelle='fussball.de' WHERE belag!='unbekannt' AND belag_quelle IS NULL")

    # ---- Stammdaten
    plz = json.load(open(os.path.join(OSM, 'plz.json')))
    streets = json.load(open(os.path.join(OSM, 'streets.json'), encoding='utf-8'))
    pitches = [dict(zip(('id', 'art', 'name', 'surface', 'lat', 'lon', 'plz', 'sport', 'flaeche'), r))
               for r in json.load(open(os.path.join(OSM, 'pitches.json'), encoding='utf-8'))]
    pgrid = Grid(pitches, lambda p: p['lat'], lambda p: p['lon'])
    named_by_plz = defaultdict(list)
    for p in pitches:
        if p['name'] and p['plz']:
            named_by_plz[p['plz']].append(p)
    EPD = json.load(open(a.europlan, encoding='utf-8'))
    EP = EPD['stadiums']; EP_BY_ID = {s['id']: s for s in EP}
    egrid = Grid(EP, lambda s: s['lat'], lambda s: s['lon'])

    def gleiche_nummer(v, s):
        """Nennt die Spielstätte eine Platznummer („Sportpark Ostra Platz 21“), gilt der Europlan-Platz derselben Anlage (250 m)
        mit dieser Nummer – auch wenn Verein/Liga auf einen anderen Platz zeigten (Dresdner SC II: Platz 11 statt 21)."""
        n = platz_nr(v['name'])
        if not n or not s or platz_nr(s['name']) == n:
            return s
        gleich = [x for _, x in egrid.near(s['lat'], s['lon'], ANLAGE) if platz_nr(x['name']) == n]
        return gleich[0] if len(gleich) == 1 else s
    ep_by_club = defaultdict(list)
    for s in EP:
        for cl in s['clubs']:
            if cl.lower().startswith('ehemals'):
                continue
            k = club_key(cl)
            if k and (s, cl) not in ep_by_club[k]:
                ep_by_club[k].append((s, cl))
    # Europlan-Liga je Staffel über gemeinsame Vereine
    leagues = []; leagues_n = []   # leagues_n: Schlüssel -> alle (Vereinsname, Stadion) der Liga
    for L in EPD['leagues']:
        en = defaultdict(list)
        for cl, sid in L['entries']:
            k = club_key(cl)
            if k: en[k].append((cl, sid))
        leagues_n.append(en)
        ent = {}
        for cl, sid in L['entries']:
            k = club_key(cl)
            if k and k not in ent: ent[k] = sid
        leagues.append(ent)
    lg_by_key = defaultdict(list)
    for j, ent in enumerate(leagues):
        for k in ent: lg_by_key[k].append(j)
    staffel_keys = defaultdict(set)
    for sid, h, g in c.execute('SELECT staffel_id, heim, gast FROM spiele'):
        staffel_keys[sid].update(k for k in (club_key(h), club_key(g)) if k)
    staffel_league = {}
    for sid, ks in staffel_keys.items():
        cnt = Counter(j for k in ks for j in lg_by_key.get(k, ()))
        if cnt:
            j, ov = min(cnt.items(), key=lambda x: (-x[1], x[0]))   # meiste gemeinsame Vereine, dann kleinste Liga-Nr.
            if ov >= 3 and ov >= 0.5 * min(len(ks), len(leagues[j])): staffel_league[sid] = j
    manual = {}
    if os.path.exists(MANUAL_PATH):
        from crawl import venue_key
        for e in json.load(open(MANUAL_PATH, encoding='utf-8')).get('eintraege', []):
            manual[venue_key(e['spielstaette'])] = e

    # ---- zu bearbeitende Spielstätten
    cond = "europlan_id IS NOT NULL AND belag_quelle='fussball.de'" if a.belag_pruefen else '1=1' if a.alle or a.nur else 'bearbeitet IS NULL' + (' OR europlan_id IS NULL' if a.neu_versuchen else '')
    venues = [dict(zip(('key', 'raw', 'name', 'strasse', 'plz', 'ort', 'belag', 'platzart', 'bq', 'alt'), r[:9] + (r[9:],))) for r in
              c.execute(f'''SELECT schluessel, rohtext, name, strasse, plz, ort, belag, platzart, belag_quelle,
                                   lat, lon, koord_herkunft, europlan_id, zuordnung_herkunft, osm_id, europlan_anlage_id
                            FROM spielstaetten WHERE {cond}''')]
    if a.nur:
        venues = [v for v in venues if a.nur.lower() in v['key']]
    # Ortsregel: Nennt der Europlan-Name einen Ort (Wort, das Ort einer Spielstätte ist, z. B. „Beilrode“), der weder in
    # der Spielstätte steht noch höchstens 3 km entfernt liegt, passt der Platz nicht. Ortsteil und Gemeinde dürfen
    # verschieden heißen; entscheidend ist die Entfernung. Koordinaten der Orte aus OSM (alle Orte dieses Namens),
    # sonst die PLZ-Mittelpunkte der Spielstätten in diesem Ort.
    osm_places = defaultdict(list); osm_places_gem = defaultdict(list)
    osm_places_full = json.load(open(os.path.join(OSM, 'places.json'), encoding='utf-8'))
    osm_places_by_first = defaultdict(list)
    for k in osm_places_full: osm_places_by_first[k.split()[0] if k else ''].append(k)
    gj = json.load(open(os.path.join(OSM, 'gemeinden.json'), encoding='utf-8'))
    GEM = gj['gem']; gem_by_word = defaultdict(list)
    for i, (gn, la, lo) in enumerate(GEM):
        for w in gn.split():
            if len(w) >= 4: gem_by_word[w].append((i, la, lo))
    for nm, pts in osm_places_full.items():
        if len(nm.split()) <= 2:
            gids = gj['orte'].get(nm) or [-1] * len(pts)
            for w in nm.split():
                if len(w) >= 4: osm_places[w] += pts; osm_places_gem[w] += gids
    def gemeinden_of(w, ref):
        """Gemeinde des nächsten Orts dieses Namens (bis 15 km um ref) und die nächste Gemeinde dieses Namens (bis 20 km)."""
        if not ref: return set()
        out = set()
        c1 = [(km(ref[0], ref[1], la, lo), g) for (la, lo), g in zip(osm_places.get(w, ()), osm_places_gem.get(w, ()))]
        c1 = [x for x in c1 if x[0] <= PLZ_RADIUS]
        if c1 and min(c1)[1] >= 0: out.add(min(c1)[1])
        c2 = [(km(ref[0], ref[1], la, lo), i) for i, la, lo in gem_by_word.get(w, ())]
        c2 = [x for x in c2 if x[0] <= 20]
        if c2: out.add(min(c2)[1])
        return out
    def same_gemeinde(ws1, ws2, ref1, ref2):
        """ws1: Ortswörter der Spielstätte (bezogen auf ref1), ws2: Ortswörter von Europlan (bezogen auf den Europlan-Platz)."""
        g1 = set().union(*(gemeinden_of(w, ref1) for w in ws1)) if ws1 else set()
        return bool(g1) and any(g1 & gemeinden_of(w, ref2) for w in ws2)
    # Wendungen wie „An der alten Ziegelei“, „Am Wasserturm“, „Zur Linde“: nie Ortsname
    PHRASE = re.compile(r'\b(?i:an\s+der|an\s+den|an\s+dem|am|zum|zur)\s+(?:[a-zäöüß][\w.-]*\s+)*[\w.-]+')
    def no_phrase(name):
        return PHRASE.sub(' ', name or '')
    PLACES = defaultdict(list)
    for o, z in c.execute('SELECT DISTINCT ort, plz FROM spielstaetten WHERE ort IS NOT NULL'):
        for w in toks(re.sub(r'/.*$', '', o)):
            if len(w) >= 4 and z in plz: PLACES[w].append(plz[z])
    rejected = []
    def ort_point(v, weit=False):
        """OSM-Ortsknoten des Spielstätten-Orts (bei gleichnamigen Orten der nächste zum PLZ-Mittelpunkt, bis 15 km).
        weit=True (nur für die Wahl unter gleichnamigen Straßen): bis 25 km – in großen ländlichen PLZ-Gebieten liegt der
        Mittelpunkt oft 15–20 km vom Ort –, dazu Namen mit Zusatz („Mühlberg/Elbe“) und Teile von Doppelnamen („Gülitz-Reetz“)."""
        pc = plz.get(v['plz'] or '')
        nm = re.sub(r'[^a-z0-9]+', ' ', fold(re.sub(r'/.*$', '', v['ort'] or ''))).strip()
        pts = [] if not nm else osm_places_full.get(nm, [])
        if weit and nm and not pts:
            pts = [p for k in osm_places_by_first.get(nm.split()[0], ()) if k.startswith(nm + ' ') for p in osm_places_full[k]]
        if weit and nm and not pts:
            pts = [p for w in nm.split() if len(w) >= 4 for p in osm_places_full.get(w, [])]
        if not pc or not pts: return None
        d, p = min((km(pc[0], pc[1], la, lo), (la, lo)) for la, lo in pts)
        return p if d <= (ORT_PLZ_RADIUS if weit else PLZ_RADIUS) else None
    def place_words(name, ref):
        """Wörter eines Namens, die einen Ort bezeichnen: Ort einer Spielstätte oder OSM-Ort bis 15 km."""
        out = set()
        for w in toks(no_phrase(name)):
            if w in PLACES or (ref and any(km(ref[0], ref[1], la, lo) <= PLZ_RADIUS for la, lo in osm_places.get(w, ()))):
                out.add(w)
        return out
    def same(a, b):  # gleich bis auf Endung („Döbeln“/„Döbelner“)
        return a == b or (len(a) >= 5 and len(b) >= 5 and a[:5] == b[:5])
    def other_place(v, s, ref):
        """True = Europlan-Platz passt nicht (und wird protokolliert)."""
        own = toks(v['name']) | toks(v['ort'] or '') | toks(v['strasse'] or '')
        # Regel A: fussball.de-Name nennt einen Ort, Europlan-Name einen anderen -> kein Treffer, egal wie nah
        vp = place_words(v['name'], ref)
        ep = {w for w in place_words(s['name'], ref) if not any(same(w, o) for o in own)}  # „An der Mulde“ = Straße
        # Nennt der Europlan-Name den Ort der Spielstätte auch selbst (zweisprachig: „Nebelschütz / Njebjelčicy“), greift A nicht
        if vp and ep and not any(same(a, b) for a in vp for b in ep | toks(s['name'])):
            if same_gemeinde(vp, ep, ref, (s['lat'], s['lon'])):  # Ortsteil und Gemeinde (z. B. Mühlbach in Müglitztal): kein Widerspruch
                return False
            rejected.append((v['raw'], s['id'], s['name'], 'A: Spielstätte nennt ' + '/'.join(sorted(vp)) +
                             ', Europlan ' + '/'.join(sorted(ep)), ''))
            return True
        # Regel B: Europlan-Name nennt einen Ort, der nicht in der Spielstätte steht und über 3 km entfernt liegt
        for w in toks(no_phrase(s['name'])):
            if w in PLACES and not any(same(w, o) for o in own) and ref:
                pts = osm_places.get(w) or PLACES[w]
                d = min(km(ref[0], ref[1], la, lo) for la, lo in pts)
                if d > ORT_RADIUS and not same_gemeinde(toks(v['ort'] or '') | toks(no_phrase(v['name'])), {w}, ref, (s['lat'], s['lon'])):
                    rejected.append((v['raw'], s['id'], s['name'], 'B: Europlan nennt ' + w, round(d, 1)))
                    return True
        return False
    homes = defaultdict(list)
    for key, heim, sid in c.execute("SELECT spielstaette, heim, staffel_id FROM spiele WHERE spielstaette_quelle IN ('druck','verein')"):
        homes[key].append((heim, sid))
    print(f'{len(venues)} Spielstätten zu bearbeiten; Europlan {len(EP)} Stadien, {len(staffel_league)} Staffeln mit Europlan-Liga; '
          f'OSM {len(pitches)} Plätze, {len(streets)} Straßen, {len(plz)} PLZ', flush=True)
    st = Counter()

    def set_(v, **kw):
        v.update(kw)

    def ep_club(v, osm_p):
        """Schritt 2: Stimmen aller Heimspiele für ein Europlan-Stadion des Heimvereins.
        Gegenprobe: höchstens 1 km vom OSM-Platz an der Adresse, sonst 3 km vom OSM-Ortsknoten, sonst 2 km von der Straßenmitte, sonst 15 km vom
        PLZ-Mittelpunkt. Fängt gleichnamige Vereine und Plätze von Partnervereinen einer Spielgemeinschaft ab."""
        sp = street_point(v); op = ort_point(v)
        if osm_p and not (v.get('strasse_unsicher') and op): ref, rad = (osm_p['lat'], osm_p['lon']), 1.0
        elif sp: ref, rad = sp, 2.0   # eigene Straße vor Ortsmitte (Bottrop: Ortsmitte 3 km ließ den Platz eines anderen Vereins zu)
        elif op: ref, rad = op, 3.0
        else: ref, rad = plz.get(v['plz'] or ''), PLZ_RADIUS
        if not ref:
            return None, 'keine PLZ'
        pc = ref
        oref = op or ref  # Ortsregel misst ab dem Ort der Spielstätte
        votes = Counter(); ambig = 0
        for team, sid in homes.get(v['key'], []):
            prior = None
            ok_team, _ = ep_vereinsplaetze(team, oref, v)
            if sid in staffel_league and ok_team:
                ents = [(cl, x) for cl, x in leagues_n[staffel_league[sid]].get(club_key(team), []) if nums_passen(team, cl)]
                if ents and anzahl_vereine([cl for cl, _ in ents]) == 1:
                    prior = EP_BY_ID.get(ents[0][1])
            parts = [team] + [p for p in re.split(r'\s*/\s*', re.sub(r'^SpG\.?\s*', '', team)) if p.strip()] if '/' in team else [team]
            cands = {}
            for p in parts:
                for s in ep_vereinsplaetze(p, oref, v)[1]:
                    cands[s['id']] = s
            if prior: cands.setdefault(prior['id'], prior)
            # Straße als Bezug: bei mehreren gleichnamigen Teilen zählt der nächste Teil
            refs = street_parts(v) if (ref is sp and v.get('strasse_unsicher')) else [pc]
            # fest sortiert: Entfernung zum Bezugspunkt, dann Europlan-ID
            alle = sorted(cands.values(), key=lambda s: (round(km(pc[0], pc[1], s['lat'], s['lon']), 6), s['id']))
            cands = [s for s in alle if (min(km(r[0], r[1], s['lat'], s['lon']) for r in refs) <= rad
                                         or (ref is sp and name_passt(v['name'], s['name'])
                                             and (strasse_km(v, s['lat'], s['lon']) or 99)
                                             <= (ORT_NAME_MAX if nur_ortsname(v, s) else NAME_MAX)))
                     and not weit_von_strasse(v, s['lat'], s['lon'], s) and not other_place(v, s, oref)]
            if not cands:
                # Rückfall: Platz des Heimvereins mit passendem Namen („Sportplatz Auerswalde“), eindeutig, bis 15 km
                # um Ort bzw. PLZ-Mitte (Gegenprobe wie im Bauplan) – wenn die Straße die Lage nicht eindeutig angibt
                vt = toks(v['name']); weit = [r for r in (op, plz.get(v['plz'] or '')) if r]
                cands = [s for s in alle if vt & toks(s['name']) and weit
                         and min(km(r[0], r[1], s['lat'], s['lon']) for r in weit) <= PLZ_RADIUS
                         and not weit_von_strasse(v, s['lat'], s['lon'], s) and not other_place(v, s, oref)]
                if len({s['id'] for s in cands}) != 1:
                    continue
            pick = None
            # Name der Spielstätte steht im Stadionnamen („Willy-Tröger-Stadion“)
            vt = toks(v['name'])
            named = [s for s in cands if vt and vt & toks(s['name'])]
            if len(named) == 1: pick = named[0]
            elif len({s['id'] for s in cands}) == 1: pick = cands[0]
            else:
                pool = named or cands
                anchor = prior if prior and prior in pool else pool[0]
                anlage = [s for s in pool if km(anchor['lat'], anchor['lon'], s['lat'], s['lon']) <= ANLAGE]
                if len(anlage) == len(pool) or (prior and prior in pool):
                    pick = by_belag(anlage, v['belag']) or (prior if prior in anlage else None)
            if pick: votes[pick['id']] += 2 if prior and pick['id'] == prior['id'] else 1
            else: ambig += 1
        if not votes:
            return None, 'mehrdeutig' if ambig else 'kein Verein'
        sid, n = min(votes.items(), key=lambda x: (-x[1], x[0]))   # meiste Stimmen, dann kleinste Europlan-ID
        if n >= 0.6 * sum(votes.values()):
            return EP_BY_ID[sid], None
        return None, 'mehrdeutig'

    def ep_vereinsplaetze(team, ref, v):
        """Europlan-Plätze eines Vereins: gleicher Schlüssel und passende Gründungsjahre/Nummern (08/21 ≠ 1911).
        Besteht der Schlüssel nur aus einem Ortsnamen („bottrop“, „koeln“) und passen bei Europlan im Umkreis von 15 km
        mehrere Vereine, gilt er nur, wenn genau einer davon dieselbe Rechtsform hat („SF“ ≠ „SV“) und einen Platz bis 1,5 km
        von der eigenen Straße, oder wenn genau ein Kandidat (eine Anlage) unter 1 km von der eigenen Straße liegt. Rückgabe (gültig, Plätze)."""
        k = club_key(team)
        if not k: return False, []
        hits = [(s, cl) for s, cl in ep_by_club.get(k, []) if nums_passen(team, cl)]
        if k in osm_places_full and ref:
            alle_nah = [(s, cl) for s, cl in hits if km(ref[0], ref[1], s['lat'], s['lon']) <= PLZ_RADIUS]
            if anzahl_vereine([cl for _, cl in alle_nah]) > 1:
                # mehrere Vereine: gültig sind a) die Plätze des einzigen Vereins mit gleicher Rechtsform („TSV Fortuna
                # Wuppertal“ ≠ „FC 1919 Wuppertal“), wenn einer davon höchstens 1,5 km von der eigenen Straße liegt (oder Straße
                # unbekannt), und b) genau ein Kandidat (eine Anlage, Plätze unter 250 m beieinander) unter 1 km von der eigenen
                # Straße (Bad Ems: Silberau). Beides zusammen geht in die Abstimmung; sonst kein Treffer.
                out = {}
                rf = [(s, cl) for s, cl in hits if gleicher_verein(team, cl)]
                rf_nah = [cl for s, cl in rf if km(ref[0], ref[1], s['lat'], s['lon']) <= PLZ_RADIUS]
                if anzahl_vereine(rf_nah) == 1 and (not street_parts(v) or
                                                    any(strasse_km(v, s['lat'], s['lon']) <= STRASSE_MAX for s, _ in rf)):
                    out.update((s['id'], s) for s, _ in rf)
                an_str = list({s['id']: s for s, _ in alle_nah if (strasse_km(v, s['lat'], s['lon']) or 99) < 1.0}.values())
                if an_str and all(km(an_str[0]['lat'], an_str[0]['lon'], s['lat'], s['lon']) <= ANLAGE for s in an_str):
                    out.update((s['id'], s) for s in an_str)
                return bool(out), list(out.values())
        return True, [s for s, _ in hits]

    def strasse_km(v, la, lo):
        """Entfernung zur eigenen Straße (nächster gleichnamiger Teil im PLZ-Gebiet), None ohne Straße im Index."""
        teile = street_parts(v)
        return min(km(t[0], t[1], la, lo) for t in teile) if teile else None

    def strasse_alternative(v):
        """Gibt es an der eigenen Straße (unter 300 m) einen Europlan-Platz oder OSM-Fußballplatz?"""
        if 'str_alt' not in v:
            v['str_alt'] = any(egrid.near(t[0], t[1], EP_RADIUS) or
                               any(p['art'] == 'pitch' and (not p['sport'] or 'soccer' in p['sport'])
                                   for _, p in pgrid.near(t[0], t[1], PITCH_RADIUS))
                               for t in street_parts(v))
        return v['str_alt']

    def weit_von_strasse(v, la, lo, s=None):
        """True: Punkt über 1,5 km von der eigenen Straße UND dort gibt es eine bessere Alternative (Europlan- oder
        OSM-Fußballplatz unter 300 m von der Straße). Ohne Alternative bleibt der Treffer (lange Straßen, Straßenindex ungenau).
        Europlan-Platz s bis 5 km bleibt auch, wenn alle prägenden Wörter seines Namens im Spielstätten-Namen stehen
        („Waldstadion“ für „Waldstadion Ellewick (Rasen1)“, nicht „Sportplatz Schulzentrum Kelheim“ für „Sportanlage Kelheim-SC“)."""
        d = strasse_km(v, la, lo)
        if d is None or d <= STRASSE_MAX or not strasse_alternative(v):
            return False
        return not (s and d <= NAME_MAX and name_passt(v['name'], s['name']))

    def size_pref(ps):
        """Flächen ab 3.000 m² zuerst, dann nur als Punkt erfasste Plätze, zuletzt kleine Flächen."""
        for ok in (lambda p: p['flaeche'] >= MIN_FLAECHE, lambda p: p['flaeche'] == 0, lambda p: True):
            sel = [x for x in ps if ok(x[1] if isinstance(x, tuple) else x)]
            if sel: return sel
        return []

    def pitch_near(v, la, lo):
        vt = toks(v['name'])
        near = size_pref([(d, p) for d, p in pgrid.near(la, lo, PITCH_RADIUS) if p['art'] == 'pitch' or p['name']])
        def score(dp):
            d, p = dp
            sc = -d * 4
            if vt & toks(p['name']): sc += 3
            b = osm_belag(p['surface'])
            if b and v['belag'] != 'unbekannt': sc += 1.5 if b == v['belag'] else -1.5
            if p['art'] != 'pitch': sc -= 0.5
            return sc
        return min(near, key=lambda dp: (-score(dp), dp[0], dp[1]['lat'], dp[1]['lon']))[1] if near else None

    def name_orte(v):
        """Ortsknoten zu Ortsnamen im Namen der Spielstätte, die nicht der Ort der Adresse sind
        („Waldsportplatz Zabeltitz“ bei „01561 Großenhain“), bis 15 km um den Ort der Adresse oder den PLZ-Mittelpunkt;
        je Name der nächste."""
        if 'name_orte' in v: return v['name_orte']
        pc = plz.get(v['plz'] or ''); out = []
        if pc:
            own = toks(re.sub(r'/.*$', '', v['ort'] or ''))
            ws = re.sub(r'[^a-z0-9]+', ' ', fold(no_phrase(v['name']))).split()
            zwei = {f'{a} {b}' for a, b in zip(ws, ws[1:]) if f'{a} {b}' in osm_places_full}   # „Groß Kölzig“
            for w in sorted(zwei) + sorted(toks(no_phrase(v['name'])) - {x for z in zwei for x in z.split()}):
                if len(w) < 4 or any(same(w, o) for o in own) or w in own: continue
                # nur vollständige Ortsnamen („zabeltitz“), nicht Wortteile wie „neuer“ aus „Neuer Anbau“
                refs = [r for r in (ort_point(v, weit=True), pc) if r]   # große PLZ-Gebiete: vom Ort der Adresse aus messen
                pts = [(min(km(r[0], r[1], la, lo) for r in refs), (la, lo)) for la, lo in osm_places_full.get(w, ())]
                pts = [x for x in pts if x[0] <= PLZ_RADIUS]
                # nur Ortsteile derselben Gemeinde (Zabeltitz gehört zu Großenhain; Lübeck nicht zu Schönberg)
                # nur Ortsteile derselben Gemeinde (Zabeltitz gehört zu Großenhain; Lübeck nicht zu Schönberg); ohne
                # auffindbaren Ort der Adresse (Amtsname wie „Neiße-Malxetal“) genügt die Nähe zur PLZ
                if pts and (same_gemeinde({w}, own, refs[0], refs[0]) if own and ort_point(v, weit=True) else True):
                    out.append(min(pts)[1])
        v['name_orte'] = out
        return out

    def street_parts(v):
        """Teile der Straße im PLZ-Gebiet, sortiert nach Nähe zum im Namen genannten Ortsteil, sonst zum Ort der Adresse,
        sonst zum PLZ-Mittelpunkt. v['strasse_unsicher']: mehrere Teile und kein Ortsteil im Namen (Wahl nur geschätzt)."""
        val = streets.get(f"{v['plz']}|{street_key(v['strasse'] or '')}") if v['strasse'] and v['plz'] else None
        if not val: return []
        teile = [t[:2] for t in (val if isinstance(val[0], list) else [val])]
        hints = name_orte(v) or [p for p in [ort_point(v, weit=True), plz.get(v['plz'] or '')] if p][:1]
        v['strasse_unsicher'] = len(teile) > 1 and not name_orte(v)
        if len(teile) > 1 and hints:
            teile.sort(key=lambda t: min(km(t[0], t[1], h[0], h[1]) for h in hints))
        return teile

    def street_point(v):
        t = street_parts(v)
        return t[0] if t else None

    def osm_locate(v):
        """Schritt 3: Platz bis 300 m von der Straße, sonst benannter Platz im PLZ-Gebiet."""
        vt = toks(v['name'])
        teile = street_parts(v)
        if len(teile) > 1:  # gleichnamige Straßenteile: Platz mit passendem Namen an irgendeinem Teil vor dem nächstgelegenen
            ps = [p for p in (pitch_near(v, t[0], t[1]) for t in teile) if p]
            named = [p for p in ps if vt & toks(p['name'])]
            if named: return named[0]
            p0 = pitch_near(v, teile[0][0], teile[0][1])   # nur der gewählte (nächste) Teil, nie ein Platz an einem anderen
            if p0: return p0
        elif teile:
            p = pitch_near(v, teile[0][0], teile[0][1])
            if p: return p
        if vt and v['plz']:
            hits = size_pref([p for p in named_by_plz.get(v['plz'], []) if len(vt & toks(p['name'])) >= max(1, min(2, len(vt)))])
            if hits:
                # mehrere Plätze derselben Anlage: Belag entscheidet, sonst der erste
                if v['belag'] != 'unbekannt':
                    hits = [p for p in hits if osm_belag(p['surface']) == v['belag']] or hits
                h = hits[0]
                # Namenstreffer über 1,5 km von der eigenen Straße gilt nie (trifft oft nur den Gemeindenamen, z. B. „Sportplatz
                # Bad Endbach“ für „HP Bad Endbach-Bottenhorn“); dann lieber Europlan über den Verein oder die Straßenmitte
                if all(km(h['lat'], h['lon'], p['lat'], p['lon']) <= 1 for p in hits) and not (strasse_km(v, h['lat'], h['lon']) or 0) > STRASSE_MAX:
                    return h
        # Ortsteil im Namen („Waldsportplatz Zabeltitz“): Fußballplatz im Umkreis seines Ortsknotens
        for la, lo in name_orte(v):
            near = size_pref([(d, p) for d, p in pgrid.near(la, lo, ORTSTEIL_RADIUS) if p['art'] == 'pitch' or p['name']])
            if near:
                named = [x for x in near if vt & toks(x[1]['name'])]
                pool = named or near
                if v['belag'] != 'unbekannt':
                    pool = [x for x in pool if osm_belag(x[1]['surface']) == v['belag']] or pool
                d, p = min(pool, key=lambda x: (x[0], x[1]['lat'], x[1]['lon']))
                # nicht weit weg von der (eindeutigen) Straße der Adresse
                if teile and not v.get('strasse_unsicher') and km(p['lat'], p['lon'], teile[0][0], teile[0][1]) > 1.0:
                    continue
                if named or all(km(p['lat'], p['lon'], q['lat'], q['lon']) <= 0.5 for _, q in pool):
                    return p
        return None

    def ep_near(v):
        """Schritt 5: Europlan-Platz bis 300 m um die Koordinaten, mehrere: Belag, sonst der nächste eindeutige."""
        near = [(d, s) for d, s in egrid.near(v['lat'], v['lon'], EP_RADIUS)
                if not weit_von_strasse(v, s['lat'], s['lon'], s) and not other_place(v, s, ort_point(v) or (v['lat'], v['lon']))]
        if not near: return None
        cands = [s for _, s in near]
        pick = by_belag(cands, v['belag']) if len(cands) > 1 else cands[0]
        if not pick and (len(near) == 1 or near[1][0] - near[0][0] > 0.15): pick = near[0][1]
        return pick

    # Ortsnamen je Punkt: VG250-Gemeinde (Punkt im Polygon, UTM32) und nächster OSM-Ortsknoten bis 3 km
    import shapefile, shapely
    from pyproj import Transformer
    _gem_r = shapefile.Reader(VG250_GEM, encoding='utf-8')
    _gem = [(sr.record['GEN'], shapely.geometry.shape(sr.shape.__geo_interface__)) for sr in _gem_r.iterShapeRecords()
            if sr.record['GF'] == 4]
    _gem_tree = shapely.STRtree([g for _, g in _gem])
    _to_utm = Transformer.from_crs('EPSG:4326', 'EPSG:25832', always_xy=True).transform
    _orte = Grid([{'id': n, 'lat': la, 'lon': lo} for n, pts in osm_places_full.items() for la, lo in pts],
                 lambda o: o['lat'], lambda o: o['lon'])
    _ortsnamen_cache = {}
    def ortsnamen_bei(la, lo):
        k = (round(la, 4), round(lo, 4))
        if k not in _ortsnamen_cache:
            x, y = _to_utm(lo, la); pt = shapely.Point(x, y); out = set()
            for i in _gem_tree.query(pt, predicate='within'):
                out.add(_gem[int(i)][0])
            near = _orte.near(la, lo, 3.0)
            if near: out.add(near[0][1]['id'])
            _ortsnamen_cache[k] = out
        return _ortsnamen_cache[k]
    def ortswoerter(v, s):
        """Wörter aus Ort, Ortsteil und Gemeinde von Spielstätte (PLZ-Ort, Straßenpunkt) und Europlan-Platz."""
        namen = {re.sub(r'/.*$', '', v['ort'] or '')}
        teile = street_parts(v)
        for la, lo in ([teile[0]] if teile else []) + [(s['lat'], s['lon'])]:
            namen |= ortsnamen_bei(la, lo)
        return {w for n in namen for w in re.sub(r'[^a-z0-9]+', ' ', fold(n)).split()}
    def nur_ortsname(v, s):
        """True: die prägenden Wörter des Europlan-Namens sind nur Ortsnamen („Sportzentrum Weilmünster“)."""
        pw = praegend(s['name'])
        return bool(pw) and pw <= ortswoerter(v, s)

    def ep_name(v):
        teile = street_parts(v)
        if not teile: return None
        ref = ort_point(v) or teile[0]
        # nur Ortsname im Europlan-Namen: höchstens 1 km von der eigenen Straße
        c = {s['id']: s for t in teile for _, s in egrid.near(t[0], t[1], NAME_MAX)
             if name_passt(v['name'], s['name']) and not other_place(v, s, ref)
             and not (nur_ortsname(v, s) and (strasse_km(v, s['lat'], s['lon']) or 99) > ORT_NAME_MAX)}
        c = list(c.values())
        if not c or not all(km(c[0]['lat'], c[0]['lon'], s['lat'], s['lon']) <= ANLAGE for s in c): return None
        return gleiche_nummer(v, by_belag(c, v['belag']) if len(c) > 1 else c[0]) or c[0]

    HART = ('gravel', 'fine_gravel', 'clay', 'dirt', 'ground', 'compacted', 'sand', 'earth', 'pebblestone')
    def belag_ort(v, s):
        """Belagprüfung für Namenstreffer nur über den Ortsnamen: Europlan-Belag bekannt und anders als der der Spielstätte
        (Rasen, Kunstrasen, Hartplatz) -> A anderer Europlan-Platz der Anlage mit passendem Belag, B OSM-Platz der Anlage
        mit passendem Belag (Pin dorthin, Link „Europlan (Anlage)“), sonst Treffer verwerfen (None). Rückgabe: Änderungen."""
        vb = 'hart' if (v['platzart'] or '').lower() == 'hartplatz' else v['belag']
        eb = ep_belag(s)
        if vb not in ('rasen', 'kunstrasen', 'hart') or eb is None or eb == vb:
            return {}
        alt = [x for _, x in egrid.near(s['lat'], s['lon'], ANLAGE) if x['id'] != s['id'] and ep_belag(x) == vb
               and not other_place(v, x, ort_point(v) or (s['lat'], s['lon']))]
        if alt:
            x = alt[0]; st['5c Ortsname: anderer Europlan-Platz (Belag)'] += 1
            return dict(ep=x['id'], lat=x['lat'], lon=x['lon'], kh='europlan', zh='name+belag')
        ob = lambda p: 'hart' if (p['surface'] or '').lower() in HART else osm_belag(p['surface'])
        osm = [p for _, p in pgrid.near(s['lat'], s['lon'], ANLAGE) if ob(p) == vb
               and (not p['sport'] or 'soccer' in p['sport']) and (p['flaeche'] == 0 or p['flaeche'] >= 1000)]
        if osm:
            p = osm[0]; st['5c Ortsname: OSM-Platz, Europlan (Anlage)'] += 1
            return dict(ep=None, anl=s['id'], lat=p['lat'], lon=p['lon'], kh='osm_platz', osm=p['id'], zh='anlage_belag')
        st['5c Ortsname: verworfen (Belag)'] += 1
        return None

    ep_belag_cache = {}
    def ep_belag(s):
        """Belag eines Europlan-Platzes: Name oder Link-Slug („jahnsportplatz-kr“), sonst OSM-Fußballplatz bis 40 m. None = unbekannt."""
        if s['id'] not in ep_belag_cache:
            b = None
            if is_art(s['name']) or is_art(s['href'].split('/')[0].replace('-', ' ')):
                b = 'kunstrasen'
            else:
                n = [p for _, p in pgrid.near(s['lat'], s['lon'], 0.04)
                     if osm_belag(p['surface']) and (not p['sport'] or 'soccer' in p['sport'])]
                if n: b = osm_belag(n[0]['surface'])
            ep_belag_cache[s['id']] = b
        return ep_belag_cache[s['id']]

    def ep_vereine(s):
        return {club_key(cl) for cl in s['clubs'] if not cl.lower().startswith('ehemals')} - {None, ''}

    def belag_pruefung(v):
        """Schritt 5b (siehe oben). Ändert v, zählt in st."""
        if (v['ep'] is None or v['bq'] != 'fussball.de' or v['belag'] not in ('rasen', 'kunstrasen')
                or v['zh'] == 'manuell' or v['kh'] == 'manuell' or v['ep'] not in EP_BY_ID):
            return
        s = EP_BY_ID[v['ep']]; eb = ep_belag(s)
        if eb == v['belag'] or (eb is None and v['belag'] == 'rasen'):
            return
        verein = {club_key(p) for t, _ in homes.get(v['key'], [])
                  for p in [t] + re.split(r'\s*/\s*', re.sub(r'^SpG\.?\s*', '', t))} - {None, ''}
        verein = verein or ep_vereine(s)
        ref = ort_point(v) or (s['lat'], s['lon'])
        # A: anderer Europlan-Platz der Anlage, derselbe oder kein Verein eingetragen
        alt = [x for _, x in egrid.near(s['lat'], s['lon'], ANLAGE) if x['id'] != s['id'] and ep_belag(x) == v['belag']
               and (not ep_vereine(x) or ep_vereine(x) & verein) and not other_place(v, x, ref)]
        if alt:
            x = alt[0]
            set_(v, ep=x['id'], lat=x['lat'], lon=x['lon'], kh='europlan', zh=(v['zh'] or '') + '+belag')
            st['5b A anderer Europlan-Platz (Belag)'] += 1
            return
        # B: OSM-Fußballplatz mit passendem Belag in der Anlage
        osm = [p for _, p in pgrid.near(s['lat'], s['lon'], ANLAGE) if osm_belag(p['surface']) == v['belag']
               and (not p['sport'] or 'soccer' in p['sport']) and (p['flaeche'] == 0 or p['flaeche'] >= 1000)]
        if osm:
            p = osm[0]
            set_(v, ep=None, anl=s['id'], lat=p['lat'], lon=p['lon'], kh='osm_platz', osm=p['id'], ob=v['belag'], zh='anlage_belag')
            st['5b B OSM-Platz, Europlan (Anlage)'] += 1
            return
        # C: Europlan-Belag widerspricht sicher: Pin bleibt, nur der Link wird „Europlan (Anlage)“
        if eb is not None:
            set_(v, ep=None, anl=s['id'], zh='anlage_belag')
            st['5b C Belag widerspricht, Europlan (Anlage)'] += 1

    last_nom = [0.0]
    sess = requests.Session(); sess.headers['User-Agent'] = UA
    def nominatim(v):
        q = {'street': re.sub(r'\s+', ' ', v['strasse'] or ''), 'postalcode': v['plz'] or '', 'city': v['ort'] or '',
             'country': 'de', 'format': 'jsonv2', 'limit': '1'}
        if not q['street'] and not q['postalcode']:
            return None
        k = json.dumps(q, sort_keys=True, ensure_ascii=False)
        r = c.execute('SELECT antwort FROM nominatim WHERE anfrage=?', (k,)).fetchone()
        if r:
            res = json.loads(r[0])
        else:
            if a.ohne_nominatim:
                return None
            wait = last_nom[0] + NOMINATIM_PAUSE - time.time()
            if wait > 0: time.sleep(wait)
            last_nom[0] = time.time()
            resp = sess.get('https://nominatim.openstreetmap.org/search', params=q, timeout=60)
            if resp.status_code in (403, 429):
                raise SystemExit(f'Nominatim Status {resp.status_code}: Abbruch')
            if resp.status_code != 200:
                return None
            res = resp.json()
            c.execute('INSERT OR REPLACE INTO nominatim VALUES (?,?,?)', (k, json.dumps(res), int(time.time()))); c.commit()
            st['Nominatim-Abrufe'] += 1
        if not res: return None
        la, lo = float(res[0]['lat']), float(res[0]['lon'])
        pc = plz.get(v['plz'] or '')
        if pc and km(la, lo, pc[0], pc[1]) > PLZ_RADIUS:
            return None
        return la, lo

    zeitende = vorrang = False
    for i, v in enumerate(venues, 1):
        if ende and time.time() >= ende:
            zeitende = True; st['offen (Zeitgrenze)'] = len(venues) - i + 1; break
        if a.nachgeben and vorrang_aktiv():
            vorrang = True; st['offen (Vorrang täglicher Lauf)'] = len(venues) - i + 1; break
        v.update(lat=None, lon=None, kh=None, ep=None, zh=None, osm=None, ob=None, anl=None)
        if a.belag_pruefen:  # nur Schritt 5b auf die gespeicherte Zuordnung
            v.update(zip(('lat', 'lon', 'kh', 'ep', 'zh', 'osm', 'anl'), v['alt']))
            vorher = (v['ep'], v['anl'], v['lat'], v['lon'])
            belag_pruefung(v)
            if (v['ep'], v['anl'], v['lat'], v['lon']) != vorher:
                print('  5b:', v['raw'], '|', vorher[0], '->', v['ep'], '| Anlage', v['anl'], '|', v['zh'], flush=True)
                c.execute('''UPDATE spielstaetten SET lat=?, lon=?, koord_herkunft=?, europlan_id=?, zuordnung_herkunft=?, osm_id=?,
                             europlan_anlage_id=?, bearbeitet=? WHERE schluessel=?''',
                          (v['lat'], v['lon'], v['kh'], v['ep'], v['zh'], v['osm'], v['anl'], int(time.time()), v['key']))
            continue
        man = manual.get(v['key'])
        if man:  # 1. Handkorrektur
            if man.get('europlan') in EP_BY_ID:
                s = EP_BY_ID[man['europlan']]; set_(v, ep=s['id'], lat=s['lat'], lon=s['lon'], kh='europlan', zh='manuell')
            if 'lat' in man:
                set_(v, lat=man['lat'], lon=man['lon'], kh='manuell', zh=v['zh'] or 'manuell')
            st['1 Handkorrektur'] += 1
        o = osm_locate(v)
        if a.nur:
            print('Diagnose:', v['raw'], '| Ortsteile im Namen:', name_orte(v), '| Ort der Adresse:', ort_point(v),
                  '| Straße:', street_point(v), '| OSM-Platz:', o and (o['name'], o['lat'], o['lon']), flush=True)
        if v['ep'] is None and not man:  # 2. Europlan über Verein und Liga
            s, why = ep_club(v, o)
            s = gleiche_nummer(v, s)
            if s:
                set_(v, ep=s['id'], lat=s['lat'], lon=s['lon'], kh='europlan', zh='verein_liga'); st['2 Europlan Verein/Liga'] += 1
            else:
                st['2 nicht: ' + why] += 1
            if a.nur: print('  Europlan über Verein:', s and (s['id'], s['name']), why, '| Heimspiele:', homes.get(v['key'], [])[:3], flush=True)
        # 3. OSM-Platz (auch nach Europlan-Treffer, dann nur für den Belag)
        if o:
            v['osm'] = o['id']; v['ob'] = osm_belag(o['surface'])
            if v['lat'] is None:
                set_(v, lat=o['lat'], lon=o['lon'], kh='osm_platz'); st['3 OSM-Platz'] += 1
        # 4. Nominatim, danach Platz um den Adresspunkt
        if v['lat'] is None:
            n = nominatim(v)
            if n:
                p = pitch_near(v, n[0], n[1])
                if p:
                    set_(v, lat=p['lat'], lon=p['lon'], kh='osm_platz', osm=p['id'], ob=osm_belag(p['surface']))
                    st['4 Nominatim + OSM-Platz'] += 1
                else:
                    set_(v, lat=n[0], lon=n[1], kh='nominatim'); st['4 Nominatim'] += 1
        # 5. Europlan über Entfernung
        if v['ep'] is None and v['lat'] is not None and v['kh'] in ('osm_platz', 'nominatim', 'manuell'):
            s = gleiche_nummer(v, ep_near(v))
            if s:
                set_(v, ep=s['id'], zh='entfernung'); st['5 Europlan Entfernung'] += 1
                if v['kh'] != 'manuell': set_(v, lat=s['lat'], lon=s['lon'], kh='europlan')
        # 5c. Europlan über Namen: noch kein Platz, Europlan-Platz bis 5 km von der eigenen Straße, alle prägenden Wörter
        # seines Namens im Spielstätten-Namen, alle Treffer eine Anlage („Waldstadion“ für „Waldstadion Ellewick (Rasen1)“)
        if v['ep'] is None and not man:
            s = ep_name(v)
            ch = belag_ort(v, s) if s and nur_ortsname(v, s) else {}
            if s and ch is not None:
                set_(v, ep=s['id'], lat=s['lat'], lon=s['lon'], kh='europlan', zh='name'); set_(v, **ch)
                st['5c Europlan über Namen'] += 1
        belag_pruefung(v)  # 5b
        # 6. Rückfall (ungefähr): Straßenmitte, sonst PLZ-Mittelpunkt
        if v['lat'] is None:
            sp = street_point(v)
            if sp:
                set_(v, lat=sp[0], lon=sp[1], kh='osm_strasse'); st['6 Straßenmitte (ungefähr)'] += 1
            elif name_orte(v):
                la, lo = name_orte(v)[0]; set_(v, lat=la, lon=lo, kh='osm_ortsteil'); st['6 Ortsteil (ungefähr)'] += 1
            elif plz.get(v['plz'] or ''):
                pc = plz[v['plz']]; set_(v, lat=pc[0], lon=pc[1], kh='plz'); st['6 PLZ-Mittelpunkt (ungefähr)'] += 1
        if v['lat'] is None:
            st['ohne Koordinaten'] += 1
        # 7. Kein eigener Platz bei Europlan: Europlan-Platz derselben Anlage (unter 250 m, nur genaue Koordinaten)
        if v['ep'] is None and v['anl'] is None and v['lat'] is not None and v['kh'] not in UNGEFAEHR:
            ref = ort_point(v) or (v['lat'], v['lon'])
            near = [s for d, s in egrid.near(v['lat'], v['lon'], ANLAGE) if not other_place(v, s, ref)]
            if near:
                v['anl'] = near[0]['id']; st['7 Europlan (Anlage)'] += 1
        belag_upd = v['belag'] == 'unbekannt' and v['ob']
        c.execute('''UPDATE spielstaetten SET lat=?, lon=?, koord_herkunft=?, koord_ungefaehr=?, europlan_id=?,
                     zuordnung_herkunft=?, osm_id=?, bearbeitet=?, europlan_anlage_id=?, belag=CASE WHEN ? THEN ? ELSE belag END,
                     belag_quelle=CASE WHEN ? THEN 'osm' ELSE belag_quelle END WHERE schluessel=?''',
                  (v['lat'], v['lon'], v['kh'], int(v['kh'] in UNGEFAEHR), v['ep'], v['zh'] or 'keine', v['osm'], int(time.time()), v['anl'],
                   bool(belag_upd), v['ob'], bool(belag_upd), v['key']))
        if belag_upd: st['Belag aus OSM'] += 1
        if i % 100 == 0:
            if not a.trocken: c.commit()
            print(f'  {i}/{len(venues)}', dict(st), flush=True)
    if a.trocken:
        c.rollback()
    else:
        c.commit()
    seen = set(); rej = [r for r in rejected if not (r[:2] in seen or seen.add(r[:2]))]
    with open(ORTSREGEL_LOG, 'w', encoding='utf-8') as f:
        f.write('spielstaette\teuroplan_id\teuroplan_name\tgrund\tkm\n')
        for r in rej: f.write('\t'.join(map(str, r)) + '\n')
    st['Ortsregel verworfen'] = len(rej)
    print('fertig:', dict(sorted(st.items())), flush=True)
    if zeitende: sys.exit(3)
    if vorrang: sys.exit(4)

if __name__ == '__main__':
    main()
