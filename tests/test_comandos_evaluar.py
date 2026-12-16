import json
import os
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import anthropic_falso as falso
import insights_en_base as en_base
import pytest
from ragas.llms.base import InstructorBaseRagasLLM
from ragas.metrics.collections.faithfulness.util import (
    NLIStatementOutput,
    StatementGeneratorOutput,
)
from sqlalchemy import create_engine, text

from fantasy_copilot.comandos import Servicios, main
from fantasy_copilot.evaluacion import ErrorConjunto, evaluar_extraccion
from fantasy_copilot.recomendaciones import guardar_recomendacion

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()
TEMPORADA = 2026
AHORA = datetime(2026, 10, 21, 12, 0, tzinfo=ZoneInfo("Europe/Madrid"))
FECHA = "2026-10-21"

MODELOS = {
    "FANTASY_MODELO_EXTRACCION": "modelo-extraccion-prueba",
    "FANTASY_MODELO_NORMALIZACION": "modelo-normalizacion-prueba",
    "FANTASY_MODELO_AGENTE": "modelo-agente-prueba",
    "FANTASY_MODELO_EMBEDDINGS": "modelo-embeddings-prueba",
}
VARIABLES = (
    "FANTASY_PROVEEDOR",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "YOUTUBE_API_KEY",
    "WEBSHARE_PROXY_USERNAME",
    "WEBSHARE_PROXY_PASSWORD",
    "FANTASY_DATOS_DIR",
    *MODELOS,
)


@pytest.fixture(autouse=True)
def datos(tmp_path, monkeypatch):
    """Entorno aislado con claves de prueba, modelos reconocibles y los datos en `tmp_path`.

    El proveedor es OpenAI y no hay clave de Anthropic; los tests de Anthropic lo cambian.
    """
    for variable in VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-prueba")
    monkeypatch.setenv("FANTASY_DATOS_DIR", str(tmp_path / "datos"))
    for variable, modelo in MODELOS.items():
        monkeypatch.setenv(variable, modelo)
    return tmp_path / "datos"


@pytest.fixture(autouse=True)
def base(base_migrada):
    """`evaluar` guarda en la base de tests, migrada y vacía al empezar cada test."""
    return base_migrada


# --- Transfermarkt: un solo equipo con los jugadores de la plantilla ---------------------------

OFICIALES = [
    ("121483", "Jan Oblak", "Portero", "portero"),
    ("264335", "Augusto Batalla", "Portero", "portero"),
    ("411975", "Jules Koundé", "Lateral derecho", "defensa"),
    ("937945", "Pau Cubarsí", "Defensa central", "defensa"),
    ("462250", "Dani Vivian", "Defensa central", "defensa"),
    ("683723", "Miguel Gutiérrez", "Lateral izquierdo", "defensa"),
    ("636688", "Alejandro Balde", "Lateral izquierdo", "defensa"),
    ("683840", "Pedri", "Mediocentro", "centrocampista"),
    ("369081", "Federico Valverde", "Mediocentro", "centrocampista"),
    ("937958", "Lamine Yamal", "Extremo derecho", "centrocampista"),
    ("411295", "Raphinha", "Extremo izquierdo", "delantero"),
    ("576024", "Julián Álvarez", "Delantero centro", "delantero"),
    ("709187", "Nico Williams", "Extremo izquierdo", "delantero"),
]
ID = {nombre: identificador for identificador, nombre, _, _ in OFICIALES}
PLANTILLA = [{"nombre": nombre, "posicion": posicion} for _, nombre, _, posicion in OFICIALES]
NOMBRES = [jugador["nombre"] for jugador in PLANTILLA]
POSICION = {jugador["nombre"]: jugador["posicion"] for jugador in PLANTILLA}
ONCE = [n for n in NOMBRES if n not in ("Augusto Batalla", "Alejandro Balde")]

BASE = "https://www.transfermarkt.es"
URL_LIGA = f"{BASE}/laliga/startseite/wettbewerb/ES1/plus/?saison_id={TEMPORADA}"
URL_EQUIPO = f"{BASE}/fc-barcelona/kader/verein/131/saison_id/{TEMPORADA}"
PAGINA_LIGA = f"""
<table class="items"><tbody>
  <tr><td class="hauptlink"><a href="/fc-barcelona/startseite/verein/131/saison_id/{TEMPORADA}">FC Barcelona</a></td></tr>
</tbody></table>
"""  # noqa: E501


def _fila_transfermarkt(identificador, nombre, posicion, _):
    return f"""
  <tr>
    <td class="posrela">
      <table class="inline-table">
        <tr><td rowspan="2"><img src="x.png"></td><td class="hauptlink"><a href="/jugador/profil/spieler/{identificador}">{nombre}</a></td></tr>
        <tr><td>{posicion}</td></tr>
      </table>
    </td>
  </tr>"""  # noqa: E501


PAGINA_EQUIPO = (
    '<table class="items"><tbody>'
    + "".join(_fila_transfermarkt(*oficial) for oficial in OFICIALES)
    + "</tbody></table>"
)


@dataclass
class Respuesta:
    status_code: int
    text: str


class WebFalsa:
    """Hace de cliente HTTP. Guarda las URL pedidas; una URL sin página responde 404."""

    def __init__(self, paginas):
        self.paginas = paginas
        self.urls = []

    def get(self, url, headers=None, **_):
        self.urls.append(url)
        pagina = self.paginas.get(url)
        return Respuesta(404, "") if pagina is None else Respuesta(200, pagina)


def transfermarkt():
    return WebFalsa({URL_LIGA: PAGINA_LIGA, URL_EQUIPO: PAGINA_EQUIPO})


# --- futbolfantasy.com --------------------------------------------------------------------------


def url_puntos(jornada):
    return f"https://www.futbolfantasy.com/laliga/puntos/{TEMPORADA + 1}/{jornada}/laliga-fantasy"


def pagina_puntos(jornada):
    """Una jornada ya disputada con un partido del Barcelona en el que puntúa Raphinha."""
    caja = "racha-box columna_puntos mx-auto point"
    return f"""<html><body>
<div class="col-6 col-lg-2">
    <div class="local score">1</div>
    <div class="visitante score">1</div>
</div>
<div class="fecha">
    Jornada {jornada}. Lunes, 12 de octubre del 2026 a las 21:00h
</div>
<h2 class="title">Puntos <span class="game"></span> del Barcelona</h2>
<table><tbody>
<tr class="plegado plegable">
  <td class="name" data-posicion-laliga-fantasy="Delantero">
    <i class="fa fa-plus desplegar" aria-hidden="true"></i>
    <i class="fa fa-minus plegar" aria-hidden="true"></i> Raphinha
  </td>
  <td class="data bold d-flex">
    <span class="{caja} high laliga-fantasy ">7</span><span class="{caja} low comunio scale2">4</span>
  </td>
</tr>
<tr class="desglose">
  <td colspan="3">
    <div class="desg laliga-fantasy">
      <a class="link" href="https://www.futbolfantasy.com/jugadores/raphinha/laliga-26-27">Ver la ficha del jugador</a>
    </div>
  </td>
</tr>
</tbody></table>
</body></html>"""  # noqa: E501


# Puntos por jornada. La plantilla solo admite 1-4-3-3: cambian el portero y los defensas.
# J2: recomendado 54, mejor 69 y elección simple (por la j1) 59.
# J3: recomendado 36, mejor 38 y elección simple (por la media de j1 y j2) 34.
PUNTOS = {
    1: {"Jan Oblak": 10, "Miguel Gutiérrez": 9, "Jules Koundé": 8, "Pau Cubarsí": 7,
        "Alejandro Balde": 6},
    2: {"Jan Oblak": 2, "Augusto Batalla": 9, "Jules Koundé": 4, "Pau Cubarsí": 5,
        "Dani Vivian": 6, "Miguel Gutiérrez": 3, "Alejandro Balde": 11, "Pedri": 7,
        "Federico Valverde": 1, "Lamine Yamal": 8, "Raphinha": 10, "Julián Álvarez": 2,
        "Nico Williams": 6},
    3: {"Jan Oblak": 1, "Augusto Batalla": 3, "Jules Koundé": 2, "Pau Cubarsí": 2,
        "Dani Vivian": 2, "Miguel Gutiérrez": 2, "Pedri": 5, "Federico Valverde": 5,
        "Lamine Yamal": 5, "Raphinha": 4, "Julián Álvarez": 4, "Nico Williams": 4},
}  # fmt: skip
CIFRAS_DEL_CASO = {2: (54, 69, 59), 3: (36, 38, 34)}


