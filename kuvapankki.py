#!/usr/bin/env python3
"""Kuvapankki – Vantaan hoitourakan kelikameroiden kuvat ja tiesääasemien mittaukset opetusaineistoksi.

Ajetaan GitHub Actionsissa kerran tunnissa (säilö Sambbor/Vantaakeli-kuvat).
- Kamerat, joiden kuvasuunta on enintään PAIR_MAX m päässä tiesääasemasta ("pari"): kuva joka tunti,
  ja viereen aseman mittaukset samalta hetkeltä (keli, varoitus, vesi/lumi/jää, kitka, suola, tienpinta, kuurapiste ...).
  Aseman mittaus on kuvan "oikea vastaus", kun kameran tunnistusta opetetaan.
- Muut urakan kamerat ("vertailu"): kuva 3 tunnin välein, kun talvikeli on mahdollinen (kylmin asema ≤ +3 °C tai
  jollain asemalla muu kuin kuiva keli). Niillä testataan myöhemmin, toimiiko tunnistus ilman asemaa.
- Kuivan kelin kuvista tallennetaan vain osa, talviset tilanteet ja kelin vaihtumiset aina.
- kp4 (3.11.2026, Samuli: "kelikuvia tunnin välein tiesääasema datan kanssa, jotta saadaan dataa kuuran muodostumisesta",
  Vantaa ja Salo): kuurayönä (klo 18–09 Suomen aikaa ja urakan kylmin tienpinta ≤ +2 °C) kaikki urakan kuvasuunnat
  (myös vertailukamerat) joka tunti ilman harvennusta, merkintään lähimmän aseman mittaukset (reason = kuurayö).
  Salon urakka (333) mukaan; kuvat samaan kansioon, urakka kameraluettelossa (data/cams.json) ja yhteenvedossa.
- kp5 (15.12.2026, Astran katselmus): label_ok katsoi vain aseman uusinta mittausaikaa, joten tuore ilman lämpötila riitti,
  vaikka tienpinta, kitka tai keli olisi ollut vanha. Nyt merkintään kaista (lane) ja kenttäkohtaiset ajat tr_t, fric_t ja
  keli_t (sarakkeet lisätty loppuun, vanhat rivit ennallaan), ja label_ok = 1 vain, kun vanhinkin näistä on enintään
  LABEL_MAX_MIN min kuvan ajasta. Rivin v = kp5 kertoo uuden säännön. Palautus: label_ok-ehto takaisin st_t:hen
  (rivi 'label_ok' mainissa); uudet sarakkeet voivat jäädä.
Data: Fintraffic / Digitraffic, CC BY 4.0.
"""
import gzip, io, json, math, os, time, urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from PIL import Image

VERSION = 'kp5'
CAMS_V = 'kp4'                    # kameraluettelon (data/cams.json) muoto; ei muuttunut kp5:ssä, joten luetteloa ei haeta uudelleen
DT = 'https://tie.digitraffic.fi'
HDR = {'Digitraffic-User': 'Vantaa-urakka-kuvapankki', 'User-Agent': 'vantaa-kuvapankki/1', 'Accept-Encoding': 'gzip'}
# urakka: (Digitrafficin contractAreaCode, esirajaus)
URAKAT = {'vantaa': (301, (24.55, 60.15, 25.45, 60.50)), 'salo': (333, (22.75, 60.05, 23.85, 60.62))}
PAIR_MAX = 300                    # m: kamera ja asema samassa paikassa ("pari")
NEAR_MAX = 1000                   # m: asema lähellä ("lähi"), merkintä hieman epävarmempi; tallennetaan kuten parit
IMG_W = 400                       # tallennettavan kuvan leveys (px)
JPEG_Q = 78
STALE_MIN = 40                    # vanhempia kamerakuvia ei tallenneta
LABEL_MAX_MIN = 25                # aseman mittaus enintään näin kaukana kuvan ajasta, muuten merkintä "label_ok=0"
COMPARE_EVERY_H = 3               # vertailukameroiden väli
PREDAWN = (4, 6)                  # kp3 (21.10.2026): klo 4–6 kaikki pari- ja lähikuvat talteen, kun tie on kylmä (≤ +2 °C) –
                                  # kuuran tarkistus aamukuvista ennen kuin kuura sulaa pientareilta
