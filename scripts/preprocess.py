#!/usr/bin/env python3
"""Aufbereitung für die Seite: SQLite -> Datenpakete je Bundesland („nächste 6 Wochen“ und „Rest der Saison“) + index.

  .venv/bin/python scripts/preprocess.py [--out DIR] [--klartext]

Ausgabe in DIR (Standard ~/klobasa-de-data/build/daten):
  index.enc / index.json             Stand, Länder, Kreise, Paketliste mit Größen
  <AGS>-test.enc                     Testspiele je Bundesland (ganzer Zeitraum), lädt die Seite nur bei eingeschaltetem Filter
  <AGS>-6w.enc, <AGS>-rest.enc       je Bundesland (AGS = Landesschlüssel, Sachsen 14); Inhalt gzip-JSON, AES-GCM (fczcrypt)
Verschlüsselt wird mit KLOBASA_PASSWORT (aus ~/.config/klobasa-de/env). --klartext schreibt zusätzlich .json (nur zum Testen
lokal, nie veröffentlichen).
Zuordnung Spiel -> Land/Kreis über den Spielort (BKG VG250, ~/klobasa-de-data/grenzen_genau.json aus grenzen.py),
ohne Spielort über den Landesverband (MANDANT_LAND).
Positivliste Ligatypen (scripts/ligatyp.py): Staffeln ohne bekannten Ligatyp in Spielklasse und Name (z. B. Freizeitligen)
werden ausgefiltert und stehen in ~/klobasa-de-data/logs/ligatyp_pruefliste.tsv (seit 25.11.2026 freigegeben).
KLOBASA_LIGATYP=pruefen: nur auflisten, nichts ausfiltern.
Veröffentlicht werden nur Staffeln der Verbände in KLOBASA_MANDANTEN (Umgebung, kommagetrennt, Standard 63 = Sachsen;
„alle“ = bundesweit). So bleiben Länder aus der Erstbefüllung unsichtbar, bis sie täglich aufgefrischt werden.

Paketformat (Arrays, damit es klein bleibt):
  comps   [name, kat (0 Herren, 1 Frauen, 2 Kleinfeld/7er/9er), ebene (0 = unbekannt), staffel_id, spielklasse, art des Wettbewerbs (nur Testspiele: 2)]
  teams   [name]
  places  [name, lat, lon, kreis, land, ep_href, ep_name, ungefähr (0/1), belag (1 Rasen, 2 Kunstrasen, 4 Hartplatz, 0 unbekannt),
           adresse, anlage_href, anlage_name, platzart]
  matches [comp, 'JJJJ-MM-TTTHH:MM', heim, gast, status (0 normal, 1 abgesetzt, 2 ausgefallen, 3 Nichtantritt), place (-1),
           spiel_id, ort_geschätzt (0/1), verlegt_vom]
"""
import argparse, gzip, json, os, re, sqlite3, sys, time
from datetime import date, datetime, timedelta
import shapely
from shapely.geometry import shape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fczcrypt import encrypt  # noqa: E402
from namen import ist_kleinfeld, ohne_personen_klammer  # noqa: E402
from ligatyp import Ligatyp  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DATA = os.path.expanduser('~/klobasa-de-data')
DB = os.environ.get('KLOBASA_DB') or os.path.join(DATA, 'klobasa.sqlite')
NAH_TAGE = 42
# Landesverband -> Bundesland (AGS), für Spiele ohne Spielort (89 = DFB-Ebene: kein Land)
MANDANT_LAND = {'04': '01', '03': '02', '01': '03', '02': '04', '21': '05', '22': '05', '23': '05', '34': '06', '41': '07',
                '42': '07', '32': '08', '33': '08', '35': '08', '31': '09', '43': '10', '66': '11', '61': '12', '62': '13',
                '63': '14', '64': '15', '65': '16'}
STATUS = {'normal': 0, 'abgesetzt': 1, 'ausgefallen': 2, 'nichtantritt': 3}
BELAG = {'rasen': 1, 'kunstrasen': 2}