def guardar_puntos(jornadas):
    """Deja en la base de tests la lista oficial y los puntos de las `jornadas`."""
    motor = create_engine(URL_TESTS)
    try:
        with motor.begin() as conexion:
            for identificador, nombre, posicion, _ in OFICIALES:
                conexion.execute(
                    text(
                        "INSERT INTO jugador (temporada, id, nombre, posicion, equipo, equipos)"
                        " VALUES (:temporada, :id, :nombre, :posicion, 'FC Barcelona',"
                        " CAST(:equipos AS jsonb)) ON CONFLICT DO NOTHING"
                    ),
                    {
                        "temporada": TEMPORADA,
                        "id": identificador,
                        "nombre": nombre,
                        "posicion": posicion,
                        "equipos": json.dumps(["FC Barcelona"]),
                    },
                )
            for jornada in jornadas:
                for nombre, puntos in PUNTOS[jornada].items():
                    conexion.execute(
                        text(
                            "INSERT INTO puntos (temporada, jornada, jugador_id, nombre, puntos)"
                            " VALUES (:temporada, :jornada, :jugador_id, :nombre, :puntos)"
                        ),
                        {
                            "temporada": TEMPORADA,
                            "jornada": jornada,
                            "jugador_id": ID[nombre],
                            "nombre": nombre,
                            "puntos": puntos,
                        },
                    )
    finally:
        motor.dispose()


def filas_de_puntos(motor, jornada):
    with motor.connect() as conexion:
        return conexion.execute(
            text("SELECT count(*) FROM puntos WHERE temporada = :temporada AND jornada = :jornada"),
            {"temporada": TEMPORADA, "jornada": jornada},
        ).scalar_one()


# --- Insights normalizados de una jornada ingerida ----------------------------------------------
# Pedri tiene 11 insights y Raphinha 1. Con los vectores de `OpenAIFalso`, a Pedri le llegan 10
# de los suyos y a Raphinha el suyo y 9 de Pedri: la recuperación da de media una precisión
# de (1 + 0,1) / 2 = 0,55 y una cobertura de (10/11 + 1) / 2 ≈ 0,9545.


def insight_normalizado(nombre, razon, video_id, jornada):
    return {
        "jugador": nombre,
        "jugador_id": ID[nombre],
        "equipo": "FC Barcelona",
        "posicion": POSICION[nombre],
        "nombre_transcrito": nombre,
        "accion": "alinear",
        "confianza": 0.9,
        "razon_corta": razon,
        "criterios": {
            "forma_actual": None,
            "dinamica_equipo": None,
            "calendario_rival": None,
            "prediccion_puntos": None,
        },
        "quote_original": None,
        "fuente": {
            "canal": "carrasco",
            "video_id": video_id,
            "titulo": f"Jornada {jornada}",
            "fecha": "2026-10-01",
            "jornada": jornada,
            "temporada": TEMPORADA,
            "url": f"https://youtube.com/watch?v={video_id}",
            "chunk": None,
        },
    }


def guardar_oficiales():
    en_base.guardar_jugadores(
        URL_TESTS,
        TEMPORADA,
        [
            {"id": identificador, "nombre": nombre, "posicion": posicion, "equipo": "FC Barcelona"}
            for identificador, nombre, posicion, _ in OFICIALES
        ],
    )


def guardar_normalizados(jornada):
    """Deja en la base los insights de la jornada tal como los deja la ingesta, con su jugador."""
    insights = [
        insight_normalizado(
            "Pedri", f"Pedri suma en cada partido {n}", f"j{jornada:02d}pedri{n:02d}", jornada
        )
        for n in range(11)
    ] + [
        insight_normalizado(
            "Raphinha", "Raphinha vive en racha", f"j{jornada:02d}raphinha00", jornada
        )
    ]
    guardar_oficiales()
    en_base.guardar_insights(URL_TESTS, insights)


def guardar_sin_resolver(jornada):
    """Deja en la base un insight extraído de la jornada cuyo nombre no se resolvió."""
    sin_jugador = {
        **insight_normalizado("Pedri", "Nadie sabe quién es", f"j{jornada:02d}nadie", jornada),
        "jugador": "Fulanito",
        "jugador_id": None,
        "nombre_transcrito": "Fulanito",
    }
    en_base.guardar_insights(URL_TESTS, [sin_jugador])


# --- Conjuntos etiquetados ----------------------------------------------------------------------

# Nombres: 2 correctos, 1 resuelto a otro jugador y 2 eliminados (uno esperaba nulo).
# Precisión 2/3, cobertura 2/4 y eliminados 2/5.
CONJUNTO_NOMBRES = [
    ("Rafiña", "Rafiña está en un momento brutal", ID["Raphinha"], ID["Raphinha"]),
    ("Pedri", "Pedri tiene que jugar sí o sí", ID["Pedri"], ID["Pedri"]),
    ("Chamenamení", "Chamenamení vuelve al once", ID["Pau Cubarsí"], ID["Dani Vivian"]),
    ("Ok Bueno", "ok bueno, vamos con el siguiente", None, None),
    ("Gabi", "Gabi vuelve a entrenar", ID["Federico Valverde"], None),
]

RAZON_PEDRI = "Pedri llega con tres goles en dos partidos"
RAZON_RAPHINHA = "Raphinha marca en cada jornada"
RAZON_KOUNDE = "Koundé cierra su banda sin fallos"
RAZON_LAMINE = "Lamine Yamal vuelve tras la lesión"


def insight_extraido(jugador, razon, accion="alinear"):
    return {
        "jugador": jugador,
        "accion": accion,
        "confianza": 0.8,
        "razon_corta": razon,
        "criterios": {
            "forma_actual": None,
            "dinamica_equipo": None,
            "calendario_rival": None,
            "prediccion_puntos": None,
        },
        "quote_original": None,
    }


# Extracción: del TEXTOUNO se esperan 5 y se extraen 4, 3 de ellos correctos (precisión 0,75 y
# cobertura 0,6). El TEXTODOS no tiene ninguno.
EXTRAIDOS = {
    "TEXTOUNO": [
        insight_extraido("Pedri", RAZON_PEDRI),
        insight_extraido("Raphinha", RAZON_RAPHINHA),
        insight_extraido("Jules Koundé", RAZON_KOUNDE),
        insight_extraido("Lamine Yamal", RAZON_LAMINE),
    ],
    "TEXTODOS": [],
}
ESPERADOS = {
    "TEXTOUNO": [
        ("Pedri", "alinear"),
        ("Raphinha", "alinear"),
        ("Jules Koundé", "alinear"),
        ("Jan Oblak", "evitar"),
        ("Dani Vivian", "alinear"),
    ],
    "TEXTODOS": [],
}


def texto_del_conjunto(marca, chunk):
    return {
        "canal": "jornada_perfecta",
        "video_id": "abc123def45",
        "titulo": "ONCE IDEAL JORNADA 2",
        "fecha": "2026-09-01",
        "jornada": 2,
        "temporada": TEMPORADA,
        "url": "https://www.youtube.com/watch?v=abc123def45",
        "chunk": chunk,
        "texto": f"{marca} El analista repasa sus recomendaciones de la jornada",
        "insights_esperados": [{"jugador": j, "accion": a} for j, a in ESPERADOS[marca]],
    }


def escribir_conjunto(datos, nombre, contenido):
    fichero = datos / "evaluacion" / f"{nombre}.json"
    fichero.parent.mkdir(parents=True, exist_ok=True)
    texto = contenido if isinstance(contenido, str) else json.dumps(contenido, ensure_ascii=False)
    fichero.write_text(texto, encoding="utf-8")
    return fichero


