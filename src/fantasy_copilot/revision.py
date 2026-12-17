import json
from pathlib import Path

from rapidfuzz import fuzz
from sqlalchemy import text

from fantasy_copilot.bd import crear_motor
from fantasy_copilot.textos import clave_nombre

CANDIDATOS = 5


class ErrorRevision(Exception):
    pass


def ruta_revision(datos_dir: Path, jornada: int, temporada: int) -> Path:
    return Path(datos_dir) / "revision" / f"{temporada}-{jornada}.json"


def escribir_revision(
    bd_url: str, ruta: Path, *, jornada: int, temporada: int, jugadores: list[dict]
) -> int:
    """Escribe los nombres eliminados de la jornada para revisarlos a mano y devuelve cuántos son.
    Sin ninguno no escribe nada; un fichero que ya existe no se sobrescribe."""
    if ruta.exists():
        raise ErrorRevision(f"El fichero de revisión ya existe y no se sobrescribe: {ruta}")
    motor = crear_motor(bd_url)
    try:
        with motor.connect() as conexion:
            eliminados = conexion.execute(
                text(
                    "SELECT nombre, quote, motivo FROM nombre_eliminado "
                    "WHERE temporada = :temporada AND jornada = :jornada ORDER BY nombre"
                ),
                {"temporada": temporada, "jornada": jornada},
            ).all()
    finally:
        motor.dispose()
    if not eliminados:
        return 0
    entradas = [
        {
            "nombre": nombre,
            "cita": cita,
            "motivo": motivo,
            "candidatos": _candidatos(nombre, jugadores),
            "jugador_id": None,
        }
        for nombre, cita, motivo in eliminados
    ]
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(
            {"temporada": temporada, "jornada": jornada, "nombres": entradas},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return len(entradas)


def _candidatos(nombre: str, jugadores: list[dict]) -> list[dict]:
    """Los jugadores más parecidos, comparando con el nombre completo y con cada una de sus
    palabras: así un apellido oído a medias («Hazon») encuentra a «Iván Azón»."""
    clave = clave_nombre(nombre)

    def parecido(jugador: dict) -> float:
        completo = clave_nombre(jugador["nombre"])
        return max(fuzz.ratio(clave, parte) for parte in [completo, *completo.split()])

    mejores = sorted(jugadores, key=parecido, reverse=True)[:CANDIDATOS]
    return [{"id": j["id"], "nombre": j["nombre"], "equipo": j["equipo"]} for j in mejores]


def leer_revision(ruta: Path) -> dict:
    try:
        revision = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ErrorRevision(f"No se puede leer el fichero de revisión {ruta}: {error}") from error
    if (
        not isinstance(revision, dict)
        or not isinstance(revision.get("temporada"), int)
        or not isinstance(revision.get("jornada"), int)
        or not isinstance(revision.get("nombres"), list)
    ):
        raise ErrorRevision(
            f"El fichero de revisión {ruta} no tiene el formato que escribe fantasy-copilot revisar"
        )
    for posicion, entrada in enumerate(revision["nombres"], start=1):
        if (
            not isinstance(entrada, dict)
            or not isinstance(entrada.get("nombre"), str)
            or not isinstance(entrada.get("jugador_id"), str | int | None)
            or isinstance(entrada.get("jugador_id"), bool)
        ):
            raise ErrorRevision(
                f"La entrada {posicion} del fichero de revisión {ruta} no tiene nombre y jugador_id"
            )
        if isinstance(entrada["jugador_id"], int):
            entrada["jugador_id"] = str(entrada["jugador_id"])
    return revision


def aplicar_revision(bd_url: str, revision: dict, *, jugadores: list[dict], origen) -> int:
    """Guarda cada corrección como alias `manual` y recupera los insights de ese nombre en la
    jornada. Comprueba todas las entradas antes de cambiar nada; devuelve cuántas se aplican."""
    oficiales = {jugador["id"] for jugador in jugadores}
    correcciones = [e for e in revision["nombres"] if e["jugador_id"] is not None]
    for entrada in correcciones:
        if entrada["jugador_id"] not in oficiales:
            raise ErrorRevision(
                f"{entrada['nombre']} lleva el jugador_id {entrada['jugador_id']}, que no está en "
                f"la lista oficial de la temporada {revision['temporada']} ({origen})"
            )
    parametros = {"temporada": revision["temporada"], "jornada": revision["jornada"]}
    motor = crear_motor(bd_url)
    try:
        with motor.begin() as conexion:
            for entrada in correcciones:
                datos = {
                    **parametros,
                    "nombre": entrada["nombre"],
                    "jugador": entrada["jugador_id"],
                }
                conexion.execute(
                    text(
                        "INSERT INTO alias (temporada, jugador_id, alias, origen) "
                        "VALUES (:temporada, :jugador, :nombre, 'manual') "
                        "ON CONFLICT (temporada, jugador_id, alias) DO UPDATE SET origen = 'manual'"
                    ),
                    datos,
                )
                conexion.execute(
                    text(
                        "UPDATE insight SET jugador_id = :jugador "
                        "WHERE nombre_transcrito = :nombre "
                        "AND video_id IN (SELECT video_id FROM video "
                        "WHERE temporada = :temporada AND jornada = :jornada)"
                    ),
                    datos,
                )
                conexion.execute(
                    text(
                        "DELETE FROM nombre_eliminado WHERE temporada = :temporada "
                        "AND jornada = :jornada AND nombre = :nombre"
                    ),
                    datos,
                )
    finally:
        motor.dispose()
    return len(correcciones)