# Staffelname ohne Sponsor: „Brandible Stadtliga A“ -> „Stadtliga A“, „Sonnen-Apotheke-1.Kreisklasse“ -> „1. Kreisklasse“,
# „Erzgebirgssparkassen-Liga“ -> „Erzgebirgsliga“. Geschnitten wird vor dem ersten Wort auf -liga/-klasse (samt Ordnungszahl).
LIGA_WORT = re.compile(r'(?:(?<=^)|(?<=[\s\-.+]))(?:(\d)\.\s*)?((?:Frauen-|Herren-)?(?:[A-ZÄÖÜ][A-Za-zÄÖÜäöüß]*?(?:liga|klasse)|[A-Da-d]-(?:[Kk]lasse|[Ll]iga)))'
                       r'(?![A-Za-zäöüß])', re.I)
# Ligakürzel als Anker zum Abschneiden eines Sponsors davor; sie werden nie ausgeschrieben (01.12.2026)
LIGA_KURZ = re.compile(r'(?:(?<=^)|(?<=[\s\-.+]))(?:(\d)\.\s*)?((?:F|R)?(?:KK|KL|KOL|BZL|BOL|BK|LL|LK|FSK|FOL|OL|VL))(?![A-Za-zÄÖÜäöüß])')
# Vor dem Ligawort bleibt nur, was ausschließlich aus Kreiskürzeln besteht (2–4 Großbuchstaben, auch mit „/“ wie RE, KL/DOB);
# „Herren“/„Frauen“ fallen weg; steht sonst noch etwas davor (Sponsor, Nummer), fällt alles davor weg
KREISKUERZEL = re.compile(r'^[A-ZÄÖÜ]{2,4}(?:/[A-ZÄÖÜ]{2,4})*$')
SPONSOR_KURZ = {'AOK', 'IGA'}   # Sponsoren in Kürzelform (auch von sponsor_pruefung.py genutzt)

# Ligakürzel im Staffelnamen: genau dieses Kürzel durch die Spielklasse aus dem Menü ersetzen, aber nur, wenn
# die Spielklasse eindeutig zum Kürzel passt (nie raten; 01.12.2026). Regionalkürzel (DA, KL/DOB) bleiben unberührt.
KUERZEL_TYP = {'KK': 'kreisklasse', 'KL': 'kreisliga', 'KOL': 'kreisoberliga', 'BZL': 'bezirksliga', 'BOL': 'bezirksoberliga',
               'LL': 'landesliga', 'LK': 'landesklasse', 'VL': 'verbandsliga', 'OL': 'oberliga', 'SK': 'sonderklasse',
               'AK': 'a[ -]klasse', 'BK': 'b[ -]klasse', 'CK': 'c[ -]klasse'}
# Eindeutige Kürzel: Widerspricht die (eindeutige) Spielklasse im Menü, gewinnt der Name (FKOL DA, Menü „Oberliga (Region)“
# -> „Kreisoberliga DA“; 01.12.2026). Bei mehrdeutiger Spielklasse („1.Kreisklasse/Kreisklasse“) bleibt das Kürzel.
KUERZEL_EINDEUTIG = {'KOL': 'Kreisoberliga'}
# Ligakürzel irgendwo im Namen, nicht Teil eines Regionalkürzels mit „/“ (KL/DOB = Kaiserslautern/Donnersberg)
KUERZEL_IRGENDWO = re.compile(r'(?:(?<=^)|(?<=[\s\-]))(?:(\d)\.\s*)?(?:F|R)?(' + '|'.join(sorted(KUERZEL_TYP, key=len, reverse=True)) +
                              r')(?![A-Za-zÄÖÜäöüß/])')

