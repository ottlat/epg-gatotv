#!/usr/bin/env python3
"""Genera XMLTV desde las fichas de programación de GatoTV."""
from __future__ import annotations

import gzip
import html
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from lxml import etree

BASE_URL = "https://www.gatotv.com"
GUIDE_URL = f"{BASE_URL}/guia_tv/completa"
TZ_NAME = os.getenv("EPG_TIMEZONE", "America/Lima")
TZ = ZoneInfo(TZ_NAME)
# GatoTV mezcla señales regionales. Las fichas identificadas por país se
# interpretan en la zona horaria de esa señal y luego se convierten a Perú.
# Los canales sin país explícito se dejan en la referencia de Perú: no se
# inventa un desfase para señales panregionales o ambiguas.
COUNTRY_TIMEZONES = {
    "chile": "America/Santiago",
    "mexico": "America/Mexico_City",
    "méxico": "America/Mexico_City",
    "colombia": "America/Bogota",
    "peru": "America/Lima",
    "perú": "America/Lima",
    "ecuador": "America/Guayaquil",
    "panama": "America/Panama",
    "panamá": "America/Panama",
    "venezuela": "America/Caracas",
    "bolivia": "America/La_Paz",
    "argentina": "America/Argentina/Buenos_Aires",
    "uruguay": "America/Montevideo",
    "paraguay": "America/Asuncion",
    "brasil": "America/Sao_Paulo",
    "brazil": "America/Sao_Paulo",
    "costa rica": "America/Costa_Rica",
    "guatemala": "America/Guatemala",
    "honduras": "America/Tegucigalpa",
    "nicaragua": "America/Managua",
    "el salvador": "America/El_Salvador",
    "cuba": "America/Havana",
    "puerto rico": "America/Puerto_Rico",
    "republica dominicana": "America/Santo_Domingo",
    "república dominicana": "America/Santo_Domingo",
    "espana": "Europe/Madrid",
    "españa": "Europe/Madrid",
}
OUT = Path("public")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; GatoTV-EPG/1.0; +https://github.com/ottlat/epg-gatotv)",
    "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
}
CLOCK_RE = re.compile(r"^\s*(\d{1,2}:\d{2})\s+(\d{1,2}:\d{2})\s+(.+?)\s*$")


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value or "")).strip()


def get_soup(url: str) -> BeautifulSoup:
    response = requests.get(url, headers=HEADERS, timeout=40)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def parse_clock(value: str, day: date, source_tz: ZoneInfo = TZ) -> datetime | None:
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", clean(value))
    if not match:
        return None
    hour, minute = map(int, match.groups())
    if hour > 23 or minute > 59:
        return None
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=source_tz)


def timezone_for_channel(name: str) -> ZoneInfo:
    """Devuelve la zona regional solo cuando el nombre identifica un país."""
    normalized = clean(name).casefold()
    for country in sorted(COUNTRY_TIMEZONES, key=len, reverse=True):
        if re.search(rf"(?:^|[\\s(]){re.escape(country)}\\)?$", normalized):
            return ZoneInfo(COUNTRY_TIMEZONES[country])
    return TZ


def get_guide_day(soup: BeautifulSoup) -> date:
    heading = soup.find(string=re.compile(r"Horarios de programación para el", re.I))
    if heading:
        text = clean(str(heading))
        months = {
            "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
            "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9,
            "octubre": 10, "noviembre": 11, "diciembre": 12,
        }
        match = re.search(r"(\d{1,2}) de ([a-záéíóú]+) de (\d{4})", text, re.I)
        if match and months.get(match.group(2).lower()):
            return date(int(match.group(3)), months[match.group(2).lower()], int(match.group(1)))
    return datetime.now(TZ).date()


def get_page_day(soup: BeautifulSoup) -> date | None:
    """Detecta la fecha mostrada en una ficha de canal."""
    months = {
        "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
        "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9,
        "octubre": 10, "noviembre": 11, "diciembre": 12,
    }
    page_text = clean(soup.get_text(" ", strip=True))
    match = re.search(r"(?:lunes|martes|miércoles|miercoles|jueves|viernes|sábado|sabado|domingo)?\s*(\d{1,2}) de ([a-záéíóú]+) de (\d{4})", page_text, re.I)
    if not match:
        return None
    month = months.get(match.group(2).lower())
    if not month:
        return None
    return date(int(match.group(3)), month, int(match.group(1)))