FROST_NIGHT = (18, 9)             # kp4: kuurayö klo 18–09 Suomen aikaa, kun urakan kylmin tienpinta ≤ FROST_TR
FROST_TR = 2.0
SIZE_SOFT_MB = 900                # kun säilössä (img/) on kuvia tätä enemmän, kuivia kuvia harvennetaan lisää
                                  # ks1 (1.12.2026): koko lasketaan säilössä nyt olevista kuvista, ei kertymästä, koska vanhat
                                  # kuvat siirtyvät viikoittain julkaisuun (kuvasiirto.yml)
TZ = ZoneInfo('Europe/Helsinki')
M_LAT = 111320.0
M_LON = 111320.0 * math.cos(math.radians(60.3))
LAT0, LON0 = 60.30, 24.97
# KELI: 0 vika, 1 kuiva, 2 kostea, 3 märkä, 4 märkä ja suolattu, 5 kuura, 6 lumi, 7 jää, 8 tod. kostea ja suolainen, 9 sohjoinen
KELI_FI = {0: 'vika', 1: 'kuiva', 2: 'kostea', 3: 'märkä', 4: 'märkä+suola', 5: 'kuura', 6: 'lumi', 7: 'jää', 8: 'kostea+suola', 9: 'sohjo'}
WINTER_KELI = {5, 6, 7, 9}
WET_KELI = {2, 3, 4, 8}
# tallennusosuus kelin mukaan (1 = kaikki): kuivasta joka 4., märästä joka 2., talvisesta kaikki
KEEP_EVERY = {'kuiva': 4, 'märkä': 2, 'talvi': 1}
COLS = ['t', 'file', 'kind', 'cam', 'preset', 'dir', 'road', 'img_t', 'station', 'dist_m', 'st_t', 'label_ok',
        'keli', 'keli_fi', 'keli2', 'warn', 'tr', 'ta', 'td', 'fp', 'tf', 'water', 'snow', 'ice', 'fric', 'salt',
        'rain', 'rain_i', 'rain_form', 'vis', 'ws', 'sun', 'mean_L', 'reason', 'v',
        'lane', 'tr_t', 'fric_t', 'keli_t']   # kp5: uudet sarakkeet aina loppuun, jotta vanhat rivit pysyvät oikeissa sarakkeissa

OUT = 'data'
IMG = 'img'


def img_bytes():
    """Säilössä nyt olevien kuvien yhteiskoko (tavua)."""
    n = 0
    for d, _, fs in os.walk(IMG):
        for f in fs:
            n += os.path.getsize(os.path.join(d, f))
    return n


# hu1 (24.12.2026, huolto): ajon kaksi päähakua (kuvien ajat ja asemien mittaukset) sinnittelevät 5 yritystä, tauot yhteensä noin
# 2,5 min. Lyhyt Digitrafficin katko (22.12. klo 10.23, HTTP 503) vei koko tunnin kuvat. Yksittäiset kuvat kuten ennen (3 yritystä).
# Palautus: wait=PITKA pois main-funktiosta.
PITKA = (5, 15, 45, 90)


def get(url, raw=False, timeout=40, wait=(5, 10)):
    # kt1 (8.12.2026, kooditarkastus): uusinta 5 s ja 10 s tauolla, jottei yksi Digitrafficin katkos kaada tunnin keruuta
    # (7.12. 19.23 ja 8.12. 08.23 jäivät pois). 4xx-virheitä (paitsi 429) ei yritetä uudelleen.
    for i in range(len(wait) + 1):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                b = r.read()
                if r.headers.get('Content-Encoding', '').lower() == 'gzip' or b[:2] == b'\x1f\x8b':
                    b = gzip.decompress(b)
            return b if raw else json.loads(b)
        except Exception as e:
            code = getattr(e, 'code', None)
            if i >= len(wait) or (code is not None and 400 <= code < 500 and code != 429):
                raise
            print('haku epäonnistui (%s), uusi yritys: %s' % (e, url[:90]), flush=True)
            time.sleep(wait[i])


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_t(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp() if s else None


def load(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj, indent=None):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)


def dist(a, b):
    return math.hypot((a[0] - b[0]) * M_LON, (a[1] - b[1]) * M_LAT)


def sun_elev(t, lat=LAT0, lon=LON0):
    n = t / 86400.0 + 2440587.5 - 2451545.0
    L = (280.460 + 0.9856474 * n) % 360
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam)))
    gmst = (18.697374558 + 24.06570982441908 * n) % 24
    ha = math.radians(gmst * 15 + lon - ra)
    la = math.radians(lat)
    return round(math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha))), 1)


