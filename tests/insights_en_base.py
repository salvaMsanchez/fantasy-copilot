"""Deja en la base de tests jugadores e insights tal como los dejan la ingesta y la normalización.

Un insight extraído se guarda sin jugador; uno normalizado, con su `jugador_id` y su
`nombre_transcrito`. Su vídeo y su jornada salen de la `fuente`.
"""

import json
from collections import Counter

from sqlalchemy import create_engine, text

_CRITERIOS = ("forma_actual", "dinamica_equipo", "calendario_rival", "prediccion_puntos")
_CAMPOS = (
    "video_id",
    "chunk",
    "nombre_transcrito",
    "accion",
    "confianza",
    "razon_corta",
    *_CRITERIOS,
    "quote_original",
)


def guardar_jugadores(url, temporada, jugadores):
    motor = create_engine(url)
    try:
        with motor.begin() as conexion:
            for jugador in jugadores:
                conexion.execute(
                    text(
                        "INSERT INTO jugador (temporada, id, nombre, posicion, equipo, equipos)"
                        " VALUES (:temporada, :id, :nombre, :posicion, :equipo,"
                        " CAST(:equipos AS jsonb)) ON CONFLICT DO NOTHING"
                    ),
                    {
                        "temporada": temporada,
                        "id": jugador["id"],
                        "nombre": jugador["nombre"],
                        "posicion": jugador.get("posicion"),
                        "equipo": jugador.get("equipo"),
                        "equipos": json.dumps(
                            jugador.get("equipos") or [jugador.get("equipo")], ensure_ascii=False
                        ),
                    },
                )
    finally:
        motor.dispose()


def _fila(insight):
    criterios = insight.get("criterios") or {}
    return {
        "video_id": insight["fuente"]["video_id"],
        "chunk": insight["fuente"]["chunk"],
        "nombre_transcrito": insight.get("nombre_transcrito", insight["jugador"]),
        "accion": insight["accion"],
        "confianza": insight["confianza"],
        "razon_corta": insight.get("razon_corta"),
        **{clave: criterios.get(clave) for clave in _CRITERIOS},
        "quote_original": insight.get("quote_original"),
        "jugador_id": insight.get("jugador_id"),
    }


def guardar_insights(url, insights):
    """Guarda los insights que aún no están en la base: repetir la llamada no los duplica."""
    motor = create_engine(url)
    try:
        with motor.begin() as conexion:
            existentes = Counter(
                tuple(fila)
                for fila in conexion.execute(text(f"SELECT {', '.join(_CAMPOS)} FROM insight"))
            )
            for insight in insights:
                fuente = insight["fuente"]
                conexion.execute(
                    text(
                        "INSERT INTO jornada (temporada, numero) VALUES (:temporada, :jornada)"
                        " ON CONFLICT DO NOTHING"
                    ),
                    fuente,
                )
                conexion.execute(
                    text(
                        "INSERT INTO video (video_id, canal, titulo, fecha, url, temporada,"
                        " jornada) VALUES (:video_id, :canal, :titulo, CAST(:fecha AS date),"
                        " :url, :temporada, :jornada) ON CONFLICT DO NOTHING"
                    ),
                    fuente,
                )
                fila = _fila(insight)
                clave = tuple(fila[campo] for campo in _CAMPOS)
                if existentes[clave]:
                    existentes[clave] -= 1
                    continue
                conexion.execute(
                    text(
                        "INSERT INTO insight (video_id, chunk, nombre_transcrito, accion,"
                        " confianza, razon_corta, forma_actual, dinamica_equipo,"
                        " calendario_rival, prediccion_puntos, quote_original, jugador_id)"
                        " VALUES (:video_id, :chunk, :nombre_transcrito, :accion, :confianza,"
                        " :razon_corta, :forma_actual, :dinamica_equipo, :calendario_rival,"
                        " :prediccion_puntos, :quote_original, :jugador_id)"
                    ),
                    fila,
                )
    finally:
        motor.dispose()


def consultar(url, sql, parametros=None):
    motor = create_engine(url)
    try:
        with motor.connect() as conexion:
            return [dict(fila) for fila in conexion.execute(text(sql), parametros or {}).mappings()]
    finally:
        motor.dispose()
