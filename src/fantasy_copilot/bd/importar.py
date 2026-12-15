import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from fantasy_copilot.bd import SEGUNDOS_PARA_CONECTAR

CRITERIOS = ("forma_actual", "dinamica_equipo", "calendario_rival", "prediccion_puntos")
_CARPETA_JORNADA = re.compile(r"j(\d{2})")
_JUGADORES = re.compile(r"jugadores_(\d{4})\.json")


class ErrorImportacion(Exception):
    pass


class ErrorSinMigrar(Exception):
    pass


def importar(datos_dir: Path, url: str) -> dict:
    """Guarda en la base los JSON de `datos_dir`, todo o nada. Devuelve cuántas filas de cada."""
    filas = _leer_todo(Path(datos_dir))
    motor = create_engine(url, connect_args={"connect_timeout": SEGUNDOS_PARA_CONECTAR})
    try:
        with motor.begin() as conexion:
            if not inspect(conexion).has_table("alembic_version"):
                raise ErrorSinMigrar(
                    "La base de datos no tiene el esquema: ejecuta antes fantasy-copilot migrar"
                )
            _guardar(conexion, filas)
    finally:
        motor.dispose()
    return {tabla: len(lista) for tabla, lista in filas.items()}


def _leer(fichero: Path):
    try:
        return json.loads(fichero.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ErrorImportacion(f"El fichero {fichero} no es JSON válido") from error


def _forma(fichero: Path, condicion: bool) -> None:
    if not condicion:
        raise ErrorImportacion(f"El fichero {fichero} no tiene la forma esperada")


def _leer_todo(datos_dir: Path) -> dict:
    filas = defaultdict(list)
    videos = {}
    jornadas = set()

    for fichero in sorted(datos_dir.glob("jugadores_*.json")):
        coincide = _JUGADORES.fullmatch(fichero.name)
        if not coincide:
            continue
        with _fichero(fichero):
            temporada = int(coincide.group(1))
            for jugador in _lista(fichero, _leer(fichero)):
                filas["jugador"].append(
                    {
                        "temporada": temporada,
                        "id": str(jugador["id"]),
                        "nombre": jugador["nombre"],
                        "posicion": jugador.get("posicion"),
                        "equipo": jugador.get("equipo"),
                        "equipos": json.dumps(jugador.get("equipos") or [], ensure_ascii=False),
                    }
                )

    for fichero in sorted((datos_dir / "transcripciones").glob("*.json")):
        with _fichero(fichero):
            transcripcion = _leer(fichero)
            _forma(fichero, isinstance(transcripcion, dict))
            videos[transcripcion["video_id"]] = _video(transcripcion)
            filas["transcripcion"].append(
                {
                    "video_id": transcripcion["video_id"],
                    "estado": transcripcion["estado"],
                    "motivo": transcripcion.get("motivo"),
                    "transcripcion_cruda": transcripcion.get("transcripcion_cruda"),
                    "fragmentos": json.dumps(
                        transcripcion.get("fragmentos") or [], ensure_ascii=False
                    ),
                }
            )

    for carpeta in sorted(datos_dir.glob("[0-9][0-9][0-9][0-9]/j[0-9][0-9]")):
        if not carpeta.is_dir() or not _CARPETA_JORNADA.fullmatch(carpeta.name):
            continue
        temporada, numero = int(carpeta.parent.name), int(carpeta.name[1:])
        jornadas.add((temporada, numero))
        _leer_jornada(carpeta, temporada, numero, filas, videos)

    for video in videos.values():
        jornadas.add((video["temporada"], video["jornada"]))
    filas["jornada"] = [{"temporada": t, "numero": n} for t, n in sorted(jornadas)]
    filas["video"] = list(videos.values())
    return filas


def _leer_jornada(carpeta: Path, temporada: int, numero: int, filas, videos) -> None:
    fichero = carpeta / "insights.json"
    if fichero.exists():
        with _fichero(fichero):
            extraccion = _leer(fichero)
            _forma(fichero, isinstance(extraccion, dict))
            insights = _lista(fichero, extraccion["insights"])
            normalizados = _normalizados(carpeta / "insights_normalizados.json")
            for insight in insights:
                fuente = insight["fuente"]
                videos.setdefault(fuente["video_id"], _video(fuente))
                normalizado = normalizados.get(_clave(insight, insight["jugador"]), [])
                jugador_id = normalizado.pop(0)["jugador_id"] if normalizado else None
                criterios = insight.get("criterios") or {}
                filas["insight"].append(
                    {
                        "video_id": fuente["video_id"],
                        "chunk": fuente.get("chunk"),
                        "nombre_transcrito": insight["jugador"],
                        "accion": insight["accion"],
                        "confianza": float(insight["confianza"]),
                        "razon_corta": insight.get("razon_corta"),
                        **{criterio: criterios.get(criterio) for criterio in CRITERIOS},
                        "quote_original": insight.get("quote_original"),
                        "jugador_id": jugador_id,
                    }
                )
            for estado, clave in (("procesado", "procesados"), ("fallido", "fallidos")):
                for trozo in _lista(fichero, extraccion[clave]):
                    filas["trozo"].append(
                        {
                            "video_id": trozo["video_id"],
                            "chunk": trozo.get("chunk"),
                            "estado": estado,
                            "motivo": trozo.get("motivo"),
                        }
                    )

    fichero = carpeta / "nombres_eliminados.json"
    if fichero.exists():
        with _fichero(fichero):
            for eliminado in _lista(fichero, _leer(fichero)):
                filas["nombre_eliminado"].append(
                    {
                        "temporada": temporada,
                        "jornada": numero,
                        "nombre": eliminado["nombre"],
                        "quote": eliminado.get("quote"),
                        "motivo": eliminado["motivo"],
                    }
                )

    fichero = carpeta / "puntos.json"
    if fichero.exists():
        with _fichero(fichero):
            puntos = _leer(fichero)
            _forma(fichero, isinstance(puntos, dict))
            asociados = _lista(fichero, puntos["puntos"])
            sin_asociar = _lista(fichero, puntos.get("sin_asociar", []))
            for fila in [*asociados, *sin_asociar]:
                filas["puntos"].append(
                    {
                        "temporada": temporada,
                        "jornada": numero,
                        "jugador_id": fila.get("jugador_id"),
                        "nombre": fila["nombre"],
                        "equipo": fila.get("equipo"),
                        "puntos": int(fila["puntos"]),
                    }
                )


def _normalizados(fichero: Path) -> dict:
    """Los insights normalizados por su clave, para casarlos con los de la extracción."""
    if not fichero.exists():
        return {}
    por_clave = defaultdict(list)
    with _fichero(fichero):
        for insight in _lista(fichero, _leer(fichero)):
            por_clave[_clave(insight, insight["nombre_transcrito"])].append(insight)
    return por_clave


def _clave(insight: dict, nombre: str) -> tuple:
    fuente = insight["fuente"]
    return (
        fuente["video_id"],
        fuente.get("chunk"),
        nombre,
        insight["accion"],
        insight.get("razon_corta"),
        insight.get("quote_original"),
    )


def _video(origen: dict) -> dict:
    fecha = origen.get("fecha")
    return {
        "video_id": origen["video_id"],
        "canal": origen["canal"],
        "titulo": origen["titulo"],
        "fecha": date.fromisoformat(fecha) if fecha else None,
        "url": origen.get("url"),
        "temporada": int(origen["temporada"]),
        "jornada": int(origen["jornada"]),
    }


def _lista(fichero: Path, valor) -> list:
    _forma(fichero, isinstance(valor, list) and all(isinstance(item, dict) for item in valor))
    return valor


class _fichero:
    """Convierte cualquier fallo al leer un fichero en un error que lo nombra."""

    def __init__(self, fichero: Path) -> None:
        self.fichero = fichero

    def __enter__(self):
        return self

    def __exit__(self, tipo, error, traza):
        if tipo is None or issubclass(tipo, ErrorImportacion):
            return False
        if issubclass(tipo, (KeyError, TypeError, ValueError, AttributeError)):
            raise ErrorImportacion(
                f"El fichero {self.fichero} no tiene la forma esperada"
            ) from error
        return False


# Lo que se importa sustituye a lo guardado de las mismas jornadas, así que repetir no duplica.
_BORRAR_JORNADA = (
    "DELETE FROM insight WHERE video_id IN "
    "(SELECT video_id FROM video WHERE temporada = :temporada AND jornada = :numero)",
    "DELETE FROM trozo WHERE video_id IN "
    "(SELECT video_id FROM video WHERE temporada = :temporada AND jornada = :numero)",
    "DELETE FROM nombre_eliminado WHERE temporada = :temporada AND jornada = :numero",
    "DELETE FROM puntos WHERE temporada = :temporada AND jornada = :numero",
)

_INSERTAR = {
    "jugador": "INSERT INTO jugador (temporada, id, nombre, posicion, equipo, equipos) "
    "VALUES (:temporada, :id, :nombre, :posicion, :equipo, CAST(:equipos AS jsonb)) "
    "ON CONFLICT (temporada, id) DO UPDATE SET nombre = EXCLUDED.nombre, "
    "posicion = EXCLUDED.posicion, equipo = EXCLUDED.equipo, equipos = EXCLUDED.equipos",
    "jornada": "INSERT INTO jornada (temporada, numero) VALUES (:temporada, :numero) "
    "ON CONFLICT DO NOTHING",
    "video": "INSERT INTO video (video_id, canal, titulo, fecha, url, temporada, jornada) "
    "VALUES (:video_id, :canal, :titulo, :fecha, :url, :temporada, :jornada) "
    "ON CONFLICT (video_id) DO UPDATE SET canal = EXCLUDED.canal, titulo = EXCLUDED.titulo, "
    "fecha = EXCLUDED.fecha, url = EXCLUDED.url, temporada = EXCLUDED.temporada, "
    "jornada = EXCLUDED.jornada",
    "transcripcion": "INSERT INTO transcripcion "
    "(video_id, estado, motivo, transcripcion_cruda, fragmentos) "
    "VALUES (:video_id, :estado, :motivo, :transcripcion_cruda, CAST(:fragmentos AS jsonb)) "
    "ON CONFLICT (video_id) DO UPDATE SET estado = EXCLUDED.estado, "
    "motivo = EXCLUDED.motivo, transcripcion_cruda = EXCLUDED.transcripcion_cruda, "
    "fragmentos = EXCLUDED.fragmentos",
    "trozo": "INSERT INTO trozo (video_id, chunk, estado, motivo) "
    "VALUES (:video_id, :chunk, :estado, :motivo)",
    "insight": "INSERT INTO insight (video_id, chunk, nombre_transcrito, accion, confianza, "
    "razon_corta, forma_actual, dinamica_equipo, calendario_rival, prediccion_puntos, "
    "quote_original, jugador_id) VALUES (:video_id, :chunk, :nombre_transcrito, :accion, "
    ":confianza, :razon_corta, :forma_actual, :dinamica_equipo, :calendario_rival, "
    ":prediccion_puntos, :quote_original, :jugador_id)",
    "nombre_eliminado": "INSERT INTO nombre_eliminado (temporada, jornada, nombre, quote, motivo) "
    "VALUES (:temporada, :jornada, :nombre, :quote, :motivo)",
    "puntos": "INSERT INTO puntos (temporada, jornada, jugador_id, nombre, equipo, puntos) "
    "VALUES (:temporada, :jornada, :jugador_id, :nombre, :equipo, :puntos)",
}


def _guardar(conexion, filas: dict) -> None:
    for jornada in filas["jornada"]:
        for sentencia in _BORRAR_JORNADA:
            conexion.execute(text(sentencia), jornada)
    for tabla in (
        "jugador",
        "jornada",
        "video",
        "transcripcion",
        "trozo",
        "insight",
        "nombre_eliminado",
        "puntos",
    ):
        if filas[tabla]:
            conexion.execute(text(_INSERTAR[tabla]), filas[tabla])