def frost_pt(td):
    """Kuurapiste kastepisteestä (sama kaava kuin kelisivun säännöissä)."""
    if td is None:
        return None
    if td >= 0:
        return td
    g = 17.62 * td / (243.12 + td)
    return round(272.62 * g / (22.46 - g), 2)


def cameras():
    """Urakan kamerat ja kuvasuunnat sekä lähin tiesääasema (välimuisti 7 vrk)."""
    c = load(OUT + '/cams.json', None)
    old = c.get('cams') if c and c.get('v') == CAMS_V else None
    if old and time.time() - c.get('t', 0) < 7 * 86400:
        return old
    # kt1 (8.12.2026): jos päivitys kaatuu tai uusi luettelo on alle 80 % vanhasta (osa kameroista jäi hakematta),
    # käytetään vanhaa luetteloa ja yritetään uudelleen seuraavassa ajossa – vajaa luettelo ei jää voimaan viikoksi.
    try:
        cams = fetch_cameras()
    except Exception as e:
        if old:
            print('kameraluettelon päivitys epäonnistui (%s) – käytetään vanhaa (%d)' % (e, len(old)), flush=True)
            return old
        raise
    if old and len(cams) < 0.8 * len(old):
        print('kameraluettelo vajaa (%d / %d) – käytetään vanhaa, uusi yritys seuraavassa ajossa' % (len(cams), len(old)), flush=True)
        return old
    save(OUT + '/cams.json', {'t': time.time(), 'v': CAMS_V, 'cams': cams}, indent=1)
    return cams


def fetch_cameras():
    ws = {}
    for f in get(DT + '/api/weather/v1/stations')['features']:
        ws[f['id']] = f['geometry']['coordinates'][:2]
    cams = []
    for f in get(DT + '/api/weathercam/v1/stations')['features']:
        x, y = f['geometry']['coordinates'][:2]
        if not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for _, b in URAKAT.values()) or f['properties'].get('collectionStatus') != 'GATHERING':
            continue
        try:
            d = get(DT + '/api/weathercam/v1/stations/' + f['id'])
        except Exception:
            continue
        p0 = d['properties']
        ra = p0.get('roadAddress') or {}
        urakka = next((u for u, (code, _) in URAKAT.items() if ra.get('contractAreaCode') == code), None)
        if urakka is None:
            continue
        # lähin asema: Digitrafficin oma tieto, tarkistetaan etäisyys; jos sitä ei ole, haetaan lähin itse
        sid = p0.get('nearestWeatherStationId')
        if sid not in ws:
            sid = min(ws, key=lambda i: dist(ws[i], (x, y))) if ws else None
        dm = round(dist(ws[sid], (x, y))) if sid in ws else None
        name = (p0.get('names') or {}).get('fi') or p0.get('name')
        for p in p0.get('presets', []):
            if not p.get('inCollection', True):
                continue
            cams.append({'cam': d['id'], 'preset': p['id'], 'urakka': urakka, 'name': name, 'dir': p.get('presentationName') or '',
                         'road': ra.get('roadNumber'), 'lon': x, 'lat': y, 'station': sid, 'dist_m': dm,
                         'kind': 'pari' if dm is not None and dm <= PAIR_MAX else 'lähi' if dm is not None and dm <= NEAR_MAX else 'vertailu',
                         'url': p.get('imageUrl') or ('https://weathercam.digitraffic.fi/' + p['id'] + '.jpg')})
    return cams


def lane_val(v, base, lanes=(1, 2)):
    for n in lanes:
        for k in (base + str(n), base + '_' + str(n)):
            if k in v:
                return v[k]
    return None


def lane_key(v, base, lanes=(1, 2)):
    """Kuten lane_val, mutta palauttaa anturin nimen (kp5: kentän mittausaikaa varten)."""
    for n in lanes:
        for k in (base + str(n), base + '_' + str(n)):
            if k in v:
                return k
    return None


