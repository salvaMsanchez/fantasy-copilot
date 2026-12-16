import hashlib
import json

from sqlalchemy import text

from fantasy_copilot.bd import crear_motor
from fantasy_copilot.normalizacion import (
    NORMALIZADOS_DE_LA_JORNADA,
    agrupar_opiniones,
    normalizado_de_fila,
)

TOP_K = 10
TEXTOS_POR_LOTE = 100
CRITERIOS = (
    ("forma_actual", "Forma actual"),
    ("dinamica_equipo", "Dinámica equipo"),
    ("calendario_rival", "Calendario rival"),
    ("prediccion_puntos", "Predicción puntos"),
)


class ErrorInsightNoNormalizado(Exception):
    pass


class Indice:
    """Índice de los insights normalizados sobre la tabla `insight`: el embedding de cada uno se
    guarda con su modelo y solo se pide a OpenAI si falta o es de otro modelo."""

    def __init__(self, *, cliente, modelo: str, bd_url: str) -> None:
        self._cliente = cliente
        self._modelo = modelo
        self._bd_url = bd_url

    def indexar(self, insights: list[dict]) -> None:
        sin_normalizar = [insight for insight in insights if not insight.get("jugador_id")]
        if sin_normalizar:
            raise ErrorInsightNoNormalizado(
                f"{len(sin_normalizar)} insights no tienen jugador_id: "
                "solo se indexan insights normalizados"
            )
        pedidos = {identificador(insight): insight for insight in insights}
        jornadas = {
            (int(insight["fuente"]["temporada"]), int(insight["fuente"]["jornada"]))
            for insight in insights
        }
        motor = crear_motor(self._bd_url)
        try:
            with motor.begin() as conexion:
                pendientes = {}
                for temporada, jornada in sorted(jornadas):
                    filas = conexion.execute(
                        text(NORMALIZADOS_DE_LA_JORNADA + " ORDER BY i.id"),
                        {"temporada": temporada, "jornada": jornada},
                    ).mappings()
                    for fila in filas:
                        clave = identificador(normalizado_de_fila(fila))
                        actual = fila["embedding"] is not None
                        if clave in pedidos and not (
                            actual and fila["modelo_embedding"] == self._modelo
                        ):
                            pendientes.setdefault(clave, []).append(fila["id"])
                if not pendientes:
                    return
                textos = [_texto(pedidos[clave]) for clave in pendientes]
                vectores = self._embeddings(textos)
                conexion.execute(
                    text(
                        "UPDATE insight SET embedding = CAST(:embedding AS vector), "
                        "modelo_embedding = :modelo WHERE id = ANY(:ids)"
                    ),
                    [
                        {"embedding": _vector(vector), "modelo": self._modelo, "ids": ids}
                        for ids, vector in zip(pendientes.values(), vectores, strict=True)
                    ],
                )
        finally:
            motor.dispose()

    def consultar(
        self, pregunta: str, *, jornada: int, temporada: int, top_k: int = TOP_K
    ) -> list[dict]:
        (vector,) = self._embeddings([pregunta])
        motor = crear_motor(self._bd_url)
        try:
            with motor.connect() as conexion:
                filas = conexion.execute(
                    text(
                        "SELECT sub.*, sub.embedding <=> CAST(:pregunta AS vector) AS distancia "
                        f"FROM ({NORMALIZADOS_DE_LA_JORNADA} AND i.embedding IS NOT NULL "
                        "AND i.modelo_embedding = :modelo) sub ORDER BY sub.id"
                    ),
                    {
                        "temporada": temporada,
                        "jornada": jornada,
                        "modelo": self._modelo,
                        "pregunta": _vector(vector),
                    },
                ).mappings()
                # Se agrupa sobre toda la jornada para elegir la misma opinión que la lectura de
                # los normalizados; después se ordenan las opiniones por distancia.
                distancias = {}
                insights = []
                for fila in filas:
                    insight = normalizado_de_fila(fila)
                    distancias[id(insight)] = (float(fila["distancia"]), fila["id"])
                    insights.append(insight)
                opiniones = sorted(agrupar_opiniones(insights), key=lambda i: distancias[id(i)])
                resultados, vistos = [], set()
                for insight in opiniones:
                    clave = identificador(insight)
                    if clave in vistos:
                        continue
                    vistos.add(clave)
                    resultados.append(
                        {
                            "id": clave,
                            "texto": _texto(insight),
                            "metadatos": _metadatos(insight),
                            "distancia": distancias[id(insight)][0],
                        }
                    )
                return resultados[:top_k]
        finally:
            motor.dispose()

    def _embeddings(self, textos: list[str]) -> list[list[float]]:
        vectores = []
        for inicio in range(0, len(textos), TEXTOS_POR_LOTE):
            respuesta = self._cliente.embeddings.create(
                model=self._modelo, input=textos[inicio : inicio + TEXTOS_POR_LOTE]
            )
            vectores.extend(dato.embedding for dato in respuesta.data)
        return vectores


def _vector(valores: list[float]) -> str:
    return "[" + ",".join(repr(float(valor)) for valor in valores) + "]"


def identificador(insight: dict) -> str:
    contenido = json.dumps(insight, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def _texto(insight: dict) -> str:
    criterios = insight.get("criterios") or {}
    fuente = insight["fuente"]
    partes = [
        ", ".join(filter(None, (insight["jugador"], insight.get("posicion")))) + ".",
        f"Recomendación: {insight['accion']}.",
        f"Razón: {insight.get('razon_corta', '')}.",
        *(
            f"{etiqueta}: {criterios[clave]}."
            for clave, etiqueta in CRITERIOS
            if criterios.get(clave)
        ),
        f"Fuente: {fuente['canal']}, Jornada {fuente['jornada']}.",
    ]
    return " ".join(partes)


def _metadatos(insight: dict) -> dict:
    fuente = insight["fuente"]
    return {
        "jugador": insight["jugador"],
        "jugador_id": insight["jugador_id"],
        "equipo": insight["equipo"],
        "posicion": insight["posicion"] or "",
        "accion": insight["accion"],
        "confianza": float(insight["confianza"]),
        "canal": fuente["canal"],
        "fecha": fuente["fecha"],
        "jornada": int(fuente["jornada"]),
        "temporada": int(fuente["temporada"]),
        "url": fuente["url"],
    }