def channel_programmes(url: str, day: date, source_tz: ZoneInfo = TZ) -> tuple[list[tuple[datetime, datetime, str]], str | None]:
    """Lee la programación del texto de la ficha, sin depender de tablas HTML."""
    try:
        soup = get_soup(url)
    except requests.RequestException as exc:
        return [], f"{url}: {exc}"

    actual_day = get_page_day(soup)
    if actual_day and actual_day != day:
        return [], f"FECHA INCORRECTA {url}: se esperaba {day}, la página muestra {actual_day}"

    # GatoTV presenta las filas como bloques de texto, no como elementos <tr>.
    # Al unir el texto visible conservamos el orden y detectamos cada pareja horaria.
    page_text = clean(soup.get_text(" ", strip=True))
    # La página entrega horas en formato de 12 horas: "12:00 AM 1:00 AM".
    # Convertimos cada marca horaria a 24 horas antes de formar los programas.
    clock = r"\d{1,2}:\d{2}"
    ampm = r"(?:AM|PM)?"
    row_re = re.compile(
        rf"(?P<start>{clock})\s*(?P<start_ampm>AM|PM)?\s+"
        rf"(?P<stop>{clock})\s*(?P<stop_ampm>AM|PM)?\s+"
        rf"(?P<title>.*?)"
        rf"(?=(?:{clock}\s*{ampm})\s+(?:{clock}\s*{ampm})\s+|$)",
        re.I | re.S,
    )

    def convert_clock(value: str, meridiem: str | None) -> str | None:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", value)
        if not match:
            return None
        hour, minute = map(int, match.groups())
        if minute > 59:
            return None
        if meridiem:
            if hour < 1 or hour > 12:
                return None
            hour = hour % 12 + (12 if meridiem.upper() == "PM" else 0)
        elif hour > 23:
            return None
        return f"{hour:02d}:{minute:02d}"

    found: list[tuple[datetime, datetime, str]] = []
    for match in row_re.finditer(page_text):
        start_text = convert_clock(match.group("start"), match.group("start_ampm"))
        stop_text = convert_clock(match.group("stop"), match.group("stop_ampm"))
        if not start_text or not stop_text:
            continue
        start = parse_clock(start_text, day, source_tz)
        stop = parse_clock(stop_text, day, source_tz)
        title = clean(match.group("title"))
        if not start or not stop or not title:
            continue
        title = re.sub(r"^(?:Madrugada|Mañana|Tarde|Noche)\s+", "", title, flags=re.I)
        title = clean(title)
        if not title or len(title) > 300:
            continue
        if stop <= start:
            stop += timedelta(days=1)
        if stop - start > timedelta(hours=12):
            continue
        # XMLTV se publica siempre con offsets de la zona de Perú.
        start = start.astimezone(TZ)
        stop = stop.astimezone(TZ)
        found.append((start, stop, title))

    unique = []
    seen = set()
    for item in found:
        key = (item[0], item[1], item[2].casefold())
        if key not in seen:
            seen.add(key)
            unique.append(item)
    if not unique:
        sample = page_text[:700]
        return [], f"SIN HORARIOS {url} | texto recibido ({len(page_text)} caracteres): {sample}"
    return unique, None


def atomic_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        temporary = Path(tmp.name)
    temporary.replace(path)


