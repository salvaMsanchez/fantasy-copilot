import json
import time

from sqlalchemy import text

from fantasy_copilot.bd import crear_motor
from fantasy_copilot.proveedores import ERRORES_API, pedir
from fantasy_copilot.textos import CAMPOS_VIDEO

ACCIONES = ("alinear", "evitar")
INTENTOS = 3
ESPERA_ENTRE_INTENTOS = 1
MAXIMO_TOKENS_RESPUESTA = 6000
TEMPERATURA = 0.1

_TEXTO_O_NULO = {"type": ["string", "null"]}
CRITERIOS = ("forma_actual", "dinamica_equipo", "calendario_rival", "prediccion_puntos")

ESQUEMA_INSIGHTS = {
    "type": "json_schema",
    "json_schema": {
        "name": "insights_extraidos",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "insights": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "jugador": {"type": "string"},
                            "accion": {"type": "string", "enum": list(ACCIONES)},
                            "confianza": {"type": "number"},
                            "razon_corta": {"type": "string"},
                            "criterios": {
                                "type": "object",
                                "properties": {criterio: _TEXTO_O_NULO for criterio in CRITERIOS},
                                "required": list(CRITERIOS),
                                "additionalProperties": False,
                            },
                            "quote_original": _TEXTO_O_NULO,
                        },
                        "required": [
                            "jugador",
                            "accion",
                            "confianza",
                            "razon_corta",
                            "criterios",
                            "quote_original",
                        ],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["insights"],
            "additionalProperties": False,
        },
    },
}

INSTRUCCIONES = """Eres un experto analista de fantasy football español.
Se te proporciona la transcripción de un vídeo de YouTube de un canal de análisis de LaLiga Fantasy.

QUÉ CUENTA COMO RECOMENDACIÓN:
- Solo cuenta que el analista recomiende alinear o evitar a un jugador en la jornada del vídeo.
- No cuentan los consejos de mercado: vender, fichar, comprar, blindar, pujar o subir cláusulas. \
Un jugador del que solo se dice que conviene venderlo o ficharlo no da insight.
- No cuentan las alineaciones probables sin recomendación: «Prati volvería al once» informa de \
quién jugará, no recomienda alinearlo.
- Solo dan insight los jugadores. Equipos, entrenadores y presentadores no son jugadores y no dan \
insight, aunque se hable bien o mal de ellos.
- El canal jornada_perfecta usa etiquetas propias: capitán, ariete y joker equivalen a alinear; \
pufo y riesgo equivalen a evitar. En los demás canales, esas palabras se leen en su sentido \
normal.

INSTRUCCIONES:
1. Extrae todos los insights sobre jugadores concretos que contengan una recomendación clara según \
el criterio anterior.
2. Escribe el nombre del jugador EXACTAMENTE como aparece en la transcripción: no lo corrijas ni \
lo normalices.
3. Incluye solo jugadores con una recomendación explícita en el texto: alinear o evitar.
4. La confianza (de 0.0 a 1.0) refleja lo seguro que suena el analista: si duda, bájala; si es \
tajante, súbela.
5. Si un criterio no se menciona, usa null.
6. Si el texto no contiene ninguna recomendación, devuelve una lista vacía."""

_CONTEXTO = """

CONTEXTO DEL VÍDEO:
- Canal: {canal}
- Título: {titulo}
- Fecha: {fecha}
- Jornada: {jornada}"""


class _TextoFallido(Exception):
    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


def extraer_insights(
    textos: list[dict],
    *,
    jornada: int,
    temporada: int,
    bd_url: str,
    modelo: str,
    cliente,
    proveedor: str = "openai",
    esperar=time.sleep,
) -> dict:
    """Extrae los textos aún no procesados y guarda cada trozo en la base al terminarlo, así que
    una extracción interrumpida se reanuda donde se quedó. El vídeo de cada texto ya está en
    `video` desde la ingesta."""
    motor = crear_motor(bd_url)
    try:
        return _extraer(
            textos,
            _AlmacenBase(motor, textos),
            modelo=modelo,
            cliente=cliente,
            proveedor=proveedor,
            esperar=esperar,
        )
    finally:
        motor.dispose()