def preparar(datos, sin=(), casos=(2,), ingeridas=None, sin_puntos=()):
    """Los tres conjuntos (salvo los de `sin`), las jornadas ingeridas y los puntos guardados de
    todas las jornadas salvo las de `sin_puntos`."""
    if "nombres" not in sin:
        escribir_conjunto(
            datos,
            "nombres",
            {
                "temporada": TEMPORADA,
                "nombres": [
                    {"nombre_transcrito": n, "cita": c, "jugador_id": esperado}
                    for n, c, esperado, _ in CONJUNTO_NOMBRES
                ],
            },
        )
    if "extraccion" not in sin:
        escribir_conjunto(
            datos,
            "extraccion",
            {"textos": [texto_del_conjunto("TEXTOUNO", 0), texto_del_conjunto("TEXTODOS", 1)]},
        )
    if "recomendacion" not in sin:
        escribir_conjunto(
            datos,
            "recomendacion",
            {
                "casos": [
                    {"temporada": TEMPORADA, "jornada": j, "plantilla": PLANTILLA} for j in casos
                ]
            },
        )
    for jornada in casos if ingeridas is None else ingeridas:
        guardar_normalizados(jornada)
    guardar_puntos([jornada for jornada in PUNTOS if jornada not in sin_puntos])


# --- OpenAI -------------------------------------------------------------------------------------

RESUMEN_PEDRI = "Pedri vuelve a ser titular y es el capitán"
RESUMEN_RAPHINHA = "Raphinha juega de extremo zurdo"
RESUMENES = {"Pedri": RESUMEN_PEDRI, "Raphinha": RESUMEN_RAPHINHA}

_ESCAPE_UNICODE = re.compile(r"\\+u([0-9a-fA-F]{4})")


def _respuesta(contenido):
    mensaje = SimpleNamespace(
        role="assistant",
        content=json.dumps(contenido, ensure_ascii=False),
        refusal=None,
        tool_calls=None,
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason="stop")])


def _vector(texto):
    if "Pedri" in texto:
        eje = 0
    elif "Raphinha" in texto:
        eje = 1
    else:
        eje = 2
    return [1.0 if n == eje else 0.0 for n in range(1536)]


class OpenAIFalso:
    """Hace de cliente de OpenAI para todas las evaluaciones.

    Cada petición de chat se atiende según el nombre del esquema de respuesta que pide. Los
    vectores separan los textos que nombran a Pedri, a Raphinha y a ninguno de los dos. Solo
    Pedri y Raphinha tienen un resumen que juzgar: los demás jugadores salen `sin_datos`.
    Cuenta las extracciones por marca de texto y las peticiones del once.
    """

    def __init__(self):
        self.extracciones = Counter()
        self.onces = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._crear))
        self.embeddings = SimpleNamespace(create=self._embeddings)

    def _embeddings(self, *, model, input, **_):
        textos = [input] if isinstance(input, str) else list(input)
        return SimpleNamespace(data=[SimpleNamespace(embedding=_vector(t)) for t in textos])

    def _crear(self, **peticion):
        sin_instrucciones = [
            mensaje
            for mensaje in peticion.get("messages", [])
            if not (isinstance(mensaje, dict) and mensaje.get("role") == "system")
        ]
        enviado = json.dumps(sin_instrucciones, ensure_ascii=False, default=str)
        enviado = _ESCAPE_UNICODE.sub(lambda escape: chr(int(escape.group(1), 16)), enviado)
        esquema = (peticion.get("response_format") or {}).get("json_schema", {}).get("name")
        if esquema == "insights_extraidos":
            marca = next(m for m in EXTRAIDOS if m in enviado)
            self.extracciones[marca] += 1
            return _respuesta({"insights": EXTRAIDOS[marca]})
        if esquema == "jugador_resuelto":
            elegido = next(
                (obtenido for _, cita, _, obtenido in CONJUNTO_NOMBRES if cita in enviado),
                ID["Raphinha"] if "Rafiña" in enviado else None,
            )
            return _respuesta({"jugador_id": elegido})
        if esquema == "resumen_jugador":
            return self._resumir(enviado)
        if esquema == "recomendacion_once":
            self.onces += 1
            return _respuesta(
                {
                    "once_recomendado": [
                        {
                            "jugador": nombre,
                            "posicion": POSICION[nombre],
                            "confianza": 0.75,
                            "justificacion": "En forma",
                        }
                        for nombre in ONCE
                    ],
                    "advertencias": [],
                    "resumen": "Once de prueba",
                }
            )
        raise AssertionError(f"Petición inesperada con esquema {esquema!r}")

    def _resumir(self, enviado):
        nombrados = [n for n in NOMBRES if n in enviado]
        otros = [n for n in nombrados if n not in RESUMENES]
        if len(otros) > 1:
            raise AssertionError(f"Petición de resumen con varios jugadores: {otros}")
        sujeto = otros[0] if otros else "Raphinha" if "Raphinha" in nombrados else "Pedri"
        return _respuesta(
            {
                "jugador": sujeto,
                "posicion": POSICION[sujeto],
                "accion_recomendada": "alinear" if sujeto in RESUMENES else "sin_datos",
                "confianza_media": 0.8,
                "resumen": RESUMENES.get(sujeto, "No hay información suficiente"),
                "fuentes": ["carrasco - Jornada 2"],
            }
        )


# --- Juez de RAGAS -------------------------------------------------------------------------------

NO_RESPALDADA_INSIGHT = ("Pedri lanza los penaltis", "El texto no habla de penaltis")
NO_RESPALDADA_RESUMEN = ("Pedri es el capitán", "Ningún insight habla de la capitanía")

# Insights: Pedri 1/3, Raphinha 1, Koundé 1 y Lamine 0; media 7/12 ≈ 0,5833.
# Resúmenes: Pedri 1/2 y Raphinha 0; media 0,25.
VEREDICTOS = {
    RAZON_PEDRI: [
        ("Pedri marca goles", 1, "Lleva tres goles"),
        ("Pedri es titular indiscutible", 0, "El texto no dice que sea titular"),
        (*NO_RESPALDADA_INSIGHT[:1], 0, NO_RESPALDADA_INSIGHT[1]),
    ],
    RAZON_RAPHINHA: [("Raphinha está en racha", 1, "Marca cada jornada")],
    RAZON_KOUNDE: [("Koundé defiende bien", 1, "Cierra su banda")],
    RAZON_LAMINE: [("Lamine Yamal vuelve a jugar", 0, "El texto no nombra a Lamine Yamal")],
    RESUMEN_PEDRI: [
        ("Pedri vuelve a ser titular", 1, "Lo dicen los insights"),
        (*NO_RESPALDADA_RESUMEN[:1], 0, NO_RESPALDADA_RESUMEN[1]),
    ],
    RESUMEN_RAPHINHA: [("Raphinha juega de extremo", 0, "Ningún insight dice su demarcación")],
}


def entrada(prompt):
    """Los datos que RAGAS pone al final de su petición al juez, como diccionario."""
    return json.loads(prompt.rsplit("input: ", 1)[1].rsplit("Output:", 1)[0])


class JuezFalso(InstructorBaseRagasLLM):
    """Hace de modelo juez de RAGAS: reconoce la respuesta juzgada (una razón de insight o un
    resumen) por su texto y sus afirmaciones en la petición de veredictos."""

    def generate(self, prompt, response_model):
        raise AssertionError("RAGAS debe usar agenerate")

    async def agenerate(self, prompt, response_model):
        datos = entrada(prompt)
        if response_model is StatementGeneratorOutput:
            juzgadas = [r for r in VEREDICTOS if r in datos["answer"]]
            if len(juzgadas) != 1:
                raise AssertionError(f"Respuesta a juzgar inesperada: {datos['answer']!r}")
            return StatementGeneratorOutput(statements=[a for a, _, _ in VEREDICTOS[juzgadas[0]]])
        if response_model is NLIStatementOutput:
            veredictos = next(
                v for v in VEREDICTOS.values() if [a for a, _, _ in v] == datos["statements"]
            )
            return NLIStatementOutput(
                statements=[
                    {"statement": a, "reason": motivo, "verdict": v} for a, v, motivo in veredictos
                ]
            )
        raise AssertionError(f"Modelo de salida inesperado: {response_model}")


# --- Ejecución ----------------------------------------------------------------------------------


def servicios(cliente=None, futbolfantasy=None):
    cliente = cliente or OpenAIFalso()
    juez = JuezFalso()
    return Servicios(
        youtube=lambda clave: None,
        transcripciones=None,
        transfermarkt=transfermarkt(),
        openai=lambda clave: cliente,
        esperar=lambda segundos: None,
        futbolfantasy=futbolfantasy or WebFalsa({}),
        juez=lambda clave, modelo: juez,
        ahora=lambda: AHORA,
    )