def kuerzel_ersetzen(n, spielklasse):
    m = KUERZEL_IRGENDWO.search(n)
    if not m or (m.start() > 0 and n[m.start() - 1] == '/') or not spielklasse or re.search(r'[/;]', spielklasse):
        return n                                                      # „Kreisliga A; Kreisliga“: mehrdeutig, Kürzel bleibt
    nr, kz = m.groups()
    vorn, rest = n[:m.start()].strip(), n[m.end():].strip()
    if re.search(r'(?i)liga|klasse', vorn + ' ' + rest):
        return rest if not vorn else n                                # „FOL Frauen-Oberliga Hamburg“: Ligatyp steht schon da
    typ = re.search(KUERZEL_TYP[kz], spielklasse, re.I)
    if typ:
        sk_nr = re.match(r'\s*(\d)\.', spielklasse)
        if nr and sk_nr and nr != sk_nr.group(1):
            return n
        sk = re.sub(r'(\d)\.(?=\S)', r'\1. ', spielklasse.strip())
        if nr and not sk_nr:
            sk = f'{nr}. {sk}'
        zusatz = spielklasse[typ.end():].strip()                      # „Kreisliga A“ + „KL A 1“ -> „Kreisliga A 1“
        if zusatz and re.match(re.escape(zusatz) + r'(?:\s|$)', rest):
            rest = rest[len(zusatz):].strip()
    elif kz in KUERZEL_EINDEUTIG:
        sk = (f'{nr}. ' if nr else '') + KUERZEL_EINDEUTIG[kz]
    else:
        return n                                                      # Kürzel passt nicht zur Spielklasse: nicht raten
    vorn = ' '.join(w for w in vorn.split() if w not in ('Herren', 'Frauen'))   # „Frauen KFV Warnow KOL“ -> „KFV Warnow Kreisoberliga“
    return ' '.join(x for x in (vorn, sk, rest) if x)

def liga_name(name, spielklasse=''):
    """Ligenname ohne Sponsor; ein Ligakürzel wird durch die passende Spielklasse ersetzt (RE KL A 1 -> RE Kreisliga A 1)."""
    n = re.sub(r'\s+', ' ', ohne_personen_klammer(name)).strip()
    n = re.sub(r'\s*-\s*Herren$', '', n)
    if n.isupper() and any(len(w) > 4 for w in re.findall(r'[A-ZÄÖÜ]+', n)):
        n = n.title()                                            # „KREISOBERLIGA FRAUEN“, nicht „FKOL DA“
    n = re.sub(r'(?i)sparkassen-?', '', n)                       # „Sparkassen-Kreisliga“, „Sparkassenvogtlandliga“
    n = re.sub(r'(?<=[a-zäöüß])L(iga)\b', r'l\1', n)            # „ErzgebirgsLiga“ -> „Erzgebirgsliga“
    treffer = [m for m in (LIGA_WORT.search(n), LIGA_KURZ.search(n)) if m]
    if treffer:
        m = min(treffer, key=lambda x: x.start())
        rest = n[m.start(2):]
        kurz_am_ende = m.re is LIGA_KURZ and rest.strip() == m.group(2)   # „Frauen KFV Warnow KOL“: nichts abschneiden
        if m.start() > 0 and not kurz_am_ende:
            vorn = [w for w in n[:m.start()].split() if w not in ('Herren', 'Frauen')]
            if not all(KREISKUERZEL.match(w) and w not in SPONSOR_KURZ for w in vorn):
                vorn = []                                        # Sponsor („Teamsport NDH“, „IGA 2027“): alles davor weg
            n = ' '.join(vorn + [(m.group(1) + '. ' if m.group(1) else '') + rest])
        elif m.group(1) and m.start() == 0:
            n = m.group(1) + '. ' + rest
    n = kuerzel_ersetzen(n, spielklasse)
    n = re.sub(r'(\d)\.(?=[A-ZÄÖÜ])', r'\1. ', n).strip(' -')
    n = n[:1].upper() + n[1:]
    if n.lower() in ('liga', 'klasse', 'oberliga') and spielklasse and spielklasse.lower() != n.lower():
        n = spielklasse                                          # nur Sponsor + Allerweltswort: Spielklasse nehmen
    return n or name