def extraer_sin_guardar(
    textos: list[dict], *, modelo: str, cliente, proveedor: str = "openai", esperar=time.sleep
) -> dict:
    """La misma extracción, sin leer ni escribir nada en la base."""
    return _extraer(
        textos,
        _AlmacenMemoria(),
        modelo=modelo,
        cliente=cliente,
        proveedor=proveedor,
        esperar=esperar,
    )


def _extraer(textos, almacen, *, modelo, cliente, proveedor, esperar) -> dict:
    procesados = almacen.procesados()
    for texto in textos:
        clave = (texto["video_id"], texto["chunk"])
        if clave in procesados:
            continue
        try:
            insights = _extraer_de_texto(
                texto, modelo=modelo, cliente=cliente, proveedor=proveedor, esperar=esperar
            )
        except _TextoFallido as fallo:
            almacen.guardar(texto, None, fallo.motivo)
        else:
            almacen.guardar(texto, insights, None)
            procesados.add(clave)
    return almacen.resultado({(texto["video_id"], texto["chunk"]) for texto in textos})


class _AlmacenMemoria:
    def __init__(self) -> None:
        self._insights, self._trozos = [], {}

    def procesados(self) -> set:
        return set()

    def guardar(self, texto: dict, insights: list[dict] | None, motivo: str | None) -> None:
        clave = (texto["video_id"], texto["chunk"])
        self._trozos.pop(clave, None)
        self._trozos[clave] = motivo
        self._insights.extend(insights or [])

    def resultado(self, entrada: set) -> dict:
        return {
            "insights": self._insights,
            "procesados": [_identidad(c) for c, motivo in self._trozos.items() if motivo is None],
            "fallidos": [
                {**_identidad(c), "motivo": motivo}
                for c, motivo in self._trozos.items()
                if motivo is not None
            ],
        }


class _AlmacenBase:
    def __init__(self, motor, textos: list[dict]) -> None:
        self._motor = motor
        self._videos = sorted({texto["video_id"] for texto in textos})

    def _trozos(self, conexion) -> list:
        return conexion.execute(
            text(
                "SELECT video_id, chunk, estado, motivo FROM trozo "
                "WHERE video_id = ANY(:videos) ORDER BY id"
            ),
            {"videos": self._videos},
        ).all()

    def procesados(self) -> set:
        with self._motor.connect() as conexion:
            return {
                (fila.video_id, fila.chunk)
                for fila in self._trozos(conexion)
                if fila.estado == "procesado"
            }

    def guardar(self, texto: dict, insights: list[dict] | None, motivo: str | None) -> None:
        clave = {"video_id": texto["video_id"], "chunk": texto["chunk"]}
        with self._motor.begin() as conexion:
            conexion.execute(
                text(
                    "DELETE FROM trozo WHERE video_id = :video_id "
                    "AND chunk IS NOT DISTINCT FROM :chunk"
                ),
                clave,
            )
            conexion.execute(
                text(
                    "INSERT INTO trozo (video_id, chunk, estado, motivo) "
                    "VALUES (:video_id, :chunk, :estado, :motivo)"
                ),
                {
                    **clave,
                    "estado": "fallido" if insights is None else "procesado",
                    "motivo": motivo,
                },
            )
            if insights:
                conexion.execute(
                    text(
                        "INSERT INTO insight (video_id, chunk, nombre_transcrito, accion, "
                        "confianza, razon_corta, forma_actual, dinamica_equipo, calendario_rival, "
                        "prediccion_puntos, quote_original) VALUES (:video_id, :chunk, :jugador, "
                        ":accion, :confianza, :razon_corta, :forma_actual, :dinamica_equipo, "
                        ":calendario_rival, :prediccion_puntos, :quote_original)"
                    ),
                    [
                        {
                            **clave,
                            **{campo: insight.get(campo) for campo in _CAMPOS_INSIGHT},
                            **{c: (insight.get("criterios") or {}).get(c) for c in CRITERIOS},
                        }
                        for insight in insights
                    ],
                )

    def resultado(self, entrada: set) -> dict:
        with self._motor.connect() as conexion:
            trozos = [f for f in self._trozos(conexion) if (f.video_id, f.chunk) in entrada]
            filas = conexion.execute(
                text(
                    "SELECT i.*, v.canal, v.titulo, v.fecha, v.url, v.temporada, v.jornada "
                    "FROM insight i JOIN video v USING (video_id) "
                    "WHERE i.video_id = ANY(:videos) ORDER BY i.id"
                ),
                {"videos": self._videos},
            ).mappings()
            insights = [
                _insight_de_fila(f) for f in filas if (f["video_id"], f["chunk"]) in entrada
            ]
        return {
            "insights": insights,
            "procesados": [
                _identidad((f.video_id, f.chunk)) for f in trozos if f.estado == "procesado"
            ],
            "fallidos": [
                {**_identidad((f.video_id, f.chunk)), "motivo": f.motivo}
                for f in trozos
                if f.estado == "fallido"
            ],
        }


