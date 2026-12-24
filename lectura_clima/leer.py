#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lectura diaria de fuentes publicas de clima para Temuco: alertas de SENAPRED, pronostico MET Norway, UV y rafagas NOAA, mediciones DMC. Escribe un JSON."""
import datetime as dt, struct, time, html, json, os, re, shutil, subprocess, sys, tempfile, unicodedata, urllib.parse
from zoneinfo import ZoneInfo

TZ = ZoneInfo('America/Santiago')
URL = 'https://senapred.cl/alertas/'
CHROME = '/usr/bin/google-chrome'
COMUNAS = ['araucania', 'cautin', 'malleco', 'temuco', 'padre las casas', 'angol', 'villarrica', 'pucon', 'victoria', 'lautaro',
           'nueva imperial', 'carahue', 'collipulli', 'pitrufquen', 'freire', 'loncoche', 'gorbea', 'curacautin', 'lonquimay']
CALOR = re.compile(r'calor|altas temperaturas')


def plano(s):
    return ''.join(c for c in unicodedata.normalize('NFD', s.lower()) if not unicodedata.combining(c))


def nivel(titulo):
    t = plano(titulo)
    if 'alerta roja' in t: return 3
    if 'alerta amarilla' in t: return 2
    if 'temprana preventiva' in t: return 1
    return 0


def extraer(dom):
    """Lista [{titulo, url, fecha}] desde el HTML ya renderizado."""
    out = []
    for m in re.finditer(r'<a[^>]+href="((?:https://senapred\.cl)?/alerta/[^"]+)"[^>]*>(.*?)</a>', dom, re.S):
        partes = [html.unescape(x).strip() for x in re.sub(r'<[^>]+>', '\n', m.group(2)).split('\n') if x.strip()]
        f = next((p for p in partes if re.match(r'\d\d-\d\d-\d{4} \d\d:\d\d', p)), None)
        tit = ' '.join(p for p in partes if p != f)
        if f and tit:
            u = m.group(1) if m.group(1).startswith('http') else 'https://senapred.cl' + m.group(1)
            out.append({'titulo': tit, 'url': u, 'fecha': dt.datetime.strptime(f[:16], '%d-%m-%Y %H:%M').strftime('%Y-%m-%d %H:%M')})
    return out


def clave_area(titulo):
    """Agrupa las actualizaciones de una misma alerta por su zona."""
    t = plano(titulo)
    t = re.sub(r'.*?(para|en) (la|las|el|los)? ?', '', t, count=1)
    return re.sub(r' por .*', '', t).strip()


def de_calor_local(items, hoy):
    """Ultimo estado de cada alerta por calor que toque La Araucania. Una cancelacion la elimina."""
    ult = {}
    for a in sorted(items, key=lambda x: x['fecha']):
        t = plano(a['titulo'])
        if CALOR.search(t) and any(re.search(r'\b%s\b' % c, t) for c in COMUNAS):
            ult[clave_area(a['titulo'])] = a
    corte = (hoy - dt.timedelta(days=7)).strftime('%Y-%m-%d')
    return [dict(a, nivel=nivel(a['titulo'])) for a in ult.values()
            if 'cancela' not in plano(a['titulo']) and a['fecha'] >= corte and nivel(a['titulo'])]