@dataclass
class Ejecucion:
    codigo: int
    salida: str
    errores: str


def evaluar(capsys, con=None):
    """Lanza `fantasy-copilot evaluar` en el mismo proceso."""
    errores_de_salida = ""
    try:
        codigo = main(["evaluar"], servicios=con or servicios())
    except SystemExit as salida:
        codigo = salida.code
        if isinstance(codigo, str):
            errores_de_salida, codigo = codigo, 1
        codigo = codigo or 0
    capturado = capsys.readouterr()
    return Ejecucion(codigo, capturado.out, capturado.err + errores_de_salida)


def informes(datos):
    return sorted((datos / "evaluacion" / "informes").glob("*"))


def informe(datos):
    return (datos / "evaluacion" / "informes" / f"{FECHA}.md").read_text(encoding="utf-8")


_NUMERO = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)([^\S\n]*%)?")


def muestra_fraccion(texto, valor):
    """Si el texto da `valor` como fracción (0.67, 0,67) o como porcentaje (67 %)."""
    numeros = [
        float(cifra.replace(",", ".")) / (100 if porcentaje else 1)
        for cifra, porcentaje in _NUMERO.findall(texto)
    ]
    return any(abs(numero - valor) <= 0.005 for numero in numeros)


def muestra_entero(texto, valor):
    return re.search(rf"(?<![\d.,]){valor}(?!\d|[.,]\d)", texto) is not None


def muestra(texto, valor):
    return (
        muestra_entero(texto, valor) if isinstance(valor, int) else muestra_fraccion(texto, valor)
    )


def seccion(texto, palabra):
    """El texto bajo el primer encabezado Markdown que contiene `palabra`, hasta el siguiente
    encabezado de su nivel o de uno superior."""
    lineas = texto.splitlines()
    nivel = None
    for numero, linea in enumerate(lineas):
        marca = re.match(r"\s*(#+)\s", linea)
        if marca and palabra.lower() in linea.lower():
            nivel, inicio = len(marca.group(1)), numero + 1
            break
    assert nivel is not None, f"El informe no tiene ningún encabezado con {palabra!r}:\n{texto}"
    bloque = []
    for linea in lineas[inicio:]:
        marca = re.match(r"\s*(#+)\s", linea)
        if marca and len(marca.group(1)) <= nivel:
            break
        bloque.append(linea)
    return "\n".join(bloque)


def cifras_de(texto, etiqueta):
    """Las cifras que acompañan a `etiqueta`: `5 nombres`, `Nombres: 5` o `| Nombres | 5 |`."""
    espacio = r"[^\S\n]"
    patron = (
        rf"(\d+){espacio}+(?:\w+{espacio}+)?{etiqueta}"
        rf"|{etiqueta}\w*(?:{espacio}+\w+)?{espacio}*[:|]{espacio}*(\d+)"
    )
    return [int(a or b) for a, b in re.findall(patron, texto, re.IGNORECASE)]


CIFRAS = [
    pytest.param(2 / 3, id="precision_de_los_nombres"),
    pytest.param(0.5, id="cobertura_de_los_nombres"),
    pytest.param(0.4, id="eliminados_de_los_nombres"),
    pytest.param(0.75, id="precision_de_la_extraccion"),
    pytest.param(0.6, id="cobertura_de_la_extraccion"),
    pytest.param(7 / 12, id="fidelidad_media_de_los_insights"),
    pytest.param(0.55, id="precision_media_de_la_recuperacion"),
    pytest.param(21 / 22, id="cobertura_media_de_la_recuperacion"),
    pytest.param(54, id="puntos_del_once_recomendado"),
    pytest.param(69, id="puntos_del_mejor_once"),
    pytest.param(59, id="puntos_de_la_eleccion_simple"),
    pytest.param(0.25, id="fidelidad_media_de_los_resumenes"),
]


# --- Tests --------------------------------------------------------------------------------------


def test_sin_ningun_conjunto_termina_con_codigo_1_nombrando_los_ficheros_y_sin_informe(
    capsys, datos
):
    resultado = evaluar(capsys)

    assert resultado.codigo == 1
    faltan = [
        fichero
        for fichero in ("nombres.json", "extraccion.json", "recomendacion.json")
        if fichero not in resultado.salida + resultado.errores
    ]
    assert faltan == []
    assert informes(datos) == []


def test_un_conjunto_danado_termina_con_codigo_1_con_su_mensaje_y_sin_informe(capsys, datos):
    preparar(datos)
    escribir_conjunto(datos, "extraccion", {"textos": "no es una lista"})
    with pytest.raises(ErrorConjunto) as error:
        evaluar_extraccion(datos_dir=datos, modelo="modelo", cliente=OpenAIFalso())

    resultado = evaluar(capsys)

    assert resultado.codigo == 1
    assert str(error.value) in resultado.errores
    assert informes(datos) == []


def test_con_los_tres_conjuntos_termina_con_codigo_0_y_escribe_el_informe_con_la_fecha_del_dia(
    capsys, datos
):
    preparar(datos)

    resultado = evaluar(capsys)

    assert resultado.codigo == 0
    assert [ruta.name for ruta in informes(datos)] == [f"{FECHA}.md"]


def test_el_informe_de_un_dia_sustituye_al_que_ya_habia_de_ese_dia(capsys, datos):
    preparar(datos)
    carpeta = datos / "evaluacion" / "informes"
    carpeta.mkdir(parents=True)
    (carpeta / f"{FECHA}.md").write_text("INFORME ANTERIOR DEL MISMO DIA", encoding="utf-8")

    evaluar(capsys)

    assert [ruta.name for ruta in informes(datos)] == [f"{FECHA}.md"]
    assert "INFORME ANTERIOR" not in informe(datos)


@pytest.mark.parametrize("valor", CIFRAS)
def test_la_salida_muestra_la_cifra_de_cada_evaluacion(capsys, datos, valor):
    preparar(datos)

    resultado = evaluar(capsys)

    assert muestra(resultado.salida, valor), resultado.salida


@pytest.mark.parametrize("valor", CIFRAS)
def test_el_informe_recoge_la_cifra_de_cada_evaluacion(capsys, datos, valor):
    preparar(datos)

    evaluar(capsys)

    assert muestra(informe(datos), valor), informe(datos)


@pytest.mark.parametrize(
    "etiqueta, elementos", [("nombre", 5), ("texto", 2), ("caso", 2)], ids=lambda x: str(x)
)
def test_el_informe_da_el_numero_de_elementos_de_cada_conjunto(capsys, datos, etiqueta, elementos):
    preparar(datos, casos=(2, 3))

    evaluar(capsys)

    assert elementos in cifras_de(informe(datos), etiqueta), informe(datos)


def test_el_informe_da_los_modelos_de_la_configuracion(capsys, datos):
    preparar(datos)

    evaluar(capsys)

    assert [m for m in MODELOS.values() if m not in informe(datos)] == []


@pytest.mark.parametrize("jornada", [2, 3])
def test_el_informe_da_una_fila_por_caso_con_jornada_temporada_puntos_y_fidelidad(
    capsys, datos, jornada
):
    preparar(datos, casos=(2, 3))

    evaluar(capsys)

    cifras = (jornada, TEMPORADA, *CIFRAS_DEL_CASO[jornada])
    filas = [
        linea
        for linea in informe(datos).splitlines()
        if all(muestra_entero(linea, cifra) for cifra in cifras) and muestra_fraccion(linea, 0.25)
    ]
    assert len(filas) == 1, informe(datos)


@pytest.mark.parametrize(
    "afirmacion, motivo",
    [NO_RESPALDADA_INSIGHT, NO_RESPALDADA_RESUMEN],
    ids=["de_un_insight", "de_un_resumen"],
)
def test_el_informe_da_aparte_cada_afirmacion_no_respaldada_con_su_motivo(
    capsys, datos, afirmacion, motivo
):
    preparar(datos)

    evaluar(capsys)

    no_respaldadas = seccion(informe(datos), "respaldad")
    assert afirmacion in no_respaldadas
    assert motivo in no_respaldadas


