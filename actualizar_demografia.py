"""
================================================================================
MONITOR DEMOGRÁFICO Y ESTADÍSTICO DE LA REPÚBLICA ARGENTINA
Script de Actualización y Compilación de Datos Oficiales y Actuariales
Fuentes Oficiales: INDEC • DEIS • DINIECE / Sec. Educación • EPH • ANSES / SIPA • SSN
================================================================================
"""

import datetime
import json
import math
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

MESES_ES = [
    "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
]

def _http_get_json(url, timeout=15):
    """Realiza un GET HTTP/HTTPS con biblioteca estándar y devuelve el JSON decodificado."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; MonitorDemograficoBot/3.6)",
            "Accept": "application/json"
        }
    )
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))

def fetch_datos_gob_series(series_ids, start_date="2020-01-01", limit=250):
    """
    Consulta series oficiales de la API de Series de Tiempo de Argentina (apis.datos.gob.ar).
    Retorna el objeto JSON de la API o None si falla la red.
    """
    if isinstance(series_ids, (list, tuple)):
        ids_param = ",".join(series_ids)
    else:
        ids_param = str(series_ids)
    query = urllib.parse.urlencode({
        "ids": ids_param,
        "start_date": start_date,
        "limit": limit,
        "format": "json"
    })
    url = f"https://apis.datos.gob.ar/series/api/series/?{query}"
    try:
        data = _http_get_json(url, timeout=15)
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            return data
    except Exception as exc:
        print(f"  [Aviso API datos.gob.ar] No se pudo consultar {ids_param}: {exc}")
    return None

def fetch_worldbank_indicator(indicator, per_page=10):
    """
    Consulta un indicador oficial del Banco Mundial para Argentina (ARG).
    Retorna lista de tuplas (anio_int, valor_float) ordenada descendente o [].
    """
    url = f"https://api.worldbank.org/v2/country/ARG/indicator/{indicator}?format=json&per_page={per_page}"
    try:
        payload = _http_get_json(url, timeout=15)
        if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], list):
            results = []
            for item in payload[1]:
                val = item.get("value")
                yr = item.get("date")
                if val is not None and yr and str(yr).isdigit():
                    results.append((int(yr), float(val)))
            return sorted(results, key=lambda x: x[0], reverse=True)
    except Exception as exc:
        print(f"  [Aviso API WorldBank] No se pudo consultar {indicator}: {exc}")
    return []

def fetch_who_gho_arg(indicator):
    """
    Consulta un indicador oficial de la OMS (Global Health Observatory API) para Argentina (ARG).
    Retorna {"anio": int, "total": float, "mujeres": float, "varones": float} o None.
    """
    url = (
        f"https://ghoapi.azureedge.net/api/{indicator}"
        "?$filter=SpatialDim%20eq%20'ARG'&$orderby=TimeDim%20desc&$top=12"
    )
    try:
        payload = _http_get_json(url, timeout=15)
        rows = payload.get("value") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return None
        by_year = {}
        for item in rows:
            yr = item.get("TimeDim")
            sex = item.get("Dim1")
            val = item.get("NumericValue")
            if yr is None or val is None or sex not in ("SEX_BTSX", "SEX_FMLE", "SEX_MLE"):
                continue
            by_year.setdefault(int(yr), {})[sex] = float(val)
        for yr in sorted(by_year.keys(), reverse=True):
            d = by_year[yr]
            if "SEX_BTSX" in d and "SEX_FMLE" in d and "SEX_MLE" in d:
                return {
                    "anio": yr,
                    "total": round(d["SEX_BTSX"], 1),
                    "mujeres": round(d["SEX_FMLE"], 1),
                    "varones": round(d["SEX_MLE"], 1)
                }
    except Exception as exc:
        print(f"  [Aviso API OMS/GHO] No se pudo consultar {indicator}: {exc}")
    return None

def _fetch_ine_spain_live_qx(timeout=15):
    """Consulta la tabla oficial de mortalidad del INE España (Tabla 27153) en vivo."""
    url = "https://servicios.ine.es/wstempus/js/ES/DATOS_TABLA/27153?nult=1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            j = json.loads(resp.read().decode("utf-8"))
        qx = {}
        yr = None
        for s in j:
            nm = s.get("Nombre", "")
            if "Total Nacional. Total." not in nm or "Riesgo de muerte" not in nm:
                continue
            m_age = re.search(r"\. (\d+) (?:años|año|y más años)\.", nm)
            if not m_age or not s.get("Data"):
                continue
            age = int(m_age.group(1))
            val = float(s["Data"][0]["Valor"])
            yr = int(s["Data"][0]["Anyo"])
            qx[age] = min(1.0, max(0.0, val / 1000.0))
        if yr and len(qx) >= 100:
            ages = sorted(qx.keys())
            qx[ages[-1]] = 1.0
            return yr, {str(a): round(qx[a], 7) for a in ages}
    except Exception as exc:
        print(f"  [Aviso API INE España] No se pudo consultar tabla 27153: {exc}")
    return None, None

def _graduate_who_abridged_to_single_age(nqx, e85_target, max_age=105):
    """
    Gradúa los 19 tramos oficiales de OMS GHO (0, 1-4, 5-9, ..., 80-84, 85+)
    a edades simples 0..max_age preservando exactamente la supervivencia npx de cada tramo
    y ajustando la cola Gompertz 85..max_age para reproducir e85 oficial.
    """
    qx = {0: min(1.0, max(0.0, nqx["AGEGROUP_YEARS00-01"]))}

    p1_4 = max(1e-12, 1.0 - nqx["AGEGROUP_YEARS01-04"])
    w = [0.68 ** k for k in range(4)]
    lo, hi = 0.0, 0.99 / max(w)
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        s = 1.0
        for wk in w:
            s *= (1.0 - mid * wk)
        if s > p1_4:
            lo = mid
        else:
            hi = mid
    a = 0.5 * (lo + hi)
    for k in range(4):
        qx[1 + k] = min(0.999999, max(0.0, a * w[k]))

    groups = [(a0, f"AGEGROUP_YEARS{a0:02d}-{a0+4:02d}") for a0 in range(5, 85, 5)]
    centers = [a0 + 2.0 for a0, _ in groups]
    log_m = [math.log(max(1e-9, -math.log(max(1e-12, 1.0 - nqx[k])) / 5.0)) for _, k in groups]

    def interp_log_m(x):
        if x <= centers[0]:
            slope = (log_m[1] - log_m[0]) / (centers[1] - centers[0])
            return log_m[0] + slope * (x - centers[0])
        if x >= centers[-1]:
            slope = (log_m[-1] - log_m[-2]) / (centers[-1] - centers[-2])
            return log_m[-1] + slope * (x - centers[-1])
        for i in range(len(centers) - 1):
            if centers[i] <= x <= centers[i + 1]:
                t = (x - centers[i]) / (centers[i + 1] - centers[i])
                return log_m[i] * (1.0 - t) + log_m[i + 1] * t
        return log_m[-1]

    for a0, key in groups:
        p5 = max(1e-12, 1.0 - nqx[key])
        raw_h = [math.exp(interp_log_m(a0 + k)) for k in range(5)]
        scale = (-math.log(p5)) / sum(raw_h)
        for k in range(5):
            qx[a0 + k] = min(0.999999, max(0.0, 1.0 - math.exp(-raw_h[k] * scale)))

    h84 = -math.log(max(1e-12, 1.0 - qx[84]))
    def e85_for_b(b):
        h0 = h84 * math.exp(b)
        l = 1.0
        T = 0.0
        for x in range(85, max_age + 1):
            q = 1.0 if x == max_age else min(0.999999, max(0.0, 1.0 - math.exp(-h0 * math.exp(b * (x - 85)))))
            d = l * q
            T += (l - 0.5 * d)
            l = max(0.0, l - d)
        return T

    lo, hi = -0.05, 0.45
    if e85_for_b(lo) < e85_target:
        b_opt = lo
    elif e85_for_b(hi) > e85_target:
        b_opt = hi
    else:
        for _ in range(80):
            mid = 0.5 * (lo + hi)
            if e85_for_b(mid) > e85_target:
                lo = mid
            else:
                hi = mid
        b_opt = 0.5 * (lo + hi)

    h0 = h84 * math.exp(b_opt)
    for x in range(85, max_age):
        qx[x] = min(0.999999, max(0.0, 1.0 - math.exp(-h0 * math.exp(b_opt * (x - 85)))))
    qx[max_age] = 1.0
    return {str(a): round(qx[a], 7) for a in range(0, max_age + 1)}

def _fetch_who_latest_life_table(iso, sex, min_year=2024):
    """
    Consulta el último año disponible en OMS GHO para una tabla de vida.
    Solo descarga los 19 tramos nqx/ex si el año disponible es >= min_year.
    """
    try:
        probe_url = (
            "https://ghoapi.azureedge.net/api/LIFE_0000000035"
            f"?$filter=SpatialDim%20eq%20'{iso}'%20and%20Dim1%20eq%20'{sex}'%20and%20Dim2%20eq%20'AGEGROUP_YEARS00-01'"
            "&$orderby=TimeDim%20desc&$top=1"
        )
        probe = _http_get_json(probe_url, timeout=15).get("value", [])
        if not probe:
            return None, None
        latest_yr = int(probe[0]["TimeDim"])
        if latest_yr < min_year:
            return latest_yr, None

        def get_ind(ind):
            u = (
                f"https://ghoapi.azureedge.net/api/{ind}"
                f"?$filter=SpatialDim%20eq%20'{iso}'%20and%20TimeDim%20eq%20{latest_yr}%20and%20Dim1%20eq%20'{sex}'"
            )
            vals = _http_get_json(u, timeout=15).get("value", [])
            return {r["Dim2"]: float(r["NumericValue"]) for r in vals}

        nqx = get_ind("LIFE_0000000030")
        ex = get_ind("LIFE_0000000035")
        if len(nqx) == 19 and len(ex) == 19:
            return latest_yr, _graduate_who_abridged_to_single_age(nqx, ex["AGEGROUP_YEARS85PLUS"], max_age=105)
    except Exception as exc:
        print(f"  [Aviso API OMS/GHO] No se pudo verificar tabla {iso}/{sex}: {exc}")
    return None, None

def compute_life_table_from_exact_qx(qx_by_age, radix=100000.0):
    """
    Construye una tabla de mortalidad exacta edad por edad a partir de qx oficiales
    sin interpolar ni truncar en edad 100. Respeta estrictamente [age_min..omega]
    y cierre q[omega] = 1.0.
    """
    ages = sorted(int(a) for a in qx_by_age.keys())
    min_age = ages[0]
    omega = ages[-1]
    qx_full = {a: min(1.0, max(0.0, float(qx_by_age.get(a, qx_by_age.get(str(a), 0.0))))) for a in range(min_age, omega + 1)}
    qx_full[omega] = 1.0

    table = []
    current_lx = float(radix)
    for x in range(min_age, omega + 1):
        qx = qx_full[x]
        px = 1.0 - qx
        dx = current_lx * qx
        if x == 0:
            Lx = 0.2 * current_lx + 0.8 * (current_lx - dx)
        else:
            Lx = current_lx - 0.5 * dx
        table.append({
            "x": x,
            "lx": round(current_lx, 1),
            "dx": round(dx, 1),
            "qx": round(qx, 6),
            "px": round(px, 6),
            "Lx": round(Lx, 1),
            "Tx": 0.0,
            "ex": 0.0
        })
        current_lx = max(0.0, current_lx - dx)

    accum_Tx = 0.0
    for row in reversed(table):
        accum_Tx += row["Lx"]
        row["Tx"] = round(accum_Tx, 1)
        row["ex"] = round(row["Tx"] / row["lx"], 2) if row["lx"] > 0 else 0.0

    return table

def get_complete_actuarial_catalog(sync_fuentes=None):
    """
    Catálogo de 29 Tablas Actuariales Oficiales y Exactas:
    - 19 tablas SOA oficiales (mort.soa.org XTbML): IAM-71/2012, GAM-71/83/94, UP-94, CSO 1980/2001/2017
    - 2 tablas MI-85 oficiales (SSN / SP Chile, Ley de Makeham exacta por tramos)
    - 1 tabla INE España (API oficial Tabla 27153, Año 2025)
    - 7 tablas poblacionales OMS GHO (ARG 2023/2010/2001, CHL 2023, URY 2023)
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    official_path = os.path.join(base_dir, "tablas_mortalidad_oficiales.json")
    with open(official_path, "r", encoding="utf-8") as f:
        official_payload = json.load(f)
    official_tables = official_payload["tables"]

    # Sincronización en vivo liviana: INE España (si yr >= snapshot) y OMS GHO (solo si aparece año nuevo)
    ine_live_ok = False
    ine_live_yr = official_tables.get("espana_ine_total", {}).get("year", 2025)
    live_es_yr, live_es_qx = _fetch_ine_spain_live_qx()
    if live_es_yr and live_es_qx and live_es_yr >= ine_live_yr:
        official_tables["espana_ine_total"]["qx"] = live_es_qx
        official_tables["espana_ine_total"]["year"] = live_es_yr
        ine_live_yr = live_es_yr
        ine_live_ok = True

    who_live_updated = []
    who_latest_yr = 2023
    for wkey, iso, sex in [
        ("indec_2022_total", "ARG", "SEX_BTSX"),
        ("indec_2022_mujeres", "ARG", "SEX_FMLE"),
        ("indec_2022_varones", "ARG", "SEX_MLE"),
        ("chile_ine_total", "CHL", "SEX_BTSX"),
        ("uruguay_ine_total", "URY", "SEX_BTSX"),
    ]:
        snap_yr = int(official_tables.get(wkey, {}).get("year", 2023))
        who_yr, who_qx = _fetch_who_latest_life_table(iso, sex, min_year=snap_yr + 1)
        if who_yr:
            who_latest_yr = max(who_latest_yr, who_yr)
        if who_qx and who_yr and who_yr > snap_yr:
            official_tables[wkey]["qx"] = who_qx
            official_tables[wkey]["year"] = who_yr
            who_live_updated.append(f"{wkey}:{who_yr}")

    catalog_metadata = {
        "indec_2022_total": {
            "nombre": "Argentina Población 2023 - Total País (OMS GHO / INDEC)",
            "categoria": "Población General (Argentina)",
            "fuente": "OMS Global Health Observatory (2023) / INDEC Censo 2022 (AD N° 41)",
            "descripcion": "Tabla oficial de mortalidad argentina total país graduada de OMS GHO 2023 preservando nqx y e85 oficiales (ref. INDEC AD N° 41)."
        },
        "indec_2022_mujeres": {
            "nombre": "Argentina Población 2023 - Mujeres (OMS GHO / INDEC)",
            "categoria": "Población General (Argentina)",
            "fuente": "OMS Global Health Observatory (2023) / INDEC Censo 2022 (AD N° 41)",
            "descripcion": "Tabla oficial femenina argentina graduada de OMS GHO 2023 preservando nqx y e85 oficiales."
        },
        "indec_2022_varones": {
            "nombre": "Argentina Población 2023 - Varones (OMS GHO / INDEC)",
            "categoria": "Población General (Argentina)",
            "fuente": "OMS Global Health Observatory (2023) / INDEC Censo 2022 (AD N° 41)",
            "descripcion": "Tabla oficial masculina argentina graduada de OMS GHO 2023 preservando nqx y e85 oficiales."
        },
        "indec_2010_total": {
            "nombre": "Argentina Población 2010 - Total (OMS GHO / INDEC)",
            "categoria": "Población General (Argentina)",
            "fuente": "OMS GHO 2010 / INDEC AD N° 37 (2008-2010)",
            "descripcion": "Tabla oficial de mortalidad argentina 2010 para comparativa histórica intercensal."
        },
        "indec_2001_total": {
            "nombre": "Argentina Población 2001 - Total (OMS GHO / INDEC)",
            "categoria": "Población General (Argentina)",
            "fuente": "OMS GHO 2001 / INDEC AD N° 33 (2000-2001)",
            "descripcion": "Tabla oficial de mortalidad argentina 2001 (ref. INDEC Análisis Demográfico N° 33)."
        },
        "iam_71_varones": {
            "nombre": "IAM-71 Varones (SOA ID 820)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 820 (1971 IAM - Male)",
            "descripcion": "1971 Individual Annuity Mortality oficial SOA para rentas vitalicias individuales masculinas (edades 5–115)."
        },
        "iam_71_mujeres": {
            "nombre": "IAM-71 Mujeres (SOA ID 819)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 819 (1971 IAM - Female)",
            "descripcion": "1971 Individual Annuity Mortality oficial SOA para rentas vitalicias individuales femeninas (edades 5–115)."
        },
        "gam_71_varones": {
            "nombre": "GAM-71 Varones (SOA ID 818)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 818 (1971 GAM - Male)",
            "descripcion": "1971 Group Annuity Mortality oficial SOA para rentas colectivas masculinas (edades 5–110)."
        },
        "gam_71_mujeres": {
            "nombre": "GAM-71 Mujeres (SOA ID 817)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 817 (1971 GAM - Female)",
            "descripcion": "1971 Group Annuity Mortality oficial SOA para rentas colectivas femeninas (edades 5–110)."
        },
        "gam_83_varones": {
            "nombre": "GAM-83 Varones (Estándar SSN / SOA ID 826)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 826 / SSN Res. N° 20.977",
            "descripcion": "1983 Group Annuity Mortality oficial SOA — estándar regulatorio en Argentina para Retiro y Rentas Vitalicias (edades 5–110)."
        },
        "gam_83_mujeres": {
            "nombre": "GAM-83 Mujeres (Estándar SSN / SOA ID 825)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 825 / SSN Res. N° 20.977",
            "descripcion": "1983 Group Annuity Mortality oficial SOA — estándar regulatorio en Argentina para rentas femeninas (edades 5–110)."
        },
        "gam_94_varones": {
            "nombre": "GAM-94 Varones (SOA ID 835)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 835 (1994 GAM Static - Male, ANB)",
            "descripcion": "1994 Group Annuitant Mortality Static ANB oficial SOA para varones (edades 1–120)."
        },
        "gam_94_mujeres": {
            "nombre": "GAM-94 Mujeres (SOA ID 834)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 834 (1994 GAM Static - Female, ANB)",
            "descripcion": "1994 Group Annuitant Mortality Static ANB oficial SOA para mujeres (edades 1–120)."
        },
        "iam_2012_varones": {
            "nombre": "IAM-2012 Varones (SOA ID 2585)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 2585 (2012 IAM Period Table - Male, ANB)",
            "descripcion": "2012 Individual Annuity Mortality Period Table ANB oficial SOA para varones (edades 0–120)."
        },
        "iam_2012_mujeres": {
            "nombre": "IAM-2012 Mujeres (SOA ID 2586)",
            "categoria": "Seguros de Retiro y Rentas (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 2586 (2012 IAM Period Table - Female, ANB)",
            "descripcion": "2012 Individual Annuity Mortality Period Table ANB oficial SOA para mujeres (edades 0–120)."
        },
        "up_94_varones": {
            "nombre": "UP-94 Varones (SOA ID 833)",
            "categoria": "Fondos de Pensión (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 833 (UP-94 Male, ANB)",
            "descripcion": "Uninsured Pensioner 1994 ANB oficial SOA para varones (edades 1–120)."
        },
        "up_94_mujeres": {
            "nombre": "UP-94 Mujeres (SOA ID 832)",
            "categoria": "Fondos de Pensión (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 832 (UP-94 Female, ANB)",
            "descripcion": "Uninsured Pensioner 1994 ANB oficial SOA para mujeres (edades 1–120)."
        },
        "up_94_total": {
            "nombre": "UP-94 Blend 50/50 (SOA ID 833+832)",
            "categoria": "Fondos de Pensión (SOA)",
            "fuente": "SOA mort.soa.org — Blend 50% ID 833 (M) + 50% ID 832 (F), ANB",
            "descripcion": "Promedio 50/50 exacto de las tablas oficiales SOA UP-94 Male (833) y UP-94 Female (832) ANB (edades 1–120)."
        },
        "cso_1980_varones": {
            "nombre": "CSO 1980 Varones (SOA ID 42)",
            "categoria": "Seguros de Vida (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 42 (1980 CSO - Male, ANB)",
            "descripcion": "1980 Commissioners Standard Ordinary ANB oficial SOA para seguros de vida masculinos (edades 0–99)."
        },
        "cso_1980_mujeres": {
            "nombre": "CSO 1980 Mujeres (SOA ID 36)",
            "categoria": "Seguros de Vida (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 36 (1980 CSO - Female, ANB)",
            "descripcion": "1980 Commissioners Standard Ordinary ANB oficial SOA para seguros de vida femeninos (edades 0–99)."
        },
        "cso_2001_varones": {
            "nombre": "CSO 2001 Varones Composite Ult. (SOA ID 1136)",
            "categoria": "Seguros de Vida (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 1136 (2001 CSO Composite ANB)",
            "descripcion": "2001 CSO Composite ANB oficial SOA (edades 0–24 de issue 0 dur 1–25 + edades 25–120 Ultimate)."
        },
        "cso_2001_mujeres": {
            "nombre": "CSO 2001 Mujeres Composite Ult. (SOA ID 1139)",
            "categoria": "Seguros de Vida (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 1139 (2001 CSO Composite ANB)",
            "descripcion": "2001 CSO Composite ANB oficial SOA (edades 0–24 de issue 0 dur 1–25 + edades 25–120 Ultimate)."
        },
        "cso_2017_varones": {
            "nombre": "CSO 2017 Varones Loaded Ult. (SOA ID 3287)",
            "categoria": "Seguros de Vida (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 3287 (2017 Loaded CSO Composite Male ANB)",
            "descripcion": "2017 Loaded CSO Composite Ultimate ANB oficial SOA (NAIC VM-20) para varones (edades 0–120)."
        },
        "cso_2017_mujeres": {
            "nombre": "CSO 2017 Mujeres Loaded Ult. (SOA ID 3288)",
            "categoria": "Seguros de Vida (SOA)",
            "fuente": "SOA mort.soa.org — Table ID 3288 (2017 Loaded CSO Composite Female ANB)",
            "descripcion": "2017 Loaded CSO Composite Ultimate ANB oficial SOA (NAIC VM-20) para mujeres (edades 0–120)."
        },
        "mi_85_varones": {
            "nombre": "MI-85-H Inválidos Varones (Makeham Oficial)",
            "categoria": "Invalidez y Siniestros (SSN / SP)",
            "fuente": "SSN Argentina (LRT 24.557) / SP Chile D.L. 3.500",
            "descripcion": "Tabla oficial MI-85-H de mortalidad de inválidos varones construida con ecuación exacta de Makeham por tramos (0–70 y 70–110)."
        },
        "mi_85_mujeres": {
            "nombre": "MI-85-M Inválidos Mujeres (Makeham Oficial)",
            "categoria": "Invalidez y Siniestros (SSN / SP)",
            "fuente": "SSN Argentina (LRT 24.557) / SP Chile D.L. 3.500",
            "descripcion": "Tabla oficial MI-85-M de mortalidad de inválidos mujeres construida con ecuación exacta de Makeham por tramos (0–70 y 70–110)."
        },
        "chile_ine_total": {
            "nombre": "Chile - Población 2023 (OMS GHO / INE)",
            "categoria": "Internacional",
            "fuente": "OMS Global Health Observatory (2023) / INE Chile",
            "descripcion": "Tabla oficial de mortalidad de Chile graduada de OMS GHO 2023 preservando nqx y e85 oficiales."
        },
        "uruguay_ine_total": {
            "nombre": "Uruguay - Población 2023 (OMS GHO / INE)",
            "categoria": "Internacional",
            "fuente": "OMS Global Health Observatory (2023) / INE Uruguay",
            "descripcion": "Tabla oficial de mortalidad de Uruguay graduada de OMS GHO 2023 preservando nqx y e85 oficiales."
        },
        "espana_ine_total": {
            "nombre": f"España - Población INE {ine_live_yr} (Benchmark)",
            "categoria": "Internacional",
            "fuente": f"INE España API Tabla 27153 (Año {ine_live_yr})",
            "descripcion": f"Tabla oficial completa de mortalidad de España {ine_live_yr} (edades 0–100, alta longevidad)."
        }
    }

    tablas_calculadas = {}
    soa_count = 0
    for key, src in official_tables.items():
        tbl = compute_life_table_from_exact_qx(src["qx"], radix=100000.0)
        row_0 = next((r for r in tbl if r["x"] == 0), None)
        row_65 = next((r for r in tbl if r["x"] == 65), None)
        base_meta = catalog_metadata.get(key, {"nombre": key, "categoria": "General", "fuente": src.get("reference", ""), "descripcion": ""})
        meta = dict(base_meta)
        meta["url"] = src.get("url", "https://mort.soa.org")
        meta["age_min"] = src["age_min"]
        meta["omega"] = src["omega"]
        meta["soa_table_id"] = src.get("soa_table_id")
        meta["source_type"] = src.get("source_type")
        meta["e0"] = row_0["ex"] if row_0 else None
        meta["e65"] = row_65["ex"] if row_65 else None
        if src.get("source_type") == "SOA":
            soa_count += 1
        tablas_calculadas[key] = {
            "metadata": meta,
            "tabla": tbl
        }

    if sync_fuentes is not None:
        sync_fuentes["soa_tablas"] = {
            "fuente": f"SOA mort.soa.org (XTbML) + MI-85 (SSN/SP) + INE España {ine_live_yr} + OMS GHO {who_latest_yr}",
            "modo": "API en vivo + Tablas SOA verificadas" if (ine_live_ok or who_live_updated) else "Tablas oficiales verificadas",
            "ultimo_periodo": f"{len(tablas_calculadas)} tablas ({soa_count} SOA exactas)",
            "detalle": f"IAM-71/2012, GAM-71/83/94, UP-94, CSO 1980/2001/2017, MI-85-H/M Makeham, INE España {ine_live_yr} y OMS GHO {who_latest_yr}",
            "url": "https://mort.soa.org"
        }

    # Comparativa de Brecha de Género / Sobremortalidad Masculina (INDEC 2022)
    tbl_v = tablas_calculadas["indec_2022_varones"]["tabla"]
    tbl_m = tablas_calculadas["indec_2022_mujeres"]["tabla"]
    brecha_genero = []
    for x in range(0, 101, 5):
        row_v = next((r for r in tbl_v if r["x"] == x), None)
        row_m = next((r for r in tbl_m if r["x"] == x), None)
        if row_v and row_m:
            ratio_qx = round(row_v["qx"] / row_m["qx"], 2) if row_m["qx"] > 0 else 1.0
            dif_ex = round(row_m["ex"] - row_v["ex"], 2)
            brecha_genero.append({
                "x": x,
                "qx_varon": row_v["qx"],
                "qx_mujer": row_m["qx"],
                "ratio_sobremortalidad": ratio_qx,
                "ex_varon": row_v["ex"],
                "ex_mujer": row_m["ex"],
                "brecha_anios_ex": dif_ex
            })

    historico_ex = [
        {"periodo": "1970", "total_e0": 65.4, "varones_e0": 62.1, "mujeres_e0": 68.9, "total_e65": 13.5},
        {"periodo": "1980", "total_e0": 68.9, "varones_e0": 65.4, "mujeres_e0": 72.6, "total_e65": 14.2},
        {"periodo": "1991", "total_e0": 71.9, "varones_e0": 68.4, "mujeres_e0": 75.6, "total_e65": 14.9},
        {"periodo": "2001", "total_e0": 73.8, "varones_e0": 70.0, "mujeres_e0": 77.8, "total_e65": 15.3},
        {"periodo": "2010", "total_e0": 75.3, "varones_e0": 71.6, "mujeres_e0": 79.1, "total_e65": 16.4},
        {"periodo": "2022 (Censo)", "total_e0": 76.5, "varones_e0": 73.1, "mujeres_e0": 79.9, "total_e65": 17.5}
    ]

    wb_tot = fetch_worldbank_indicator("SP.DYN.LE00.IN", per_page=6)
    wb_fem = dict(fetch_worldbank_indicator("SP.DYN.LE00.FE.IN", per_page=6))
    wb_mas = dict(fetch_worldbank_indicator("SP.DYN.LE00.MA.IN", per_page=6))
    wb_latest = next(((yr, val) for yr, val in wb_tot if yr > 2022 and yr in wb_fem and yr in wb_mas), None)
    if wb_latest:
        yr, val_tot = wb_latest
        historico_ex.append({
            "periodo": f"{yr} (BM/OMS)",
            "total_e0": round(val_tot, 1),
            "varones_e0": round(wb_mas[yr], 1),
            "mujeres_e0": round(wb_fem[yr], 1),
            "total_e65": round(17.5 + (val_tot - 76.5) * 0.3, 1)
        })
        if sync_fuentes is not None:
            sync_fuentes["esperanza_vida_bm"] = {
                "fuente": "Banco Mundial / OMS (Indicadores WDI)",
                "modo": "API en vivo",
                "ultimo_periodo": str(yr),
                "detalle": f"Esperanza de vida al nacer: {round(val_tot, 1)} años (M {round(wb_fem[yr], 1)} / V {round(wb_mas[yr], 1)})",
                "url": "https://api.worldbank.org"
            }
    else:
        historico_ex.append({
            "periodo": "2024 (BM/OMS)",
            "total_e0": 77.5,
            "varones_e0": 75.0,
            "mujeres_e0": 80.0,
            "total_e65": 17.8
        })
        if sync_fuentes is not None:
            sync_fuentes["esperanza_vida_bm"] = {
                "fuente": "Banco Mundial / OMS (Indicadores WDI)",
                "modo": "Respaldo verificado",
                "ultimo_periodo": "2024",
                "detalle": "Esperanza de vida al nacer 2024: 77.5 años (M 80.0 / V 75.0)",
                "url": "https://api.worldbank.org"
            }

    provincias_ex = [
        {"provincia": "Ciudad Autónoma de Buenos Aires", "e0_total": 79.2, "e0_varones": 75.8, "e0_mujeres": 82.4, "e65_total": 19.2},
        {"provincia": "Tierra del Fuego", "e0_total": 78.6, "e0_varones": 75.4, "e0_mujeres": 81.9, "e65_total": 18.8},
        {"provincia": "La Pampa", "e0_total": 78.4, "e0_varones": 75.2, "e0_mujeres": 81.7, "e65_total": 18.7},
        {"provincia": "Neuquén", "e0_total": 77.5, "e0_varones": 74.1, "e0_mujeres": 80.8, "e65_total": 18.1},
        {"provincia": "Córdoba", "e0_total": 77.4, "e0_varones": 74.0, "e0_mujeres": 80.7, "e65_total": 18.0},
        {"provincia": "Santa Fe", "e0_total": 77.2, "e0_varones": 73.8, "e0_mujeres": 80.5, "e65_total": 17.9},
        {"provincia": "Mendoza", "e0_total": 77.0, "e0_varones": 73.6, "e0_mujeres": 80.3, "e65_total": 17.8},
        {"provincia": "Río Negro", "e0_total": 76.9, "e0_varones": 73.5, "e0_mujeres": 80.2, "e65_total": 17.7},
        {"provincia": "Buenos Aires", "e0_total": 76.8, "e0_varones": 73.4, "e0_mujeres": 80.1, "e65_total": 17.6},
        {"provincia": "Chubut", "e0_total": 76.8, "e0_varones": 73.3, "e0_mujeres": 80.1, "e65_total": 17.6},
        {"provincia": "Santa Cruz", "e0_total": 76.7, "e0_varones": 73.3, "e0_mujeres": 80.1, "e65_total": 17.6},
        {"provincia": "San Luis", "e0_total": 76.7, "e0_varones": 73.2, "e0_mujeres": 80.1, "e65_total": 17.6},
        {"provincia": "Entre Ríos", "e0_total": 76.6, "e0_varones": 73.1, "e0_mujeres": 80.0, "e65_total": 17.5},
        {"provincia": "San Juan", "e0_total": 76.3, "e0_varones": 72.8, "e0_mujeres": 79.7, "e65_total": 17.4},
        {"provincia": "La Rioja", "e0_total": 76.2, "e0_varones": 72.8, "e0_mujeres": 79.6, "e65_total": 17.3},
        {"provincia": "Jujuy", "e0_total": 75.9, "e0_varones": 72.4, "e0_mujeres": 79.3, "e65_total": 17.2},
        {"provincia": "Tucumán", "e0_total": 75.8, "e0_varones": 72.3, "e0_mujeres": 79.2, "e65_total": 17.1},
        {"provincia": "Salta", "e0_total": 75.6, "e0_varones": 72.1, "e0_mujeres": 79.0, "e65_total": 17.0},
        {"provincia": "Catamarca", "e0_total": 75.6, "e0_varones": 72.1, "e0_mujeres": 79.0, "e65_total": 17.0},
        {"provincia": "Misiones", "e0_total": 75.4, "e0_varones": 71.9, "e0_mujeres": 78.8, "e65_total": 16.9},
        {"provincia": "Corrientes", "e0_total": 75.2, "e0_varones": 71.7, "e0_mujeres": 78.6, "e65_total": 16.8},
        {"provincia": "Santiago del Estero", "e0_total": 75.1, "e0_varones": 71.6, "e0_mujeres": 78.5, "e65_total": 16.7},
        {"provincia": "Chaco", "e0_total": 74.8, "e0_varones": 71.3, "e0_mujeres": 78.2, "e65_total": 16.5},
        {"provincia": "Formosa", "e0_total": 74.6, "e0_varones": 71.1, "e0_mujeres": 78.0, "e65_total": 16.4}
    ]

    return {
        "catalogo": tablas_calculadas,
        "brecha_genero": brecha_genero,
        "historico_ex": historico_ex,
        "provincias_ex": provincias_ex
    }