def station_label(sv):
    """Aseman mittaukset kuvan merkinnäksi. sv = {anturin nimi: {value, measuredTime}}"""
    val = lambda k: (sv.get(k) or {}).get('value')
    ts = [parse_t(x.get('measuredTime')) for x in sv.values() if x.get('measuredTime')]
    kt = lambda k: (sv.get(k) or {}).get('measuredTime') if k else None   # kp5: anturin mittausaika
    keli_k = 'KELI_1'
    keli = val('KELI_1')
    if keli in (None, 0):
        keli_k = next(('KELI_%d' % n for n in (2, 3, 4) if val('KELI_%d' % n) not in (None, 0)), keli_k)
        keli = val(keli_k)
    warns = [val('VAROITUS_%d' % n) for n in (1, 2, 3, 4) if val('VAROITUS_%d' % n) is not None]
    rank = {0: 0, 4: 1, 1: 2, 3: 3, 2: 4}
    td = val('KASTEPISTE')
    fr_k = [k for k in ('KITKA1_LUKU', 'KITKA2_LUKU') if val(k) is not None]
    fr = [val(k) for k in fr_k]
    # kt4 (8.12.2026): kaistan anturit kuten keruu (ka1): kaista 1, varalla 2, 3 ja 4. Pirkkola 1034:llä on vain kaista 3, joten sen
    # kuvista puuttui tienpinta. Muut kaistakohtaiset lukemat samalta kaistalta, varalla muilta. Palautus: tr = val('TIE_1') jne.
    v1 = {k: (x or {}).get('value') for k, x in sv.items()}
    lane = next((n for n in (1, 2, 3, 4) if v1.get('TIE_%d' % n) is not None), 1)
    order = (lane,) + tuple(n for n in (1, 2, 3, 4) if n != lane)
    lv = lambda base: next((x for x in (lane_val(v1, base, (n,)) for n in order) if x is not None), None)
    tr_k = next((k for k in (lane_key(v1, 'TIE', (n,)) for n in order) if k and v1.get(k) is not None), None)
    fr_t = [parse_t(kt(k)) for k in fr_k]
    return {
        'st_t': iso(max(ts)) if ts else None,
        'lane': lane if tr_k else None, 'tr_t': kt(tr_k), 'fric_t': iso(min(fr_t)) if fr_t and None not in fr_t else None,
        'keli_t': kt(keli_k) if keli is not None else None,
        'keli': keli, 'keli_fi': KELI_FI.get(keli, ''), 'keli2': val('KELI_2'),
        'warn': max(warns, key=lambda w: rank.get(w, 0)) if warns else None,
        'tr': lv('TIE'), 'ta': val('ILMA'), 'td': td, 'fp': val('KUURAPISTE') if val('KUURAPISTE') is not None else frost_pt(td),
        'tf': lv('JÄÄTYMISPISTE'), 'water': lv('VEDEN_MÄÄRÄ'), 'snow': lv('LUMEN_MÄÄRÄ'), 'ice': lv('JÄÄN_MÄÄRÄ'),
        'fric': min(fr) if fr else None, 'salt': lv('SUOLAN_MÄÄRÄ'),
        'rain': val('SADE'), 'rain_i': val('SADE_INTENSITEETTI'), 'rain_form': val('SATEEN_OLOMUOTO_PWDXX'),
        'vis': val('NÄKYVYYS_KM'), 'ws': val('KESKITUULI'),
    }


def keli_group(lab):
    k = lab.get('keli')
    if k in WINTER_KELI or lab.get('warn') in (2, 3) or (lab.get('ice') or 0) >= 0.1 or (lab.get('snow') or 0) > 0.2 \
            or (lab.get('fric') is not None and lab['fric'] < 0.45):
        return 'talvi'
    if k in WET_KELI or (lab.get('water') or 0) > 0.03 or (lab.get('rain') or 0) > 0:
        return 'märkä'
    return 'kuiva'


def csv_cell(v):
    if v is None:
        return ''
    s = str(v)
    return '"' + s.replace('"', '""') + '"' if any(c in s for c in ',"\n') else s


def append_csv(path, rows):
    new = not os.path.exists(path)
    head = ','.join(COLS)
    if not new:
        # kp5: kun sarakkeita on lisätty loppuun, vaihdetaan vain otsikkorivi; vanhat (lyhyemmät) rivit jäävät ennalleen
        with open(path, encoding='utf-8') as f:
            old = f.readline().rstrip('\r\n')
        if old != head and head.startswith(old + ','):
            with open(path, encoding='utf-8') as f:
                body = f.read().split('\n', 1)[1]
            with open(path + '.tmp', 'w', encoding='utf-8') as f:
                f.write(head + '\n' + body)
            os.replace(path + '.tmp', path)
            print('merkintätiedoston otsikko päivitetty (%d → %d saraketta): %s' % (old.count(',') + 1, len(COLS), path), flush=True)
        elif old != head:
            print('VAROITUS: merkintätiedoston otsikko poikkeaa sarakkeista: %s' % path, flush=True)
    with open(path, 'a', encoding='utf-8') as f:
        if new:
            f.write(','.join(COLS) + '\n')
        for r in rows:
            f.write(','.join(csv_cell(r.get(c)) for c in COLS) + '\n')


