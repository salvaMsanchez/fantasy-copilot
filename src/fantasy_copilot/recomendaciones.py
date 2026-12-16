import json
from datetime import datetime

from sqlalchemy import text

from fantasy_copilot.bd import crear_motor

_GUARDAR = text(
    "INSERT INTO recomendacion (temporada, jornada, clave_plantilla, plantilla, once, resumen, "
    "advertencias, proveedor, modelo, fecha) VALUES (:temporada, :jornada, :clave, "
    "CAST(:plantilla AS jsonb), CAST(:once AS jsonb), :resumen, CAST(:advertencias AS jsonb), "
    ":proveedor, :modelo, :fecha) "
    "ON CONFLICT (temporada, jornada, clave_plantilla) DO UPDATE SET "
    "plantilla = EXCLUDED.plantilla, once = EXCLUDED.once, resumen = EXCLUDED.resumen, "
    "advertencias = EXCLUDED.advertencias, proveedor = EXCLUDED.proveedor, "
    "modelo = EXCLUDED.modelo, fecha = EXCLUDED.fecha"
)


def guardar_recomendacion(
    bd_url: str,
    recomendacion: dict,
    plantilla: list[dict],
    *,
    jornada: int,
    temporada: int,
    proveedor: str,
    modelo: str,
    fecha: datetime,
) -> None:
    """Guarda la recomendación de la jornada; sustituye la de la misma plantilla, en cualquier
    orden. Del once se guardan los `jugador_id` de los nombres que están en la plantilla."""
    por_nombre = {jugador["nombre"]: jugador["jugador_id"] for jugador in plantilla}
    once = [
        por_nombre[jugador["jugador"]]
        for jugador in recomendacion["once_recomendado"]
        if jugador["jugador"] in por_nombre
    ]
    motor = crear_motor(bd_url)
    try:
        with motor.begin() as conexion:
            conexion.execute(
                _GUARDAR,
                {
                    "temporada": temporada,
                    "jornada": jornada,
                    "clave": clave_plantilla(plantilla),
                    "plantilla": json.dumps(
                        [
                            {"jugador_id": j["jugador_id"], "posicion": j["posicion"]}
                            for j in plantilla
                        ]
                    ),
                    "once": json.dumps(once),
                    "resumen": recomendacion["resumen"],
                    "advertencias": json.dumps(recomendacion["advertencias"], ensure_ascii=False),
                    "proveedor": proveedor,
                    "modelo": modelo,
                    "fecha": fecha,
                },
            )
    finally:
        motor.dispose()


def leer_recomendaciones(bd_url: str) -> list[dict]:
    """Las recomendaciones guardadas, por temporada y jornada."""
    motor = crear_motor(bd_url)
    try:
        with motor.connect() as conexion:
            filas = conexion.execute(
                text(
                    "SELECT temporada, jornada, plantilla, once, fecha FROM recomendacion "
                    "ORDER BY temporada, jornada, fecha"
                )
            ).all()
    finally:
        motor.dispose()
    return [dict(fila._mapping) for fila in filas]


def clave_plantilla(plantilla: list[dict]) -> str:
    return ",".join(sorted(jugador["jugador_id"] for jugador in plantilla))