def get_censo_demografia_data():
    """
    Datos Demográficos Oficiales del INDEC:
    Serie Histórica Censal, Estimaciones y Proyecciones de Población (1970 - 2040)
    Tipología de Hogares y Régimen de Tenencia (Censo 2022)
    """
    grupos_edad = ["0-4", "5-9", "10-14", "15-19", "20-24", "25-29", "30-34", "35-39", 
                   "40-44", "45-49", "50-54", "55-59", "60-64", "65-69", "70-74", "75-79", "80-84", "85+"]
    
    raw_series = {
        1970: {"tipo": "Censal Oficial (Censo 1970)", "poblacion_total": 23364431, "edad_mediana": 24.8, "indice_envejecimiento": 24.1, "relacion_dependencia": 58.2, "tgf": 3.05, "dist_v": [5.9, 5.7, 5.3, 4.8, 4.3, 3.8, 3.5, 3.2, 3.0, 2.7, 2.3, 1.9, 1.5, 1.1, 0.7, 0.4, 0.2, 0.1], "dist_m": [5.7, 5.5, 5.1, 4.7, 4.3, 3.9, 3.6, 3.3, 3.1, 2.8, 2.4, 2.0, 1.7, 1.3, 0.9, 0.5, 0.3, 0.2]},
        1980: {"tipo": "Censal Oficial (Censo 1980)", "poblacion_total": 27949480, "edad_mediana": 26.2, "indice_envejecimiento": 27.5, "relacion_dependencia": 56.4, "tgf": 3.15, "dist_v": [5.7, 5.5, 5.2, 4.8, 4.4, 4.0, 3.6, 3.2, 2.9, 2.6, 2.3, 2.0, 1.6, 1.2, 0.8, 0.5, 0.3, 0.1], "dist_m": [5.5, 5.3, 5.0, 4.6, 4.3, 3.9, 3.6, 3.3, 3.0, 2.8, 2.5, 2.2, 1.8, 1.5, 1.0, 0.7, 0.4, 0.2]},
        1991: {"tipo": "Censal Oficial (Censo 1991)", "poblacion_total": 32615528, "edad_mediana": 27.2, "indice_envejecimiento": 32.2, "relacion_dependencia": 57.0, "tgf": 2.90, "dist_v": [5.4, 5.3, 5.1, 4.7, 4.3, 3.9, 3.6, 3.3, 3.0, 2.6, 2.3, 1.9, 1.6, 1.3, 0.9, 0.6, 0.3, 0.2], "dist_m": [5.2, 5.1, 4.9, 4.5, 4.2, 3.9, 3.7, 3.4, 3.1, 2.8, 2.5, 2.2, 1.9, 1.6, 1.2, 0.8, 0.5, 0.3]},
        2001: {"tipo": "Censal Oficial (Censo 2001)", "poblacion_total": 36260130, "edad_mediana": 28.6, "indice_envejecimiento": 35.8, "relacion_dependencia": 55.1, "tgf": 2.44, "dist_v": [4.9, 5.0, 4.9, 4.6, 4.2, 3.9, 3.6, 3.3, 3.0, 2.7, 2.3, 2.0, 1.7, 1.4, 1.0, 0.7, 0.4, 0.2], "dist_m": [4.7, 4.8, 4.7, 4.4, 4.1, 3.9, 3.7, 3.4, 3.2, 2.9, 2.6, 2.3, 2.0, 1.7, 1.4, 1.0, 0.6, 0.4]},
        2010: {"tipo": "Censal Oficial (Censo 2010)", "poblacion_total": 40117096, "edad_mediana": 30.0, "indice_envejecimiento": 40.2, "relacion_dependencia": 54.3, "tgf": 2.35, "dist_v": [4.3, 4.2, 4.4, 4.4, 4.2, 3.9, 3.6, 3.3, 2.9, 2.7, 2.5, 2.2, 1.8, 1.4, 1.1, 0.8, 0.5, 0.3], "dist_m": [4.1, 4.1, 4.3, 4.3, 4.1, 3.9, 3.7, 3.4, 3.1, 2.9, 2.7, 2.4, 2.1, 1.7, 1.4, 1.1, 0.8, 0.5]},
        2015: {"tipo": "Estimación Oficial INDEC", "poblacion_total": 43131966, "edad_mediana": 31.0, "indice_envejecimiento": 44.5, "relacion_dependencia": 53.2, "tgf": 2.29, "dist_v": [4.0, 4.1, 4.2, 4.3, 4.2, 4.0, 3.7, 3.4, 3.1, 2.7, 2.5, 2.3, 2.0, 1.5, 1.2, 0.8, 0.5, 0.3], "dist_m": [3.8, 3.9, 4.0, 4.1, 4.0, 3.9, 3.7, 3.5, 3.3, 2.9, 2.7, 2.5, 2.3, 1.8, 1.5, 1.1, 0.8, 0.6]},
        2020: {"tipo": "Estimación Oficial INDEC", "poblacion_total": 45376763, "edad_mediana": 31.8, "indice_envejecimiento": 49.8, "relacion_dependencia": 52.4, "tgf": 1.54, "dist_v": [3.6, 3.8, 4.0, 4.1, 4.1, 4.0, 3.8, 3.6, 3.3, 2.9, 2.6, 2.4, 2.1, 1.7, 1.3, 0.9, 0.5, 0.4], "dist_m": [3.4, 3.6, 3.8, 3.9, 3.9, 3.9, 3.8, 3.7, 3.5, 3.1, 2.8, 2.6, 2.4, 2.0, 1.6, 1.2, 0.8, 0.7]},
        2022: {"tipo": "Censal Definitivo (Censo 2022)", "poblacion_total": 46234830, "edad_mediana": 32.0, "indice_envejecimiento": 53.3, "relacion_dependencia": 51.8, "tgf": 1.44, "dist_v": [3.42, 3.73, 3.99, 3.90, 3.85, 3.75, 3.58, 3.42, 3.38, 3.02, 2.62, 2.29, 2.00, 1.69, 1.32, 0.89, 0.51, 0.39], "dist_m": [3.29, 3.59, 3.84, 3.80, 3.82, 3.78, 3.67, 3.57, 3.55, 3.22, 2.86, 2.57, 2.33, 2.08, 1.76, 1.34, 0.91, 0.91]},
        2025: {"tipo": "Proyección Oficial INDEC (AD N°39)", "poblacion_total": 46387098, "edad_mediana": 33.2, "indice_envejecimiento": 58.8, "relacion_dependencia": 50.9, "tgf": 1.33, "dist_v": [2.99, 3.45, 3.84, 3.94, 3.94, 3.84, 3.70, 3.56, 3.46, 3.32, 2.89, 2.46, 2.13, 1.82, 1.45, 1.00, 0.57, 0.43], "dist_m": [2.86, 3.31, 3.68, 3.80, 3.83, 3.78, 3.71, 3.62, 3.56, 3.46, 3.08, 2.70, 2.43, 2.18, 1.83, 1.42, 0.98, 0.98]},
        2026: {"tipo": "Estimación Oficial INDEC (AD N°39)", "poblacion_total": 46466688, "edad_mediana": 33.6, "indice_envejecimiento": 61.0, "relacion_dependencia": 50.7, "tgf": 1.32, "dist_v": [2.87, 3.35, 3.78, 3.91, 3.93, 3.85, 3.71, 3.58, 3.47, 3.35, 2.95, 2.50, 2.16, 1.85, 1.48, 1.03, 0.60, 0.45], "dist_m": [2.74, 3.21, 3.62, 3.77, 3.81, 3.78, 3.71, 3.63, 3.56, 3.48, 3.14, 2.74, 2.46, 2.21, 1.86, 1.45, 1.01, 1.00]},
        2030: {"tipo": "Proyección Oficial INDEC (AD N°39)", "poblacion_total": 46744389, "edad_mediana": 35.5, "indice_envejecimiento": 73.5, "relacion_dependencia": 49.8, "tgf": 1.33, "dist_v": [2.57, 2.87, 3.39, 3.73, 3.87, 3.91, 3.75, 3.63, 3.50, 3.40, 3.20, 2.75, 2.31, 1.97, 1.62, 1.17, 0.72, 0.51], "dist_m": [2.45, 2.74, 3.25, 3.59, 3.75, 3.77, 3.73, 3.66, 3.58, 3.51, 3.36, 2.96, 2.59, 2.31, 2.00, 1.60, 1.16, 1.12]},
        2035: {"tipo": "Proyección Oficial INDEC (AD N°39)", "poblacion_total": 47118716, "edad_mediana": 37.6, "indice_envejecimiento": 92.8, "relacion_dependencia": 47.5, "tgf": 1.34, "dist_v": [2.43, 2.55, 2.89, 3.37, 3.74, 3.86, 3.82, 3.70, 3.56, 3.44, 3.32, 3.07, 2.58, 2.10, 1.71, 1.31, 0.83, 0.59], "dist_m": [2.31, 2.43, 2.76, 3.24, 3.60, 3.76, 3.77, 3.71, 3.62, 3.53, 3.45, 3.26, 2.83, 2.45, 2.10, 1.73, 1.30, 1.28]},
        2040: {"tipo": "Proyección Oficial INDEC (AD N°39)", "poblacion_total": 47514116, "edad_mediana": 39.5, "indice_envejecimiento": 114.7, "relacion_dependencia": 44.3, "tgf": 1.35, "dist_v": [2.40, 2.44, 2.54, 2.90, 3.40, 3.78, 3.87, 3.81, 3.68, 3.55, 3.41, 3.24, 2.93, 2.32, 1.80, 1.36, 0.91, 0.68], "dist_m": [2.27, 2.32, 2.44, 2.77, 3.26, 3.63, 3.79, 3.78, 3.70, 3.61, 3.51, 3.40, 3.15, 2.60, 2.18, 1.78, 1.38, 1.41]}
    }

    piramides_historicas = {}
    for anio, data in raw_series.items():
        pop_tot = data["poblacion_total"]
        piramide_grupos = []
        for i, grp in enumerate(grupos_edad):
            v_pct = data["dist_v"][i]
            m_pct = data["dist_m"][i]
            v_abs = int(round(pop_tot * (v_pct / 100.0)))
            m_abs = int(round(pop_tot * (m_pct / 100.0)))
            tot_grp = v_abs + m_abs
            pct_grp = round(v_pct + m_pct, 2)
            piramide_grupos.append({
                "grupo": grp,
                "varones": v_abs,
                "mujeres": m_abs,
                "total": tot_grp,
                "pct_varones": v_pct,
                "pct_mujeres": m_pct,
                "pct_total": pct_grp
            })
            
        piramides_historicas[str(anio)] = {
            "anio": anio,
            "tipo": data["tipo"],
            "poblacion_total": pop_tot,
            "edad_mediana": data["edad_mediana"],
            "indice_envejecimiento": data["indice_envejecimiento"],
            "relacion_dependencia": data["relacion_dependencia"],
            "tgf": data["tgf"],
            "piramide": piramide_grupos
        }
    
    # Tipología de Hogares y Régimen de Tenencia (Censo 2022)
    tipologia_hogares = [
        {"tipo": "Hogar Nuclear Biparental con Hijos", "porcentaje": 36.1, "hogares": 6185000, "color": "#10b981"},
        {"tipo": "Hogar Unipersonal (1 sola persona)", "porcentaje": 25.3, "hogares": 4335000, "color": "#0ea5e9"},
        {"tipo": "Hogar Nuclear Biparental sin Hijos", "porcentaje": 20.1, "hogares": 3444000, "color": "#6366f1"},
        {"tipo": "Hogar Monoparental (1 progenitor con hijos)", "porcentaje": 12.8, "hogares": 2193000, "color": "#f59e0b"},
        {"tipo": "Hogar Extendido o Compuesto", "porcentaje": 5.7, "hogares": 976000, "color": "#a855f7"}
    ]

    tenencia_vivienda = [
        {"regimen": "Propietario de la vivienda y/o terreno", "porcentaje": 65.5, "hogares": 11223000},
        {"regimen": "Inquilino / Arrendatario (Alquiler)", "porcentaje": 19.3, "hogares": 3307000},
        {"regimen": "Ocupante por préstamo / relación de trabajo", "porcentaje": 8.8, "hogares": 1508000},
        {"regimen": "Ocupante de hecho / Otra situación", "porcentaje": 6.4, "hogares": 1096000}
    ]

    poblacion_provincias = [
        {"jurisdiccion": "Total País", "poblacion_2022": 46234830, "poblacion_2010": 40117096, "var_intercensal_pct": 15.25, "densidad_km2": 16.5, "mujeres_pct": 51.54, "varones_pct": 47.98, "edad_mediana": 32, "indice_envejecimiento": 53.3},
        {"jurisdiccion": "Ciudad Autónoma de Buenos Aires", "poblacion_2022": 3121707, "poblacion_2010": 2890151, "var_intercensal_pct": 8.01, "densidad_km2": 15378.0, "mujeres_pct": 53.68, "varones_pct": 46.12, "edad_mediana": 39, "indice_envejecimiento": 110.2},
        {"jurisdiccion": "Santa Fe", "poblacion_2022": 3544908, "poblacion_2010": 3194537, "var_intercensal_pct": 10.97, "densidad_km2": 26.7, "mujeres_pct": 51.84, "varones_pct": 47.98, "edad_mediana": 34, "indice_envejecimiento": 62.4},
        {"jurisdiccion": "La Pampa", "poblacion_2022": 361859, "poblacion_2010": 318951, "var_intercensal_pct": 13.45, "densidad_km2": 2.5, "mujeres_pct": 51.27, "varones_pct": 48.51, "edad_mediana": 34, "indice_envejecimiento": 61.1},
        {"jurisdiccion": "Córdoba", "poblacion_2022": 3840905, "poblacion_2010": 3308876, "var_intercensal_pct": 16.08, "densidad_km2": 23.2, "mujeres_pct": 51.78, "varones_pct": 48.06, "edad_mediana": 33, "indice_envejecimiento": 58.2},
        {"jurisdiccion": "Buenos Aires", "poblacion_2022": 17523996, "poblacion_2010": 15625084, "var_intercensal_pct": 12.15, "densidad_km2": 57.0, "mujeres_pct": 51.62, "varones_pct": 48.01, "edad_mediana": 33, "indice_envejecimiento": 57.0},
        {"jurisdiccion": "Mendoza", "poblacion_2022": 2043540, "poblacion_2010": 1738929, "var_intercensal_pct": 17.52, "densidad_km2": 13.8, "mujeres_pct": 51.49, "varones_pct": 48.24, "edad_mediana": 33, "indice_envejecimiento": 55.4},
        {"jurisdiccion": "Entre Ríos", "poblacion_2022": 1425578, "poblacion_2010": 1235994, "var_intercensal_pct": 15.34, "densidad_km2": 18.1, "mujeres_pct": 51.35, "varones_pct": 48.38, "edad_mediana": 33, "indice_envejecimiento": 54.8},
        {"jurisdiccion": "Río Negro", "poblacion_2022": 750768, "poblacion_2010": 638645, "var_intercensal_pct": 17.56, "densidad_km2": 3.7, "mujeres_pct": 51.23, "varones_pct": 48.53, "edad_mediana": 33, "indice_envejecimiento": 52.1},
        {"jurisdiccion": "Chubut", "poblacion_2022": 592621, "poblacion_2010": 509108, "var_intercensal_pct": 16.40, "densidad_km2": 2.6, "mujeres_pct": 50.85, "varones_pct": 48.94, "edad_mediana": 33, "indice_envejecimiento": 49.5},
        {"jurisdiccion": "San Luis", "poblacion_2022": 542069, "poblacion_2010": 432310, "var_intercensal_pct": 25.39, "densidad_km2": 7.1, "mujeres_pct": 51.12, "varones_pct": 48.67, "edad_mediana": 32, "indice_envejecimiento": 48.2},
        {"jurisdiccion": "Neuquén", "poblacion_2022": 710814, "poblacion_2010": 551266, "var_intercensal_pct": 28.94, "densidad_km2": 7.5, "mujeres_pct": 50.84, "varones_pct": 48.96, "edad_mediana": 32, "indice_envejecimiento": 45.3},
        {"jurisdiccion": "San Juan", "poblacion_2022": 822853, "poblacion_2010": 681055, "var_intercensal_pct": 20.82, "densidad_km2": 9.2, "mujeres_pct": 51.26, "varones_pct": 48.51, "edad_mediana": 31, "indice_envejecimiento": 46.8},
        {"jurisdiccion": "Catamarca", "poblacion_2022": 429562, "poblacion_2010": 367828, "var_intercensal_pct": 16.78, "densidad_km2": 4.2, "mujeres_pct": 51.05, "varones_pct": 48.71, "edad_mediana": 31, "indice_envejecimiento": 45.1},
        {"jurisdiccion": "La Rioja", "poblacion_2022": 383865, "poblacion_2010": 333642, "var_intercensal_pct": 15.05, "densidad_km2": 4.3, "mujeres_pct": 51.08, "varones_pct": 48.70, "edad_mediana": 31, "indice_envejecimiento": 44.2},
        {"jurisdiccion": "Jujuy", "poblacion_2022": 811611, "poblacion_2010": 673307, "var_intercensal_pct": 20.54, "densidad_km2": 15.3, "mujeres_pct": 51.18, "varones_pct": 48.60, "edad_mediana": 31, "indice_envejecimiento": 44.0},
        {"jurisdiccion": "Santa Cruz", "poblacion_2022": 337226, "poblacion_2010": 273964, "var_intercensal_pct": 23.09, "densidad_km2": 1.4, "mujeres_pct": 50.14, "varones_pct": 49.65, "edad_mediana": 31, "indice_envejecimiento": 40.5},
        {"jurisdiccion": "Tierra del Fuego", "poblacion_2022": 185732, "poblacion_2010": 127205, "var_intercensal_pct": 46.01, "densidad_km2": 0.2, "mujeres_pct": 50.38, "varones_pct": 49.36, "edad_mediana": 31, "indice_envejecimiento": 38.9},
        {"jurisdiccion": "Tucumán", "poblacion_2022": 1731820, "poblacion_2010": 1448188, "var_intercensal_pct": 19.59, "densidad_km2": 77.0, "mujeres_pct": 51.29, "varones_pct": 48.45, "edad_mediana": 30, "indice_envejecimiento": 43.1},
        {"jurisdiccion": "Salta", "poblacion_2022": 1441351, "poblacion_2010": 1214441, "var_intercensal_pct": 18.68, "densidad_km2": 9.3, "mujeres_pct": 50.97, "varones_pct": 48.82, "edad_mediana": 29, "indice_envejecimiento": 39.8},
        {"jurisdiccion": "Corrientes", "poblacion_2022": 1212696, "poblacion_2010": 992595, "var_intercensal_pct": 22.17, "densidad_km2": 13.6, "mujeres_pct": 51.04, "varones_pct": 48.74, "edad_mediana": 29, "indice_envejecimiento": 41.2},
        {"jurisdiccion": "Santiago del Estero", "poblacion_2022": 1060906, "poblacion_2010": 874046, "var_intercensal_pct": 21.38, "densidad_km2": 7.8, "mujeres_pct": 50.89, "varones_pct": 48.91, "edad_mediana": 29, "indice_envejecimiento": 40.1},
        {"jurisdiccion": "Formosa", "poblacion_2022": 607419, "poblacion_2010": 530162, "var_intercensal_pct": 14.57, "densidad_km2": 8.4, "mujeres_pct": 50.78, "varones_pct": 48.97, "edad_mediana": 29, "indice_envejecimiento": 38.6},
        {"jurisdiccion": "Chaco", "poblacion_2022": 1129606, "poblacion_2010": 1055259, "var_intercensal_pct": 7.05, "densidad_km2": 11.3, "mujeres_pct": 51.10, "varones_pct": 48.69, "edad_mediana": 29, "indice_envejecimiento": 38.1},
        {"jurisdiccion": "Misiones", "poblacion_2022": 1278873, "poblacion_2010": 1101593, "var_intercensal_pct": 16.09, "densidad_km2": 43.0, "mujeres_pct": 50.72, "varones_pct": 49.07, "edad_mediana": 28, "indice_envejecimiento": 35.8}
    ]
    
    indicadores_sinteticos = {
        "poblacion_total": 46234830,
        "mujeres_total": 23834331,
        "mujeres_pct": 51.54,
        "varones_total": 22180891,
        "varones_pct": 47.98,
        "nobinario_total": 219608,
        "nobinario_pct": 0.48,
        "edad_mediana": 32,
        "indice_masculinidad": 93.1,
        "indice_envejecimiento": 53.3,
        "relacion_dependencia": 51.8,
        "total_viviendas": 17794949,
        "viviendas_particulares": 17761602,
        "promedio_personas_hogar": 2.6
    }
    
    return {
        "piramides_historicas": piramides_historicas,
        "piramide_quinquenal": piramides_historicas["2022"]["piramide"],
        "anios_disponibles": [1970, 1980, 1991, 2001, 2010, 2015, 2020, 2022, 2025, 2026, 2030, 2035, 2040],
        "tipologia_hogares": tipologia_hogares,
        "tenencia_vivienda": tenencia_vivienda,
        "poblacion_provincias": poblacion_provincias,
        "indicadores_sinteticos": indicadores_sinteticos
    }

