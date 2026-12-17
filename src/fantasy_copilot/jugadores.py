import json
import re
import time
from collections.abc import Callable

import requests
from bs4 import BeautifulSoup
from sqlalchemy import text

from fantasy_copilot.bd import crear_motor

_BASE = "https://www.transfermarkt.es"
_CABECERAS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}
_PERFIL_JUGADOR = re.compile(r"/profil/spieler/(\d+)$")
_SEGUNDOS_ENTRE_EQUIPOS = 1
_SEGUNDOS_DE_ESPERA_MAXIMA = 30


class ErrorTransfermarkt(Exception):
    pass


def extraer_jugadores(html: str, equipo: str) -> list[dict]:
    pagina = BeautifulSoup(html, "html.parser")
    jugadores = {}
    for fila in pagina.select("table.items > tbody > tr"):
        enlace = fila.select_one("td.hauptlink a[href]")
        perfil = _PERFIL_JUGADOR.search(enlace["href"]) if enlace else None
        if not perfil or perfil.group(1) in jugadores:
            continue
        celda_posicion = fila.select_one("td.posrela table tr:nth-of-type(2) td")
        posicion = celda_posicion.get_text(strip=True) if celda_posicion else ""
        jugadores[perfil.group(1)] = {
            "id": perfil.group(1),
            "nombre": enlace.get_text(strip=True),
            "posicion": posicion or None,
            "equipo": equipo,
        }
    return list(jugadores.values())


def obtener_jugadores(
    temporada: int,
    *,
    bd_url: str,
    cliente=requests,
    esperar: Callable[[float], None] = time.sleep,
) -> list[dict]:
    """La lista oficial de la temporada, de la base o, si aún no está, de Transfermarkt."""
    motor = crear_motor(bd_url)
    try:
        jugadores = _leer(motor, temporada)
        if not jugadores:
            jugadores = _descargar_lista(temporada, cliente, esperar)
            _guardar(motor, temporada, jugadores)
        return jugadores
    finally:
        motor.dispose()


def _leer(motor, temporada: int) -> list[dict]:
    with motor.connect() as conexion:
        filas = conexion.execute(
            text(
                "SELECT id, nombre, posicion, equipo, equipos FROM jugador "
                "WHERE temporada = :temporada ORDER BY id"
            ),
            {"temporada": temporada},
        ).mappings()
        return [dict(fila) for fila in filas]


def leer_jugadores(bd_url: str, temporada: int) -> list[dict]:
    """La lista oficial guardada de la temporada, sin descargar nada; vacía si no está."""
    motor = crear_motor(bd_url)
    try:
        return _leer(motor, temporada)
    finally:
        motor.dispose()


def _guardar(motor, temporada: int, jugadores: list[dict]) -> None:
    with motor.begin() as conexion:
        conexion.execute(
            text(
                "INSERT INTO jugador (temporada, id, nombre, posicion, equipo, equipos) "
                "VALUES (:temporada, :id, :nombre, :posicion, :equipo, CAST(:equipos AS jsonb))"
            ),
            [
                {
                    **jugador,
                    "temporada": temporada,
                    "equipos": json.dumps(jugador["equipos"], ensure_ascii=False),
                }
                for jugador in jugadores
            ],
        )


def _descargar_lista(temporada: int, cliente, esperar) -> list[dict]:

    url_liga = f"{_BASE}/laliga/startseite/wettbewerb/ES1/plus/?saison_id={temporada}"
    equipos = _extraer_equipos(_descargar(cliente, url_liga, "LaLiga"))
    if not equipos:
        raise ErrorTransfermarkt("La página de LaLiga no contiene ningún equipo")

    por_id = {}
    for indice, (equipo, url_plantilla) in enumerate(equipos):
        if indice:
            esperar(_SEGUNDOS_ENTRE_EQUIPOS)
        plantilla = extraer_jugadores(_descargar(cliente, url_plantilla, equipo), equipo)
        if not plantilla:
            raise ErrorTransfermarkt(f"La página de {equipo} no contiene ningún jugador")
        for jugador in plantilla:
            por_id.setdefault(jugador["id"], {**jugador, "equipos": []})["equipos"].append(equipo)
    return list(por_id.values())


def _extraer_equipos(html: str) -> list[tuple[str, str]]:
    pagina = BeautifulSoup(html, "html.parser")
    equipos = {}
    for enlace in pagina.select("table.items > tbody > tr td.hauptlink a[href]"):
        ruta = enlace["href"]
        nombre = enlace.get_text(strip=True)
        if nombre and "/startseite/verein/" in ruta:
            equipos.setdefault(_BASE + ruta.replace("/startseite/", "/kader/"), nombre)
    return [(nombre, url) for url, nombre in equipos.items()]


def _descargar(cliente, url: str, nombre: str) -> str:
    try:
        respuesta = cliente.get(url, headers=_CABECERAS, timeout=_SEGUNDOS_DE_ESPERA_MAXIMA)
    except OSError as error:
        raise ErrorTransfermarkt(f"No se pudo descargar la página de {nombre}: {error}") from error
    if respuesta.status_code != 200:
        raise ErrorTransfermarkt(
            f"La página de {nombre} respondió con el código {respuesta.status_code}"
        )
    return respuesta.text