def scrape() -> None:
    guide = get_soup(GUIDE_URL)
    guide_day = get_guide_day(guide)
    days = [guide_day + timedelta(days=offset) for offset in range(3)]

    channels = []
    seen_urls = set()
    for link in guide.select("a[href*='/canal/']"):
        href = link.get("href", "")
        if not href:
            continue
        url = urljoin(BASE_URL, href).split("#", 1)[0]
        # La guía completa puede enlazar a una ficha con fecha. La normalizamos
        # para consultar expresamente cada uno de los tres días.
        url = re.sub(r"/\d{4}-\d{2}-\d{2}/?$", "", url).rstrip("/")
        name = clean(link.get("title") or link.get_text(" ", strip=True))
        if not name or not url or url in seen_urls:
            continue
        seen_urls.add(url)
        channels.append((name, url))

    if not channels:
        raise RuntimeError("No se encontraron enlaces de canales en la guía completa de GatoTV.")

    print(
        f"Canales encontrados: {len(channels)}. "
        f"Consultando {len(days)} días: {', '.join(str(day) for day in days)}..."
    )

    results: dict[tuple[str, str], dict[date, list[tuple[datetime, datetime, str]]]] = {}
    errors = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {}
        for name, base_url in channels:
            for day in days:
                dated_url = f"{base_url}/{day.isoformat()}"
                future = pool.submit(channel_programmes, dated_url, day, timezone_for_channel(name))
                futures[future] = (name, base_url, day)

        for future in as_completed(futures):
            name, base_url, day = futures[future]
            try:
                programmes, error = future.result()
            except Exception as exc:
                programmes, error = [], f"{base_url}/{day.isoformat()}: {exc}"
            results.setdefault((name, base_url), {})[day] = programmes
            if error:
                errors.append(error)

    # Exigimos una cantidad razonable de datos para CADA día. Si GatoTV falla
    # o aún no publica una fecha, no reemplazamos la EPG válida anterior.
    daily_channels = {day: 0 for day in days}
    daily_programmes = {day: 0 for day in days}
    for (name, base_url), by_day in results.items():
        for day in days:
            count = len(by_day.get(day, []))
            if count:
                daily_channels[day] += 1
                daily_programmes[day] += count

    for day in days:
        print(
            f"Fecha {day}: {daily_channels[day]} canales, "
            f"{daily_programmes[day]} programas."
        )
        if daily_channels[day] < 10 or daily_programmes[day] < 30:
            print(f"Diagnóstico: {len(errors)} fichas con error o sin horarios.", file=sys.stderr)
            for detail in errors[:12]:
                print(f"DIAGNÓSTICO: {detail}", file=sys.stderr)
            raise RuntimeError(
                f"Extracción insuficiente para {day}: {daily_channels[day]} canales "
                f"y {daily_programmes[day]} programas. No se reemplazarán los archivos publicados."
            )

    root = etree.Element(
        "tv",
        attrib={
            "source-info-name": "GatoTV",
            "generator-info-name": "epg-gatotv",
            "generator-info-url": "https://github.com/ottlat/epg-gatotv",
        },
    )
    used_ids = set()
    channel_count = 0
    programme_count = 0

    # Escribimos en orden estable de canal y fecha, no en orden de descarga.
    for name, base_url in channels:
        by_day = results.get((name, base_url), {})
        all_programmes = [
            programme
            for day in days
            for programme in by_day.get(day, [])
        ]
        if not all_programmes:
            continue

        base_id = re.sub(r"[^a-z0-9]+", ".", name.casefold()).strip(".") or "canal"
        channel_id = base_id
        suffix = 2
        while channel_id in used_ids:
            channel_id = f"{base_id}.{suffix}"
            suffix += 1
        used_ids.add(channel_id)

        channel = etree.SubElement(root, "channel", id=channel_id)
        etree.SubElement(channel, "display-name").text = name
        for start, stop, title in all_programmes:
            programme = etree.SubElement(
                root,
                "programme",
                start=start.strftime("%Y%m%d%H%M%S %z"),
                stop=stop.strftime("%Y%m%d%H%M%S %z"),
                channel=channel_id,
            )
            etree.SubElement(programme, "title", lang="es").text = title
            programme_count += 1
        channel_count += 1

    if channel_count < 10 or programme_count < 90:
        raise RuntimeError(
            f"Extracción insuficiente: {channel_count} canales y {programme_count} programas. "
            "No se reemplazarán los archivos publicados."
        )

    xml_bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
    etree.fromstring(xml_bytes)
    OUT.mkdir(parents=True, exist_ok=True)
    atomic_write(OUT / "epg.xml", xml_bytes)

    import io
    compressed = io.BytesIO()
    with gzip.GzipFile(fileobj=compressed, mode="wb", mtime=0) as gz:
        gz.write(xml_bytes)
    atomic_write(OUT / "epg.xml.gz", compressed.getvalue())

    print(
        f"EPG creada correctamente: {channel_count} canales, "
        f"{programme_count} programas, {len(days)} días "
        f"({days[0]} a {days[-1]}), zona {TZ_NAME}."
    )
    if errors:
        print(f"Aviso: {len(errors)} fichas de canal no pudieron consultarse.")


if __name__ == "__main__":
    try:
        scrape()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