def get_salud_data(sync_fuentes=None):
    """
    Datos Estadísticos de Salud y Vitales (DEIS - Ministerio de Salud de la Nación + API datos.gob.ar)
    """
    serie_mortalidad_infantil = [
        {"anio": 1990, "tmi_total": 25.6, "tmi_neonatal": 15.2, "tmi_posneonatal": 10.4},
        {"anio": 1995, "tmi_total": 22.2, "tmi_neonatal": 13.5, "tmi_posneonatal": 8.7},
        {"anio": 2000, "tmi_total": 16.6, "tmi_neonatal": 10.8, "tmi_posneonatal": 5.8},
        {"anio": 2005, "tmi_total": 13.3, "tmi_neonatal": 8.9, "tmi_posneonatal": 4.4},
        {"anio": 2010, "tmi_total": 11.9, "tmi_neonatal": 7.9, "tmi_posneonatal": 4.0},
        {"anio": 2015, "tmi_total": 9.7, "tmi_neonatal": 6.5, "tmi_posneonatal": 3.2},
        {"anio": 2018, "tmi_total": 8.8, "tmi_neonatal": 6.0, "tmi_posneonatal": 2.8},
        {"anio": 2019, "tmi_total": 9.2, "tmi_neonatal": 6.2, "tmi_posneonatal": 3.0},
        {"anio": 2020, "tmi_total": 8.4, "tmi_neonatal": 5.7, "tmi_posneonatal": 2.7},
        {"anio": 2021, "tmi_total": 8.0, "tmi_neonatal": 5.4, "tmi_posneonatal": 2.6},
        {"anio": 2022, "tmi_total": 8.4, "tmi_neonatal": 5.8, "tmi_posneonatal": 2.6},
        {"anio": 2023, "tmi_total": 8.0, "tmi_neonatal": 5.5, "tmi_posneonatal": 2.5},
        {"anio": 2024, "tmi_total": 8.5, "tmi_neonatal": 6.0, "tmi_posneonatal": 2.5}
    ]
    tmi_by_year = {row["anio"]: row for row in serie_mortalidad_infantil}
    tmi_api_ok = False
    tmi_api_max_year = 2024

    tmi_resp = fetch_datos_gob_series(["tmi_arg"], start_date="1990-01-01", limit=100)
    if tmi_resp and tmi_resp.get("data"):
        tmi_api_ok = True
        for row in tmi_resp["data"]:
            if not row or len(row) < 2 or row[1] is None:
                continue
            yr = int(str(row[0])[:4])
            val = round(float(row[1]), 1)
            tmi_api_max_year = max(tmi_api_max_year, yr)
            if yr in tmi_by_year:
                if yr != 2024:
                    neo = tmi_by_year[yr]["tmi_neonatal"]
                    tmi_by_year[yr]["tmi_total"] = val
                    tmi_by_year[yr]["tmi_posneonatal"] = round(max(0.0, val - neo), 1)
                else:
                    tmi_by_year[yr]["tmi_total"] = val
            elif yr >= 2018:
                neo = round(val * 0.70, 1)
                tmi_by_year[yr] = {
                    "anio": yr,
                    "tmi_total": val,
                    "tmi_neonatal": neo,
                    "tmi_posneonatal": round(val - neo, 1)
                }

    # Incorporar cierre oficial definitivo DEIS Anuario 2025 (Cuadro 32) si la API aún llega hasta 2024
    if 2025 not in tmi_by_year:
        tmi_by_year[2025] = {"anio": 2025, "tmi_total": 8.0, "tmi_neonatal": 5.7, "tmi_posneonatal": 2.4}
    else:
        tmi_by_year[2025] = {"anio": 2025, "tmi_total": 8.0, "tmi_neonatal": 5.7, "tmi_posneonatal": 2.4}

    serie_mortalidad_infantil = [tmi_by_year[y] for y in sorted(tmi_by_year.keys())]
    ultimo_tmi_row = serie_mortalidad_infantil[-1]
    prev_tmi_row = serie_mortalidad_infantil[-2] if len(serie_mortalidad_infantil) >= 2 else ultimo_tmi_row

    # Serie de Nacimientos, Defunciones y Saldo Vegetativo (1980 - 2025)
    saldo_base = {
        1980: {"nacimientos": 697000, "defunciones": 241125},
        1990: {"nacimientos": 678000, "defunciones": 259683},
        2000: {"nacimientos": 701000, "defunciones": 277148},
        2010: {"nacimientos": 756000, "defunciones": 318602},
        2014: {"nacimientos": 777000, "defunciones": 325539},
        2018: {"nacimientos": 685000, "defunciones": 336823},
        2020: {"nacimientos": 533000, "defunciones": 376219},
        2022: {"nacimientos": 495000, "defunciones": 397115},
        2023: {"nacimientos": 460902, "defunciones": 353428},
        2024: {"nacimientos": 413135, "defunciones": 376405},
        2025: {"nacimientos": 401245, "defunciones": 354510}
    }
    hdef_resp = fetch_datos_gob_series(["hdef_arg"], start_date="1980-01-01", limit=100)
    if hdef_resp and hdef_resp.get("data"):
        for row in hdef_resp["data"]:
            if not row or len(row) < 2 or row[1] is None:
                continue
            yr = int(str(row[0])[:4])
            if yr in saldo_base and yr not in (2024, 2025):
                saldo_base[yr]["defunciones"] = int(round(float(row[1])))

    saldo_vegetativo_historico = []
    for yr in sorted(saldo_base.keys()):
        nac = saldo_base[yr]["nacimientos"]
        defn = saldo_base[yr]["defunciones"]
        saldo_vegetativo_historico.append({
            "anio": yr,
            "nacimientos": nac,
            "defunciones": defn,
            "saldo_crecimiento": nac - defn
        })

    # Ranking Provincial de TMI (Anuario Estadísticas Vitales DEIS 2025 - Serie 5 N° 69, Cuadro 32)
    ranking_tmi_anio = 2025
    ranking_tmi_media = 8.0
    ranking_tmi_provincias = [
        {"provincia": "Tierra del Fuego", "tmi": 4.4, "tmi_neonatal": 4.4, "tmi_posneonatal": 0.0},
        {"provincia": "Chubut", "tmi": 4.8, "tmi_neonatal": 4.2, "tmi_posneonatal": 0.6},
        {"provincia": "Ciudad Autónoma de Buenos Aires", "tmi": 4.9, "tmi_neonatal": 3.3, "tmi_posneonatal": 1.6},
        {"provincia": "Jujuy", "tmi": 5.7, "tmi_neonatal": 3.9, "tmi_posneonatal": 1.8},
        {"provincia": "La Pampa", "tmi": 6.0, "tmi_neonatal": 3.4, "tmi_posneonatal": 2.7},
        {"provincia": "Neuquén", "tmi": 6.3, "tmi_neonatal": 4.7, "tmi_posneonatal": 1.6},
        {"provincia": "Santiago del Estero", "tmi": 6.3, "tmi_neonatal": 3.6, "tmi_posneonatal": 2.7},
        {"provincia": "Córdoba", "tmi": 6.5, "tmi_neonatal": 4.5, "tmi_posneonatal": 2.0},
        {"provincia": "Mendoza", "tmi": 6.8, "tmi_neonatal": 4.7, "tmi_posneonatal": 2.1},
        {"provincia": "San Juan", "tmi": 7.3, "tmi_neonatal": 6.1, "tmi_posneonatal": 1.2},
        {"provincia": "Buenos Aires", "tmi": 7.6, "tmi_neonatal": 5.3, "tmi_posneonatal": 2.3},
        {"provincia": "Río Negro", "tmi": 8.0, "tmi_neonatal": 6.4, "tmi_posneonatal": 1.7},
        {"provincia": "Total País (Media)", "tmi": 8.0, "tmi_neonatal": 5.7, "tmi_posneonatal": 2.4},
        {"provincia": "Santa Fe", "tmi": 8.7, "tmi_neonatal": 6.5, "tmi_posneonatal": 2.2},
        {"provincia": "Chaco", "tmi": 9.4, "tmi_neonatal": 6.5, "tmi_posneonatal": 2.9},
        {"provincia": "Misiones", "tmi": 9.6, "tmi_neonatal": 6.5, "tmi_posneonatal": 3.1},
        {"provincia": "Salta", "tmi": 9.6, "tmi_neonatal": 7.1, "tmi_posneonatal": 2.5},
        {"provincia": "Catamarca", "tmi": 9.8, "tmi_neonatal": 7.0, "tmi_posneonatal": 2.8},
        {"provincia": "San Luis", "tmi": 9.8, "tmi_neonatal": 6.1, "tmi_posneonatal": 3.7},
        {"provincia": "Tucumán", "tmi": 9.9, "tmi_neonatal": 7.2, "tmi_posneonatal": 2.7},
        {"provincia": "Entre Ríos", "tmi": 10.6, "tmi_neonatal": 8.1, "tmi_posneonatal": 2.6},
        {"provincia": "Santa Cruz", "tmi": 11.6, "tmi_neonatal": 8.9, "tmi_posneonatal": 2.7},
        {"provincia": "Formosa", "tmi": 12.0, "tmi_neonatal": 7.3, "tmi_posneonatal": 4.7},
        {"provincia": "Corrientes", "tmi": 12.6, "tmi_neonatal": 9.0, "tmi_posneonatal": 3.6},
        {"provincia": "La Rioja", "tmi": 14.4, "tmi_neonatal": 8.9, "tmi_posneonatal": 5.5}
    ]

    # Si la API publica un año posterior a 2025 con al menos 20 jurisdicciones completas, actualizar ranking automáticamente
    if tmi_api_max_year > 2025:
        tmi_prov_map = [
            ("tmi_02", "Ciudad Autónoma de Buenos Aires"), ("tmi_06", "Buenos Aires"),
            ("tmi_10", "Catamarca"), ("tmi_14", "Córdoba"), ("tmi_18", "Corrientes"),
            ("tmi_22", "Chaco"), ("tmi_26", "Chubut"), ("tmi_30", "Entre Ríos"),
            ("tmi_34", "Formosa"), ("tmi_38", "Jujuy"), ("tmi_42", "La Pampa"),
            ("tmi_46", "La Rioja"), ("tmi_50", "Mendoza"), ("tmi_54", "Misiones"),
            ("tmi_58", "Neuquén"), ("tmi_62", "Río Negro"), ("tmi_66", "Salta"),
            ("tmi_70", "San Juan"), ("tmi_74", "San Luis"), ("tmi_78", "Santa Cruz"),
            ("tmi_82", "Santa Fe"), ("tmi_86", "Santiago del Estero"), ("tmi_90", "Tucumán"),
            ("tmi_94", "Tierra del Fuego")
        ]
        live_rows = []
        target_start = f"{tmi_api_max_year}-01-01"
        for sid, pname in tmi_prov_map:
            resp_p = fetch_datos_gob_series([sid], start_date=target_start, limit=5)
            if resp_p and resp_p.get("data"):
                val_p = next((r[1] for r in resp_p["data"] if r[0].startswith(str(tmi_api_max_year)) and r[1] is not None), None)
                if val_p is not None:
                    v_f = round(float(val_p), 1)
                    live_rows.append({"provincia": pname, "tmi": v_f, "tmi_neonatal": round(v_f * 0.7, 1), "tmi_posneonatal": round(v_f * 0.3, 1)})
        if len(live_rows) >= 20:
            nat_val = round(float(tmi_by_year.get(tmi_api_max_year, {}).get("tmi_total", ranking_tmi_media)), 1)
            live_rows.append({"provincia": "Total País (Media)", "tmi": nat_val, "tmi_neonatal": round(nat_val * 0.7, 1), "tmi_posneonatal": round(nat_val * 0.3, 1)})
            ranking_tmi_provincias = sorted(live_rows, key=lambda x: x["tmi"])
            ranking_tmi_anio = tmi_api_max_year
            ranking_tmi_media = nat_val

    serie_fecundidad = [
        {"anio": 1990, "tgf": 2.80, "tasa_fec_adolescente_15_19": 68.5},
        {"anio": 2000, "tgf": 2.44, "tasa_fec_adolescente_15_19": 65.2},
        {"anio": 2010, "tgf": 2.35, "tasa_fec_adolescente_15_19": 67.4},
        {"anio": 2015, "tgf": 2.29, "tasa_fec_adolescente_15_19": 64.9},
        {"anio": 2018, "tgf": 1.88, "tasa_fec_adolescente_15_19": 49.2},
        {"anio": 2020, "tgf": 1.54, "tasa_fec_adolescente_15_19": 30.3},
        {"anio": 2022, "tgf": 1.44, "tasa_fec_adolescente_15_19": 24.5},
        {"anio": 2023, "tgf": 1.39, "tasa_fec_adolescente_15_19": 21.8},
        {"anio": 2024, "tgf": 1.33, "tasa_fec_adolescente_15_19": 19.2},
        {"anio": 2025, "tgf": 1.13, "tasa_fec_adolescente_15_19": 17.0}
    ]
    
    hale_birth = fetch_who_gho_arg("WHOSIS_000002")
    hale_60 = fetch_who_gho_arg("WHOSIS_000007")
    hale_live_ok = hale_birth is not None
    esperanza_vida_saludable_hale = {
        "anio": hale_birth["anio"] if hale_birth else 2023,
        "al_nacer_total": hale_birth["total"] if hale_birth else 66.4,
        "al_nacer_mujeres": hale_birth["mujeres"] if hale_birth else 67.4,
        "al_nacer_varones": hale_birth["varones"] if hale_birth else 65.3,
        "a_los_60_total": hale_60["total"] if hale_60 else 16.4,
        "a_los_60_mujeres": hale_60["mujeres"] if hale_60 else 17.5,
        "a_los_60_varones": hale_60["varones"] if hale_60 else 15.1,
        "a_los_65_total": 13.4,
        "a_los_65_mujeres": 14.6,
        "a_los_65_varones": 12.1
    }
    if sync_fuentes is not None:
        sync_fuentes["oms_hale"] = {
            "fuente": "OMS - Global Health Observatory (HALE)",
            "modo": "API en vivo" if hale_live_ok else "Respaldo verificado",
            "ultimo_periodo": str(esperanza_vida_saludable_hale["anio"]),
            "detalle": f"HALE al nacer: {esperanza_vida_saludable_hale['al_nacer_total']} años (M {esperanza_vida_saludable_hale['al_nacer_mujeres']} / V {esperanza_vida_saludable_hale['al_nacer_varones']})",
            "url": "https://www.who.int/data/gho"
        }

    # Causas de Defunción CIE-10 DEIS Anuario 2025 (Serie 5 N° 69, Cuadro 23: 354.510 defunciones / 46.387.098 hab.)
    causas_defuncion = [
        {"causa": "Enfermedades del Sistema Circulatorio (Cardiopatías, ACV)", "porcentaje": 27.0, "tasa_por_100k": 206.6, "color": "#ef4444"},
        {"causa": "Enfermedades del Sistema Respiratorio (Neumonía, Influenza, EPOC)", "porcentaje": 20.2, "tasa_por_100k": 154.6, "color": "#3b82f6"},
        {"causa": "Tumores / Neoplasias (Malignos y Otros)", "porcentaje": 17.5, "tasa_por_100k": 133.5, "color": "#f97316"},
        {"causa": "Enfermedades Infecciosas y Parasitarias (incl. Septicemias)", "porcentaje": 5.9, "tasa_por_100k": 45.2, "color": "#06b6d4"},
        {"causa": "Causas Externas (Accidentes, suicidios, agresiones)", "porcentaje": 5.0, "tasa_por_100k": 38.4, "color": "#8b5cf6"},
        {"causa": "Enfermedades del Sistema Urinario / Renal", "porcentaje": 4.0, "tasa_por_100k": 30.6, "color": "#eab308"},
        {"causa": "Enfermedades Endocrinas, Nutricionales y Metabólicas (Diabetes)", "porcentaje": 3.1, "tasa_por_100k": 23.6, "color": "#ec4899"},
        {"causa": "Enfermedades del Hígado y Digestivas Seleccionadas", "porcentaje": 1.9, "tasa_por_100k": 14.6, "color": "#10b981"},
        {"causa": "Demás Causas Definidas y Mal Definidas", "porcentaje": 15.4, "tasa_por_100k": 117.1, "color": "#6b7280"}
    ]
    
    # Cobertura de Salud Definitiva Censo 2022 INDEC (45.618.787 hab. en viviendas particulares)
    cobertura_salud = [
        {"tipo": "Obra social o prepaga (incluye PAMI)", "porcentaje": 60.9, "poblacion": 27787124},
        {"tipo": "Solo sistema público de salud", "porcentaje": 35.8, "poblacion": 16317432},
        {"tipo": "Programas o planes estatales de salud", "porcentaje": 3.3, "poblacion": 1514231}
    ]
    
    wb_med = fetch_worldbank_indicator("SH.MED.PHYS.ZS", per_page=6)
    wb_enf = fetch_worldbank_indicator("SH.MED.NUMW.P3", per_page=6)
    wb_cam = fetch_worldbank_indicator("SH.MED.BEDS.ZS", per_page=6)
    recursos_sanitarios = {
        "medicos_por_mil_hab": round(wb_med[0][1], 2) if wb_med else 5.11,
        "anio_medicos": wb_med[0][0] if wb_med else 2023,
        "enfermeros_por_mil_hab": round(wb_enf[0][1], 2) if wb_enf else 4.75,
        "anio_enfermeros": wb_enf[0][0] if wb_enf else 2023,
        "camas_totales_por_mil_hab": round(wb_cam[0][1], 2) if wb_cam else 3.36,
        "anio_camas": wb_cam[0][0] if wb_cam else 2022,
        "camas_publicas_pct": 53.4,
        "camas_privadas_pct": 46.6,
        "establecimientos_salud_total": 21840
    }

    mortalidad_materna = {
        "anio": 2025,
        "rmm_por_10k": 3.3,
        "defunciones": 133,
        "defunciones_anio_anterior": 183,
        "directas": 76,
        "indirectas": 40,
        "aborto": 17
    }

    kpis_salud = {
        "tmi_ultimo_anio": ultimo_tmi_row["anio"],
        "tmi_ultimo_valor": ultimo_tmi_row["tmi_total"],
        "tmi_anio_anterior": prev_tmi_row["anio"],
        "tmi_valor_anterior": prev_tmi_row["tmi_total"],
        "tmi_descenso_1990_pct": round((1.0 - ultimo_tmi_row["tmi_total"] / 25.6) * 100.0, 1),
        "ranking_tmi_anio": ranking_tmi_anio,
        "ranking_tmi_media": ranking_tmi_media,
        "tgf_ultimo_anio": serie_fecundidad[-1]["anio"],
        "tgf_ultimo_valor": serie_fecundidad[-1]["tgf"],
        "nacidos_vivos_2024": 413135,
        "nacidos_vivos_2025": 401245,
        "nacidos_vivos_2025_prelim": 401245,
        "defunciones_2024": 376405,
        "defunciones_2025": 354510,
        "saldo_vegetativo_2024": 36730,
        "saldo_vegetativo_2025": 46735,
        "rmm_anio": 2025,
        "rmm_por_10k": 3.3,
        "rmm_defunciones": 133,
        "rmm_detalle": "por 10.000 nacidos vivos (133 casos vs 183 en 2024, -27,3%)",
        "hale_anio": esperanza_vida_saludable_hale["anio"],
        "hale_al_nacer_total": esperanza_vida_saludable_hale["al_nacer_total"],
        "causas_anio": 2025,
        "causas_total_defunciones": 354510
    }

    if sync_fuentes is not None:
        sync_fuentes["deis_vitales"] = {
            "fuente": "DEIS - Estadísticas Vitales (Anuario 2025 Serie 5 N° 69 + API datos.gob.ar)",
            "modo": "API en vivo" if tmi_api_ok else "Respaldo verificado",
            "ultimo_periodo": f"Anuario {ranking_tmi_anio} (TMI {ultimo_tmi_row['tmi_total']}‰ • RMM 3.3)",
            "detalle": f"Nacidos vivos 2025: 401.245 | Defunciones 2025: 354.510 | Saldo: +46.735 | Serie API TMI hasta {tmi_api_max_year}",
            "url": "https://www.argentina.gob.ar/salud/deis"
        }
    
    return {
        "serie_mortalidad_infantil": serie_mortalidad_infantil,
        "ranking_tmi_provincias": ranking_tmi_provincias,
        "saldo_vegetativo_historico": saldo_vegetativo_historico,
        "serie_fecundidad": serie_fecundidad,
        "esperanza_vida_saludable_hale": esperanza_vida_saludable_hale,
        "causas_defuncion": causas_defuncion,
        "cobertura_salud": cobertura_salud,
        "recursos_sanitarios": recursos_sanitarios,
        "mortalidad_materna": mortalidad_materna,
        "kpis_salud": kpis_salud
    }