# Por conjunto: el encabezado de su sección y una cifra que solo sale si se evalúa.
CONJUNTOS = {
    "nombres": ("nombres", 2 / 3),
    "extraccion": ("extracción", 0.75),
    "recomendacion": ("recomendación", 54),
}


@pytest.mark.parametrize("ausente", list(CONJUNTOS))
def test_si_falta_un_conjunto_termina_con_codigo_0_y_escribe_el_informe(capsys, datos, ausente):
    preparar(datos, sin=(ausente,))

    resultado = evaluar(capsys)

    assert resultado.codigo == 0, resultado.errores
    assert [ruta.name for ruta in informes(datos)] == [f"{FECHA}.md"]


@pytest.mark.parametrize("ausente", list(CONJUNTOS))
def test_si_falta_un_conjunto_los_demas_se_evaluan_e_informan(capsys, datos, ausente):
    preparar(datos, sin=(ausente,))

    evaluar(capsys)

    sin_cifra = [
        conjunto
        for conjunto, (_, cifra) in CONJUNTOS.items()
        if conjunto != ausente and not muestra(informe(datos), cifra)
    ]
    assert sin_cifra == [], informe(datos)


@pytest.mark.parametrize("ausente", list(CONJUNTOS))
def test_si_falta_un_conjunto_su_seccion_del_informe_dice_que_no_hay_conjunto(
    capsys, datos, ausente
):
    preparar(datos, sin=(ausente,))

    evaluar(capsys)

    encabezado, _ = CONJUNTOS[ausente]
    assert "no hay conjunto" in seccion(informe(datos), encabezado).lower()


def test_un_caso_de_una_jornada_sin_ingerir_avisa_de_la_ingesta_que_hay_que_ejecutar(capsys, datos):
    preparar(datos, casos=(2, 5), ingeridas=(2,))

    resultado = evaluar(capsys)

    assert "ingesta --jornada 5 --temporada 2026" in resultado.salida + resultado.errores


def test_un_caso_de_una_jornada_sin_ningun_insight_con_jugador_en_la_base_avisa_de_la_ingesta(
    capsys, datos
):
    preparar(datos, casos=(2, 5), ingeridas=(2,))
    guardar_sin_resolver(5)

    resultado = evaluar(capsys)

    assert (
        "No hay datos de la jornada 5 de la temporada 2026: ejecuta antes fantasy-copilot "
        "ingesta --jornada 5 --temporada 2026" in resultado.salida + resultado.errores
    )


def test_un_caso_de_una_jornada_sin_ingerir_no_impide_evaluar_los_demas(capsys, datos):
    preparar(datos, casos=(5, 2), ingeridas=(2,))

    resultado = evaluar(capsys)

    assert resultado.codigo == 0
    filas = [
        linea
        for linea in informe(datos).splitlines()
        if all(muestra_entero(linea, cifra) for cifra in CIFRAS_DEL_CASO[2])
    ]
    assert filas, informe(datos)


def test_cada_texto_de_extraccion_se_extrae_una_sola_vez(capsys, datos):
    preparar(datos)
    cliente = OpenAIFalso()

    evaluar(capsys, con=servicios(cliente=cliente))

    assert cliente.extracciones == {"TEXTOUNO": 1, "TEXTODOS": 1}


def insights_y_trozos(motor):
    with motor.connect() as conexion:
        return tuple(
            conexion.execute(text(f"SELECT count(*) FROM {tabla}")).scalar_one()
            for tabla in ("insight", "trozo")
        )


def test_la_evaluacion_de_la_extraccion_no_deja_insights_ni_trozos_en_la_base(capsys, datos, base):
    preparar(datos)
    # Los insights de las jornadas ingeridas ya están en la base; la extracción no añade más.
    antes = insights_y_trozos(base)

    evaluar(capsys)

    assert insights_y_trozos(base) == antes


def test_un_texto_del_conjunto_ya_procesado_en_la_base_se_envia_igualmente_a_openai(
    capsys, datos, base
):
    preparar(datos)
    del_conjunto = texto_del_conjunto("TEXTOUNO", 0)
    with base.begin() as conexion:
        conexion.execute(
            text(
                "INSERT INTO jornada (temporada, numero) VALUES (:temporada, :jornada)"
                " ON CONFLICT DO NOTHING"
            ),
            del_conjunto,
        )
        conexion.execute(
            text(
                "INSERT INTO video (video_id, canal, titulo, fecha, url, temporada, jornada)"
                " VALUES (:video_id, :canal, :titulo, CAST(:fecha AS date), :url, :temporada,"
                " :jornada)"
            ),
            del_conjunto,
        )
        conexion.execute(
            text(
                "INSERT INTO trozo (video_id, chunk, estado)"
                " VALUES (:video_id, :chunk, 'procesado')"
            ),
            del_conjunto,
        )
    cliente = OpenAIFalso()

    evaluar(capsys, con=servicios(cliente=cliente))

    assert cliente.extracciones["TEXTOUNO"] == 1


def test_cada_caso_de_recomendacion_se_recomienda_una_sola_vez(capsys, datos):
    preparar(datos, casos=(2, 3))
    cliente = OpenAIFalso()

    evaluar(capsys, con=servicios(cliente=cliente))

    assert cliente.onces == 2


def test_un_caso_con_un_nombre_aproximado_en_la_plantilla_se_recomienda(capsys, datos):
    preparar(datos)
    plantilla = [
        {**jugador, "nombre": "Rafiña"} if jugador["nombre"] == "Raphinha" else jugador
        for jugador in PLANTILLA
    ]
    escribir_conjunto(
        datos,
        "recomendacion",
        {"casos": [{"temporada": TEMPORADA, "jornada": 2, "plantilla": plantilla}]},
    )
    cliente = OpenAIFalso()

    evaluar(capsys, con=servicios(cliente=cliente))

    assert cliente.onces == 1


def test_se_descargan_los_puntos_que_faltan_de_la_jornada_y_las_anteriores_y_no_los_guardados(
    capsys, datos
):
    preparar(datos, casos=(3,), sin_puntos=(2, 3))
    web = WebFalsa({url_puntos(2): pagina_puntos(2), url_puntos(3): pagina_puntos(3)})

    evaluar(capsys, con=servicios(futbolfantasy=web))

    assert sorted(web.urls) == [url_puntos(2), url_puntos(3)]


# --- Conjuntos de nombres y de recomendación dañados --------------------------------------------
# Cada uno con lo que debe nombrar el mensaje de error.

DANADOS = [
    pytest.param(
        "nombres",
        {"temporada": TEMPORADA, "nombres": "no es una lista"},
        [r"nombres\.json"],
        id="nombres_sin_lista",
    ),
    pytest.param(
        "recomendacion",
        {"casos": [{"temporada": TEMPORADA, "plantilla": []}]},
        [r"recomendacion\.json", r"caso\W{0,3}1\b"],
        id="caso_sin_jornada",
    ),
    pytest.param(
        "recomendacion",
        {
            "casos": [
                {
                    "temporada": TEMPORADA,
                    "jornada": 2,
                    "plantilla": [
                        *PLANTILLA,
                        {"nombre": "Jugador Inventado", "posicion": "defensa"},
                    ],
                }
            ]
        },
        [r"caso\W{0,3}1\b", r"Jugador Inventado"],
        id="jugador_fuera_de_la_lista_oficial",
    ),
]


class OpenAIQueCuenta(OpenAIFalso):
    """Cuenta todas las peticiones a OpenAI: de chat, de embeddings y del juez de RAGAS."""

    def __init__(self):
        super().__init__()
        self.peticiones = 0
        crear, vectorizar = self._crear, self._embeddings
        self.chat.completions.create = lambda **p: self._contar(crear, **p)
        self.embeddings.create = lambda **p: self._contar(vectorizar, **p)

    def _contar(self, peticion, **argumentos):
        self.peticiones += 1
        return peticion(**argumentos)


class JuezQueCuenta(JuezFalso):
    def __init__(self, cliente):
        super().__init__()
        self.cliente = cliente

    async def agenerate(self, prompt, response_model):
        self.cliente.peticiones += 1
        return await super().agenerate(prompt, response_model)