_CAMPOS_INSIGHT = ("jugador", "accion", "confianza", "razon_corta", "quote_original")


def _identidad(clave: tuple) -> dict:
    return {"video_id": clave[0], "chunk": clave[1]}


def _insight_de_fila(fila) -> dict:
    fuente = {campo: fila[campo] for campo in CAMPOS_VIDEO}
    fuente["fecha"] = fila["fecha"].isoformat() if fila["fecha"] else None
    return {
        "jugador": fila["nombre_transcrito"],
        "accion": fila["accion"],
        "confianza": fila["confianza"],
        "razon_corta": fila["razon_corta"],
        "criterios": {criterio: fila[criterio] for criterio in CRITERIOS},
        "quote_original": fila["quote_original"],
        "fuente": {**fuente, "chunk": fila["chunk"]},
    }


def _extraer_de_texto(texto: dict, *, modelo: str, cliente, proveedor: str, esperar) -> list[dict]:
    def consultar(transcripcion):
        return _consultar(
            texto,
            transcripcion,
            modelo=modelo,
            cliente=cliente,
            proveedor=proveedor,
            esperar=esperar,
        )

    insights = consultar(texto["texto"])
    if insights is None:
        palabras = texto["texto"].split()
        mitad = len(palabras) // 2
        insights = []
        for parte in (palabras[:mitad], palabras[mitad:]):
            de_la_parte = None
            if parte:
                de_la_parte = consultar(" ".join(parte))
            if de_la_parte is None:
                raise _TextoFallido("respuesta_cortada")
            insights.extend(de_la_parte)

    fuente = {**{campo: texto[campo] for campo in CAMPOS_VIDEO}, "chunk": texto["chunk"]}
    return [{**insight, "fuente": dict(fuente)} for insight in insights if _es_valido(insight)]


def _consultar(texto: dict, transcripcion: str, *, modelo: str, cliente, proveedor, esperar):
    """Devuelve los insights de la respuesta, o None si llegó cortada por límite de tokens."""
    for intento in range(1, INTENTOS + 1):
        try:
            contenido, cortada = pedir(
                cliente,
                proveedor,
                modelo=modelo,
                instrucciones=INSTRUCCIONES + _CONTEXTO.format(**texto),
                contenido=transcripcion,
                esquema=ESQUEMA_INSIGHTS,
                maximo_tokens=MAXIMO_TOKENS_RESPUESTA,
                temperatura=TEMPERATURA,
            )
            if cortada:
                return None
            insights = json.loads(contenido)["insights"]
            if not isinstance(insights, list):
                raise TypeError("insights no es una lista")
            return insights
        except ERRORES_API:
            motivo = "error_api"
        except (ValueError, TypeError, KeyError):
            motivo = "respuesta_no_valida"
        if intento < INTENTOS:
            esperar(ESPERA_ENTRE_INTENTOS)
    raise _TextoFallido(motivo)


def _es_valido(insight) -> bool:
    if not isinstance(insight, dict) or insight.get("accion") not in ACCIONES:
        return False
    confianza = insight.get("confianza")
    return (
        isinstance(confianza, int | float)
        and not isinstance(confianza, bool)
        and 0 <= confianza <= 1
    )