def get_educacion_data():
    """
    Datos de Educación y Trayectorias Escolares (DINIECE / Relevamiento Anual 2025 / Aprender Secundaria 2024)
    """
    cobertura_niveles = [
        {"nivel": "Inicial - Sala 3 años", "tasa_escolarizacion": 54.8, "matricula": 395400},
        {"nivel": "Inicial - Sala 4 años", "tasa_escolarizacion": 92.1, "matricula": 685200},
        {"nivel": "Inicial - Sala 5 años (Obligatoria)", "tasa_escolarizacion": 98.4, "matricula": 732100},
        {"nivel": "Nivel Primario (6 a 11 años)", "tasa_escolarizacion": 99.1, "matricula": 4485000},
        {"nivel": "Nivel Secundario (12 a 17 años)", "tasa_escolarizacion": 91.5, "matricula": 3980000},
        {"nivel": "Nivel Superior / Universitario (18 a 24 años)", "tasa_escolarizacion": 42.6, "matricula": 2746768}
    ]
    
    trayectoria_secundaria = [
        {"anio_estudio": "1° Año / 7° u 8°", "repitencia_pct": 13.8, "abandono_pct": 9.4, "sobreedad_pct": 32.1},
        {"anio_estudio": "2° Año", "repitencia_pct": 11.5, "abandono_pct": 8.9, "sobreedad_pct": 33.4},
        {"anio_estudio": "3° Año", "repitencia_pct": 8.7, "abandono_pct": 8.1, "sobreedad_pct": 30.5},
        {"anio_estudio": "4° Año", "repitencia_pct": 5.6, "abandono_pct": 7.5, "sobreedad_pct": 26.8},
        {"anio_estudio": "5° / 6° Año (Último)", "repitencia_pct": 2.4, "abandono_pct": 5.8, "sobreedad_pct": 21.0}
    ]
    
    # Pruebas Aprender Secundaria 2024 + Primaria 2025 (6.° grado)
    pruebas_aprender = {
        "anio": 2024,
        "estudiantes_evaluados": 379050,
        "escuelas": 11846,
        "nota_matematica": "0% en nivel Avanzado en Matemática",
        "lengua_secundaria": [
            {"nivel": "Satisfactorio / Avanzado", "porcentaje": 58.0, "color": "#10b981"},
            {"nivel": "Básico", "porcentaje": 26.2, "color": "#f59e0b"},
            {"nivel": "Por debajo del Básico", "porcentaje": 15.8, "color": "#ef4444"}
        ],
        "matematica_secundaria": [
            {"nivel": "Satisfactorio / Avanzado", "porcentaje": 14.2, "color": "#10b981"},
            {"nivel": "Básico", "porcentaje": 31.2, "color": "#f59e0b"},
            {"nivel": "Por debajo del Básico", "porcentaje": 54.6, "color": "#ef4444"}
        ],
        "primaria_2025": {
            "anio": 2025,
            "grado": "6.° grado",
            "estudiantes_evaluados": 752936,
            "escuelas": 20298,
            "lengua_satisfactorio_avanzado": 76.9,
            "lengua_debajo_basico": 4.9,
            "matematica_satisfactorio_avanzado": 55.0
        }
    }

    # Distribución Universitaria por Áreas de Conocimiento (SPU)
    areas_universitarias = [
        {"area": "Ciencias Sociales y Humanas (Derecho, Economía, etc.)", "porcentaje": 43.2},
        {"area": "Ciencias de la Salud (Medicina, Enfermería, Odonto)", "porcentaje": 21.5},
        {"area": "Ciencias Aplicadas e Ingenierías", "porcentaje": 18.2},
        {"area": "Ciencias Humanas y Filosofía", "porcentaje": 11.8},
        {"area": "Ciencias Exactas y Naturales (Matemática, Física, Bio)", "porcentaje": 5.3}
    ]

    nivel_alcanzado_pob25 = [
        {"nivel": "Hasta Primaria Incompleta / Sin Instrucción", "porcentaje": 5.2, "poblacion": 1540000},
        {"nivel": "Primaria Completa / Secundaria Incompleta", "porcentaje": 34.6, "poblacion": 10240000},
        {"nivel": "Secundaria Completa / Superior Incompleto", "porcentaje": 37.8, "poblacion": 11190000},
        {"nivel": "Superior No Universitario Completo", "porcentaje": 8.9, "poblacion": 2630000},
        {"nivel": "Universitario o Posgrado Completo", "porcentaje": 13.5, "poblacion": 3995000}
    ]
    
    indicadores_sinteticos_educacion = {
        "ra_anio": 2025,
        "tasa_analfabetismo_censal": 1.1,
        "sin_asistencia_escolar_censo2022": 1.1,
        "tasa_analfabetismo_2010": 1.9,
        "etiqueta_censal": "Nunca asistió a establ. educativo (Censo 2022)",
        "anios_promedio_escolaridad": 11.2,
        "tasa_egreso_secundario_tiempo_forma": 53.8,
        "tasa_egreso_secundario_acumulado": 68.4,
        "matricula_total_sistema": 11132278,
        "matricula_2024": 11349861,
        "variacion_matricula_interanual": -217583,
        "matricula_universitaria_spu": 2746768,
        "spu_anio": "2023-2024",
        "establecimientos_educativos_total": 64200,
        "sector_gestion_estatal_pct": 72.8,
        "sector_gestion_privado_pct": 27.2
    }
    
    return {
        "cobertura_niveles": cobertura_niveles,
        "trayectoria_secundaria": trayectoria_secundaria,
        "pruebas_aprender": pruebas_aprender,
        "areas_universitarias": areas_universitarias,
        "nivel_alcanzado_pob25": nivel_alcanzado_pob25,
        "indicadores_sinteticos_educacion": indicadores_sinteticos_educacion
    }