def main():
    now = time.time()
    loc = datetime.fromtimestamp(now, TZ)
    os.makedirs(OUT, exist_ok=True)
    cams = cameras()
    state = load(OUT + '/state.json', {})
    stats = load(OUT + '/index.json', {'n': 0, 'bytes': 0, 'by_keli': {}, 'by_kind': {}, 'by_preset': {}})
    # kuvien ajat ja asemien mittaukset kerralla
    cam_t = {}
    for s in get(DT + '/api/weathercam/v1/stations/data', wait=PITKA).get('stations', []):
        for p in s.get('presets', []):
            cam_t[p['id']] = p.get('measuredTime')
    st_vals = {}
    for s in get(DT + '/api/weather/v1/stations/data', wait=PITKA).get('stations', []):
        st_vals[s['id']] = {v['name']: v for v in s.get('sensorValues', [])}
    # talvikeli mahdollinen: urakan asemien kylmin tienpinta ≤ +3 °C tai jollain asemalla muu kuin kuiva keli
    own = {c['station'] for c in cams if c.get('station') in st_vals}
    labs = {i: station_label(st_vals[i]) for i in own}
    trs = [l['tr'] for l in labs.values() if l['tr'] is not None]
    wintry = (min(trs) <= 3 if trs else False) or any(keli_group(l) != 'kuiva' for l in labs.values())
    predawn = PREDAWN[0] <= loc.hour < PREDAWN[1] and bool(trs) and min(trs) <= 2
    # kp4: kuurayö urakoittain (kylmin oma tienpinta)
    night = loc.hour >= FROST_NIGHT[0] or loc.hour < FROST_NIGHT[1]
    frost = {}
    for u in URAKAT:
        tu = [labs[c['station']]['tr'] for c in cams if c.get('urakka', 'vantaa') == u and c.get('station') in labs and labs[c['station']]['tr'] is not None]
        frost[u] = night and bool(tu) and min(tu) <= FROST_TR
    compare_now = wintry and loc.hour % COMPARE_EVERY_H == 0
    ib = img_bytes()
    big = ib > SIZE_SOFT_MB * 1e6
    sun = sun_elev(now)
    month = loc.strftime('%Y-%m')
    rows, skipped = [], {'vanha': 0, 'sama': 0, 'harvennus': 0, 'vertailu': 0, 'virhe': 0}
    for c in cams:
        pid = c['preset']
        st = state.setdefault(pid, {})
        fn = frost.get(c.get('urakka', 'vantaa'), False)
        if c['kind'] == 'vertailu' and not compare_now and not fn:
            skipped['vertailu'] += 1
            continue
        mt = parse_t(cam_t.get(pid))
        if mt is None or now - mt > STALE_MIN * 60:
            skipped['vanha'] += 1
            continue
        if st.get('img_t') == cam_t.get(pid):
            skipped['sama'] += 1
            continue
        lab = labs.get(c['station']) or (station_label(st_vals[c['station']]) if c['station'] in st_vals else {})
        grp = keli_group(lab) if lab else 'kuiva'
        changed = lab and st.get('last_keli') is not None and lab.get('keli') != st.get('last_keli')
        cnt = st.get('cnt_' + grp, 0) + 1
        every = 1 if (c['kind'] == 'vertailu' or predawn or fn) else KEEP_EVERY[grp] * (4 if big and grp == 'kuiva' else 1)   # vertailukamerat jo harvaan
        reason = 'muutos' if changed else ('kuurayö' if fn and grp == 'kuiva' else 'aamu' if predawn and grp == 'kuiva' else grp)
        st['cnt_' + grp] = cnt
        st['last_keli'] = lab.get('keli') if lab else None
        if not changed and (cnt - 1) % every != 0:   # ensimmäinen kuva aina
            skipped['harvennus'] += 1
            continue
        try:
            img = Image.open(io.BytesIO(get(c['url'], raw=True)))
            img.load()
            im = img.convert('RGB')
            w, h = im.size
            if w > IMG_W:
                im = im.resize((IMG_W, round(h * IMG_W / w)), Image.LANCZOS)
            small = im.resize((40, 22), Image.BOX)
            px = list(small.getdata())
            mean_L = round(sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b in px) / len(px), 1)
            # cx1 (26.12.2026): talviaikaan siirryttäessä tunti 03 toistuu; jälkimmäisen tunnin kuvan nimeen tulee b, ettei se korvaa edellistä
            ot = datetime.fromtimestamp(mt, TZ)
            rel = '%s/%s/%s_%s%s.jpg' % (IMG, month, pid, ot.strftime('%Y%m%d-%H%M'), 'b' if ot.fold else '')
            os.makedirs(os.path.dirname(rel), exist_ok=True)
            im.save(rel, 'JPEG', quality=JPEG_Q, optimize=True)
            size = os.path.getsize(rel)
        except Exception as e:
            print('kuva %s: %s' % (pid, e))
            skipped['virhe'] += 1
            continue
        st['img_t'] = cam_t.get(pid)
        # kp5: label_ok vain, kun tienpinnan, kitkan ja kelin anturit (ne joita asemalla on) ovat kaikki enintään LABEL_MAX_MIN
        # min kuvan ajasta. Aiemmin riitti aseman uusin mittaus (st_t), jolloin vanha tienpinta tai kitka saattoi päätyä oikeaksi
        # vastaukseksi. Palautus: st_ts = [parse_t(lab.get('st_t'))] if lab and lab.get('st_t') else []
        # cx1 (26.12.2026): jos mittausarvo on mutta sen aika puuttuu, label_ok = 0. Kokonaan puuttuva anturi ei haittaa.
        st_ts = [parse_t(lab.get(k + '_t')) for k in ('tr', 'fric', 'keli') if lab and lab.get(k) is not None]
        row = {'t': iso(now), 'file': rel, 'kind': c['kind'], 'cam': c['cam'], 'preset': pid, 'dir': c['dir'], 'road': c['road'],
               'img_t': iso(mt), 'station': c['station'], 'dist_m': c['dist_m'],
               'label_ok': 1 if st_ts and all(x is not None and abs(x - mt) <= LABEL_MAX_MIN * 60 for x in st_ts) else 0,
               'sun': sun, 'mean_L': mean_L, 'reason': reason, 'v': VERSION}
        row.update(lab or {})
        rows.append(row)
        stats['n'] = stats.get('n', 0) + 1
        stats['bytes'] = stats.get('bytes', 0) + size
        k = row.get('keli_fi') or '?'
        stats['by_keli'][k] = stats['by_keli'].get(k, 0) + 1
        stats['by_kind'][c['kind']] = stats['by_kind'].get(c['kind'], 0) + 1
        stats['by_preset'][pid] = stats['by_preset'].get(pid, 0) + 1
        u = c.get('urakka', 'vantaa'); stats.setdefault('by_urakka', {})[u] = stats.get('by_urakka', {}).get(u, 0) + 1
    if rows:
        append_csv('%s/labels-%s.csv' % (OUT, month), rows)
    stats.update({'updated': iso(now), 'v': VERSION, 'img_mb': round(ib / 1e6, 1), 'last_saved': len(rows), 'last_skipped': skipped, 'wintry': wintry, 'frost_night': frost,
                  'cams': len({c['cam'] for c in cams}), 'presets': len(cams),
                  'pairs': sorted({'%s→%s (%s m, %s)' % (c['cam'], c['station'], c['dist_m'], c['kind']) for c in cams if c['kind'] != 'vertailu'})})
    if not stats.get('first'):
        stats['first'] = iso(now)
    save(OUT + '/state.json', state)
    save(OUT + '/index.json', stats, indent=1)
    kinds = {}
    for c in cams:
        kinds[c['kind']] = kinds.get(c['kind'], 0) + 1
    print('Kuurayö %s. Tallennettu %d kuvaa (%s), ohitettu %s; yhteensä %d kuvaa, %.1f Mt; kuvasuunnat %s' % (
        frost, len(rows), ', '.join('%s %d' % (r['preset'], r.get('keli') or 0) for r in rows[:6]) + (' …' if len(rows) > 6 else ''),
        skipped, stats['n'], stats['bytes'] / 1e6, kinds))


if __name__ == '__main__':
    main()
