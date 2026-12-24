import os
import json
import time
import re
from datetime import datetime
import zoneinfo
import gspread
from google.oauth2.service_account import Credentials
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup

print("Iniciando scraper de JapanMotion...")

# 1. Autenticación con Google Sheets
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

gcp_key = os.environ.get("GCP_SA_KEY")
if not gcp_key:
    raise ValueError("No se encontró GCP_SA_KEY en los Secrets de GitHub.")

credentials_info = json.loads(gcp_key)
credentials = Credentials.from_service_account_info(credentials_info, scopes=SCOPES)
client = gspread.authorize(credentials)

SPREADSHEET_ID = "1JKs0R5aFs4uWMBFDAuVtf2-hDDYd87ZkibTqFV600Rs"
NOMBRE_PESTANA = "JPM"

def abrir_sheet_con_reintento(spreadsheet_id, nombre_pestana=None, max_intentos=5):
    for intento in range(1, max_intentos + 1):
        try:
            doc = client.open_by_key(spreadsheet_id)
            if nombre_pestana:
                try:
                    return doc.worksheet(nombre_pestana)
                except Exception:
                    return doc.add_worksheet(title=nombre_pestana, rows=1000, cols=10)
            return doc.sheet1
        except gspread.exceptions.APIError as e:
            code = getattr(e.response, "status_code", None)
            if code in [500, 502, 503, 504] and intento < max_intentos:
                espera = intento * 5
                print(f"Aviso: Google API error {code}. Reintentando en {espera}s ({intento}/{max_intentos})...")
                time.sleep(espera)
            else:
                raise e

sheet = abrir_sheet_con_reintento(SPREADSHEET_ID, NOMBRE_PESTANA)
dias_mapa = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]

# 2. Scraping Web apuntando a la sección de Horarios
url = "https://www.japanmotion.com/horarios"
print(f"Navegando a {url}...")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(
        timezone_id="America/Argentina/Buenos_Aires",
        viewport={"width": 1280, "height": 800},
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )
    page = context.new_page()
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(6000)

    for _ in range(3):
        page.evaluate("window.scrollBy(0, 800)")
        page.wait_for_timeout(1000)

    html_content = page.content()
    browser.close()

# 3. Extracción y Separación de Título vs Descripción
soup = BeautifulSoup(html_content, "html.parser")
bloques = soup.find_all("article")
if not bloques:
    bloques = soup.find_all(["div", "tr", "li"], class_=re.compile(r'item|card|program|schedule|show|event', re.I))

print(f"Bloques HTML encontrados: {len(bloques)}")

tz_local = zoneinfo.ZoneInfo("America/Argentina/Buenos_Aires")
indice_dia = datetime.now(tz_local).weekday()

programas_raw = []

for b in bloques:
    texto_completo = re.sub(r'\s+', ' ', b.get_text(" ", strip=True)).strip()
    if not texto_completo or len(texto_completo) < 5:
        continue

    # Extraer hora de inicio
    match_h = re.search(r'\b(\d+:\d+)\b', texto_completo)
    if not match_h:
        continue
    hora_ini = match_h.group(1).zfill(5)

    # Limpiar "Al aire" y textos de UI / botones en cualquier parte del bloque
    texto_limpio = re.sub(r'\bal\s+aire\b[\s\.\:\-–·]*', '', texto_completo, flags=re.I)
    texto_limpio = re.sub(r'\b(Agendar|Google Calendar|Descargar|\.ics)\b', '', texto_limpio, flags=re.I)
    texto_limpio = re.sub(r'\s+', ' ', texto_limpio).strip()

    # Separar usando "Horario HH:MM – HH:MM Episodio ..."
    match_sep = re.search(
        r'^(?:Al\s+aire\.?\s+)?(?:Programa\s+)?(.+?)\s+Horario\s+\d+:\d+\s*.\s*\d+:\d+\s+(?:Episodio\s+)?(.*)$',
        texto_limpio,
        flags=re.I
    )

    if match_sep:
        titulo = match_sep.group(1).strip()
        descripcion = match_sep.group(2).strip()
    else:
        titulo = texto_limpio
        descripcion = ""

    # Limpiar hora inicial, "Programa" y "Al aire" del título
    titulo = re.sub(r'^\d+:\d+\s*', '', titulo)
    titulo = re.sub(r'\bPrograma\b\s*', '', titulo, flags=re.I)
    titulo = re.sub(r'\bal\s+aire\b[\s\.\:\-–·]*', '', titulo, flags=re.I)
    titulo = re.sub(r'\s+', ' ', titulo).strip()

    # Si es película (no empieza con Ep o Episodio) y contiene "Sinopsis", dejar solo el texto posterior
    desc_limpia = descripcion.lstrip()
    if "sinopsis" in desc_limpia.lower() and not re.match(r'^(Ep\.?|Episodio)\b', desc_limpia, re.I):
        descripcion = re.split(r'\bsinopsis\b\s*:?\s*', desc_limpia, maxsplit=1, flags=re.I)[1].strip()

    if programas_raw and programas_raw[-1]["inicio"] == hora_ini and programas_raw[-1]["programa"] == titulo:
        continue

    programas_raw.append({
        "inicio": hora_ini,
        "programa": titulo,
        "descripcion": descripcion
    })

print(f"Programas válidos parseados: {len(programas_raw)}")

if not programas_raw:
    raise RuntimeError("No se encontraron programas en la página. Se aborta para no borrar la hoja.")

# 4. Formatear grilla EPG
filas_epg = [
    ["Dia", "Inicio", "Fin", "Programa", "Descripcion"]
]

for i in range(len(programas_raw)):
    p_curr = programas_raw[i]
    
    if i > 0:
        hora_prev = programas_raw[i-1]["inicio"]
        hora_curr = p_curr["inicio"]
        if hora_prev >= "20:00" and hora_curr < "06:00":
            indice_dia = (indice_dia + 1) % 7

    dia_nombre = dias_mapa[indice_dia]

    if i < len(programas_raw) - 1:
        fin = programas_raw[i+1]["inicio"]
    else:
        fin = programas_raw[0]["inicio"]

    filas_epg.append([dia_nombre, p_curr["inicio"], fin, p_curr["programa"], p_curr["descripcion"]])

# 5. Volcar en Google Sheets
sheet.clear()
sheet.update(range_name='A1', values=filas_epg)
print(f"¡Éxito! Se actualizaron {len(filas_epg)-1} registros desde /horarios en JapanMotion (pestaña {NOMBRE_PESTANA}).")