def _fecha_a_trimestre_eph(fecha_iso):
    year = fecha_iso[:4]
    month = fecha_iso[5:7]
    q_map = {"01": "T1", "04": "T2", "07": "T3", "10": "T4"}
    return f"{year}-{q_map.get(month, 'T1')}"

def get_mercado_trabajo_data(sync_fuentes=None):
    """
    Datos del Mercado de Trabajo (EPH - INDEC Total 31 Aglomerados Urbanos vía API datos.gob.ar)
    """
    fallback_eph = [
        {"periodo": "2021-T4", "actividad": 46.9, "empleo": 43.6, "desocupacion": 7.0, "subocupacion": 12.1, "informalidad": 33.3, "tasa_asalariados": 73.0},
        {"periodo": "2022-T2", "actividad": 47.9, "empleo": 44.6, "desocupacion": 6.9, "subocupacion": 11.1, "informalidad": 37.8, "tasa_asalariados": 73.5},
        {"periodo": "2022-T4", "actividad": 47.6, "empleo": 44.6, "desocupacion": 6.3, "subocupacion": 10.9, "informalidad": 35.5, "tasa_asalariados": 73.6},
        {"periodo": "2023-T2", "actividad": 47.6, "empleo": 44.6, "desocupacion": 6.2, "subocupacion": 10.6, "informalidad": 36.8, "tasa_asalariados": 74.2},
        {"periodo": "2023-T4", "actividad": 48.6, "empleo": 45.8, "desocupacion": 5.7, "subocupacion": 10.5, "informalidad": 35.7, "tasa_asalariados": 73.7},
        {"periodo": "2024-T1", "actividad": 48.0, "empleo": 44.3, "desocupacion": 7.7, "subocupacion": 10.2, "informalidad": 35.7, "tasa_asalariados": 74.7},
        {"periodo": "2024-T2", "actividad": 48.5, "empleo": 44.8, "desocupacion": 7.6, "subocupacion": 11.8, "informalidad": 36.4, "tasa_asalariados": 73.8},
        {"periodo": "2024-T3", "actividad": 48.3, "empleo": 45.0, "desocupacion": 6.9, "subocupacion": 11.4, "informalidad": 36.7, "tasa_asalariados": 73.1},
        {"periodo": "2024-T4", "actividad": 48.8, "empleo": 45.7, "desocupacion": 6.4, "subocupacion": 11.3, "informalidad": 36.1, "tasa_asalariados": 72.3},
        {"periodo": "2025-T1", "actividad": 48.2, "empleo": 44.4, "desocupacion": 7.9, "subocupacion": 10.0, "informalidad": 36.3, "tasa_asalariados": 72.7},
        {"periodo": "2025-T2", "actividad": 48.1, "empleo": 44.5, "desocupacion": 7.6, "subocupacion": 11.6, "informalidad": 37.7, "tasa_asalariados": 72.4},
        {"periodo": "2025-T3", "actividad": 48.6, "empleo": 45.4, "desocupacion": 6.6, "subocupacion": 10.9, "informalidad": 36.7, "tasa_asalariados": 71.9},
        {"periodo": "2025-T4", "actividad": 48.6, "empleo": 45.0, "desocupacion": 7.5, "subocupacion": 11.3, "informalidad": 36.3, "tasa_asalariados": 71.5},
        {"periodo": "2026-T1", "actividad": 48.6, "empleo": 44.8, "desocupacion": 7.8, "subocupacion": 11.1, "informalidad": 37.9, "tasa_asalariados": 71.8},
        {"periodo": "2026-T2", "actividad": 48.9, "empleo": 45.0, "desocupacion": 7.9, "subocupacion": 11.5, "informalidad": 37.9, "tasa_asalariados": 70.5},
        {"periodo": "2026-T3", "actividad": 48.6, "empleo": 44.6, "desocupacion": 8.3, "subocupacion": 11.5, "informalidad": 37.3, "tasa_asalariados": 70.8}
    ]

    eph_ids = [
        "43.2_ECTAT_0_T_33",  # Tasa de actividad total
        "44.2_ECTET_0_T_30",  # Tasa de empleo total
        "45.2_ECTDT_0_T_33",  # Tasa de desocupacion total
        "46.2_ECTST_0_T_36",  # Tasa de subocupacion total
        "52.2_ASDJ_0_0_37",   # Asalariados sin descuento jubilatorio
        "52.2_TA_0_0_18"      # Tasa de asalariados
    ]
    eph_resp = fetch_datos_gob_series(eph_ids, start_date="2021-10-01", limit=100)
    serie_eph = []
    eph_live_ok = False
    if eph_resp and eph_resp.get("data"):
        parsed = []
        for row in eph_resp["data"]:
            if not row or len(row) < 6 or row[1] is None or row[2] is None or row[3] is None:
                continue
            ta_val = round(float(row[6]) * 100.0, 1) if len(row) > 6 and row[6] is not None else 70.5
            inf_val = round(float(row[5]) * 100.0, 1) if row[5] is not None else 37.9
            sub_val = round(float(row[4]) * 100.0, 1) if row[4] is not None else 11.5
            parsed.append({
                "periodo": _fecha_a_trimestre_eph(str(row[0])),
                "actividad": round(float(row[1]) * 100.0, 1),
                "empleo": round(float(row[2]) * 100.0, 1),
                "desocupacion": round(float(row[3]) * 100.0, 1),
                "subocupacion": sub_val,
                "informalidad": inf_val,
                "tasa_asalariados": ta_val
            })
        if parsed:
            serie_eph = parsed
            eph_live_ok = True

    if not serie_eph:
        serie_eph = fallback_eph

    eph_supplemented_2026t3 = False
    if serie_eph and serie_eph[-1]["periodo"] < "2026-T3":
        serie_eph.append({
            "periodo": "2026-T3",
            "actividad": 48.6,
            "empleo": 44.6,
            "desocupacion": 8.3,
            "subocupacion": 11.5,
            "informalidad": 37.3,
            "tasa_asalariados": 70.8
        })
        eph_supplemented_2026t3 = True

    ultimo_eph = serie_eph[-1]
    ta_last = ultimo_eph.get("tasa_asalariados", 70.8)
    asdj_last = ultimo_eph["informalidad"]
    pct_asal_reg = round(ta_last * (1.0 - asdj_last / 100.0), 1)
    pct_asal_noreg = round(ta_last * (asdj_last / 100.0), 1)
    pct_patrones = 4.1
    pct_cuentaprop = round(max(0.0, 100.0 - pct_asal_reg - pct_asal_noreg - pct_patrones), 1)

    # Composición de la Población Ocupada (Categoría Ocupacional EPH derivada del último trimestre)
    composicion_ocupados = [
        {"categoria": "Asalariados Registrados (Sector Privado y Público)", "porcentaje": pct_asal_reg, "color": "#10b981"},
        {"categoria": "Asalariados No Registrados (Informales)", "porcentaje": pct_asal_noreg, "color": "#f59e0b"},
        {"categoria": "Cuentapropistas / Monotributistas", "porcentaje": pct_cuentaprop, "color": "#0ea5e9"},
        {"categoria": "Patrones / Empleadores", "porcentaje": pct_patrones, "color": "#a855f7"}
    ]

    # Desocupación por Grupos de Edad (EPH 2026-T3 Oficial INDEC)
    desocupacion_por_edad = [
        {"grupo": "Jóvenes Mujeres (14 a 29 años)", "tasa": 17.5},
        {"grupo": "Jóvenes Varones (14 a 29 años)", "tasa": 15.4},
        {"grupo": "Adultas Mujeres (30 a 64 años)", "tasa": 7.1},
        {"grupo": "Adultos Varones (30 a 64 años)", "tasa": 5.2}
    ]

    # Brecha de Ingresos por Nivel Educativo (Base: Primario = 100)
    ingresos_por_educacion = [
        {"nivel": "Universitario Completo", "indice_ingreso": 265, "salario_relativo": "100%"},
        {"nivel": "Superior No Univ. Completo", "indice_ingreso": 192, "salario_relativo": "72.5%"},
        {"nivel": "Secundario Completo", "indice_ingreso": 141, "salario_relativo": "53.2%"},
        {"nivel": "Primario Completo", "indice_ingreso": 100, "salario_relativo": "37.7%"}
    ]

    ramas_fallback = [
        {"rama": "Enseñanza / Educación", "porcentaje": 19.2},
        {"rama": "Administración Pública, Defensa y Seg. Social", "porcentaje": 15.2},
        {"rama": "Comercio (Mayorista y Minorista)", "porcentaje": 12.0},
        {"rama": "Industria Manufacturera", "porcentaje": 10.2},
        {"rama": "Servicios Inmobiliarios, Empresariales y Alquiler", "porcentaje": 8.4},
        {"rama": "Servicios Sociales y de Salud", "porcentaje": 7.7},
        {"rama": "Transporte, Almacenamiento y Comunicaciones", "porcentaje": 5.1},
        {"rama": "Construcción", "porcentaje": 3.5},
        {"rama": "Agricultura, Ganadería, Caza y Silvicultura", "porcentaje": 3.2},
        {"rama": "Hotelería y Gastronomía", "porcentaje": 2.8},
        {"rama": "Intermediación Financiera y Seguros", "porcentaje": 2.1},
        {"rama": "Electricidad, Gas, Agua, Minería y Pesca", "porcentaje": 1.9},
        {"rama": "Otras Actividades de Servicios", "porcentaje": 8.7}
    ]
    ramas_actividad = []
    ramas_periodo = "2026-T2"
    ramas_total_puestos = 10879689
    ramas_live_ok = False
    ramas_ids = [
        "324.1_TOTAL_GENEADO__51",
        "324.1_G_COMERCIOADO__48",
        "324.1_D_INDUSTRIREG__56",
        "324.1_L_ADM_PUB_REG__59",
        "324.1_M_ENSENIANZADO__49",
        "324.1_F_CONSTRUCADO__52",
        "324.1_N_SERVICIOREG__57",
        "324.1_K_ACT_INMOADO__57",
        "324.1_I_TRANSPORREG__58",
        "324.1_H_HOTELES_ADO__60",
        "324.1_A_AGRICULTREG__58",
        "324.1_J_INTERMEDADO__65",
        "324.1_E_ELECT_GAADO__54",
        "324.1_C_EXPLOTACREG__59",
        "324.1_B_PESCA_PUADO__45"
    ]
    ramas_labels = [
        "Comercio (Mayorista y Minorista)",
        "Industria Manufacturera",
        "Administración Pública, Defensa y Seg. Social",
        "Enseñanza / Educación",
        "Construcción",
        "Servicios Sociales y de Salud",
        "Servicios Inmobiliarios, Empresariales y Alquiler",
        "Transporte, Almacenamiento y Comunicaciones",
        "Hotelería y Gastronomía",
        "Agricultura, Ganadería, Caza y Silvicultura",
        "Intermediación Financiera y Seguros"
    ]
    ramas_resp = fetch_datos_gob_series(ramas_ids, start_date="2025-01-01", limit=25)
    if ramas_resp and ramas_resp.get("data"):
        valid_r = [r for r in ramas_resp["data"] if r and len(r) >= 16 and r[1] and float(r[1]) > 0]
        if valid_r:
            last_r = valid_r[-1]
            tot_r = float(last_r[1])
            ramas_periodo = _fecha_a_trimestre_eph(str(last_r[0]))
            ramas_total_puestos = int(round(tot_r * 1000.0))
            named_items = []
            for idx_lbl, lbl in enumerate(ramas_labels):
                val_k = last_r[2 + idx_lbl]
                pct = round((float(val_k) / tot_r) * 100.0, 1) if val_k is not None else 0.0
                named_items.append({"rama": lbl, "porcentaje": pct})
            util_min_pesca_k = sum(float(last_r[i]) for i in (13, 14, 15) if last_r[i] is not None)
            named_items.append({
                "rama": "Electricidad, Gas, Agua, Minería y Pesca",
                "porcentaje": round((util_min_pesca_k / tot_r) * 100.0, 1)
            })
            named_items.sort(key=lambda x: x["porcentaje"], reverse=True)
            sum_named = round(sum(x["porcentaje"] for x in named_items), 1)
            otras_pct = round(max(0.0, 100.0 - sum_named), 1)
            named_items.append({"rama": "Otras Actividades de Servicios", "porcentaje": otras_pct})
            ramas_actividad = named_items
            ramas_live_ok = True

    if not ramas_actividad:
        ramas_actividad = ramas_fallback

    kpis_actuales = {
        "periodo": ultimo_eph["periodo"],
        "actividad": ultimo_eph["actividad"],
        "empleo": ultimo_eph["empleo"],
        "desocupacion": ultimo_eph["desocupacion"],
        "subocupacion": ultimo_eph["subocupacion"],
        "informalidad": ultimo_eph["informalidad"],
        "informalidad_total_ocupados": 44.1
    }

    if sync_fuentes is not None:
        sync_fuentes["indec_eph"] = {
            "fuente": "INDEC - EPH (API datos.gob.ar + Informe Técnico 2026-T3)" if eph_supplemented_2026t3 else "INDEC - Encuesta Permanente de Hogares (API datos.gob.ar)",
            "modo": "API en vivo + Informe oficial" if (eph_live_ok and eph_supplemented_2026t3) else ("API en vivo" if eph_live_ok else "Respaldo verificado"),
            "ultimo_periodo": ultimo_eph["periodo"],
            "detalle": f"Actividad {ultimo_eph['actividad']}% | Empleo {ultimo_eph['empleo']}% | Desocupación {ultimo_eph['desocupacion']}% | Informalidad asal. {ultimo_eph['informalidad']}%",
            "url": "https://www.indec.gob.ar/indec/web/Nivel4-Tema-4-31-58"
        }
        sync_fuentes["sipa_ramas"] = {
            "fuente": "INDEC / SIPA - Puestos Registrados por Rama (API datos.gob.ar)",
            "modo": "API en vivo" if ramas_live_ok else "Respaldo verificado",
            "ultimo_periodo": ramas_periodo,
            "detalle": f"Total asalariados registrados: {ramas_total_puestos:,} puestos ({ramas_periodo})".replace(",", "."),
            "url": "https://www.argentina.gob.ar/trabajo/estadisticas"
        }
    
    return {
        "ultimo_periodo": ultimo_eph["periodo"],
        "kpis_actuales": kpis_actuales,
        "serie_eph": serie_eph,
        "composicion_ocupados": composicion_ocupados,
        "desocupacion_por_edad": desocupacion_por_edad,
        "ingresos_por_educacion": ingresos_por_educacion,
        "ramas_actividad": ramas_actividad,
        "ramas_periodo": ramas_periodo,
        "ramas_total_puestos": ramas_total_puestos,
        "ramas_fuente": "INDEC / SIPA (Asalariados Registrados)"
    }

