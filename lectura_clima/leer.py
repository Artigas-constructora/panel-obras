#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lectura diaria de fuentes publicas de clima para Temuco: alertas de SENAPRED, modelo WRF-DMC y mediciones de la DMC. Escribe un JSON."""
import datetime as dt, time, html, json, os, re, shutil, subprocess, sys, tempfile, unicodedata, urllib.parse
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


RUMBOS = ['norte', 'noreste', 'este', 'sureste', 'sur', 'suroeste', 'oeste', 'noroeste']
FACTOR_RAFAGA = 1.6   # rafaga maxima / viento medio maximo medidos por la DMC en La Araucania Ad. (24 al 27-12-2026: 1,8 1,6 1,5 1,6)
METEOGRAMA = 'https://climatologia.meteochile.gob.cl/application/diarioe/graficoMeteogramaEstacion/380029'
# iconos del meteograma de la DMC (de dia y de noche)
CIELO = {'01': 0, '02': 0, '03': 1, '04': 1, '05': 1, '11': 1, '12': 1}   # 0 despejado, 1 parcial; el resto, nublado


def rumbo(g):
    return RUMBOS[int((float(g) + 22.5) // 45) % 8]


def leer_pronostico(hoy):
    """Modelo WRF-DMC (5 dias, hora por hora), estacion La Araucania Ad., Temuco. Portal climatologico de la DMC, de uso publico citando la fuente.
    El meteograma rotula el viento en m/s, pero son nudos: es la misma serie que el producto RE5062 de la DMC publica en kt (comprobado el 28-12-2026)."""
    r = subprocess.run(['/usr/bin/curl', '-sSL', '--fail', '-m', '40', METEOGRAMA], capture_output=True, check=True)
    return de_meteograma(r.stdout.decode('utf-8', 'ignore'), hoy)


def de_meteograma(p, hoy):
    def lista(n):
        return re.search(r'\b' + n + r'\s*:\s*\[(.*?)\]\s*[,}\n]', p, re.S).group(1)
    ts = re.findall(r"'(\d{4}-\d\d-\d\d) (\d\d):\d\d:\d\d'", lista('time'))
    temp = [float(x) for x in lista('temperature').split(',')]
    mm = [float(x) for x in lista('precipitation').split(',')]
    viento = [(float(a), float(b)) for a, b in re.findall(r'\[\s*([\d.]+)\s*,\s*(-?[\d.]+)\s*\]', re.search(r'\bwind\s*:\s*\[(.*?\])\s*\]', p, re.S).group(1))]
    ts = ts[:len(temp)]   # la lista de horas trae algunas de mas al final, sin valores
    ic = re.findall(r'iconosMeteograma/(\d\d)', p)[:len(ts)]
    seguidas = all((dt.datetime.strptime(b[0] + b[1], '%Y-%m-%d%H') - dt.datetime.strptime(a[0] + a[1], '%Y-%m-%d%H')).total_seconds() == 3600 for a, b in zip(ts, ts[1:]))
    if len(ts) < 24 or not seguidas or not len(ts) == len(temp) == len(mm) == len(viento) == len(ic): raise RuntimeError('meteograma DMC con formato inesperado')
    if max(temp) > 50 or max(v for v, _ in viento) > 70: raise RuntimeError('meteograma DMC con valores imposibles')
    dias = {}
    for (f, h), t, m, (v, g), i in zip(ts, temp, mm, viento, ic):
        dias.setdefault(f, []).append(dict(h=int(h), temp=t, mm=m, viento=v * 1.852, dir=(g + 180) % 360, ic=i))   # g: hacia donde sopla
    out = []
    for n in range(5):
        f = (hoy + dt.timedelta(days=n)).isoformat()
        hh = [x for x in dias.get(f, []) if 8 <= x['h'] <= 19]
        if not hh: continue
        out.append(dict(fecha=f, fuente='DMC', **resumen(hh), tarde=resumen([x for x in hh if x['h'] >= 14])))
    if not out: raise RuntimeError('meteograma DMC sin horas de jornada')
    return out


def resumen(hh):
    if not hh: return {'max': None, 'viento': None, 'rafaga': None, 'rafaga_hora': None, 'viento_dir': '', 'clima': None, 'lluvia': ''}
    v = max(hh, key=lambda x: x['viento'])
    llueve = [x for x in hh if x['mm'] >= .1]
    nub = sum(CIELO.get(x['ic'], 2) for x in hh) / len(hh)
    if len(llueve) >= 2 or sum(x['mm'] for x in llueve) >= 1: k = 'lluvia' if len(llueve) / len(hh) >= .6 and nub >= 1.4 else 'chubascos'
    else: k = 'sol' if nub < .4 else 'parcial' if nub < 1.5 else 'nublado'
    return {'max': max(x['temp'] for x in hh), 'viento': round(v['viento']), 'rafaga': round(v['viento'] * FACTOR_RAFAGA), 'rafaga_hora': v['h'], 'viento_dir': rumbo(v['dir']), 'clima': k,
            'lluvia': '%02d:00 y las %02d:00' % (llueve[0]['h'], llueve[-1]['h'] + 1) if llueve else ''}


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
        completo = s['ok'] and not s.get('falla') and None not in (dia['max'], dia['rafaga'], ayer['uv'], ayer['viento']) and dia.get('fuente') == 'DMC'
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
            if antes.get('fuente') != 'DMC': continue
            if antes.get('clima'): x['clima'], x['lluvia'] = antes['clima'], antes.get('lluvia', '')
            if (antes.get('rafaga') or 0) > (x.get('rafaga') or 0): x.update({k: antes.get(k) for k in ('viento', 'rafaga', 'rafaga_hora', 'viento_dir')})
            for k in ('max',):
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


def completar_semana(med, hoy, dias):
    """UV medido por la DMC en los 7 dias anteriores (cada dia cerrado se lee una vez) y rafaga prevista para hoy, para compararla manana con lo medido."""
    for n in range(2, 8):
        f = hoy - dt.timedelta(days=n)
        if (med.get(f.isoformat()) or {}).get('uv') is not None: continue
        try:
            m = leer_uv_medido(f)
            if m: med.setdefault(f.isoformat(), {}).update(uv=m[0], hora=m[1])
        except Exception:
            pass
    x = next((x for x in dias if x.get('fecha') == hoy.isoformat()), None)
    if x and x.get('fuente') == 'DMC' and x.get('rafaga') is not None: med.setdefault(hoy.isoformat(), {}).setdefault('raf_dmc', x['rafaga'])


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
         'pronostico': {'fuente': 'Dirección Meteorológica de Chile', 'dias': []}}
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
        d['pronostico']['dias'] = [x for x in previo.get('pronostico', {}).get('dias', []) if x.get('fuente') == 'DMC' and x['fecha'] >= ahora.date().isoformat()]
        d['pronostico']['error'] = str(e)[:200]
    try:
        d['dmc'] = leer_dmc(ahora.date())
    except Exception as e:
        d['dmc'] = {'ok': False, 'error': str(e)[:150]}
    # lo ya medido no se pierde si la DMC no responde en esta corrida
    corte = (ahora.date() - dt.timedelta(days=8)).isoformat()
    med = {f: dict(v) for f, v in ((previo.get('dmc') or {}).get('medido') or {}).items() if f >= corte}
    for f, v in (d['dmc'].get('medido') or {}).items(): med.setdefault(f, {}).update(v)
    completar_semana(med, ahora.date(), d['pronostico']['dias'])
    d['dmc']['medido'] = med
    tmp = destino + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, destino)
    print(d['generado'], 'senapred_ok=%s leidas=%d calor_local=%d dias=%d dmc_ok=%s' % (d['senapred']['ok'], d['senapred']['leidas'], len(d['senapred']['alertas']), len(d['pronostico']['dias']), d['dmc'].get('ok')), destino)


if __name__ == '__main__':
    main()