@pytest.mark.parametrize("conjunto, contenido, nombrados", DANADOS)
def test_un_conjunto_de_nombres_o_recomendacion_danado_termina_con_codigo_1_nombrado_y_sin_informe(
    capsys, datos, conjunto, contenido, nombrados
):
    preparar(datos)
    escribir_conjunto(datos, conjunto, contenido)

    resultado = evaluar(capsys)

    assert resultado.codigo == 1
    mensaje = resultado.salida + resultado.errores
    assert [n for n in nombrados if not re.search(n, mensaje, re.IGNORECASE)] == [], mensaje
    assert informes(datos) == []


# Un jugador fuera de la lista oficial se consulta a la resolución de nombres antes de rechazarse.
DANADOS_SIN_CONSULTAR_NOMBRES = DANADOS[:2]


@pytest.mark.parametrize("conjunto, contenido, nombrados", DANADOS_SIN_CONSULTAR_NOMBRES)
def test_un_conjunto_de_nombres_o_recomendacion_danado_no_hace_ninguna_peticion_a_openai(
    capsys, datos, conjunto, contenido, nombrados
):
    preparar(datos)
    escribir_conjunto(datos, conjunto, contenido)
    cliente = OpenAIQueCuenta()
    con = servicios(cliente=cliente)
    juez = JuezQueCuenta(cliente)
    con.juez = lambda clave, modelo: juez

    evaluar(capsys, con=con)

    assert cliente.peticiones == 0


# --- Una plantilla con un nombre que la resolución de nombres no asigna -------------------------
# El doble de OpenAI no resuelve «Jugador Inventado»: su petición de resolución devuelve `None`.

PLANTILLA_CON_INVENTADO = [*PLANTILLA, {"nombre": "Jugador Inventado", "posicion": "delantero"}]


class JuezQueCuentaJuicios(JuezFalso):
    def __init__(self):
        super().__init__()
        self.juicios = 0

    async def agenerate(self, prompt, response_model):
        self.juicios += 1
        return await super().agenerate(prompt, response_model)


def evaluar_contando_onces_y_juicios(capsys):
    cliente = OpenAIFalso()
    con = servicios(cliente=cliente)
    juez = JuezQueCuentaJuicios()
    con.juez = lambda clave, modelo: juez
    resultado = evaluar(capsys, con=con)
    return resultado, cliente.onces, juez.juicios


def test_un_unico_caso_con_un_nombre_sin_resolver_no_pide_el_once_ni_el_juez(capsys, datos):
    preparar(datos)
    escribir_conjunto(
        datos,
        "recomendacion",
        {"casos": [{"temporada": TEMPORADA, "jornada": 2, "plantilla": PLANTILLA_CON_INVENTADO}]},
    )

    resultado, onces, juicios = evaluar_contando_onces_y_juicios(capsys)

    assert (onces, juicios) == (0, 0), resultado.salida + resultado.errores


def casos_valido_y_con_inventado(datos):
    preparar(datos, casos=(2, 3))
    escribir_conjunto(
        datos,
        "recomendacion",
        {
            "casos": [
                {"temporada": TEMPORADA, "jornada": 2, "plantilla": PLANTILLA},
                {"temporada": TEMPORADA, "jornada": 3, "plantilla": PLANTILLA_CON_INVENTADO},
            ]
        },
    )


def test_un_nombre_sin_resolver_en_el_segundo_caso_no_pide_el_once_del_primero_ni_el_juez(
    capsys, datos
):
    casos_valido_y_con_inventado(datos)

    resultado, onces, juicios = evaluar_contando_onces_y_juicios(capsys)

    assert (onces, juicios) == (0, 0), resultado.salida + resultado.errores


def test_un_nombre_sin_resolver_en_el_segundo_caso_termina_con_codigo_1_nombrandolo_y_sin_informe(
    capsys, datos
):
    casos_valido_y_con_inventado(datos)

    resultado, _, _ = evaluar_contando_onces_y_juicios(capsys)

    assert resultado.codigo == 1
    assert "Jugador Inventado" in resultado.salida + resultado.errores
    assert informes(datos) == []


# --- Un caso con puntos provisionales -----------------------------------------------------------
# La jornada 3 acabó el 20 de octubre a las 21:00 y se evalúa el 21 a las 12:00 (`AHORA`): sus
# puntos aún son provisionales.


def preparar_jornada_3_provisional(datos):
    preparar(datos, casos=(2, 3), sin_puntos=(3,))
    provisional = pagina_puntos(3).replace(
        "Lunes, 12 de octubre del 2026", "Martes, 20 de octubre del 2026"
    )
    return WebFalsa({url_puntos(3): provisional})


def test_un_caso_con_puntos_provisionales_no_impide_evaluar_los_demas(capsys, datos):
    web = preparar_jornada_3_provisional(datos)

    resultado = evaluar(capsys, con=servicios(futbolfantasy=web))

    assert resultado.codigo == 0, resultado.errores
    filas = [
        linea
        for linea in informe(datos).splitlines()
        if all(muestra_entero(linea, cifra) for cifra in CIFRAS_DEL_CASO[2])
    ]
    assert filas, informe(datos)


def test_un_caso_con_puntos_provisionales_avisa_de_que_se_salta_por_ser_provisionales(
    capsys, datos
):
    web = preparar_jornada_3_provisional(datos)

    resultado = evaluar(capsys, con=servicios(futbolfantasy=web))

    avisos = [
        linea
        for linea in (resultado.salida + resultado.errores).splitlines()
        if "provisional" in linea.lower() and muestra_entero(linea, 3)
    ]
    assert avisos, resultado.salida + resultado.errores


def test_un_caso_con_puntos_provisionales_sale_en_el_informe_como_no_evaluado(capsys, datos):
    web = preparar_jornada_3_provisional(datos)

    evaluar(capsys, con=servicios(futbolfantasy=web))

    no_evaluado = re.compile(r"provisional|sin evaluar|no evaluad|saltad", re.IGNORECASE)
    encabezado, saltados = "", []
    for linea in informe(datos).splitlines():
        if re.match(r"\s*#+\s", linea):
            encabezado = linea
        elif muestra_entero(linea, 3) and muestra_entero(linea, TEMPORADA):
            if no_evaluado.search(linea) or no_evaluado.search(encabezado):
                saltados.append(linea)
    assert saltados, informe(datos)


def test_un_caso_con_puntos_provisionales_no_pide_la_recomendacion_del_once(capsys, datos):
    web = preparar_jornada_3_provisional(datos)
    cliente = OpenAIFalso()

    evaluar(capsys, con=servicios(cliente=cliente, futbolfantasy=web))

    assert cliente.onces == 1


def test_los_puntos_provisionales_de_la_jornada_no_se_guardan(capsys, datos, base):
    web = preparar_jornada_3_provisional(datos)

    evaluar(capsys, con=servicios(futbolfantasy=web))

    assert filas_de_puntos(base, 3) == 0


# --- Proveedor de los modelos de texto ----------------------------------------------------------

CLAVE_ANTHROPIC = "clave-anthropic-de-prueba"


@pytest.fixture
def con_anthropic(monkeypatch):
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)


def servicios_con_anthropic(anthropic_falso=None, **opciones):
    """Servicios en los que el cliente de Anthropic se crea con la clave que recibe."""
    anthropic_falso = anthropic_falso or falso.AnthropicFalso(falso.como_openai(OpenAIFalso()))
    return replace(servicios(**opciones), anthropic=anthropic_falso.cliente)


def test_con_anthropic_sin_su_clave_evaluar_termina_con_el_error_de_la_variable(
    capsys, datos, monkeypatch
):
    preparar(datos)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")

    resultado = evaluar(capsys, con=servicios_con_anthropic())

    assert resultado.codigo != 0
    assert "Falta la variable de entorno ANTHROPIC_API_KEY" in resultado.errores


def test_con_anthropic_sin_su_clave_evaluar_no_hace_ninguna_peticion_a_servicios_externos(
    capsys, datos, monkeypatch
):
    preparar(datos)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")
    cliente = OpenAIQueCuenta()
    web, futbolfantasy = transfermarkt(), WebFalsa({})
    anthropic_falso = falso.AnthropicFalso(falso.como_openai(OpenAIFalso()))
    con = replace(
        servicios_con_anthropic(anthropic_falso, cliente=cliente, futbolfantasy=futbolfantasy),
        transfermarkt=web,
    )
    juez = JuezQueCuenta(cliente)
    con.juez = lambda clave, modelo: juez

    evaluar(capsys, con=con)

    peticiones = {
        "openai": cliente.peticiones,
        "anthropic": len(anthropic_falso.peticiones),
        "web": len(web.urls) + len(futbolfantasy.urls),
    }
    assert peticiones == {"openai": 0, "anthropic": 0, "web": 0}