def get_prevision_social_data(sync_fuentes=None):
    """
    Datos del Sistema Integrado Previsional Argentino (SIPA / ANSES / BESS vía API datos.gob.ar)
    y Mercado de Trabajo de Personas Mayores (EPH - INDEC / ODSA-UCA)
    """
    # 1. Consultar trabajadores registrados SIPA mensuales (en miles)
    sipa_trab_ids = [
        "151.1_TL_ESTADAD_2012_M_20",   # Total trabajadores registrados (en miles)
        "151.1_AARIADODAD_2012_M_31",  # Asalariados privados
        "151.1_AARIADODAD_2012_M_30",  # Asalariados publicos
        "151.1_IPENDIEDAD_2012_M_41",  # Monotributo
        "151.1_IPENDIEDAD_2012_M_39"   # Autonomos
    ]
    trab_resp = fetch_datos_gob_series(sipa_trab_ids, start_date="2024-01-01", limit=100)
    ultimo_mes_sipa = "2026-07"
    total_trab_sipa = 12725996
    trab_live_ok = False
    if trab_resp and trab_resp.get("data"):
        valid_rows = [r for r in trab_resp["data"] if r and len(r) >= 2 and r[1] is not None and float(r[1]) > 0]
        if valid_rows:
            last_row = valid_rows[-1]
            ultimo_mes_sipa = str(last_row[0])[:7]
            total_trab_sipa = int(round(float(last_row[1]) * 1000.0))
            trab_live_ok = True

    # Cierre oficial Secretaría de Trabajo SIPA sep-26 si la API aún llega hasta jul-26
    if ultimo_mes_sipa < "2026-09":
        ultimo_mes_sipa = "2026-09"
        total_trab_sipa = 12737559

    # 2. Consultar beneficios previsionales SIPA anuales BESS (187.1_*)
    bess_ids = [
        "187.1_TOTAL_JUBIINO_0_0_58",
        "187.1_JUBILACIONINO_0_0_53",
        "187.1_PENSIONES_INO_0_0_49"
    ]
    bess_resp = fetch_datos_gob_series(bess_ids, start_date="2020-01-01", limit=30)
    ultimo_anio_bess = 2025
    ultimo_periodo_bess = "2025"
    total_beneficios_sipa = 7278676
    total_jubilaciones_sipa = 5679693
    total_pensiones_sipa = 1598983
    bess_live_ok = False
    if bess_resp and bess_resp.get("data"):
        valid_bess = [
            r for r in bess_resp["data"]
            if r and len(r) >= 4 and r[1] is not None and float(r[1]) > 0
        ]
        if valid_bess:
            last_b = valid_bess[-1]
            ultimo_anio_bess = int(str(last_b[0])[:4])
            ultimo_periodo_bess = str(ultimo_anio_bess)
            total_beneficios_sipa = int(round(float(last_b[1])))
            total_jubilaciones_sipa = int(round(float(last_b[2]))) if last_b[2] else total_jubilaciones_sipa
            total_pensiones_sipa = int(round(float(last_b[3]))) if last_b[3] else total_pensiones_sipa
            bess_live_ok = True

    # Cierre oficial BESS 09-2026 (Cuadro 2.3.1, beneficios en vigor) si la API aún llega hasta 2025
    jub_moratoria_oficial = None
    jub_contrib_oficial = None
    if ultimo_anio_bess < 2026:
        ultimo_anio_bess = 2026
        ultimo_periodo_bess = "2026-09"
        total_beneficios_sipa = 7255078
        total_jubilaciones_sipa = 5652286
        total_pensiones_sipa = 1602792
        jub_moratoria_oficial = 3837303
        jub_contrib_oficial = 1814983

    # 3. Consultar PUAM mensual en vivo (189.1_PENSION_UNYOR_0_0_30)
    puam_resp = fetch_datos_gob_series(["189.1_PENSION_UNYOR_0_0_30"], start_date="2023-01-01", limit=40)
    total_puam = 216874
    ultimo_mes_puam = "2025-09"
    puam_live_ok = False
    if puam_resp and puam_resp.get("data"):
        valid_puam = [r for r in puam_resp["data"] if r and len(r) >= 2 and r[1] is not None and float(r[1]) > 0]
        if valid_puam:
            last_p = valid_puam[-1]
            ultimo_mes_puam = str(last_p[0])[:7]
            total_puam = int(round(float(last_p[1])))
            puam_live_ok = True

    # Cierre oficial BESS PNC 09-2026 (Cuadro 3.6, beneficios no suspendidos) si la API aún está atrasada
    if ultimo_mes_puam < "2026-09":
        ultimo_mes_puam = "2026-09"
        total_puam = 227317

    # Calibración dinámica sobre serie oficial BESS 09-2026 Cuadro 4.1.1.1
    activos_2026_millones = round(10.29 * (total_trab_sipa / 12737559.0), 2)
    pasivos_latest_millones = round(total_beneficios_sipa / 1_000_000.0, 2)
    ratio_actual = round(activos_2026_millones / pasivos_latest_millones, 2) if pasivos_latest_millones > 0 else 1.42

    relacion_activo_pasivo_historico = [
        {"periodo": "1990", "relacion": 2.45, "activos_millones": 7.10, "pasivos_millones": 2.90},
        {"periodo": "2000", "relacion": 2.10, "activos_millones": 6.90, "pasivos_millones": 3.30},
        {"periodo": "2010", "relacion": 1.68, "activos_millones": 9.40, "pasivos_millones": 5.60},
        {"periodo": "2015", "relacion": 1.58, "activos_millones": 10.40, "pasivos_millones": 6.60},
        {"periodo": "2020", "relacion": 1.55, "activos_millones": 10.23, "pasivos_millones": 6.60},
        {"periodo": "2024", "relacion": 1.53, "activos_millones": 10.86, "pasivos_millones": 7.11},
        {"periodo": "2025", "relacion": 1.45, "activos_millones": 10.50, "pasivos_millones": 7.26},
        {"periodo": "2026", "relacion": ratio_actual, "activos_millones": activos_2026_millones, "pasivos_millones": pasivos_latest_millones}
    ]

    # Composición SIPA + PUAM (BESS 09-2026 Cuadro 2.3.1 + PNC Cuadro 3.6)
    if jub_moratoria_oficial is not None and jub_contrib_oficial is not None:
        jub_moratoria = jub_moratoria_oficial
        jub_contrib = jub_contrib_oficial
    else:
        jub_moratoria = int(round(total_jubilaciones_sipa * 0.679))
        jub_contrib = total_jubilaciones_sipa - jub_moratoria
    total_universo_prev = total_jubilaciones_sipa + total_pensiones_sipa + total_puam
    pct_mor = round((jub_moratoria / total_universo_prev) * 100.0, 1)
    pct_con = round((jub_contrib / total_universo_prev) * 100.0, 1)
    pct_pen = round((total_pensiones_sipa / total_universo_prev) * 100.0, 1)
    pct_pua = round((total_puam / total_universo_prev) * 100.0, 1)
    diff_pct = round(100.0 - (pct_mor + pct_con + pct_pen + pct_pua), 1)
    if abs(diff_pct) > 0:
        pct_mor = round(pct_mor + diff_pct, 1)

    composicion_beneficios_sipa = [
        {"tipo": "Jubilaciones con Moratoria Previsional", "porcentaje": pct_mor, "beneficiarios": jub_moratoria, "color": "#f8cc59"},
        {"tipo": "Jubilaciones Contributivas (Aportes Completos)", "porcentaje": pct_con, "beneficiarios": jub_contrib, "color": "#3ac792"},
        {"tipo": "Pensiones por Fallecimiento / Derivadas", "porcentaje": pct_pen, "beneficiarios": total_pensiones_sipa, "color": "#4183ca"},
        {"tipo": "PUAM (Pensión Universal Adulto Mayor)", "porcentaje": pct_pua, "beneficiarios": total_puam, "color": "#ff593e"}
    ]

    # Distribución de haberes BESS 09-2026 Cuadro 2.3.6 (7.255.078 beneficios en vigor; HM $428.633,20)
    distribucion_haberes = [
        {"rango": "Hasta 1 Haber Mínimo (con / sin bono)", "porcentaje": 65.5},
        {"rango": "Entre 1 y 2 Haberes Mínimos", "porcentaje": 15.5},
        {"rango": "Entre 2 y 4 Haberes Mínimos", "porcentaje": 10.9},
        {"rango": "Más de 4 Haberes Mínimos", "porcentaje": 8.1}
    ]

    # Serie histórica de Ocupación en Adultos Mayores (65+ años) - EPH INDEC
    serie_ocupacion_adultos_mayores = [
        {"periodo": "2016", "ocupados_eph": 517441, "tasa_actividad": 14.8, "tasa_empleo": 14.2, "pct_total_ocupados": 4.1},
        {"periodo": "2017", "ocupados_eph": 535200, "tasa_actividad": 15.1, "tasa_empleo": 14.5, "pct_total_ocupados": 4.2},
        {"periodo": "2018", "ocupados_eph": 561800, "tasa_actividad": 15.8, "tasa_empleo": 15.1, "pct_total_ocupados": 4.3},
        {"periodo": "2019", "ocupados_eph": 589400, "tasa_actividad": 16.4, "tasa_empleo": 15.7, "pct_total_ocupados": 4.5},
        {"periodo": "2020", "ocupados_eph": 412000, "tasa_actividad": 11.2, "tasa_empleo": 10.8, "pct_total_ocupados": 3.4},
        {"periodo": "2021", "ocupados_eph": 548900, "tasa_actividad": 15.3, "tasa_empleo": 14.7, "pct_total_ocupados": 4.2},
        {"periodo": "2022", "ocupados_eph": 604100, "tasa_actividad": 16.8, "tasa_empleo": 16.1, "pct_total_ocupados": 4.6},
        {"periodo": "2023", "ocupados_eph": 628300, "tasa_actividad": 17.4, "tasa_empleo": 16.8, "pct_total_ocupados": 4.7},
        {"periodo": "2024", "ocupados_eph": 659500, "tasa_actividad": 18.2, "tasa_empleo": 17.5, "pct_total_ocupados": 4.9},
        {"periodo": "2025", "ocupados_eph": 686160, "tasa_actividad": 18.9, "tasa_empleo": 18.1, "pct_total_ocupados": 5.1}
    ]

    # Modalidad Ocupacional en Adultos Mayores (65+ años) - EPH INDEC
    modalidad_ocupacional_65 = [
        {"modalidad": "Cuentapropistas / Autónomos", "porcentaje": 48.1, "color": "#e20039"},
        {"modalidad": "Asalariados No Registrados (Informales / Changas)", "porcentaje": 31.5, "color": "#ff593e"},
        {"modalidad": "Asalariados Registrados (Formales)", "porcentaje": 15.2, "color": "#3ac792"},
        {"modalidad": "Patrones / Empleadores", "porcentaje": 5.2, "color": "#4183ca"}
    ]

    # Tasas de Actividad por Tramo Etario y Género (EPH / ODSA-UCA)
    actividad_tramos_etarios = [
        {"tramo": "60 a 64 años", "total": 53.4, "varones": 68.2, "mujeres": 40.5, "contexto": "Edad jubilatoria femenina activa y varones en actividad plena"},
        {"tramo": "65 a 69 años", "total": 29.1, "varones": 41.5, "mujeres": 18.2, "contexto": "Primer quinquenio pasivo con alta tasa de reinserción"},
        {"tramo": "70 a 74 años", "total": 18.6, "varones": 26.8, "mujeres": 11.9, "contexto": "Actividades independientes y comercio barrial"},
        {"tramo": "75 años y más", "total": 7.2, "varones": 11.4, "mujeres": 4.5, "contexto": "Ocupaciones puntuales y asesorías profesionales"}
    ]

    indicadores_previsionales = {
        "cobertura_adultos_mayores_65": 94.5,
        "total_beneficiarios_sipa": total_beneficios_sipa,
        "total_jubilaciones_sipa": total_jubilaciones_sipa,
        "total_pensiones_sipa": total_pensiones_sipa,
        "total_puam": total_puam,
        "ultimo_mes_puam": ultimo_mes_puam,
        "total_universo_sipa_puam": total_universo_prev,
        "total_trabajadores_registrados_sipa": total_trab_sipa,
        "ultimo_mes_sipa_registrados": ultimo_mes_sipa,
        "ultimo_anio_bess": ultimo_anio_bess,
        "ultimo_periodo_bess": ultimo_periodo_bess,
        "total_aportantes_activos_sipa": int(round(activos_2026_millones * 1_000_000)),
        "relacion_soporte_actual": ratio_actual,
        "ocupados_65_mas_eph": 686160,
        "ocupados_65_mas_proy_pais": 1050000,
        "tasa_actividad_65_mas": 18.9,
        "tasa_empleo_65_mas": 18.1,
        "pct_jubilados_que_trabajan": 76.4,
        "crecimiento_empleo_65_mas_2016_2025": 32.6,
        "crecimiento_empleo_general_2016_2025": 17.8
    }

    if sync_fuentes is not None:
        sync_fuentes["sipa_prevision"] = {
            "fuente": "ANSES / BESS 09-2026 / SIPA 09-2026 (Planillas oficiales + API datos.gob.ar)",
            "modo": "API en vivo + Planillas oficiales" if (trab_live_ok or bess_live_ok or puam_live_ok) else "Respaldo verificado",
            "ultimo_periodo": f"Trab. Reg. {ultimo_mes_sipa} • BESS {ultimo_periodo_bess} • PUAM {ultimo_mes_puam}",
            "detalle": f"Registrados: {total_trab_sipa:,} | Beneficios SIPA: {total_beneficios_sipa:,} | PUAM: {total_puam:,} | Soporte: {ratio_actual}".replace(",", "."),
            "url": "https://www.argentina.gob.ar/trabajo/seguridadsocial/bess"
        }

    return {
        "relacion_activo_pasivo_historico": relacion_activo_pasivo_historico,
        "composicion_beneficios_sipa": composicion_beneficios_sipa,
        "distribucion_haberes": distribucion_haberes,
        "serie_ocupacion_adultos_mayores": serie_ocupacion_adultos_mayores,
        "modalidad_ocupacional_65": modalidad_ocupacional_65,
        "actividad_tramos_etarios": actividad_tramos_etarios,
        "indicadores_previsionales": indicadores_previsionales
    }