# Testspiele: Hallenspiele und Turniere (Gegner „Hallenturnier Frauen“) gehören nicht auf die Seite.
# Ü-Teams und Jugend haben eine andere Mannschaftsart und werden gar nicht erst geholt; „Herren gegen U19“ bleibt.
HALLE = re.compile(r'(?i)(?<!an der )(?<!an der sport)(?:\w+halle|[\w.]+-halle)\b|soccer|futsal|hallen')
FREIPLATZ = re.compile(r'(?i)rasen|platz|stadion|sportanlage|sportpark|kampfbahn')
KEIN_TEAM = re.compile(r'(?i)turnier|cup\b|masters?\b|meisterschaft|hallen|futsal|spielfrei|\bn\.?\s?n\.?$|trainingslager|budenzauber|mannschaften\b|'
                       r'\bteams\b|\bHTU?\b|\bHKM\b|runde\b|\buhr\b|noch offen|in planung|trainingsmannschaft|pokal de[sr]|,.*,')

def testspiel_raus(heim, gast, ort, platzart, echte_teams):
    """Grund zum Aussortieren oder None. „Kunstrasen an der Sporthalle“ ist ein Freiplatz, „Sporthalle Kellen“ nicht."""
    # Turniere sind freier Text ohne Team-ID; mit zwei IDs nie nach dem Namen aussortieren (Hamburg: „HT 16“)
    if not echte_teams and (KEIN_TEAM.search(heim) or KEIN_TEAM.search(gast)): return 'turnier'
    if (platzart or '').lower() == 'halle': return 'halle'
    if not platzart and ort and HALLE.search(ort) and not FREIPLATZ.search(ort): return 'halle'
    return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.join(DATA, 'build', 'daten'))
    ap.add_argument('--klartext', action='store_true')
    a = ap.parse_args()
    pw = os.environ.get('KLOBASA_PASSWORT')
    if not pw and not a.klartext:
        raise SystemExit('KLOBASA_PASSWORT fehlt (oder --klartext zum lokalen Testen)')
    os.makedirs(a.out, exist_ok=True)
    c = sqlite3.connect(DB)
    t0 = time.time()

    # ---- Grenzen
    G = json.load(open(os.path.join(DATA, 'grenzen_genau.json'), encoding='utf-8'))
    laender = [(l['name'], l['ags']) for l in G['laender']]
    land_idx = {ags: i for i, (_, ags) in enumerate(laender)}
    names = [k['name'] for k in G['kreise']]
    kreise = []
    for k in G['kreise']:
        nm = k['name']
        if names.count(nm) > 1:  # Leipzig, Landkreis Leipzig usw.
            nm += ' (Stadt)' if 'Stadt' in k['bez'] else ' (Landkreis)' if 'kreis' in k['bez'].lower() else f" ({k['bez']})"
        kreise.append([nm, land_idx[k['land']], k['ags']])
    tree = shapely.STRtree([shape(k['geom']) for k in G['kreise']])

    # ---- Ligaebenen
    # Entwurf (außerhalb des Repos, ungeprüft) zuerst, dann die geprüften Einträge aus dem Repo: geprüft gewinnt
    lv = {}
    for pfad in (os.path.join(DATA, 'ligaebenen_entwurf.json'), os.path.join(ROOT, 'data', 'ligaebenen.json')):
        if not os.path.exists(pfad):
            continue
        for e in json.load(open(pfad, encoding='utf-8'))['eintraege']:
            lv[(e['mandant'], e['art'], e['gebiet'], e['spielklasse'])] = e['stufe'] or 0

    # ---- Europlan
    ep = {s['id']: s for s in json.load(open(os.path.join(DATA, 'europlan', 'europlan_de.json'), encoding='utf-8'))['stadiums']}

    # ---- Spielstätten
    venues = {}
    rows = c.execute('''SELECT schluessel, name, strasse, plz, ort, belag, platzart, lat, lon, koord_ungefaehr, europlan_id,
                        europlan_anlage_id FROM spielstaetten''').fetchall()
    pts = [(r[8], r[7]) for r in rows if r[7] is not None]
    hit = {}
    if pts:
        ip, ig = tree.query(shapely.points([p[0] for p in pts], [p[1] for p in pts]), predicate='within')
        for i, j in zip(ip, ig): hit.setdefault(int(i), int(j))
    k = 0
    for r in rows:
        key, name, strasse, plz, ort, belag, platzart, lat, lon, ung, epid, anl = r
        ki = -1
        if lat is not None:
            ki = hit.get(k, -1); k += 1
        b = 4 if (platzart or '').lower() == 'hartplatz' else BELAG.get(belag or '', 0)
        e = ep.get(epid); an = ep.get(anl)
        venues[key] = [name or '', round(lat, 5) if lat is not None else None, round(lon, 5) if lon is not None else None,
                       ki, kreise[ki][1] if ki >= 0 else -1, e['href'] if e else '', e['name'] if e else '', int(bool(ung)),
                       b, ', '.join(x for x in (strasse, ' '.join(y for y in (plz, ort) if y)) if x),
                       an['href'] if an else '', an['name'] if an else '', platzart or '']

    # ---- Spiele
    today = date.today()
    nah = (today + timedelta(days=NAH_TAGE)).isoformat()
    rows = c.execute('''SELECT p.spiel_id, p.datum, p.zeit, p.heim, p.gast, p.status, p.spielstaette, p.spielstaette_quelle,
                               p.verlegt_vom, s.staffel_id, s.name, s.art, s.mandant, s.gebiet, s.spielklasse, s.mandant_name
                        FROM spiele p JOIN staffeln s ON s.staffel_id=p.staffel_id
                        WHERE s.im_menue=1 AND p.datum >= ? AND p.status IN ('normal','abgesetzt','ausgefallen','nichtantritt')
                        ORDER BY p.datum, p.zeit, s.name''', (today.isoformat(),)).fetchall()
    frei = os.environ.get('KLOBASA_MANDANTEN', '63')
    if frei != 'alle':
        frei = set(frei.split(',')); rows = [r for r in rows if r[12] in frei]
    # ---- Positivliste Ligatypen
    lt, filtern, pruef = Ligatyp(), os.environ.get('KLOBASA_LIGATYP', 'filter') != 'pruefen', {}
    for r in rows:
        if r[9] not in pruef:
            pruef[r[9]] = [lt.pruefe(r[9], r[10], r[14], r[13], r[15], liga_name(r[10], r[14])), r, 0]
        pruef[r[9]][2] += 1
    raus = {k: v for k, v in pruef.items() if v[0]}
    with open(os.path.join(DATA, 'logs', 'ligatyp_pruefliste.tsv'), 'w', encoding='utf-8') as f:
        f.write(f"# {datetime.now():%F %T}  Modus {'filter' if filtern else 'pruefen (nichts ausgefiltert)'}; "
                "Freigabe: data/ligatyp_freigabe.json\nstaffel_id\tmandant\tart\tspielklasse\tgebiet\tname\tspiele\tgrund\n")
        sortiert = sorted(raus.items(), key=lambda x: (x[1][1][12], x[1][1][10]))
        for k, (g, r, n) in sortiert:   # offene Fälle zuerst, bestätigte Ausschlüsse nur als Kommentar
            if not g.startswith('bestätigt'):
                f.write(f'{k}\t{r[12]}\t{r[11]}\t{r[14]}\t{r[13]}\t{r[10]}\t{n}\t{g}\n')
        for k, (g, r, n) in sortiert:
            if g.startswith('bestätigt'):
                f.write(f'# {k}\t{r[12]}\t{r[11]}\t{r[14]}\t{r[13]}\t{r[10]}\t{n}\t{g}\n')
    if filtern:
        rows = [r for r in rows if r[9] not in raus]
    packs = {}
    stats = {'spiele': 0, 'ohne_ort': 0, 'ohne_ebene': set()}
    for (sid, dat, zeit, heim, gast, status, vk, vq, verlegt, stid, stname, art, mand, geb, sk, _mn) in rows:
        v = venues.get(vk) if vk else None
        land = laender[v[4]][1] if v and v[4] >= 0 else MANDANT_LAND.get(mand)
        if not land:
            continue
        teil = '6w' if dat <= nah else 'rest'
        P = packs.setdefault((land, teil), {'comps': [], 'teams': [], 'places': [], 'matches': [], '_c': {}, '_t': {}, '_p': {}})
        def idx(kind, key, val):
            m = P['_' + kind[0]]
            if key not in m:
                m[key] = len(P[kind]); P[kind].append(val)
            return m[key]
        if ist_kleinfeld(stname):  # Kleinfeld/7er/9er: keine Ligaebene, eigene Kategorie 2
            kn = liga_name(stname, sk)
            zus = ([] if ist_kleinfeld(kn) else [re.search(r'(?i)[79]er|kleinfeld', stname).group(0).capitalize()]) + \
                  (['Frauen'] if art == 'Frauen' and not re.search(r'(?i)frauen|damen', kn) else [])
            if zus:  # „Bezirksliga St.1 (7er, Frauen)“, „Regionalklasse 5 (Kleinfeld, Frauen)“
                kn = kn[:-1] + ', ' + ', '.join(zus) + ')' if kn.endswith(')') else kn + ' (' + ', '.join(zus) + ')'
            ci = idx('comps', stid, [kn, 2, 0, stid, sk])
        else:
            stufe = lv.get((mand, art, geb, sk), 0)
            if not stufe: stats['ohne_ebene'].add((mand, art, geb, sk))
            ci = idx('comps', stid, [liga_name(stname, sk), 0 if art == 'Herren' else 1, stufe, stid, sk])
        pi = idx('places', vk, v) if v and v[1] is not None else -1
        if pi < 0: stats['ohne_ort'] += 1
        P['matches'].append([ci, dat + 'T' + (zeit or ''), idx('teams', heim, heim), idx('teams', gast, gast), STATUS[status], pi,
                             sid, int(vq == 'geschaetzt'), verlegt or ''])
        stats['spiele'] += 1

    # ---- Testspiele: eigene Pakete je Land. Ohne eigenen Ort gilt der letzte bekannte Heimplatz als Schätzung.
    ts = {'spiele': 0, 'ohne_ort': 0, 'doppelt': 0}
    gesehen = set()
    for (sid, dat, zeit, heim, gast, status, vk, vk_heim, verlegt, art, mand, geb, sk, pa, ids) in c.execute('''
            SELECT t.spiel_id, t.datum, t.zeit, t.heim, t.gast, t.status, t.spielstaette, h.spielstaette, t.verlegt_vom, t.art, t.mandant,
                   t.gebiet, t.spielklasse, t.platzart,
                   t.heim_id IS NOT NULL AND t.gast_id IS NOT NULL
            FROM testspiele t LEFT JOIN team_heimplatz h ON h.team_id=t.heim_id
            WHERE t.datum >= ? AND t.status IN ('normal','abgesetzt','ausgefallen','nichtantritt')
            ORDER BY t.datum, t.zeit, t.spielstaette IS NULL, t.spiel_id''', (today.isoformat(),)):
        if frei != 'alle' and mand and mand not in frei:
            continue
        geschaetzt = not vk and vk_heim
        v = venues.get(vk or vk_heim)
        grund = testspiel_raus(heim, gast, v[0] if v else '', pa or (v[12] if v else ''), ids)
        doppel = (dat, frozenset((heim, gast)), status)   # beide Vereine haben dasselbe Spiel eingetragen
        if not grund and doppel in gesehen: grund = 'doppelt'
        if grund:
            ts[grund] = ts.get(grund, 0) + 1; continue
        gesehen.add(doppel)
        land = laender[v[4]][1] if v and v[4] >= 0 else MANDANT_LAND.get(mand)
        if not land:
            continue
        P = packs.setdefault((land, 'test'), {'comps': [], 'teams': [], 'places': [], 'matches': [], '_c': {}, '_t': {}, '_p': {}})
        def idt(kind, key, val):
            m = P['_' + kind[0]]
            if key not in m:
                m[key] = len(P[kind]); P[kind].append(val)
            return m[key]
        ci = idt('comps', art, ['Testspiel', 0 if art == 'Herren' else 1, 0, '', 'Freundschaftsspiel', 2])
        pi = idt('places', vk or vk_heim, v) if v and v[1] is not None else -1
        if pi < 0: ts['ohne_ort'] += 1
        P['matches'].append([ci, dat + 'T' + (zeit or ''), idt('teams', heim, heim), idt('teams', gast, gast), STATUS[status], pi,
                             sid, int(bool(geschaetzt)), verlegt or ''])
        ts['spiele'] += 1

    # ---- schreiben
    run = c.execute('SELECT start, ende, abrufe, fehler, abbruch FROM laeufe WHERE ende IS NOT NULL ORDER BY id DESC LIMIT 1').fetchone()
    saison = c.execute("SELECT saison FROM staffeln WHERE im_menue=1 LIMIT 1").fetchone()[0]
    salz = os.urandom(16)   # ein Salz je Bau: Schlüssel nur einmal ableiten (hier und auf der Seite)
    def write(name, obj):
        raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        gz = gzip.compress(raw, 9, mtime=0)
        n = 0
        if pw:
            blob = encrypt(gz, pw, salz); open(os.path.join(a.out, name + '.enc'), 'wb').write(blob); n = len(blob)
        if a.klartext:
            open(os.path.join(a.out, name + '.json'), 'wb').write(raw)
        return n or len(gz), len(raw)
    plist = []
    for (land, teil), P in sorted(packs.items()):
        for kk in ('_c', '_t', '_p'): P.pop(kk)
        name = f'{land}-{teil}'
        enc, raw = write(name, P)
        ds = [m[1][:10] for m in P['matches']]
        plist.append({'land': land, 'teil': teil, 'datei': name, 'bytes': enc, 'roh': raw, 'spiele': len(P['matches']),
                      'von': min(ds), 'bis': max(ds)})
    index = {'generated': datetime.now().astimezone().isoformat(timespec='seconds'), 'saison': saison, 'nah_bis': nah,
             'laender': [list(x) for x in laender], 'kreise': kreise, 'pakete': plist,
             'lauf': {'ende': run[1], 'abrufe': run[2], 'fehler': run[3], 'abbruch': run[4]} if run else None,
             'spiele': stats['spiele'], 'testspiele': ts['spiele']}
    write('index', index)
    for p in plist:
        print(f"{p['datei']:10} {p['spiele']:6} Spiele  {p['bytes'] / 1024:7.0f} KB gzip  ({p['roh'] / 1024:.0f} KB roh)  {p['von']}–{p['bis']}")
    print(f"{stats['spiele']} Spiele, {stats['ohne_ort']} ohne Spielort, {len(stats['ohne_ebene'])} Spielklassen ohne Ebene, "
          f"{time.time() - t0:.1f} s -> {a.out}")
    print(f"Testspiele: {ts['spiele']}, {ts['ohne_ort']} ohne Spielort; aussortiert: " +
          ', '.join(f'{k} {v}' for k, v in ts.items() if k not in ('spiele', 'ohne_ort')))
    print(f"Ligatyp-Prüfliste: {len(raus)} Staffeln, {sum(v[2] for v in raus.values())} Spiele "
          f"({'ausgefiltert' if filtern else 'nur gelistet'}) -> logs/ligatyp_pruefliste.tsv")

if __name__ == '__main__':
    main()