def leer_senapred():
    perfil = tempfile.mkdtemp(prefix='sena_')
    try:
        p = subprocess.Popen([CHROME, '--headless=new', '--disable-gpu', '--no-sandbox', '--no-first-run', '--user-data-dir=' + perfil,
                              '--virtual-time-budget=25000', '--timeout=40000', '--dump-dom', URL],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            out, _ = p.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill(); out, _ = p.communicate()
        return extraer(out.decode('utf-8', 'ignore'))
    finally:
        shutil.rmtree(perfil, ignore_errors=True)


def leer_pronostico(hoy):
    u = 'https://api.met.no/weatherapi/locationforecast/2.0/complete?lat=-38.7359&lon=-72.5904'
    r = subprocess.run(['/usr/bin/curl', '-sS', '--fail', '-m', '30', '-A', 'BibliotecaArtigas/1.0 constructoraartigas.cl', u],
                       capture_output=True, check=True)
    d = json.loads(r.stdout)
    dias, medio, horas = {}, set(), {}
    for s in d['properties']['timeseries']:
        t = dt.datetime.fromisoformat(s['time'].replace('Z', '+00:00')).astimezone(TZ)
        x = s['data']['instant']['details']
        n1, n6 = s['data'].get('next_1_hours'), s['data'].get('next_6_hours')
        n = n1 or n6 or {}
        if 8 <= t.hour < 18: horas.setdefault(t.date().isoformat(), []).append(dict(h=t.hour, temp=x.get('air_temperature'), dura=1 if n1 else 6, nub=x.get('cloud_area_fraction') or 0,
            simbolo=n.get('summary', {}).get('symbol_code', ''), mm=n.get('details', {}).get('precipitation_amount') or 0, viento=x.get('wind_speed'), dir=x.get('wind_from_direction'), uv=x.get('ultraviolet_index_clear_sky')))
        g = dias.setdefault(t.date().isoformat(), {'max': None, 'uv': None})
        for k, v in (('max', x.get('air_temperature')), ('uv', x.get('ultraviolet_index_clear_sky'))):
            if v is not None and (g[k] is None or v > g[k]): g[k] = v
            if v is not None and 13 <= t.hour <= 14: medio.add((t.date().isoformat(), k))
    # sin datos de las 13-14 h (peak solar) el maximo UV del dia seria falso: queda sin dato
    for c, g in dias.items():
        if (c, 'uv') not in medio: g['uv'] = None
    claves = [(hoy + dt.timedelta(days=i)).isoformat() for i in range(5)]
    try:
        noaa = leer_uv_nubes()
    except Exception as e:
        print('UV con nubes no disponible:', str(e)[:120]); noaa = {}
    try:
        raf = leer_rafagas(hoy)
    except Exception as e:
        print('Rafagas no disponibles:', str(e)[:120]); raf = {}
    out = []
    for c in claves:
        if c not in dias: continue
        hh = horas.get(c, [])
        despejado = dias[c]['uv']
        uv, hora = noaa.get(c, (None, None))[:2]
        if uv is None and despejado is not None and hh:   # respaldo: cielo despejado por factor de nubes de la EPA
            uv, hora = max(((x['uv'] or 0) * factor_nubes(x['nub']), x['h']) for x in hh)
        out.append(dict(fecha=c, max=dias[c]['max'], uv=None if uv is None else round(uv, 1), uv_hora=hora, uv_despejado=despejado, **clima_del_dia(hh), **viento_del_dia(hh, raf.get(c)), tarde=tarde_del_dia(hh, noaa.get(c), raf.get(c))))
    return out


RUMBOS = ['norte', 'noreste', 'este', 'sureste', 'sur', 'suroeste', 'oeste', 'noroeste']


def rumbo(g):
    return RUMBOS[int((float(g) + 22.5) // 45) % 8]


def tarde_del_dia(hh, noaa, raf):
    """Condiciones desde las 14:00, siempre con la ultima corrida: sirve para decidir si se avisa un empeoramiento."""
    hh = [x for x in hh if x['h'] >= 14]
    t = clima_del_dia(hh)
    temp = [x['temp'] for x in hh if x.get('temp') is not None]
    u, r = (noaa[2] if noaa else None), (raf[2] if raf else None)
    return {'clima': t['clima'], 'lluvia': t['lluvia'], 'max': max(temp) if temp else None, 'uv': u[0] if u else None, 'uv_hora': u[1] if u else None,
            'rafaga': r[0] if r else None, 'rafaga_hora': r[1] if r else None}


def viento_del_dia(hh, raf):
    if any(x['dura'] > 1 for x in hh): hh = []   # solo con detalle por hora
    hh = [x for x in hh if x.get('viento') is not None and x['dura'] == 1]
    v = max(((x['viento'], x['dir']) for x in hh), default=None) if len(hh) >= 2 else None
    return {'viento': round(v[0] * 3.6) if v else None, 'viento_dir': rumbo(v[1]) if v and v[1] is not None else '',
            'rafaga': raf[0] if raf else None, 'rafaga_hora': raf[1] if raf else None}


def grib_punto(b, k=4):
    """Valor k de un GRIB2 pequeno con empaquetado simple (recorte 3x3 de NOMADS; k=4 es el centro)."""
    if b[:4] != b'GRIB': raise ValueError('no es GRIB')
    i, ref = 16, None
    while b[i:i+4] != b'7777':
        n, sec = struct.unpack('>IB', b[i:i+5])
        if sec == 5:
            plantilla, ref = struct.unpack('>Hf', b[i+9:i+15])
            if plantilla: raise ValueError('empaquetado no previsto')
            e, d = (((-1) ** (h >> 15)) * (h & 0x7fff) for h in struct.unpack('>HH', b[i+15:i+19])); bits = b[i+19]
        if sec == 7:
            x = (int.from_bytes(b[i+5:i+n], 'big') >> ((n - 5) * 8 - bits * (k + 1))) & ((1 << bits) - 1) if bits else 0
            return (ref + x * 2.0 ** e) / 10.0 ** d
        i += n
    raise ValueError('GRIB sin datos')


def gfs(ciclo, f):
    q = urllib.parse.urlencode({'dir': ciclo.strftime('/gfs.%Y%m%d/%H/atmos'), 'file': 'gfs.t%sz.pgrb2.0p25.f%03d' % (ciclo.strftime('%H'), f), 'var_GUST': 'on', 'lev_surface': 'on',
                                'subregion': '', 'toplat': -38.5, 'bottomlat': -39, 'leftlon': 287.25, 'rightlon': 287.75})
    r = subprocess.run(['/usr/bin/curl', '-sS', '--fail', '-m', '30', 'https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25_1hr.pl?' + q], capture_output=True)
    return grib_punto(r.stdout) * 3.6 if r.returncode == 0 and r.stdout[:4] == b'GRIB' else None


def leer_rafagas(hoy, ruta=None):
    """Rafagas por hora (km/h, 10 m) del modelo GFS de la NOAA, dominio publico, punto -38.75,-72.5. {fecha: (maxima 08-19 h, hora)}. Solo descarga cuando hay corrida nueva."""
    ruta = ruta or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'rafagas_gfs.json')
    try: mem = json.load(open(ruta))
    except Exception: mem = {'ciclo': '', 'horas': {}}
    ahora = dt.datetime.now(dt.timezone.utc)
    fin = dt.datetime.combine(hoy + dt.timedelta(days=2), dt.time(19), TZ).astimezone(dt.timezone.utc)
    c = ahora.replace(hour=ahora.hour // 6 * 6, minute=0, second=0, microsecond=0)
    for _ in range(5):
        if c.isoformat() <= mem['ciclo']: break
        if (ahora - c).total_seconds() > 3.4 * 3600 and gfs(c, int((fin - c).total_seconds() // 3600)) is not None:
            nuevas = {}
            for f in range(0, int((fin - c).total_seconds() // 3600) + 1):
                t = (c + dt.timedelta(hours=f)).astimezone(TZ)
                if 8 <= t.hour <= 19:
                    v = gfs(c, f); time.sleep(.3)
                    if v is not None: nuevas[t.strftime('%Y-%m-%d %H')] = round(v, 1)
            mem = {'ciclo': c.isoformat(), 'horas': {**{k: v for k, v in mem['horas'].items() if k[:10] >= hoy.isoformat()}, **nuevas}}
            with open(ruta, 'w') as a: json.dump(mem, a)
            break
        c -= dt.timedelta(hours=6)
    out = {}
    for k, v in mem['horas'].items(): out.setdefault(k[:10], []).append((v, int(k[11:])))
    def tope(l): return (round(max(l)[0]), max(l)[1]) if l else None
    return {f: tope(l) + (tope([x for x in l if x[1] >= 14]),) for f, l in out.items() if len(l) >= 9}


def leer_viento_medido(hoy):
    """Viento maximo medido por la DMC hoy y ayer, estacion La Araucania Ad. (pagina publica). {fecha: {...}}"""
    r = subprocess.run(['/usr/bin/curl', '-sS', '--fail', '-m', '40', DMC + 'diariob/visorDeDatosEma/380029'], capture_output=True, check=True)
    return de_pagina_viento(r.stdout.decode('utf-8', 'ignore'), hoy)


def de_pagina_viento(p, hoy):
    p = p[p.index('DATOS DE VIENTO MAXIMO'):][:4000]
    out = {}
    for nombre, f in (('Hoy', hoy), ('Ayer', hoy - dt.timedelta(days=1))):
        m = re.search(nombre + r'\s*</h4>.*?/\d+\s*<small>.*?(\d{1,3})/(\d+)\s*<small>\((\d\d:\d\d)\)', p, re.S)
        if m: out[f.isoformat()] = {'viento': int(m.group(2)), 'viento_hora': m.group(3), 'viento_dir': rumbo(m.group(1))}
    return out


def factor_nubes(n):
    return 1 if n < 20 else .89 if n < 50 else .73 if n < 87.5 else .31


def clima_del_dia(hh):
    """Clima predominante de la jornada (08 a 18 h) y horario probable de lluvia."""
    if not hh or any(x['dura'] > 1 for x in hh): return {'clima': None, 'lluvia': ''}   # solo con detalle por hora
    llueve = [x for x in hh if re.search('rain|sleet|snow', x['simbolo']) and x['mm'] >= .1]
    total = sum(x['dura'] for x in hh); mojadas = sum(x['dura'] for x in llueve)
    nub = sum(x['nub'] * x['dura'] for x in hh) / total
    if any('thunder' in x['simbolo'] for x in hh): k = 'tormenta'
    elif mojadas >= 2 or sum(x['mm'] for x in llueve) >= 1: k = 'lluvia' if mojadas / total >= .6 and nub >= 65 else 'chubascos'
    else: k = 'sol' if nub < 30 else 'parcial' if nub < 75 else 'nublado'
    r = '%02d:00 y las %02d:00' % (llueve[0]['h'], min(20, llueve[-1]['h'] + llueve[-1]['dura'])) if llueve else ''
    return {'clima': k, 'lluvia': r}


def leer_uv_nubes():
    """Indice UV por hora CON nubosidad (NOAA, via currentuvindex.com, CC BY 4.0). {fecha: (maximo, hora local)}"""
    u = 'https://currentuvindex.com/api/v1/uvi?latitude=-38.7359&longitude=-72.5904'
    r = subprocess.run(['/usr/bin/curl', '-sS', '--fail', '-m', '30', u], capture_output=True, check=True)
    d = json.loads(r.stdout)
    if not d.get('ok'): raise RuntimeError(d.get('message', 'sin datos'))
    dias = {}
    for x in d.get('history', []) + [d['now']] + d['forecast']:
        t = dt.datetime.fromisoformat(x['time'].replace('Z', '+00:00')).astimezone(TZ)
        dias.setdefault(t.date().isoformat(), {})[t.hour] = float(x['uvi'])
    return {f: max((v, h) for h, v in hh.items()) + (max(((v, h) for h, v in hh.items() if h >= 14), default=None),) for f, hh in dias.items() if all(h in hh for h in range(11, 16))}


def leer_uv_medido(fecha):
    """Maximo UV medido por la DMC en la estacion La Araucania Ad. (380029, aeropuerto). Pagina publica. (valor, hora local) o None"""
    u = DMC + 'diario/indiceUvbDiario/380029/' + fecha.strftime('%Y/%m/%d')
    r = subprocess.run(['/usr/bin/curl', '-sS', '--fail', '-m', '40', u], capture_output=True, check=True)
    return de_pagina_uv(r.stdout.decode('utf-8', 'ignore'), fecha)


def de_pagina_uv(p, fecha):
    mejor = None
    for fila in re.findall(r'<tr[^>]*>(.*?)</tr>', p, re.S):
        c = [re.sub(r'<[^>]+>|\s+', '', x) for x in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', fila, re.S)]
        if len(c) != 15 or not re.fullmatch(r'\d\d', c[0]) or not re.fullmatch(r'\d\d:\d\d', c[14]): continue
        v = float(c[13].replace(',', '.'))
        if mejor is None or v > mejor[0]:
            mejor = (v, utc_local('%s %s' % (fecha.isoformat(), c[14]), '%Y-%m-%d %H:%M').strftime('%H:%M'))
    return mejor


ESPERA = 20


def hace_falta(previo, ahora):
    """launchd llama cada 10 minutos: se lee cada 55 minutos, y cada 10 mientras falte algun dato. Entre 20:00 y 06:00 no se lee."""
    if not 6 <= ahora.hour < 20: return False
    try:
        hoy = ahora.date().isoformat()
        s, dia = previo['senapred'], next(x for x in previo['pronostico']['dias'] if x['fecha'] == hoy)
        ayer = previo['dmc']['medido'][(ahora.date() - dt.timedelta(days=1)).isoformat()]
        completo = s['ok'] and not s.get('falla') and None not in (dia['uv'], dia['max'], dia['rafaga'], ayer['uv'], ayer['viento'])
        leido = dt.datetime.strptime(s['leido'], '%Y-%m-%d %H:%M').replace(tzinfo=TZ)
        return not completo or (ahora - leido).total_seconds() > 55 * 60
    except Exception:
        return True


def conservar_senapred(nuevo, previo):
    """Una lectura fallida nunca borra la ultima buena; queda con la fecha y hora en que se leyo de verdad."""
    ant = (previo or {}).get('senapred') or {}
    if nuevo.get('ok') or not ant.get('ok'): return nuevo
    return dict(ant, leido=ant.get('leido') or previo.get('generado'), falla=nuevo.get('error', 'sin lectura'))


def conservar_hoy(dias, previo, hoy):
    """Las horas ya pasadas salen del pronostico: el maximo de hoy no puede bajar respecto de lo leido antes en el mismo dia."""
    antes = next((x for x in (previo or {}).get('pronostico', {}).get('dias', []) if x['fecha'] == hoy.isoformat()), None)
    for x in dias:
        if antes and x['fecha'] == hoy.isoformat():
            if antes.get('clima'): x['clima'], x['lluvia'] = antes['clima'], antes.get('lluvia', '')
            for k in ('max', 'uv_despejado'):
                v = [y for y in (x.get(k), antes.get(k)) if y is not None]
                x[k] = max(v) if v else None
    return dias


DMC = 'https://climatologia.meteochile.gob.cl/application/'
LAT, LON = -38.7359, -72.5904


def clave_dmc():
    return None


def dmc_get(ruta, cred):
    url = DMC + ruta + '?' + urllib.parse.urlencode({'usuario': cred[0], 'token': cred[1]})
    r = subprocess.run(['/usr/bin/curl', '-sS', '--fail', '-m', '60', '-K', '-'], input=('url = "%s"\n' % url).encode(), capture_output=True)
    if r.returncode:
        raise RuntimeError('DMC sin respuesta (curl %d)' % r.returncode)
    d = json.loads(r.stdout.decode('utf-8', 'ignore'))
    if d.get('mensaje') and 'token' in d['mensaje'].lower():
        raise RuntimeError('La DMC no acepto el correo o la clave')
    return d


def cerca(e):
    return (float(e['latitud']) - LAT) ** 2 + (float(e['longitud']) - LON) ** 2


def utc_local(texto, formato):
    return dt.datetime.strptime(texto, formato).replace(tzinfo=dt.timezone.utc).astimezone(TZ)


def uv_medido(d, hoy):
    """Maximo UV medido ayer y hoy en la estacion DMC mas cercana a Temuco (a no mas de ~1 grado)."""
    est = [x for x in d.get('datosRecientes', []) if x.get('indiceUV') and cerca(x['estacion']) <= 1]
    if not est:
        return {}
    x = min(est, key=lambda x: cerca(x['estacion']))
    por_dia = {}
    for m in x['indiceUV']:
        try:
            f = utc_local(m['fecha'] + ' ' + m['hora'], '%d-%m-%Y %H:%M:%S').date()
            por_dia[f] = max(por_dia.get(f, 0), float(m['indiceUV']))
        except (ValueError, TypeError):
            pass
    return {'uv_estacion': x['estacion']['nombreEstacion'].strip(), 'uv_ayer': por_dia.get(hoy - dt.timedelta(days=1)), 'uv_hoy': por_dia.get(hoy)}


def max_modelo(d, hoy):
    """Maxima de temperatura de hoy segun la corrida mas nueva del modelo WRF-DMC."""
    for el in d.get('elementos', []):
        if el.get('elemento', {}).get('sigla') != 'T':
            continue
        corridas = [v['valorPronosticado'] for k, v in el.items() if k.endswith('_gfs') and v.get('valorPronosticado')]
        for serie in sorted(corridas, key=lambda s: s[0]['fecha'], reverse=True):
            vals = [(utc_local(p['fecha'], '%Y-%m-%d %H:%M:%S'), float(p['valor'])) for p in serie if p.get('valor') not in (None, '')]
            deHoy = [v for t, v in vals if t.date() == hoy]
            # solo vale si la corrida cubre la tarde
            if deHoy and any(t.date() == hoy and t.hour >= 16 for t, _ in vals):
                return round(max(deHoy), 1)
    return None


def leer_dmc(hoy):
    out = {'ok': False, 'medido': {}}
    for f in (hoy - dt.timedelta(days=1), hoy):
        try:
            m = leer_uv_medido(f)
            if m: out['medido'][f.isoformat()] = {'uv': m[0], 'hora': m[1]}; out['ok'] = True
        except Exception as e:
            out['error_uv'] = str(e)[:150]
    try:
        for f, v in leer_viento_medido(hoy).items(): out['medido'].setdefault(f, {}).update(v); out['ok'] = True
    except Exception as e:
        out['error_viento'] = str(e)[:150]
    cred = clave_dmc()   # opcional: solo agrega la maxima del modelo DMC
    if not cred:
        return out
    try:
        ests = dmc_get('servicios/getEstacionesRedEma', cred).get('datosEstacion', [])
        for e in sorted(ests, key=cerca)[:3]:
            if cerca(e) > 0.25:
                break
            t = max_modelo(dmc_get('serviciosb/getDatosModelo/%s' % e['codigoNacional'], cred), hoy)
            if t is not None:
                out.update(ok=True, max_hoy=t, max_estacion=e['nombreEstacion'].strip())
                break
    except Exception as e:
        out['error_modelo'] = str(e)[:150]
    return out


def main():
    ahora = dt.datetime.now(TZ)
    d = {'generado': ahora.strftime('%Y-%m-%d %H:%M'), 'senapred': {'ok': False, 'alertas': [], 'leidas': 0, 'url': URL},
         'pronostico': {'fuente': 'MET Norway (referencial)', 'dias': []}}
    args = [a for a in sys.argv[1:] if a != '--auto']
    destino = args[0]
    try:
        previo = json.load(open(destino, encoding='utf-8'))
    except Exception:
        previo = {}
    if '--auto' in sys.argv and not hace_falta(previo, ahora):
        return
    for intento in range(3):   # reintenta: una falla momentanea no puede dejar el informe sin alertas
        try:
            items = leer_senapred()
            if len(items) >= 10:
                d['senapred'].update(ok=True, leidas=len(items), leido=dt.datetime.now(TZ).strftime('%Y-%m-%d %H:%M'), alertas=de_calor_local(items, ahora.replace(tzinfo=None)))
                break
            d['senapred']['error'] = 'solo %d alertas leidas' % len(items)
        except Exception as e:
            d['senapred']['error'] = str(e)[:200]
        time.sleep(ESPERA)
    d['senapred'] = conservar_senapred(d['senapred'], previo)
    try:
        mismo_dia = previo if str(previo.get('generado', ''))[:10] == ahora.date().isoformat() else {}
        d['pronostico']['dias'] = conservar_hoy(leer_pronostico(ahora.date()), mismo_dia, ahora.date())
    except Exception as e:
        d['pronostico']['dias'] = previo.get('pronostico', {}).get('dias', [])
        d['pronostico']['error'] = str(e)[:200]
    try:
        d['dmc'] = leer_dmc(ahora.date())
    except Exception as e:
        d['dmc'] = {'ok': False, 'error': str(e)[:150]}
    # lo ya medido no se pierde si la DMC no responde en esta corrida
    corte = (ahora.date() - dt.timedelta(days=4)).isoformat()
    med = {f: dict(v) for f, v in ((previo.get('dmc') or {}).get('medido') or {}).items() if f >= corte}
    for f, v in (d['dmc'].get('medido') or {}).items(): med.setdefault(f, {}).update(v)
    d['dmc']['medido'] = med
    tmp = destino + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, destino)
    print(d['generado'], 'senapred_ok=%s leidas=%d calor_local=%d dias=%d dmc_ok=%s' % (d['senapred']['ok'], d['senapred']['leidas'], len(d['senapred']['alertas']), len(d['pronostico']['dias']), d['dmc'].get('ok')), destino)


if __name__ == '__main__':
    main()