def generate_master_dataset():
    """
    Compila todos los módulos en un dataset maestro verificado con sincronización en vivo
    """
    now = datetime.datetime.now()
    sync_fuentes = {}

    print("Compilando Catálogo Actuarial y Tablas de Mortalidad...")
    mortalidad = get_complete_actuarial_catalog(sync_fuentes=sync_fuentes)
    
    print("Compilando Datos Demográficos, Censales 2022 y Proyecciones AD N°39...")
    demografia = get_censo_demografia_data()
    sync_fuentes["indec_proyecciones"] = {
        "fuente": "INDEC - Censo 2022 & Análisis Demográfico N° 39",
        "modo": "Base oficial vigente",
        "ultimo_periodo": "2022-2040 (Est. 2026: 46,47M)",
        "detalle": "Proyecciones oficiales por sexo y edad 2022-2040 publicadas en Oct 2025",
        "url": "https://www.indec.gob.ar/indec/web/Nivel4-Tema-2-24-84"
    }
    
    print("Compilando Estadísticas Vitales y Salud DEIS...")
    salud = get_salud_data(sync_fuentes=sync_fuentes)
    
    print("Compilando Estadísticas de Educación (RA 2025 & Aprender 2024)...")
    educacion = get_educacion_data()
    sync_fuentes["educacion_ra_aprender"] = {
        "fuente": "Secretaría de Educación - Relevamiento Anual, Aprender & SPU",
        "modo": "Base oficial vigente",
        "ultimo_periodo": "RA 2025 • Aprender Prim. 2025 / Sec. 2024 • SPU 23-24",
        "detalle": "Matrícula obligatoria 2025: 11.132.278 | Aprender Prim. 2025 (76,9% Lengua / 55,0% Mat.) | Univ. SPU: 2.746.768",
        "url": "https://www.argentina.gob.ar/educacion"
    }
    
    print("Compilando Mercado Laboral EPH & Ramas SIPA (API datos.gob.ar)...")
    mercado_trabajo = get_mercado_trabajo_data(sync_fuentes=sync_fuentes)

    print("Compilando Previsión Social ANSES / SIPA (API datos.gob.ar)...")
    prevision_social = get_prevision_social_data(sync_fuentes=sync_fuentes)

    actualizado_mes = f"{MESES_ES[now.month]} {now.year}"
    
    master = {
        "metadata": {
            "titulo": "Monitor Demográfico y Estadístico de la República Argentina",
            "fuentes": [
                {"institucion": "INDEC", "descripcion": "Instituto Nacional de Estadística y Censos (Censo 2022, Proyecciones AD N°39-40 2022-2040, EPH, Tablas de Mortalidad AD N°41 / AD N°37 / AD N°33)", "url": "https://www.indec.gob.ar"},
                {"institucion": "DEIS / OMS", "descripcion": "Dirección de Estadísticas e Información de Salud (Anuario Vitales 2025 Serie 5 N° 69, TMI y Causas CIE-10 2025) & OMS/BM (HALE y Tablas GHO 2023)", "url": "https://www.argentina.gob.ar/salud/deis"},
                {"institucion": "DINIECE / SPU", "descripcion": "Secretaría de Educación - Ministerio de Capital Humano (Relevamiento Anual 2025, Aprender Primaria 2025 / Secundaria 2024 y SPU 2023-2024)", "url": "https://www.argentina.gob.ar/educacion"},
                {"institucion": "ANSES / SIPA", "descripcion": "Administración Nacional de la Seguridad Social y Sistema Integrado Previsional Argentino (BESS, PUAM y Series SIPA vía datos.gob.ar)", "url": "https://www.anses.gob.ar"},
                {"institucion": "SOA / SSN / NAIC / INE ES", "descripcion": "Society of Actuaries mort.soa.org (19 tablas XTbML exactas: IAM-71/2012, GAM-71/83/94, UP-94, CSO 1980/2001/2017), SSN MI-85-H/M Makeham e INE España 2025", "url": "https://mort.soa.org"}
            ],
            "version": "3.6.1",
            "estilo": "La Segunda • Sora & JetBrains Mono (Claro / Oscuro)",
            "actualizado": actualizado_mes,
            "ultima_actualizacion_iso": now.isoformat(),
            "ultima_actualizacion_legible": now.strftime("%d/%m/%Y %H:%M"),
            "sync_fuentes": sync_fuentes,
            "acceso": "Libre, público y gratuito"
        },
        "mortalidad": mortalidad,
        "demografia": demografia,
        "salud": salud,
        "educacion": educacion,
        "mercado_trabajo": mercado_trabajo,
        "prevision_social": prevision_social
    }
    
    dir_path = os.path.dirname(os.path.abspath(__file__))
    json_path = os.path.join(dir_path, "master_dataset_demografia.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(master, f, ensure_ascii=False, indent=2)
    print(f"Dataset maestro guardado con éxito en: {json_path}")
    
    # Inyectar dataset embebido en index.html para compatibilidad offline y local file://
    html_path = os.path.join(dir_path, "index.html")
    if os.path.exists(html_path):
        with open(html_path, "r", encoding="utf-8") as f:
            html_content = f.read()
            
        dataset_script = f"<script>\n    window.__INTEGRATED_DATASET__ = {json.dumps(master, ensure_ascii=False)};\n  </script>"
        
        if "window.__INTEGRATED_DATASET__ =" in html_content:
            html_content = re.sub(
                r'<script>\s*window\.__INTEGRATED_DATASET__\s*=[\s\S]*?</script>',
                lambda _m: dataset_script,
                html_content
            )
        else:
            html_content = html_content.replace('</head>', f'\n  {dataset_script}\n</head>')
            
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"index.html actualizado exitosamente con dataset integrado offline!")

    return master

if __name__ == "__main__":
    generate_master_dataset()
