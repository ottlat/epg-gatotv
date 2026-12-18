#!/usr/bin/env python3
"""Genera XMLTV desde la guía completa de GatoTV.

NOTA: GatoTV puede cambiar su HTML. El scraper valida que encuentre canales
y programas antes de reemplazar los archivos publicados.
"""
from __future__ import annotations

import gzip
import html
import os
import re
import sys
import tempfile
from datetime import datetime, date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from lxml import etree

BASE_URL = "https://www.gatotv.com"
GUIDE_URL = f"{BASE_URL}/guia_tv/completa"
TZ_NAME = os.getenv("EPG_TIMEZONE", "America/Lima")
TZ = ZoneInfo(TZ_NAME)
OUT = Path("public")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; GatoTV-EPG/1.0; +https://github.com/)",
    "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
}
TIME_RE = re.compile(r"(?<!\d)(\d{1,2}:\d{2})\s*(a\.?\s*m\.?|p\.?\s*m\.?)?", re.I)


def get_soup(url: str) -> BeautifulSoup:
    response = requests.get(url, headers=HEADERS, timeout=45)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(value or "")).strip()


def page_date(soup: BeautifulSoup) -> date:
    # El encabezado de GatoTV suele decir: "Horarios de programación para el ..."
    heading = soup.find(string=re.compile(r"Horarios de programación para el", re.I))
    if heading:
        text = clean(str(heading))
        # Primero se intenta con fechas en español; si el sitio cambia el formato,
        # se usa la fecha local actual como respaldo.
        months = {
            "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
            "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9,
            "octubre": 10, "noviembre": 11, "diciembre": 12,
        }
        m = re.search(r"(\d{1,2}) de ([a-záéíóú]+) de (\d{4})", text, re.I)
        if m:
            month = months.get(m.group(2).lower())
            if month:
                return date(int(m.group(3)), month, int(m.group(1)))
    return datetime.now(TZ).date()


def parse_clock(value: str, day: date) -> datetime | None:
    value = clean(value).lower().replace(".", "")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(am|pm)?", value)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    suffix = m.group(3)
    if suffix == "pm" and hour != 12:
        hour += 12
    elif suffix == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def find_channel_rows(soup: BeautifulSoup):
    # Selectores documentados históricamente en la plantilla de GatoTV:
    # tr.tbl_EPG_row, div_program_title_on_channel y tbl_EPG_TimesColumn.
    rows = soup.select("tr.tbl_EPG_row")
    if rows:
        return rows
    return soup.select("tr[class*='EPG_row']")


def scrape():
    soup = get_soup(GUIDE_URL)
    guide_day = page_date(soup)
    rows = find_channel_rows(soup)
    if not rows:
        raise RuntimeError("GatoTV no devolvió filas tbl_EPG_row; probablemente cambió su HTML.")

    root = etree.Element("tv", attrib={"source-info-name": "GatoTV", "generator-info-name": "epg-gatotv"})
    channel_count = 0
    programme_count = 0
    seen_channels = set()

    for row in rows:
        link = row.select_one("a[href*='/canal/']")
        if not link:
            continue
        channel_name = clean(link.get("title") or link.get_text(" ", strip=True))
        channel_url = urljoin(BASE_URL, link.get("href", ""))
        if not channel_name or channel_url in seen_channels:
            continue
        seen_channels.add(channel_url)

        channel_id = re.sub(r"[^a-z0-9]+", ".", channel_name.lower()).strip(".")
        if not channel_id:
            continue

        ch = etree.SubElement(root, "channel", id=channel_id)
        etree.SubElement(ch, "display-name").text = channel_name

        # La página completa contiene una parrilla resumida. Para obtener horarios
        # exactos se consulta la ficha individual del canal, donde GatoTV publica
        # las filas con hora de inicio/fin y título.
        try:
            detail_url = channel_url.rstrip("/") + "/" + guide_day.strftime("%Y-%m-%d")
            detail = get_soup(detail_url)
        except requests.RequestException:
            continue

        detail_rows = detail.select("tr.tbl_EPG_row, tr[class*='EPG_row']")
        for item in detail_rows:
            title_node = item.select_one(".div_program_title_on_channel")
            if not title_node:
                continue
            title = clean(title_node.get_text(" ", strip=True))
            if not title:
                continue

            time_nodes = item.select(".tbl_EPG_TimesColumn, .tbl_EPG_TimesColumnOutOfSchedule")
            times = [clean(node.get_text(" ", strip=True)) for node in time_nodes]
            times = [t for t in times if t]
            if len(times) < 2:
                # Fallback: toma las horas visibles en el texto de la fila.
                times = [m.group(0) for m in TIME_RE.finditer(item.get_text(" ", strip=True))]
            if len(times) < 2:
                continue

            start = parse_clock(times[0], guide_day)
            stop = parse_clock(times[1], guide_day)
            if not start or not stop:
                continue
            if stop <= start:
                stop += timedelta(days=1)

            # Evita programas sin intervalo temporal razonable.
            if stop - start > timedelta(hours=12):
                continue

            programme = etree.SubElement(
                root, "programme",
                start=start.strftime("%Y%m%d%H%M%S %z"),
                stop=stop.strftime("%Y%m%d%H%M%S %z"),
                channel=channel_id,
            )
            etree.SubElement(programme, "title", lang="es").text = title
            subtitle = item.select_one(".div_episode_programa_on_channel")
            if subtitle:
                subtitle_text = clean(subtitle.get_text(" ", strip=True))
                if subtitle_text and subtitle_text != title:
                    etree.SubElement(programme, "sub-title", lang="es").text = subtitle_text
            programme_count += 1

        channel_count += 1

    if channel_count == 0 or programme_count == 0:
        raise RuntimeError(
            f"Extracción insuficiente: {channel_count} canales y {programme_count} programas. "
            "No se publicará un XML vacío; revisa los selectores del scraper."
        )

    xml_bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
    # Validación XML antes de publicar.
    etree.fromstring(xml_bytes)
    OUT.mkdir(parents=True, exist_ok=True)

    with tempfile.NamedTemporaryFile(dir=OUT, delete=False) as tmp:
        tmp.write(xml_bytes)
        temp_xml = Path(tmp.name)
    temp_xml.replace(OUT / "epg.xml")

    with tempfile.NamedTemporaryFile(dir=OUT, delete=False) as tmp:
        with gzip.GzipFile(fileobj=tmp, mode="wb", mtime=0) as gz:
            gz.write(xml_bytes)
        temp_gz = Path(tmp.name)
    temp_gz.replace(OUT / "epg.xml.gz")

    print(f"EPG creada: {channel_count} canales, {programme_count} programas, fecha {guide_day}, zona {TZ_NAME}.")


if __name__ == "__main__":
    try:
        scrape()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
