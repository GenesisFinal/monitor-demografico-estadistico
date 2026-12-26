# -*- coding: utf-8 -*-
"""
Script de Chequeo y Actualización Semanal Automática de Fuentes Oficiales:
- INDEC (Calendario de difusión de EPH, Estadísticas Vitales, Proyecciones y Precios)
- DEIS (Ministerio de Salud - Anuarios de Estadísticas Vitales y TMI)
- ANSES / SIPA (Boletín Estadístico de la Seguridad Social y balances previsionales)
- DINIECE (Secretaría de Educación - Relevamiento Anual y Pruebas Aprender)
- SSN (Superintendencia de Seguros de la Nación - Resoluciones de Tablas Actuariales)

Si se detectan novedades o cambios en las series, compila el dataset maestro y realiza el despliegue automático en GitHub Pages.
"""

import json
import os
import sys
import datetime
import subprocess
import urllib.request
import urllib.error
import ssl

try:
    import requests
except ImportError:
    requests = None

def _check_endpoint(url, headers=None, timeout=10, method="HEAD"):
    if requests is not None:
        r = requests.request(method, url, headers=headers or {}, timeout=timeout, allow_redirects=True)
        return r.status_code, r.headers
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.getcode(), resp.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers

FUENTES_ENDPOINTS = {
    "DATOS_GOB_AR_API": ("https://apis.datos.gob.ar/series/api/series/?ids=43.2_ECTAT_0_T_33&limit=1&format=json", "GET"),
    "WORLD_BANK_API": ("https://api.worldbank.org/v2/country/ARG/indicator/SP.DYN.LE00.IN?format=json&per_page=1", "GET"),
    "WHO_GHO_API": ("https://ghoapi.azureedge.net/api/WHOSIS_000002?$filter=SpatialDim%20eq%20'ARG'&$top=1", "GET"),
    "INDEC_CALENDARIO": ("https://www.indec.gob.ar/indec/web/Calendario-Fecha-0", "HEAD"),
    "INDEC_EPH": ("https://www.indec.gob.ar/indec/web/Nivel4-Tema-4-31-58", "HEAD"),
    "DEIS_ESTADISTICAS": ("https://www.argentina.gob.ar/salud/deis", "HEAD"),
    "ANSES_BESS": ("https://www.argentina.gob.ar/trabajo/seguridadsocial/bess", "HEAD"),
    "SSN_CIRCULARES": ("https://www.argentina.gob.ar/ssn", "HEAD"),
    "SOA_MORT_ORG": ("https://mort.soa.org/Export.aspx?Type=xml&TableIdentity=826", "GET"),
    "INE_ESPANA_API": ("https://servicios.ine.es/wstempus/js/ES/DATOS_TABLA/27153?nult=1", "GET")
}

def check_sources_for_updates():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    print(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Iniciando chequeo y sincronización automática de fuentes...")
    headers = {"User-Agent": "Mozilla/5.0"}
    
    status_report = {}
    for name, (url, method) in FUENTES_ENDPOINTS.items():
        try:
            status_code, resp_headers = _check_endpoint(url, headers=headers, timeout=20, method=method)
            status_report[name] = {
                "status_code": status_code,
                "last_modified": resp_headers.get("Last-Modified", "N/A"),
                "etag": resp_headers.get("ETag", "N/A"),
                "ok": status_code == 200
            }
            print(f" -> {name}: Código {status_code} ({status_report[name]['last_modified']})")
        except Exception as e:
            status_report[name] = {"error": str(e), "ok": False}
            print(f" -> {name}: Error al consultar ({e})")

    # Recompilar dataset maestro con ingesta en vivo desde APIs oficiales
    print("Recompilando dataset maestro e index.html con actualizar_demografia.py...")
    subprocess.run([sys.executable, os.path.join(base_dir, "actualizar_demografia.py")], check=True)

    # Leer resumen de sincronización generado en master_dataset_demografia.json
    sync_fuentes = {}
    master_path = os.path.join(base_dir, "master_dataset_demografia.json")
    if os.path.exists(master_path):
        try:
            with open(master_path, "r", encoding="utf-8") as mf:
                master_data = json.load(mf)
                sync_fuentes = master_data.get("metadata", {}).get("sync_fuentes", {})
        except Exception as exc:
            print(f"Aviso: No se pudo leer sync_fuentes de master_dataset_demografia.json: {exc}")

    # Guardar bitácora de chequeo + estado de sincronización en vivo
    log_entry = {
        "fecha_chequeo": datetime.datetime.now().isoformat(),
        "fuentes": status_report,
        "sincronizacion_datos": sync_fuentes
    }
    
    log_path = os.path.join(base_dir, "registro_actualizaciones_fuentes.json")
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(log_entry, f, ensure_ascii=False, indent=2)
    
    print("Chequeo y sincronización completados exitosamente.")
    return True

if __name__ == "__main__":
    check_sources_for_updates()
