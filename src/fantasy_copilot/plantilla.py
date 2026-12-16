import json
import unicodedata
from pathlib import Path

from fantasy_copilot.normalizacion import ResolucionFallida, resolver_con_reintentos

POSICIONES = ("portero", "defensa", "centrocampista", "delantero")
MINIMO_JUGADORES = 11
LETRAS_SIN_DESCOMPOSICION = str.maketrans("øłđ", "old")


class ErrorPlantilla(Exception):
    pass


def leer_entradas(ruta: Path):
    try:
        return json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ErrorPlantilla(f"No se puede leer la plantilla de {ruta}: {error}") from error


def cargar_plantilla(
    ruta: Path, jugadores: list[dict], *, modelo=None, cliente=None, proveedor="openai"
) -> list[dict]:
    return resolver_plantilla(
        leer_entradas(ruta),
        jugadores,
        origen=ruta,
        modelo=modelo,
        cliente=cliente,
        proveedor=proveedor,
    )


def resolver_plantilla(
    entradas, jugadores: list[dict], *, origen, modelo=None, cliente=None, proveedor="openai"
) -> list[dict]:
    return asignar_plantilla(
        entradas,
        jugadores,
        origen=origen,
        modelo=modelo,
        cliente=cliente,
        proveedor=proveedor,
    )[0]


def asignar_plantilla(
    entradas, jugadores: list[dict], *, origen, modelo=None, cliente=None, proveedor="openai"
) -> tuple[list[dict], list[dict]]:
    """Devuelve la plantilla y los nombres aproximados con el jugador oficial asignado a cada uno.

    Un nombre que no coincide sin contar mayúsculas ni tildes se pasa a la resolución de nombres
    de la ingesta; sin `cliente` se rechaza."""
    _comprobar_formato(entradas, origen)
    if len(entradas) < MINIMO_JUGADORES:
        raise ErrorPlantilla(
            f"La plantilla de {origen} tiene {len(entradas)} jugadores y hacen falta "
            f"al menos {MINIMO_JUGADORES}"
        )

    plantilla = []
    aproximados = []
    vistos = set()
    for entrada in entradas:
        nombre, posicion = entrada["nombre"], entrada["posicion"]
        if posicion not in POSICIONES:
            raise ErrorPlantilla(
                f"La posición de {nombre} es {posicion!r} y debe ser una de: "
                + ", ".join(POSICIONES)
            )
        oficial, exacto = _resolver_entrada(
            entrada, jugadores, modelo=modelo, cliente=cliente, proveedor=proveedor
        )
        if oficial["id"] in vistos:
            raise ErrorPlantilla(
                f"{nombre} aparece más de una vez en la plantilla (como {oficial['nombre']})"
            )
        vistos.add(oficial["id"])
        if not exacto:
            aproximados.append(
                {"escrito": nombre, "nombre": oficial["nombre"], "equipo": oficial["equipo"]}
            )
        plantilla.append(
            {
                "nombre": oficial["nombre"],
                "jugador_id": oficial["id"],
                "equipo": oficial["equipo"],
                "posicion": posicion,
            }
        )
    return plantilla, aproximados


def _resolver_entrada(entrada, jugadores, *, modelo, cliente, proveedor) -> tuple[dict, bool]:
    nombre, equipo = entrada["nombre"], entrada.get("equipo") or None
    candidatos = jugadores
    if equipo is not None:
        candidatos = [j for j in jugadores if _es_del_equipo(j, equipo)]
        if not candidatos:
            raise ErrorPlantilla(
                f"El equipo de {nombre}, {equipo}, no está en la lista oficial de jugadores"
            )

    coincidencias = [j for j in candidatos if clave_nombre(j["nombre"]) == clave_nombre(nombre)]
    if len(coincidencias) > 1:
        raise ErrorPlantilla(
            f"{nombre} es ambiguo: coincide con {len(coincidencias)} jugadores oficiales"
        )
    if coincidencias:
        return coincidencias[0], True
    if cliente is None:
        raise ErrorPlantilla(f"{nombre} no está en la lista oficial de jugadores")

    try:
        jugador_id = resolver_con_reintentos(
            nombre,
            _cita(entrada),
            candidatos,
            modelo=modelo,
            cliente=cliente,
            proveedor=proveedor,
        )
    except ResolucionFallida as fallo:
        raise ErrorPlantilla(
            f"No se ha podido resolver {nombre} a un jugador oficial ({fallo.motivo})"
        ) from fallo
    por_id = {jugador["id"]: jugador for jugador in jugadores}
    if jugador_id not in por_id:
        raise ErrorPlantilla(f"{nombre} no corresponde a ningún jugador de la lista oficial")
    oficial = por_id[jugador_id]
    if equipo is not None and not _es_del_equipo(oficial, equipo):
        raise ErrorPlantilla(
            f"{nombre} se ha resuelto a {oficial['nombre']}, que es del {oficial['equipo']} "
            f"y no del {equipo}"
        )
    return oficial, False


def _es_del_equipo(jugador: dict, equipo: str) -> bool:
    # `equipo` es solo el primero de `equipos`: un traspasado figura en todos los suyos.
    equipos = jugador.get("equipos") or [jugador["equipo"]]
    return clave_nombre(equipo) in {clave_nombre(de) for de in equipos}


def _cita(entrada) -> str:
    cita = (
        "Jugador de la plantilla de LaLiga Fantasy del usuario, "
        f"en la posición {entrada['posicion']}"
    )
    if entrada.get("equipo"):
        cita += f", del {entrada['equipo']}"
    return cita + "."


def _comprobar_formato(entradas, origen) -> None:
    if not isinstance(entradas, list) or any(
        not isinstance(entrada, dict)
        or not isinstance(entrada.get("nombre"), str)
        or not isinstance(entrada.get("posicion"), str)
        or not isinstance(entrada.get("equipo") or "", str)
        for entrada in entradas
    ):
        raise ErrorPlantilla(
            f"La plantilla de {origen} debe ser una lista de objetos con nombre y posicion, "
            "y equipo opcional"
        )


def clave_nombre(nombre: str) -> str:
    sin_marcas = "".join(
        caracter
        for caracter in unicodedata.normalize("NFKD", nombre)
        if not unicodedata.combining(caracter)
    )
    return " ".join(sin_marcas.casefold().translate(LETRAS_SIN_DESCOMPOSICION).split())