def test_un_proveedor_no_admitido_evaluar_termina_con_error_que_nombra_el_valor_y_los_admitidos(
    capsys, datos, monkeypatch
):
    preparar(datos)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)

    resultado = evaluar(capsys, con=servicios_con_anthropic())

    assert resultado.codigo != 0
    assert [p for p in ("gemini", "anthropic", "openai") if p not in resultado.errores] == []


def test_un_proveedor_no_admitido_evaluar_no_hace_ninguna_peticion_a_servicios_externos(
    capsys, datos, monkeypatch
):
    preparar(datos)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)
    cliente = OpenAIQueCuenta()
    web, futbolfantasy = transfermarkt(), WebFalsa({})
    anthropic_falso = falso.AnthropicFalso(falso.como_openai(OpenAIFalso()))
    con = replace(
        servicios_con_anthropic(anthropic_falso, cliente=cliente, futbolfantasy=futbolfantasy),
        transfermarkt=web,
    )
    juez = JuezQueCuenta(cliente)
    con.juez = lambda clave, modelo: juez

    evaluar(capsys, con=con)

    peticiones = {
        "openai": cliente.peticiones,
        "anthropic": len(anthropic_falso.peticiones),
        "web": len(web.urls) + len(futbolfantasy.urls),
    }
    assert peticiones == {"openai": 0, "anthropic": 0, "web": 0}


def test_con_anthropic_sin_clave_de_openai_evaluar_termina_con_error_que_la_nombra(
    capsys, datos, monkeypatch, con_anthropic
):
    preparar(datos)
    monkeypatch.delenv("OPENAI_API_KEY")

    resultado = evaluar(capsys, con=servicios_con_anthropic())

    assert resultado.codigo != 0
    assert "OPENAI_API_KEY" in resultado.errores


@pytest.mark.parametrize("proveedor", ["anthropic", "openai"])
def test_el_informe_da_el_proveedor_de_los_modelos(capsys, datos, monkeypatch, proveedor):
    preparar(datos)
    monkeypatch.setenv("FANTASY_PROVEEDOR", proveedor)
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)

    evaluar(capsys, con=servicios_con_anthropic())

    assert proveedor in informe(datos)


@pytest.mark.parametrize(
    ("proveedor", "clave"),
    [("anthropic", CLAVE_ANTHROPIC), ("openai", "sk-openai-de-prueba")],
)
def test_evaluar_crea_el_juez_con_la_clave_del_proveedor_y_el_modelo_del_agente(
    capsys, datos, monkeypatch, proveedor, clave
):
    preparar(datos)
    monkeypatch.setenv("FANTASY_PROVEEDOR", proveedor)
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-de-prueba")
    recibidos = []
    juez = JuezFalso()
    con = servicios_con_anthropic()
    con.juez = lambda clave, modelo: recibidos.append((clave, modelo)) or juez

    evaluar(capsys, con=con)

    assert set(recibidos) == {(clave, MODELOS["FANTASY_MODELO_AGENTE"])}


@pytest.fixture
def peticiones_http(monkeypatch):
    """Sustituye el transporte HTTP de los SDK: guarda (host, modelo) y responde con un 400."""
    import httpx
    import httpx2

    enviadas = []
    for libreria in (httpx, httpx2):

        async def responder(self, request, libreria=libreria):
            cuerpo = json.loads(request.content or b"{}")
            enviadas.append((request.url.host, cuerpo.get("model")))
            return libreria.Response(
                400,
                json={"error": {"type": "invalid_request_error", "message": "rechazada"}},
                request=request,
            )

        monkeypatch.setattr(libreria.AsyncHTTPTransport, "handle_async_request", responder)
    return enviadas


@pytest.mark.parametrize(
    ("proveedor", "host"), [("anthropic", "api.anthropic.com"), ("openai", "api.openai.com")]
)
def test_el_juez_de_los_servicios_reales_pide_al_proveedor_elegido_con_el_modelo_recibido(
    monkeypatch, peticiones_http, proveedor, host
):
    import asyncio

    from fantasy_copilot.comandos import _servicios_reales

    monkeypatch.setenv("FANTASY_PROVEEDOR", proveedor)
    juez = _servicios_reales().juez("clave-de-prueba", "modelo-del-agente")

    with pytest.raises(Exception):  # noqa: B017 - la API sustituida rechaza la petición
        asyncio.run(juez.agenerate("Di algo", StatementGeneratorOutput))

    assert set(peticiones_http) == {(host, "modelo-del-agente")}


class JuezQueRechazaLaClave(JuezFalso):
    """Hace de juez de RAGAS sobre Anthropic cuando la API rechaza la clave y la repite."""

    async def agenerate(self, prompt, response_model):
        raise falso.error_de_autenticacion(CLAVE_ANTHROPIC)


def test_con_anthropic_la_clave_devuelta_por_la_api_no_aparece_en_la_salida_ni_en_los_ficheros(
    capsys, datos, con_anthropic
):
    preparar(datos)
    rechaza_la_clave = falso.AnthropicFalso(falso.en_orden(falso.autenticacion_fallida()))
    con = servicios_con_anthropic(rechaza_la_clave)
    juez = JuezQueRechazaLaClave()
    con.juez = lambda clave, modelo: juez

    resultado = evaluar(capsys, con=con)

    assert rechaza_la_clave.peticiones, "La evaluación no ha llegado a pedir nada a Anthropic"
    ficheros = [f.read_text(encoding="utf-8") for f in datos.rglob("*") if f.is_file()]
    textos = [resultado.salida, resultado.errores, *ficheros]
    assert [t for t in textos if CLAVE_ANTHROPIC in t] == []


# --- Base de datos que no se puede usar ---------------------------------------------------------

BD_SIN_SERVIDOR = "postgresql+psycopg://fantasy:secreta@localhost:1/fantasy"


def lineas_de_error(resultado):
    return [linea for linea in resultado.errores.splitlines() if linea.startswith("Error:")]


def test_sin_migrar_la_base_evaluar_termina_con_error_que_pide_ejecutar_migrar(
    capsys, datos, quitar_esquema
):
    preparar(datos)
    quitar_esquema()

    resultado = evaluar(capsys)

    assert resultado.codigo == 1
    assert any("fantasy-copilot migrar" in linea for linea in lineas_de_error(resultado))
    assert "Traceback" not in resultado.errores


def test_sin_migrar_la_base_evaluar_no_llama_a_transfermarkt_ni_a_openai(
    capsys, datos, quitar_esquema
):
    preparar(datos)
    quitar_esquema()
    cliente, web = OpenAIQueCuenta(), transfermarkt()
    con = replace(servicios(cliente=cliente), transfermarkt=web)
    juez = JuezQueCuenta(cliente)
    con.juez = lambda clave, modelo: juez

    evaluar(capsys, con=con)

    assert {"openai": cliente.peticiones, "transfermarkt": len(web.urls)} == {
        "openai": 0,
        "transfermarkt": 0,
    }


def test_sin_conexion_con_la_base_evaluar_termina_con_error_que_lo_dice(capsys, datos, monkeypatch):
    preparar(datos)
    monkeypatch.setenv("FANTASY_BD_URL", BD_SIN_SERVIDOR)

    resultado = evaluar(capsys)

    assert resultado.codigo == 1
    errores = [linea.lower() for linea in lineas_de_error(resultado)]
    assert any("conectar" in linea and "base de datos" in linea for linea in errores)


def test_sin_conexion_con_la_base_evaluar_no_muestra_la_contrasena_ni_una_traza(
    capsys, datos, monkeypatch
):
    preparar(datos)
    monkeypatch.setenv("FANTASY_BD_URL", BD_SIN_SERVIDOR)

    resultado = evaluar(capsys)

    salida = resultado.salida + resultado.errores
    assert "secreta" not in salida
    assert "Traceback" not in salida


def test_si_a_la_base_le_falta_una_migracion_evaluar_termina_con_error_que_pide_migrar(
    capsys, datos, dejar_solo_la_primera_migracion
):
    dejar_solo_la_primera_migracion()
    preparar(datos)

    resultado = evaluar(capsys)

    assert resultado.codigo == 1
    assert any("fantasy-copilot migrar" in linea for linea in lineas_de_error(resultado))
    assert "Traceback" not in resultado.errores


def test_si_a_la_base_le_falta_una_migracion_evaluar_no_escribe_ningun_informe(
    capsys, datos, dejar_solo_la_primera_migracion
):
    dejar_solo_la_primera_migracion()
    preparar(datos)

    try:
        evaluar(capsys)
    except Exception:
        pass

    assert informes(datos) == []


# --- Recomendaciones guardadas ------------------------------------------------------------------
# Se guardan con `guardar_recomendacion`, como las deja `fantasy-copilot recomendar`. Con el once
# `ONCE`, la de la jornada 3 da 36 puntos frente a 38 del mejor once (0,947) y 34 de la elección
# simple; sin Nico Williams, que puntúa 4, el once es inválido y suma 32.

PLANTILLA_GUARDADA = [
    {"nombre": nombre, "jugador_id": identificador, "equipo": "FC Barcelona", "posicion": posicion}
    for identificador, nombre, _, posicion in OFICIALES
]
ONCE_INVALIDO = [n for n in ONCE if n != "Nico Williams"]


def guardar_recomendada(jornada, once=ONCE):
    guardar_recomendacion(
        URL_TESTS,
        {
            "once_recomendado": [
                {
                    "jugador": nombre,
                    "posicion": POSICION[nombre],
                    "confianza": 0.75,
                    "justificacion": "En forma",
                }
                for nombre in once
            ],
            "advertencias": [],
            "resumen": "Once guardado",
        },
        PLANTILLA_GUARDADA,
        jornada=jornada,
        temporada=TEMPORADA,
        proveedor="openai",
        modelo=MODELOS["FANTASY_MODELO_AGENTE"],
        fecha=AHORA,
    )


def guardar_puntos_de(jornada, **puntos):
    """Puntos de la jornada para toda la plantilla: 0 salvo los indicados por nombre de pila."""
    por_nombre = {nombre: 0 for nombre in NOMBRES}
    for clave, valor in puntos.items():
        por_nombre[next(n for n in NOMBRES if n.split()[0] == clave)] = valor
    motor = create_engine(URL_TESTS)
    try:
        with motor.begin() as conexion:
            for nombre, valor in por_nombre.items():
                conexion.execute(
                    text(
                        "INSERT INTO puntos (temporada, jornada, jugador_id, nombre, puntos)"
                        " VALUES (:temporada, :jornada, :jugador_id, :nombre, :puntos)"
                    ),
                    {
                        "temporada": TEMPORADA,
                        "jornada": jornada,
                        "jugador_id": ID[nombre],
                        "nombre": nombre,
                        "puntos": valor,
                    },
                )
    finally:
        motor.dispose()


def preparar_sin_casos_de_recomendacion(datos):
    """Los conjuntos de nombres y extracción y la lista oficial, sin puntos de ninguna jornada."""
    preparar(datos, sin=("recomendacion",), sin_puntos=tuple(PUNTOS))


def muestra_media(texto, valor):
    return any(
        "media" in linea.lower() and muestra_fraccion(linea, valor) for linea in texto.splitlines()
    )


_SALTADA = re.compile(r"salt|provisional|sin puntos|definitiv", re.IGNORECASE)


def avisos_de_la_jornada_3(resultado):
    return [
        linea
        for linea in (resultado.salida + resultado.errores).splitlines()
        if _SALTADA.search(linea) and muestra_entero(linea, 3) and muestra_entero(linea, TEMPORADA)
    ]


def test_sin_recomendaciones_guardadas_el_informe_lo_dice(capsys, datos):
    preparar(datos)

    evaluar(capsys)

    sin_guardadas = re.compile(
        r"(no hay|ninguna|sin)\b.*\bguardad|guardad.*\b(no hay|ninguna)\b", re.IGNORECASE
    )
    assert any(sin_guardadas.search(linea) for linea in informe(datos).splitlines()), informe(datos)


def test_el_informe_da_una_fila_por_recomendacion_guardada_con_sus_puntos_y_proporcion(
    capsys, datos
):
    preparar(datos)
    guardar_recomendada(3)

    evaluar(capsys)

    filas = [
        linea
        for linea in informe(datos).splitlines()
        if all(muestra_entero(linea, cifra) for cifra in (3, TEMPORADA, 36, 38, 34))
        and muestra_fraccion(linea, 36 / 38)
    ]
    assert len(filas) == 1, informe(datos)


def test_medir_las_recomendaciones_guardadas_no_pide_el_once_al_modelo(capsys, datos):
    preparar(datos)
    guardar_recomendada(3)
    cliente = OpenAIFalso()

    evaluar(capsys, con=servicios(cliente=cliente))

    assert cliente.onces == 1


def test_el_informe_da_la_media_de_las_proporciones_de_las_recomendaciones_guardadas(capsys, datos):
    preparar_sin_casos_de_recomendacion(datos)
    guardar_puntos_de(1, Pedri=20, Augusto=16)
    guardar_puntos_de(2, Pedri=30, Augusto=10)
    guardar_recomendada(1)
    guardar_recomendada(2)

    evaluar(capsys)

    assert muestra_media(informe(datos), (20 / 36 + 30 / 40) / 2), informe(datos)


def test_una_recomendacion_guardada_con_puntos_provisionales_se_salta_con_aviso_de_su_jornada(
    capsys, datos
):
    preparar(datos, sin_puntos=(3,))
    provisional = pagina_puntos(3).replace(
        "Lunes, 12 de octubre del 2026", "Martes, 20 de octubre del 2026"
    )
    guardar_recomendada(3)

    resultado = evaluar(capsys, con=servicios(futbolfantasy=WebFalsa({url_puntos(3): provisional})))

    assert resultado.codigo == 0, resultado.errores
    assert avisos_de_la_jornada_3(resultado), resultado.salida + resultado.errores


def test_una_recomendacion_guardada_sin_puntos_de_su_jornada_se_salta_con_aviso_de_su_jornada(
    capsys, datos
):
    preparar(datos, sin_puntos=(3,))
    guardar_recomendada(3)

    resultado = evaluar(capsys, con=servicios(futbolfantasy=WebFalsa({})))

    assert resultado.codigo == 0, resultado.errores
    assert avisos_de_la_jornada_3(resultado), resultado.salida + resultado.errores


def test_una_recomendacion_guardada_saltada_no_entra_en_la_media(capsys, datos):
    preparar_sin_casos_de_recomendacion(datos)
    guardar_puntos_de(1, Pedri=12, Augusto=28)
    guardar_recomendada(1)
    guardar_recomendada(2)
    provisional = pagina_puntos(2).replace(
        "Lunes, 12 de octubre del 2026", "Martes, 20 de octubre del 2026"
    )

    evaluar(capsys, con=servicios(futbolfantasy=WebFalsa({url_puntos(2): provisional})))

    assert muestra_media(informe(datos), 12 / 40), informe(datos)


def test_un_once_guardado_con_menos_de_11_jugadores_sale_marcado_como_invalido(capsys, datos):
    preparar(datos)
    guardar_recomendada(3, once=ONCE_INVALIDO)

    evaluar(capsys)

    invalido = re.compile(r"inv[aá]lid|no v[aá]lid", re.IGNORECASE)
    filas = [
        linea
        for linea in informe(datos).splitlines()
        if all(muestra_entero(linea, cifra) for cifra in (3, TEMPORADA, 32, 38))
        and invalido.search(linea)
    ]
    assert len(filas) == 1, informe(datos)


def test_un_once_guardado_invalido_entra_en_la_media_con_su_proporcion(capsys, datos):
    preparar_sin_casos_de_recomendacion(datos)
    guardar_puntos_de(1, Pedri=20, Augusto=16)
    guardar_puntos_de(2, Pedri=30, Augusto=10)
    guardar_recomendada(1)
    guardar_recomendada(2, once=ONCE_INVALIDO)

    evaluar(capsys)

    assert muestra_media(informe(datos), (20 / 36 + 30 / 40) / 2), informe(datos)
