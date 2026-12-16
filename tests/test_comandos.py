import contextlib
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import anthropic_falso as falso
import insights_en_base as en_base
import openai
import pytest
from sqlalchemy import text
from youtube_transcript_api import TranscriptsDisabled

from fantasy_copilot.comandos import Servicios, main
from fantasy_copilot.jugadores import obtener_jugadores
from fantasy_copilot.plantilla import ErrorPlantilla, cargar_plantilla

JORNADA = 12
TEMPORADA = 2026

VARIABLES = (
    "FANTASY_PROVEEDOR",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "YOUTUBE_API_KEY",
    "WEBSHARE_PROXY_USERNAME",
    "WEBSHARE_PROXY_PASSWORD",
    "FANTASY_DATOS_DIR",
    "FANTASY_MODELO_EXTRACCION",
    "FANTASY_MODELO_NORMALIZACION",
    "FANTASY_MODELO_AGENTE",
    "FANTASY_MODELO_EMBEDDINGS",
)


@pytest.fixture(autouse=True)
def datos(tmp_path, monkeypatch):
    """Entorno aislado con claves de prueba y la carpeta de datos dentro de `tmp_path`.

    El proveedor es OpenAI y no hay clave de Anthropic; los tests de Anthropic lo cambian.
    """
    for variable in VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-prueba")
    monkeypatch.setenv("YOUTUBE_API_KEY", "yt-prueba")
    monkeypatch.setenv("FANTASY_DATOS_DIR", str(tmp_path / "datos"))
    return tmp_path / "datos"


@pytest.fixture(autouse=True)
def base(base_migrada):
    """Los comandos guardan en la base de tests, migrada y vacía al empezar cada test."""
    return base_migrada


# --- Transfermarkt: una sola página de LaLiga con un equipo de doce jugadores ---------------

OFICIALES = [
    ("121483", "Jan Oblak", "Portero"),
    ("411975", "Jules Koundé", "Lateral derecho"),
    ("937945", "Pau Cubarsí", "Defensa central"),
    ("462250", "Dani Vivian", "Defensa central"),
    ("683723", "Miguel Gutiérrez", "Lateral izquierdo"),
    ("683840", "Pedri", "Mediocentro"),
    ("369081", "Federico Valverde", "Mediocentro"),
    ("937958", "Lamine Yamal", "Extremo derecho"),
    ("411295", "Raphinha", "Extremo izquierdo"),
    ("576024", "Julián Álvarez", "Delantero centro"),
    ("709187", "Nico Williams", "Extremo izquierdo"),
    ("264335", "Augusto Batalla", "Portero"),
]

BASE = "https://www.transfermarkt.es"
URL_LIGA = f"{BASE}/laliga/startseite/wettbewerb/ES1/plus/?saison_id={TEMPORADA}"
URL_EQUIPO = f"{BASE}/fc-barcelona/kader/verein/131/saison_id/{TEMPORADA}"
PAGINA_LIGA = f"""
<table class="items"><tbody>
  <tr><td class="hauptlink"><a href="/fc-barcelona/startseite/verein/131/saison_id/{TEMPORADA}">FC Barcelona</a></td></tr>
</tbody></table>
"""  # noqa: E501


def _fila(identificador, nombre, posicion):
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
    + "".join(_fila(*oficial) for oficial in OFICIALES)
    + "</tbody></table>"
)


@dataclass
class Respuesta:
    status_code: int
    text: str


class TransfermarktFalso:
    """Hace de cliente HTTP de Transfermarkt. Una URL sin página responde 404."""

    def __init__(self, paginas=None):
        if paginas is None:
            paginas = {URL_LIGA: PAGINA_LIGA, URL_EQUIPO: PAGINA_EQUIPO}
        self.paginas = paginas

    def get(self, url, headers=None, **_):
        pagina = self.paginas.get(url)
        return Respuesta(404, "") if pagina is None else Respuesta(200, pagina)


# --- YouTube Data API: los vídeos se publican en el canal de carrasco --------------------------


def video(video_id, titulo, fecha="2026-11-05"):
    return {
        "snippet": {
            "title": titulo,
            "publishedAt": f"{fecha}T10:00:00Z",
            "resourceId": {"videoId": video_id},
        }
    }


VIDEO_UNO = video("videouno01", "J12 onces probables")
VIDEO_DOS = video("videodos002", "Jornada 12: chollos y descartes")
CARRASCO = "UCu7ZOzCUgWpvvJzYAdnw0_Q"
JORNADA_PERFECTA = "UCvMw41zGXyYYPDvyXcHZfug"


class _Peticion:
    def __init__(self, respuesta):
        self._respuesta = respuesta

    def execute(self):
        return self._respuesta


class _Recurso:
    def __init__(self, responder):
        self._responder = responder

    def list(self, **parametros):
        return _Peticion(self._responder(**parametros))


class YouTubeFalso:
    """Hace de cliente de YouTube Data API: una sola página de subidas por canal.

    `videos` son los de carrasco; `por_canal` asocia el id de otros canales con sus vídeos.
    """

    def __init__(self, videos=(VIDEO_UNO, VIDEO_DOS), por_canal=None):
        self.por_canal = {CARRASCO: list(videos), **(por_canal or {})}

    def channels(self):
        return _Recurso(self._canal)

    def playlistItems(self):
        return _Recurso(self._pagina)

    def _canal(self, id, **_):
        return {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU" + id[2:]}}}]}

    def _pagina(self, playlistId, **_):
        canal = next((c for c in self.por_canal if playlistId == "UU" + c[2:]), None)
        return {"items": self.por_canal.get(canal, [])}


# --- youtube-transcript-api -------------------------------------------------------------------


@dataclass
class Fragmento:
    text: str
    start: float
    duration: float


def transcripcion(marca):
    """La marca y un relleno propio de ella: transcripciones con marcas distintas no son copias."""
    relleno = " ".join(palabras(marca, 120))
    return [Fragmento(f"{marca} {relleno}", 0.0, 60.0)]


def palabras(semilla, cantidad):
    """Palabras inventadas, deterministas, que apenas comparten letras seguidas con otra semilla."""
    azar = random.Random(semilla)
    return [
        "".join(azar.choice(string.ascii_lowercase) for _ in range(azar.randint(4, 9)))
        for _ in range(cantidad)
    ]


# Contenido de un vídeo: la marca que reconoce `OpenAIFalso` y 199 palabras más.
CONTENIDO = ["marcadoruno", *palabras("contenido", 199)]


def hablado(palabras_del_video):
    return [Fragmento(" ".join(palabras_del_video), 0.0, 600.0)]


class TranscripcionesFalsas:
    """Hace de `YouTubeTranscriptApi`. Un vídeo sin entrada no tiene transcripción."""

    def __init__(self, respuestas=None):
        self.respuestas = (
            {"videouno01": transcripcion("marcadoruno")} if respuestas is None else respuestas
        )

    def __call__(self, proxy_config=None, **_):
        return self

    def fetch(self, video_id, languages=("en",), **_):
        if video_id not in self.respuestas:
            raise TranscriptsDisabled(video_id)
        return self.respuestas[video_id]


# --- OpenAI -----------------------------------------------------------------------------------

PLANTILLA = [
    {"nombre": "Jan Oblak", "posicion": "portero"},
    {"nombre": "Jules Koundé", "posicion": "defensa"},
    {"nombre": "Pau Cubarsí", "posicion": "defensa"},
    {"nombre": "Dani Vivian", "posicion": "defensa"},
    {"nombre": "Miguel Gutiérrez", "posicion": "defensa"},
    {"nombre": "Pedri", "posicion": "centrocampista"},
    {"nombre": "Federico Valverde", "posicion": "centrocampista"},
    {"nombre": "Lamine Yamal", "posicion": "centrocampista"},
    {"nombre": "Raphinha", "posicion": "delantero"},
    {"nombre": "Julián Álvarez", "posicion": "delantero"},
    {"nombre": "Nico Williams", "posicion": "delantero"},
    {"nombre": "Augusto Batalla", "posicion": "portero"},
]
NOMBRES = [jugador["nombre"] for jugador in PLANTILLA]
POSICION = {jugador["nombre"]: jugador["posicion"] for jugador in PLANTILLA}
ONCE = PLANTILLA[:11]
JUSTIFICACION = {
    jugador["nombre"]: f"Justificación {letra}"
    for jugador, letra in zip(ONCE, "ABCDEFGHIJK", strict=True)
}
ADVERTENCIA = "Vigilar las rotaciones entre semana"
RESUMEN_FINAL = "Once ofensivo aprovechando el calendario"
RAZON_RAFINA = "Marca en cada partido"

INSIGHT_RAFINA = {
    "jugador": "Rafiña",
    "accion": "alinear",
    "confianza": 0.9,
    "razon_corta": RAZON_RAFINA,
    "criterios": {
        "forma_actual": None,
        "dinamica_equipo": None,
        "calendario_rival": None,
        "prediccion_puntos": None,
    },
    "quote_original": "Rafiña es fijo esta jornada",
}
INSIGHT_INVENTADO = {**INSIGHT_RAFINA, "jugador": "Zzyzx Qwerty", "quote_original": None}

_ESCAPE_UNICODE = re.compile(r"\\+u([0-9a-fA-F]{4})")


def _respuesta(contenido):
    mensaje = SimpleNamespace(
        role="assistant",
        content=json.dumps(contenido, ensure_ascii=False),
        refusal=None,
        tool_calls=None,
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason="stop")])


class OpenAIFalso:
    """Hace de cliente de OpenAI para todas las etapas.

    Cada petición de chat se atiende según el nombre del esquema de respuesta que pide:
    extracción (por la marca de la transcripción), resolución de nombres, resumen por jugador y
    recomendación final. Solo se miran los mensajes que no son instrucciones de sistema.
    `extraccion` asocia una marca con sus insights o con una excepción. Con `fallar`, toda
    petición lanza un error de la API.
    """

    def __init__(self, extraccion=None, fallar=False):
        if extraccion is None:
            extraccion = {"marcadoruno": [INSIGHT_RAFINA, INSIGHT_INVENTADO]}
        self.extraccion = extraccion
        self.fallar = fallar
        self.resumenes = []
        self.extracciones = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._crear))
        self.embeddings = SimpleNamespace(create=self._embeddings)

    def _embeddings(self, *, model, input, **_):
        if self.fallar:
            raise openai.OpenAIError("fallo de conexión")
        textos = [input] if isinstance(input, str) else list(input)
        vector = [1.0] + [0.0] * 1535
        return SimpleNamespace(data=[SimpleNamespace(embedding=vector) for _ in textos])

    def _crear(self, **peticion):
        if self.fallar:
            raise openai.OpenAIError("fallo de conexión")
        sin_instrucciones = [
            mensaje
            for mensaje in peticion.get("messages", [])
            if not (isinstance(mensaje, dict) and mensaje.get("role") == "system")
        ]
        enviado = json.dumps(sin_instrucciones, ensure_ascii=False, default=str)
        enviado = _ESCAPE_UNICODE.sub(lambda escape: chr(int(escape.group(1), 16)), enviado)
        esquema = (peticion.get("response_format") or {}).get("json_schema", {}).get("name")
        if esquema == "insights_extraidos":
            return self._extraer(enviado)
        if esquema == "jugador_resuelto":
            return self._resolver(enviado)
        if esquema == "resumen_jugador":
            return self._resumir(enviado)
        if esquema == "recomendacion_once":
            return _respuesta(
                {
                    "once_recomendado": [
                        {
                            "jugador": jugador["nombre"],
                            "posicion": jugador["posicion"],
                            "confianza": 0.75,
                            "justificacion": JUSTIFICACION[jugador["nombre"]],
                        }
                        for jugador in ONCE
                    ],
                    "advertencias": [ADVERTENCIA],
                    "resumen": RESUMEN_FINAL,
                }
            )
        raise AssertionError(f"Petición inesperada con esquema {esquema!r}")

    def _extraer(self, enviado):
        self.extracciones += 1
        marca = next((m for m in self.extraccion if m in enviado), None)
        if marca is None:
            raise AssertionError("Petición de extracción sin marca conocida")
        insights = self.extraccion[marca]
        if isinstance(insights, Exception):
            raise insights
        return _respuesta({"insights": insights})

    def _resolver(self, enviado):
        if "Rafiña" in enviado:
            return _respuesta({"jugador_id": "411295"})
        return _respuesta({"jugador_id": None})

    def _resumir(self, enviado):
        nombrados = [nombre for nombre in NOMBRES if nombre in enviado]
        otros = [nombre for nombre in nombrados if nombre != "Raphinha"]
        sujeto = otros[0] if len(otros) == 1 else "Raphinha"
        self.resumenes.append({"jugador": sujeto, "enviado": enviado})
        return _respuesta(
            {
                "jugador": sujeto,
                "posicion": POSICION[sujeto],
                "accion_recomendada": "alinear",
                "confianza_media": 0.8,
                "resumen": "Titular habitual.",
                "fuentes": ["carrasco - Jornada 12"],
            }
        )


# --- Ejecución ---------------------------------------------------------------------------------


def servicios(youtube=None, transcripciones=None, web=None, cliente_openai=None):
    youtube = youtube or YouTubeFalso()
    cliente_openai = cliente_openai or OpenAIFalso()
    return Servicios(
        youtube=lambda clave: youtube,
        transcripciones=transcripciones or TranscripcionesFalsas(),
        transfermarkt=web or TransfermarktFalso(),
        openai=lambda clave: cliente_openai,
        esperar=lambda segundos: None,
    )


@dataclass
class Ejecucion:
    codigo: int
    salida: str
    errores: str


def ejecutar(capsys, *argumentos, con=None):
    """Lanza el comando en el mismo proceso. Una excepción no capturada hace fallar el test."""
    errores_de_salida = ""
    try:
        codigo = main(list(argumentos), servicios=con or servicios())
    except SystemExit as salida:
        codigo = salida.code
        if isinstance(codigo, str):
            errores_de_salida, codigo = codigo, 1
        codigo = codigo or 0
    capturado = capsys.readouterr()
    return Ejecucion(codigo, capturado.out, capturado.err + errores_de_salida)


def ingesta(capsys, jornada=JORNADA, con=None):
    return ejecutar(
        capsys, "ingesta", "--jornada", str(jornada), "--temporada", str(TEMPORADA), con=con
    )


def recomendar(capsys, plantilla, jornada=JORNADA, con=None):
    return ejecutar(
        capsys,
        "recomendar",
        "--jornada",
        str(jornada),
        "--temporada",
        str(TEMPORADA),
        "--plantilla",
        str(plantilla),
        con=con,
    )


def escribir_plantilla(carpeta, plantilla=PLANTILLA):
    ruta = carpeta / "plantilla.json"
    ruta.write_text(json.dumps(plantilla, ensure_ascii=False), encoding="utf-8")
    return ruta


def normalizados(datos, jornada=JORNADA):
    return datos / str(TEMPORADA) / f"j{jornada}" / "insights_normalizados.json"


def resueltos_en_base(jornada=JORNADA):
    """(nombre transcrito, jugador, vídeo) de cada insight de la jornada que tiene jugador."""
    filas = en_base.consultar(
        os.environ["FANTASY_BD_URL"],
        "SELECT i.nombre_transcrito, i.jugador_id, i.video_id FROM insight i"
        " JOIN video v ON v.video_id = i.video_id"
        " WHERE i.jugador_id IS NOT NULL AND v.temporada = :temporada AND v.jornada = :jornada"
        " ORDER BY i.id",
        {"temporada": TEMPORADA, "jornada": jornada},
    )
    return [(f["nombre_transcrito"], f["jugador_id"], f["video_id"]) for f in filas]


def eliminados_en_base():
    return en_base.consultar(
        os.environ["FANTASY_BD_URL"],
        "SELECT temporada, jornada, nombre, quote, motivo FROM nombre_eliminado ORDER BY nombre",
    )


def cifra(salida, etiqueta):
    """La cifra que acompaña a `etiqueta` en las últimas líneas de la salida.

    Admite `2 vídeos encontrados`, `1 transcripción obtenida` o `Vídeos encontrados: 2`.
    """
    final = "\n".join([linea for linea in salida.splitlines() if linea.strip()][-10:])
    espacio = r"[^\S\n]"
    patron = (
        rf"(\d+){espacio}+(?:\w+{espacio}+)?{etiqueta}"
        rf"|{etiqueta}\w*(?:{espacio}+\w+)?{espacio}*:{espacio}*(\d+)"
    )
    encontrada = re.search(patron, final, re.IGNORECASE)
    assert encontrada, f"El resumen final no da la cifra de {etiqueta!r}:\n{final}"
    return int(encontrada.group(1) or encontrada.group(2))


# --- Tests -------------------------------------------------------------------------------------


@pytest.mark.parametrize("jornada", [0, 39])
def test_una_jornada_fuera_de_1_a_38_termina_con_error_que_nombra_el_argumento(capsys, jornada):
    resultado = ingesta(capsys, jornada=jornada)

    assert resultado.codigo != 0
    assert "--jornada" in resultado.errores


def test_sin_clave_de_openai_la_ingesta_termina_con_error_que_nombra_la_variable(
    capsys, monkeypatch
):
    monkeypatch.delenv("OPENAI_API_KEY")

    resultado = ingesta(capsys)

    assert resultado.codigo != 0
    assert "OPENAI_API_KEY" in resultado.errores


def test_la_ingesta_empieza_con_el_aviso_de_origen_y_uso_de_los_datos(capsys):
    resultado = ingesta(capsys)

    inicio = "\n".join([linea for linea in resultado.salida.splitlines() if linea.strip()][:5])
    assert "YouTube" in inicio
    assert "Transfermarkt" in inicio
    assert "uso educativo y no comercial" in inicio


def test_la_ingesta_deja_los_insights_resueltos_contra_la_lista_oficial_de_transfermarkt(
    capsys,
):
    resultado = ingesta(capsys)

    assert resultado.codigo == 0
    assert [(nombre, jugador) for nombre, jugador, _ in resueltos_en_base()] == [
        ("Rafiña", "411295")
    ]


def test_el_resumen_de_la_ingesta_cuenta_videos_y_transcripciones_obtenidas_y_no_disponibles(
    capsys,
):
    resultado = ingesta(capsys)

    cifras = [cifra(resultado.salida, e) for e in ("vídeo", "obtenida", "no disponible")]
    assert cifras == [2, 1, 1]


def test_el_resumen_de_la_ingesta_cuenta_insights_textos_fallidos_normalizados_y_eliminados(
    capsys,
):
    transcripciones = TranscripcionesFalsas(
        {
            "videouno01": transcripcion("marcadoruno"),
            "videodos002": transcripcion("marcadordos"),
        }
    )
    cliente = OpenAIFalso(
        extraccion={
            "marcadoruno": [INSIGHT_RAFINA, INSIGHT_INVENTADO],
            "marcadordos": openai.OpenAIError("fallo de conexión"),
        }
    )

    resultado = ingesta(
        capsys, con=servicios(transcripciones=transcripciones, cliente_openai=cliente)
    )

    etiquetas = ("extraído", "fallido", "normalizado", "eliminado")
    assert [cifra(resultado.salida, e) for e in etiquetas] == [2, 1, 1, 1]


def test_sin_videos_de_la_jornada_la_ingesta_lo_dice_y_no_escribe_insights_normalizados(
    capsys, datos
):
    youtube = YouTubeFalso([video("otrajornada", "J11 onces probables")])

    resultado = ingesta(capsys, con=servicios(youtube=youtube))

    assert resultado.codigo != 0
    assert "vídeo" in resultado.errores.lower()
    assert not normalizados(datos).exists()


def test_recomendar_sin_datos_de_la_jornada_pide_ejecutar_antes_la_ingesta_de_esa_jornada(
    capsys, tmp_path
):
    ingesta(capsys)

    resultado = recomendar(capsys, escribir_plantilla(tmp_path), jornada=13)

    assert resultado.codigo != 0
    assert "ingesta" in resultado.errores
    assert "13" in resultado.errores
    assert str(TEMPORADA) in resultado.errores


def test_una_plantilla_que_no_existe_termina_con_error_que_nombra_el_argumento(capsys, tmp_path):
    ingesta(capsys)

    resultado = recomendar(capsys, tmp_path / "no_existe.json")

    assert resultado.codigo != 0
    assert "--plantilla" in resultado.errores


def test_una_plantilla_no_valida_termina_con_el_mensaje_de_su_validacion(capsys, tmp_path, datos):
    ingesta(capsys)
    ruta = escribir_plantilla(tmp_path, PLANTILLA[:10])
    with pytest.raises(ErrorPlantilla) as error:
        oficiales = obtener_jugadores(
            TEMPORADA,
            bd_url=os.environ["FANTASY_BD_URL"],
            cliente=TransfermarktFalso(),
            esperar=lambda s: None,
        )
        cargar_plantilla(ruta, oficiales)

    resultado = recomendar(capsys, ruta)

    assert resultado.codigo != 0
    assert str(error.value) in resultado.errores


def test_recomendar_imprime_el_once_seguido_de_advertencias_y_resumen(capsys, tmp_path):
    ingesta(capsys)

    resultado = recomendar(capsys, escribir_plantilla(tmp_path))

    assert resultado.codigo == 0
    lineas = resultado.salida.splitlines()
    posiciones_del_once = []
    for jugador in ONCE:
        indice = next(
            (n for n, linea in enumerate(lineas) if JUSTIFICACION[jugador["nombre"]] in linea),
            None,
        )
        assert indice is not None, f"Falta la justificación de {jugador['nombre']}"
        linea = lineas[indice]
        assert jugador["nombre"] in linea
        assert jugador["posicion"] in linea
        assert re.search(r"0[.,]75|75\s?%", linea), f"Falta la confianza en: {linea}"
        posiciones_del_once.append(indice)
    advertencia = next(n for n, linea in enumerate(lineas) if ADVERTENCIA in linea)
    resumen = next(n for n, linea in enumerate(lineas) if RESUMEN_FINAL in linea)
    assert max(posiciones_del_once) < advertencia < resumen


def test_la_recomendacion_resume_a_cada_jugador_con_sus_insights_normalizados(capsys, tmp_path):
    cliente = OpenAIFalso()
    ingesta(capsys, con=servicios(cliente_openai=cliente))

    recomendar(capsys, escribir_plantilla(tmp_path), con=servicios(cliente_openai=cliente))

    de_raphinha = [r["enviado"] for r in cliente.resumenes if r["jugador"] == "Raphinha"]
    assert any(RAZON_RAFINA in enviado for enviado in de_raphinha)


# --- Nombres aproximados en la plantilla: `OpenAIFalso` resuelve «Rafiña» a Raphinha ------------

PLANTILLA_CON_RAFINA = [
    {**jugador, "nombre": "Rafiña"} if jugador["nombre"] == "Raphinha" else jugador
    for jugador in PLANTILLA
]
LINEA_RAFINA = "Rafiña → Raphinha (FC Barcelona)"


class OpenAIQueCuentaOnces(OpenAIFalso):
    def __init__(self):
        super().__init__()
        self.onces = 0

    def _crear(self, **peticion):
        esquema = (peticion.get("response_format") or {}).get("json_schema", {}).get("name")
        if esquema == "recomendacion_once":
            self.onces += 1
        return super()._crear(**peticion)


def test_recomendar_escribe_una_linea_por_cada_nombre_aproximado_con_su_jugador_y_equipo(
    capsys, tmp_path
):
    ingesta(capsys)

    resultado = recomendar(capsys, escribir_plantilla(tmp_path, PLANTILLA_CON_RAFINA))

    asignaciones = [linea.strip() for linea in resultado.salida.splitlines() if "→" in linea]
    assert asignaciones == [LINEA_RAFINA]


def test_recomendar_escribe_las_asignaciones_de_nombres_antes_del_once(capsys, tmp_path):
    ingesta(capsys)

    resultado = recomendar(capsys, escribir_plantilla(tmp_path, PLANTILLA_CON_RAFINA))

    lineas = resultado.salida.splitlines()
    asignacion = next((n for n, linea in enumerate(lineas) if LINEA_RAFINA in linea), len(lineas))
    primera_del_once = min(
        n
        for n, linea in enumerate(lineas)
        if any(justificacion in linea for justificacion in JUSTIFICACION.values())
    )
    assert asignacion < primera_del_once


def test_un_nombre_de_la_plantilla_que_no_se_resuelve_termina_sin_pedir_la_recomendacion(
    capsys, tmp_path
):
    ingesta(capsys)
    cliente = OpenAIQueCuentaOnces()
    plantilla = [*PLANTILLA, {"nombre": "Pepito", "posicion": "delantero"}]

    resultado = recomendar(
        capsys, escribir_plantilla(tmp_path, plantilla), con=servicios(cliente_openai=cliente)
    )

    assert resultado.codigo != 0
    assert "Pepito" in resultado.errores
    assert cliente.onces == 0


def test_una_segunda_ingesta_aprovecha_lo_guardado_sin_volver_a_consultar_los_servicios(
    capsys,
):
    ingesta(capsys)
    primera = (resueltos_en_base(), eliminados_en_base())
    sin_servicio = servicios(
        web=TransfermarktFalso(paginas={}),
        cliente_openai=OpenAIFalso(fallar=True),
    )

    resultado = ingesta(capsys, con=sin_servicio)

    assert resultado.codigo == 0
    assert (resueltos_en_base(), eliminados_en_base()) == primera


def test_el_paquete_instala_el_comando_fantasy_copilot(tmp_path):
    comando = Path(sys.executable).parent / "fantasy-copilot"
    entorno = {k: v for k, v in os.environ.items() if k not in VARIABLES}
    assert comando.exists(), "El paquete no instala el comando fantasy-copilot"

    resultado = subprocess.run(
        [str(comando), "ingesta", "--jornada", "0", "--temporada", str(TEMPORADA)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=entorno,
    )

    assert resultado.returncode != 0
    assert "--jornada" in resultado.stderr
    assert "Traceback" not in resultado.stderr


# --- Contenido publicado en varios vídeos -------------------------------------------------------

J8 = 8
PODCAST_J8 = video(
    "podcast0710",
    "9x13 - PODCAST J8 ⚽ ALINEACIONES, CHOLLOS y PICKS FANTASY 2026/27",
    "2026-10-07",
)
PODCAST_J8_COPIA = video(
    "podcast0810", "PODCAST BIWENGER FANTASY J8  ⚽ ALINEACIONES PROBABLES Y FICHITAS", "2026-10-08"
)
PODCAST_J8_TERCERA = video("podcast0910", "PODCAST J8 📱", "2026-10-09")
PREVIA_J8 = (
    "LA PREVIA FANTASY DE LA JORNADA 8 | MIS TIER LIST FANTASY POR POSICIONES | "
    "PRIMERAS ALINEACIONES"
)


def _id(video_publicado):
    return video_publicado["snippet"]["resourceId"]["videoId"]


def ingesta_j8(capsys, carrasco=(), jornada_perfecta=(), cliente=None):
    """Ingesta de la jornada 8 con pares (vídeo, palabras de su transcripción) por canal."""
    youtube = YouTubeFalso(
        [v for v, _ in carrasco], por_canal={JORNADA_PERFECTA: [v for v, _ in jornada_perfecta]}
    )
    transcripciones = TranscripcionesFalsas(
        {_id(v): hablado(p) for v, p in [*carrasco, *jornada_perfecta]}
    )
    con = servicios(youtube=youtube, transcripciones=transcripciones, cliente_openai=cliente)
    return ingesta(capsys, jornada=J8, con=con)


def linea_tras_no_disponibles(salida):
    lineas = [linea.strip() for linea in salida.splitlines()]
    indice = next(
        (n for n, linea in enumerate(lineas) if linea.startswith("Transcripciones no disponibles")),
        None,
    )
    assert indice is not None, f"El resumen no tiene la línea de no disponibles:\n{salida}"
    return lineas[indice + 1] if indice + 1 < len(lineas) else ""


def test_sin_copias_el_resumen_da_cero_transcripciones_duplicadas_tras_las_no_disponibles(capsys):
    resultado = ingesta(capsys)

    assert linea_tras_no_disponibles(resultado.salida) == "Transcripciones duplicadas: 0"


def test_de_dos_videos_con_la_misma_transcripcion_solo_se_pide_una_extraccion(capsys):
    cliente = OpenAIFalso()

    ingesta_j8(
        capsys,
        jornada_perfecta=[(PODCAST_J8, CONTENIDO), (PODCAST_J8_COPIA, CONTENIDO)],
        cliente=cliente,
    )

    assert cliente.extracciones == 1


def test_de_dos_videos_con_la_misma_transcripcion_quedan_los_insights_del_publicado_antes(
    capsys, base
):
    ingesta_j8(capsys, jornada_perfecta=[(PODCAST_J8, CONTENIDO), (PODCAST_J8_COPIA, CONTENIDO)])

    assert consultar(base, "SELECT DISTINCT video_id FROM insight") == [{"video_id": "podcast0710"}]


def test_de_tres_videos_con_la_misma_transcripcion_solo_se_pide_una_extraccion(capsys):
    cliente = OpenAIFalso()

    ingesta_j8(
        capsys,
        jornada_perfecta=[
            (PODCAST_J8, CONTENIDO),
            (PODCAST_J8_COPIA, CONTENIDO),
            (PODCAST_J8_TERCERA, CONTENIDO),
        ],
        cliente=cliente,
    )

    assert cliente.extracciones == 1


def test_con_tres_videos_de_la_misma_transcripcion_el_resumen_da_dos_duplicadas(capsys):
    resultado = ingesta_j8(
        capsys,
        jornada_perfecta=[
            (PODCAST_J8, CONTENIDO),
            (PODCAST_J8_COPIA, CONTENIDO),
            (PODCAST_J8_TERCERA, CONTENIDO),
        ],
    )

    assert linea_tras_no_disponibles(resultado.salida) == "Transcripciones duplicadas: 2"


def test_dos_transcripciones_que_difieren_en_una_de_cada_diez_palabras_se_extraen_una_vez(capsys):
    otras = palabras("cambios", len(CONTENIDO))
    retocado = [otras[n] if n % 10 == 9 else p for n, p in enumerate(CONTENIDO)]
    cliente = OpenAIFalso()

    ingesta_j8(
        capsys,
        jornada_perfecta=[(PODCAST_J8, CONTENIDO), (PODCAST_J8_COPIA, retocado)],
        cliente=cliente,
    )

    assert cliente.extracciones == 1


def test_dos_videos_con_el_mismo_titulo_que_solo_comparten_el_saludo_se_extraen_los_dos(capsys):
    saludo = CONTENIDO[:30]
    cliente = OpenAIFalso()

    ingesta_j8(
        capsys,
        carrasco=[
            (video("previa0001", PREVIA_J8, "2026-10-06"), [*saludo, *palabras("una", 170)]),
            (video("previa0002", PREVIA_J8, "2026-10-07"), [*saludo, *palabras("otra", 170)]),
        ],
        cliente=cliente,
    )

    assert cliente.extracciones == 2


def ingesta_j8_tras_extraer_la_copia(capsys):
    """Primero solo la copia tiene transcripción y se extrae; después aparece la del original."""
    ingesta_j8(capsys, jornada_perfecta=[(PODCAST_J8_COPIA, CONTENIDO)], cliente=OpenAIFalso())
    youtube = YouTubeFalso([], por_canal={JORNADA_PERFECTA: [PODCAST_J8, PODCAST_J8_COPIA]})
    transcripciones = TranscripcionesFalsas(
        {_id(PODCAST_J8): hablado(CONTENIDO), _id(PODCAST_J8_COPIA): hablado(CONTENIDO)}
    )
    con = servicios(youtube=youtube, transcripciones=transcripciones, cliente_openai=OpenAIFalso())
    return ingesta(capsys, jornada=J8, con=con)


def test_un_video_que_deja_de_extraerse_no_aporta_insights_normalizados_en_la_ingesta_siguiente(
    capsys,
):
    ingesta_j8_tras_extraer_la_copia(capsys)

    assert {video_id for _, _, video_id in resueltos_en_base(J8)} == {_id(PODCAST_J8)}


def test_un_video_que_deja_de_extraerse_no_cuenta_en_los_insights_extraidos_del_resumen(capsys):
    resultado = ingesta_j8_tras_extraer_la_copia(capsys)

    assert cifra(resultado.salida, "extraído") == 2


def test_la_misma_transcripcion_en_canales_distintos_se_extrae_en_los_dos(capsys):
    cliente = OpenAIFalso()

    ingesta_j8(
        capsys,
        carrasco=[(video("carrasco08", "J8 onces probables", "2026-10-07"), CONTENIDO)],
        jornada_perfecta=[(PODCAST_J8, CONTENIDO)],
        cliente=cliente,
    )

    assert cliente.extracciones == 2


# --- Proveedor de los modelos de texto ----------------------------------------------------------

CLAVE_ANTHROPIC = "clave-anthropic-de-prueba"
COMANDOS = pytest.mark.parametrize("comando", ["ingesta", "recomendar"])


@pytest.fixture
def con_anthropic(monkeypatch):
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)


class OpenAISoloEmbeddings(OpenAIFalso):
    """Con el proveedor Anthropic, a OpenAI solo se le piden embeddings."""

    def _crear(self, **peticion):
        raise AssertionError("Con el proveedor anthropic no se piden textos a OpenAI")


def servicios_con_anthropic(anthropic_falso, openai_falso=None):
    """Servicios en los que el cliente de Anthropic se crea con la clave que recibe."""
    openai_falso = openai_falso or OpenAISoloEmbeddings()
    return Servicios(
        youtube=lambda clave: YouTubeFalso(),
        transcripciones=TranscripcionesFalsas(),
        transfermarkt=TransfermarktFalso(),
        openai=lambda clave: openai_falso,
        anthropic=anthropic_falso.cliente,
        esperar=lambda segundos: None,
    )


def anthropic_que_responde():
    return falso.AnthropicFalso(falso.como_openai(OpenAIFalso()))


class Registro:
    """Las peticiones hechas a YouTube, a las transcripciones, a Transfermarkt y a OpenAI."""

    def __init__(self):
        self.peticiones = []
        registro = self

        class YouTube(YouTubeFalso):
            def _canal(self, **parametros):
                registro.peticiones.append("youtube")
                return super()._canal(**parametros)

            def _pagina(self, **parametros):
                registro.peticiones.append("youtube")
                return super()._pagina(**parametros)

        class Transcripciones(TranscripcionesFalsas):
            def fetch(self, video_id, **parametros):
                registro.peticiones.append("transcripciones")
                return super().fetch(video_id, **parametros)

        class Transfermarkt(TransfermarktFalso):
            def get(self, url, **parametros):
                registro.peticiones.append("transfermarkt")
                return super().get(url, **parametros)

        class OpenAI(OpenAIFalso):
            def _crear(self, **peticion):
                registro.peticiones.append("openai")
                return super()._crear(**peticion)

            def _embeddings(self, **peticion):
                registro.peticiones.append("openai")
                return super()._embeddings(**peticion)

        self.youtube, self.transcripciones = YouTube(), Transcripciones()
        self.transfermarkt, self.openai = Transfermarkt(), OpenAI()

    def servicios(self, anthropic_falso):
        return Servicios(
            youtube=lambda clave: self.youtube,
            transcripciones=self.transcripciones,
            transfermarkt=self.transfermarkt,
            openai=lambda clave: self.openai,
            anthropic=anthropic_falso.cliente,
            esperar=lambda segundos: None,
        )


def preparar(capsys, comando):
    """Para `recomendar`, deja ingerida la jornada con el proveedor OpenAI del entorno aislado."""
    if comando == "recomendar":
        assert ingesta(capsys).codigo == 0


def lanzar(capsys, comando, tmp_path, con):
    if comando == "ingesta":
        return ingesta(capsys, con=con)
    return recomendar(capsys, escribir_plantilla(tmp_path), con=con)


def peticiones_externas(capsys, comando, tmp_path):
    registro, anthropic_falso = Registro(), anthropic_que_responde()
    lanzar(capsys, comando, tmp_path, con=registro.servicios(anthropic_falso))
    return registro.peticiones + ["anthropic" for _ in anthropic_falso.peticiones]


@COMANDOS
def test_un_proveedor_no_admitido_termina_con_error_que_nombra_el_valor_y_los_admitidos(
    capsys, monkeypatch, tmp_path, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)

    con = servicios_con_anthropic(anthropic_que_responde())

    resultado = lanzar(capsys, comando, tmp_path, con=con)

    assert resultado.codigo != 0
    assert [p for p in ("gemini", "anthropic", "openai") if p not in resultado.errores] == []


@COMANDOS
def test_un_proveedor_no_admitido_no_hace_ninguna_peticion_a_servicios_externos(
    capsys, monkeypatch, tmp_path, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "gemini")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)

    assert peticiones_externas(capsys, comando, tmp_path) == []


@COMANDOS
def test_con_anthropic_sin_su_clave_el_comando_termina_con_el_error_de_la_variable(
    capsys, monkeypatch, tmp_path, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")

    con = servicios_con_anthropic(anthropic_que_responde())

    resultado = lanzar(capsys, comando, tmp_path, con=con)

    assert resultado.codigo != 0
    assert "Falta la variable de entorno ANTHROPIC_API_KEY" in resultado.errores


@COMANDOS
def test_con_anthropic_sin_su_clave_no_se_hace_ninguna_peticion_a_servicios_externos(
    capsys, monkeypatch, tmp_path, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")

    assert peticiones_externas(capsys, comando, tmp_path) == []


@COMANDOS
def test_con_anthropic_sin_clave_de_openai_el_comando_termina_con_error_que_la_nombra(
    capsys, monkeypatch, tmp_path, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_PROVEEDOR", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAVE_ANTHROPIC)
    monkeypatch.delenv("OPENAI_API_KEY")

    con = servicios_con_anthropic(anthropic_que_responde())

    resultado = lanzar(capsys, comando, tmp_path, con=con)

    assert resultado.codigo != 0
    assert "OPENAI_API_KEY" in resultado.errores


def test_con_anthropic_la_ingesta_deja_los_insights_resueltos_contra_la_lista_oficial(
    capsys, con_anthropic
):
    resultado = ingesta(capsys, con=servicios_con_anthropic(anthropic_que_responde()))

    assert resultado.codigo == 0
    assert [(nombre, jugador) for nombre, jugador, _ in resueltos_en_base()] == [
        ("Rafiña", "411295")
    ]


def test_con_anthropic_y_sin_modelos_definidos_cada_etapa_pide_su_modelo_por_defecto(
    capsys, tmp_path, con_anthropic
):
    anthropic_falso = anthropic_que_responde()
    ingesta(capsys, con=servicios_con_anthropic(anthropic_falso))
    recomendar(capsys, escribir_plantilla(tmp_path), con=servicios_con_anthropic(anthropic_falso))

    modelos = {}
    for peticion in anthropic_falso.peticiones:
        modelos.setdefault(falso.etapa(peticion), set()).add(peticion["model"])
    assert modelos == {
        "insights_extraidos": {"claude-sonnet-5-5"},
        "jugador_resuelto": {"claude-sonnet-5-5"},
        "resumen_jugador": {"claude-opus-5-5"},
        "recomendacion_once": {"claude-opus-5-5"},
    }


def test_con_anthropic_recomendar_imprime_el_once_seguido_de_advertencias_y_resumen(
    capsys, tmp_path, con_anthropic
):
    ingesta(capsys, con=servicios_con_anthropic(anthropic_que_responde()))

    resultado = recomendar(
        capsys, escribir_plantilla(tmp_path), con=servicios_con_anthropic(anthropic_que_responde())
    )

    assert resultado.codigo == 0
    lineas = resultado.salida.splitlines()

    def linea_con(texto):
        return next((n for n, linea in enumerate(lineas) if texto in linea), None)

    del_once = [linea_con(JUSTIFICACION[jugador["nombre"]]) for jugador in ONCE]
    assert None not in del_once, resultado.salida
    for jugador, indice in zip(ONCE, del_once, strict=True):
        assert jugador["nombre"] in lineas[indice] and jugador["posicion"] in lineas[indice]
        assert re.search(r"0[.,]75|75\s?%", lineas[indice]), lineas[indice]
    assert max(del_once) < linea_con(ADVERTENCIA) < linea_con(RESUMEN_FINAL)


def textos_de_los_ficheros(carpeta):
    return [f.read_text(encoding="utf-8") for f in carpeta.rglob("*") if f.is_file()]


def test_con_anthropic_la_clave_devuelta_por_la_api_no_sale_en_la_ingesta_ni_en_sus_ficheros(
    capsys, datos, con_anthropic
):
    rechaza_la_clave = falso.AnthropicFalso(falso.en_orden(falso.autenticacion_fallida()))

    resultado = ingesta(capsys, con=servicios_con_anthropic(rechaza_la_clave))

    assert rechaza_la_clave.peticiones, "La ingesta no ha llegado a pedir nada a Anthropic"
    textos = [resultado.salida, resultado.errores, *textos_de_los_ficheros(datos)]
    assert [t for t in textos if CLAVE_ANTHROPIC in t] == []


def test_con_anthropic_la_clave_devuelta_por_la_api_no_aparece_en_la_salida_de_recomendar(
    capsys, tmp_path, con_anthropic
):
    ingesta(capsys, con=servicios_con_anthropic(anthropic_que_responde()))
    rechaza_la_clave = falso.AnthropicFalso(falso.en_orden(falso.autenticacion_fallida()))

    resultado = recomendar(
        capsys, escribir_plantilla(tmp_path), con=servicios_con_anthropic(rechaza_la_clave)
    )

    assert rechaza_la_clave.peticiones, "La recomendación no ha llegado a pedir nada a Anthropic"
    assert resultado.codigo != 0
    assert CLAVE_ANTHROPIC not in resultado.salida + resultado.errores


# --- Base de datos que no se puede usar ---------------------------------------------------------

BD_SIN_SERVIDOR = "postgresql+psycopg://fantasy:secreta@localhost:1/fantasy"


def lineas_de_error(resultado):
    return [linea for linea in resultado.errores.splitlines() if linea.startswith("Error:")]


@COMANDOS
def test_sin_migrar_la_base_el_comando_termina_con_error_que_pide_ejecutar_migrar(
    capsys, tmp_path, quitar_esquema, comando
):
    preparar(capsys, comando)
    quitar_esquema()

    resultado = lanzar(capsys, comando, tmp_path, con=servicios())

    assert resultado.codigo == 1
    assert any("fantasy-copilot migrar" in linea for linea in lineas_de_error(resultado))
    assert "Traceback" not in resultado.errores


@COMANDOS
def test_sin_migrar_la_base_el_comando_no_llama_a_transfermarkt_ni_a_openai(
    capsys, tmp_path, quitar_esquema, comando
):
    preparar(capsys, comando)
    quitar_esquema()
    registro = Registro()

    lanzar(capsys, comando, tmp_path, con=registro.servicios(anthropic_que_responde()))

    assert [p for p in registro.peticiones if p in ("transfermarkt", "openai")] == []


@COMANDOS
def test_sin_conexion_con_la_base_el_comando_termina_con_error_que_lo_dice(
    capsys, tmp_path, monkeypatch, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_BD_URL", BD_SIN_SERVIDOR)

    resultado = lanzar(capsys, comando, tmp_path, con=servicios())

    assert resultado.codigo == 1
    errores = [linea.lower() for linea in lineas_de_error(resultado)]
    assert any("conectar" in linea and "base de datos" in linea for linea in errores)


@COMANDOS
def test_sin_conexion_con_la_base_el_comando_no_muestra_la_contrasena_ni_una_traza(
    capsys, tmp_path, monkeypatch, comando
):
    preparar(capsys, comando)
    monkeypatch.setenv("FANTASY_BD_URL", BD_SIN_SERVIDOR)

    resultado = lanzar(capsys, comando, tmp_path, con=servicios())

    salida = resultado.salida + resultado.errores
    assert "secreta" not in salida
    assert "Traceback" not in salida


# --- Vídeos y transcripciones en la base ---------------------------------------------------------

V1 = video("v1", "J8 onces probables", "2026-10-07")
V2 = video("v2", "Jornada 8: chollos y descartes", "2026-10-08")
FRAGMENTOS_V1 = [
    Fragmento(f"marcadoruno {' '.join(palabras('v1', 60))}", 0.0, 30.0),
    Fragmento(" ".join(palabras("v1-final", 60)), 30.0, 45.5),
]


class TranscripcionesContadas(TranscripcionesFalsas):
    """Como `TranscripcionesFalsas`, y anota cada vídeo cuya transcripción se pide."""

    def __init__(self, respuestas=None):
        super().__init__({"v1": FRAGMENTOS_V1} if respuestas is None else respuestas)
        self.pedidas = []

    def fetch(self, video_id, **parametros):
        self.pedidas.append(video_id)
        return super().fetch(video_id, **parametros)


class OpenAIQueSeDetiene(OpenAIFalso):
    """La ingesta se interrumpe al pedir la primera extracción de insights."""

    def _extraer(self, enviado):
        raise KeyboardInterrupt


def ingesta_v1_v2(capsys, transcripciones=None, cliente=None):
    """Ingesta de la jornada 8: `v1` en carrasco y `v2` en jornada_perfecta."""
    youtube = YouTubeFalso([V1], por_canal={JORNADA_PERFECTA: [V2]})
    con = servicios(
        youtube=youtube,
        transcripciones=transcripciones or TranscripcionesContadas(),
        cliente_openai=cliente,
    )
    return ingesta(capsys, jornada=J8, con=con)


def ingesta_detenida(capsys):
    with contextlib.suppress(KeyboardInterrupt):
        ingesta_v1_v2(capsys, cliente=OpenAIQueSeDetiene())


def consultar(base, sql):
    with base.connect() as conexion:
        return [dict(fila) for fila in conexion.execute(text(sql)).mappings()]


def test_la_ingesta_guarda_en_la_base_cada_video_encontrado_con_su_jornada(capsys, base):
    ingesta_v1_v2(capsys)

    assert consultar(
        base,
        "SELECT video_id, canal, titulo, fecha, url, jornada, temporada FROM video"
        " ORDER BY video_id",
    ) == [
        {
            "video_id": "v1",
            "canal": "carrasco",
            "titulo": "J8 onces probables",
            "fecha": date(2026, 10, 7),
            "url": "https://youtube.com/watch?v=v1",
            "jornada": J8,
            "temporada": TEMPORADA,
        },
        {
            "video_id": "v2",
            "canal": "jornada_perfecta",
            "titulo": "Jornada 8: chollos y descartes",
            "fecha": date(2026, 10, 8),
            "url": "https://youtube.com/watch?v=v2",
            "jornada": J8,
            "temporada": TEMPORADA,
        },
    ]


def test_la_ingesta_guarda_en_la_base_la_transcripcion_de_cada_video_con_su_estado(capsys, base):
    ingesta_v1_v2(capsys)

    guardadas = consultar(
        base,
        "SELECT video_id, estado, transcripcion_cruda, fragmentos FROM transcripcion"
        " ORDER BY video_id",
    )
    assert guardadas == [
        {
            "video_id": "v1",
            "estado": "ok",
            "transcripcion_cruda": " ".join(f.text for f in FRAGMENTOS_V1),
            "fragmentos": [
                {"texto": f.text, "inicio": f.start, "duracion": f.duration} for f in FRAGMENTOS_V1
            ],
        },
        {
            "video_id": "v2",
            "estado": "no_disponible",
            "transcripcion_cruda": None,
            "fragmentos": [],
        },
    ]


def test_tras_la_ingesta_no_queda_ningun_fichero_de_transcripciones(capsys, datos):
    ingesta_v1_v2(capsys)

    carpeta = datos / "transcripciones"
    assert not carpeta.exists() or list(carpeta.iterdir()) == []


def test_un_fichero_de_transcripcion_ok_con_la_base_vacia_no_evita_pedir_la_transcripcion(
    capsys, datos
):
    guardada = {
        "canal": "carrasco",
        "video_id": "v1",
        "titulo": "J8 onces probables",
        "fecha": "2026-10-07",
        "jornada": J8,
        "temporada": TEMPORADA,
        "url": "https://youtube.com/watch?v=v1",
        "estado": "ok",
        "motivo": None,
        "transcripcion_cruda": "marcadoruno texto guardado en un fichero",
        "fragmentos": [
            {"texto": "marcadoruno texto guardado en un fichero", "inicio": 0.0, "duracion": 5.0}
        ],
    }
    (datos / "transcripciones").mkdir(parents=True)
    (datos / "transcripciones" / "v1.json").write_text(json.dumps(guardada), encoding="utf-8")
    transcripciones = TranscripcionesContadas()

    ingesta_v1_v2(capsys, transcripciones=transcripciones)

    assert "v1" in transcripciones.pedidas


def test_si_la_ingesta_se_detiene_al_extraer_la_transcripcion_obtenida_queda_en_la_base(
    capsys, base
):
    ingesta_detenida(capsys)

    assert consultar(base, "SELECT estado FROM transcripcion WHERE video_id = 'v1'") == [
        {"estado": "ok"}
    ]


def test_tras_detenerse_la_ingesta_la_siguiente_no_vuelve_a_pedir_la_transcripcion_obtenida(
    capsys, datos
):
    ingesta_detenida(capsys)
    # Lo reutilizado ha de venir de la base: sin esto, una copia en fichero bastaría.
    shutil.rmtree(datos / "transcripciones", ignore_errors=True)
    transcripciones = TranscripcionesContadas()

    ingesta_v1_v2(capsys, transcripciones=transcripciones)

    assert transcripciones.pedidas == ["v2"]


def insights_de_la_jornada_8(datos):
    return datos / str(TEMPORADA) / "j08" / "insights.json"


def test_tras_la_ingesta_no_queda_el_fichero_de_insights_de_la_jornada(capsys, datos):
    ingesta_v1_v2(capsys)

    assert not insights_de_la_jornada_8(datos).exists()


def test_un_fichero_de_insights_con_la_base_vacia_no_evita_enviar_los_trozos_a_openai(
    capsys, datos
):
    fichero = insights_de_la_jornada_8(datos)
    fichero.parent.mkdir(parents=True)
    procesados = [{"video_id": "v1", "chunk": chunk} for chunk in (None, 0, 1)]
    fichero.write_text(
        json.dumps({"insights": [], "procesados": procesados, "fallidos": []}), encoding="utf-8"
    )
    cliente = OpenAIFalso()

    ingesta_v1_v2(capsys, cliente=cliente)

    assert cliente.extracciones == 1


def test_una_segunda_ingesta_da_las_mismas_cifras_de_videos_y_transcripciones_en_el_resumen(
    capsys,
):
    copia = video("copia08", "PODCAST J8 📱", "2026-10-09")
    youtube = YouTubeFalso([V1], por_canal={JORNADA_PERFECTA: [V2, PODCAST_J8, copia]})
    respuestas = {
        "v1": FRAGMENTOS_V1,
        "podcast0710": hablado(CONTENIDO),
        "copia08": hablado(CONTENIDO),
    }

    def lanzar_ingesta():
        con = servicios(youtube=youtube, transcripciones=TranscripcionesFalsas(respuestas))
        salida = ingesta(capsys, jornada=J8, con=con).salida
        etiquetas = ("vídeo", "obtenida", "no disponible")
        return [cifra(salida, e) for e in etiquetas], linea_tras_no_disponibles(salida)

    primera = lanzar_ingesta()

    assert lanzar_ingesta() == primera == ([4, 3, 1], "Transcripciones duplicadas: 1")


# --- Insights normalizados en la base ------------------------------------------------------------

RAZON_J8 = "Raphinha llega en racha a la jornada 8"
RAZON_J7 = "Raphinha ya brilló en la jornada 7"
SIN_DATOS_J8 = (
    "No hay datos de la jornada 8 de la temporada 2026: ejecuta antes fantasy-copilot ingesta "
    "--jornada 8 --temporada 2026"
)


def test_tras_la_ingesta_no_quedan_ficheros_de_insights_normalizados_ni_de_nombres_eliminados(
    capsys, datos
):
    ingesta_v1_v2(capsys)

    carpeta = datos / str(TEMPORADA) / "j08"
    nombres = ("insights_normalizados.json", "nombres_eliminados.json")
    assert [nombre for nombre in nombres if (carpeta / nombre).exists()] == []


def insight_de_raphinha(razon, jornada, jugador_id="411295"):
    """Un insight de la base tal como lo deja la ingesta de la `jornada`: con jugador si se
    resolvió su nombre, sin él si no."""
    video_id = f"raphinha{jornada:02d}"
    return {
        **INSIGHT_RAFINA,
        "razon_corta": razon,
        "jugador": "Raphinha",
        "jugador_id": jugador_id,
        "equipo": "FC Barcelona",
        "posicion": "Extremo izquierdo",
        "nombre_transcrito": "Rafiña",
        "fuente": {
            "canal": "carrasco",
            "video_id": video_id,
            "titulo": f"J{jornada} onces probables",
            "fecha": "2026-10-07",
            "jornada": jornada,
            "temporada": TEMPORADA,
            "url": f"https://youtube.com/watch?v={video_id}",
            "chunk": None,
        },
    }


def guardar_en_base(*insights):
    """Deja en la base la lista oficial y los insights, sin pasar por la ingesta."""
    url = os.environ["FANTASY_BD_URL"]
    en_base.guardar_jugadores(
        url,
        TEMPORADA,
        [
            {"id": identificador, "nombre": nombre, "posicion": posicion, "equipo": "FC Barcelona"}
            for identificador, nombre, posicion in OFICIALES
        ],
    )
    en_base.guardar_insights(url, list(insights))


class OpenAIQueCuenta(OpenAIFalso):
    """Como `OpenAIFalso`, y guarda cada petición y cada texto del que se pide un vector."""

    def __init__(self):
        super().__init__()
        self.peticiones = 0
        self.vectorizados = []

    def _crear(self, **peticion):
        self.peticiones += 1
        return super()._crear(**peticion)

    def _embeddings(self, *, model, input, **parametros):
        self.peticiones += 1
        self.vectorizados.extend([input] if isinstance(input, str) else list(input))
        return super()._embeddings(model=model, input=input, **parametros)


def recomendar_j8(capsys, carpeta, cliente):
    con = servicios(cliente_openai=cliente)
    return recomendar(capsys, escribir_plantilla(carpeta), jornada=J8, con=con)


def test_recomendar_indexa_los_insights_normalizados_de_la_base_de_su_jornada_y_no_de_otras(
    capsys, tmp_path
):
    guardar_en_base(insight_de_raphinha(RAZON_J8, J8), insight_de_raphinha(RAZON_J7, 7))
    cliente = OpenAIQueCuenta()

    recomendar_j8(capsys, tmp_path, cliente)

    indexadas = {r for r in (RAZON_J8, RAZON_J7) if any(r in t for t in cliente.vectorizados)}
    assert indexadas == {RAZON_J8}


def test_recomendar_una_jornada_sin_insights_con_jugador_termina_con_codigo_1_y_pide_la_ingesta(
    capsys, tmp_path
):
    guardar_en_base(insight_de_raphinha(RAZON_J8, J8, jugador_id=None))

    resultado = recomendar_j8(capsys, tmp_path, OpenAIQueCuenta())

    assert (resultado.codigo, SIN_DATOS_J8 in resultado.errores) == (1, True)


def test_recomendar_una_jornada_sin_insights_con_jugador_no_hace_ninguna_peticion_a_openai(
    capsys, tmp_path
):
    guardar_en_base(insight_de_raphinha(RAZON_J8, J8, jugador_id=None))
    cliente = OpenAIQueCuenta()

    recomendar_j8(capsys, tmp_path, cliente)

    assert cliente.peticiones == 0


def test_un_segundo_recomendar_de_la_jornada_no_pide_los_embeddings_de_sus_insights(
    capsys, tmp_path
):
    guardar_en_base(insight_de_raphinha(RAZON_J8, J8))
    recomendar_j8(capsys, tmp_path, OpenAIQueCuenta())
    segundo = OpenAIQueCuenta()

    recomendar_j8(capsys, tmp_path, segundo)

    assert [t for t in segundo.vectorizados if RAZON_J8 in t] == []


# --- Una opinión por vídeo y jugador ------------------------------------------------------------


def raphinha_en_trozo(chunk, confianza):
    insight = insight_de_raphinha(f"Raphinha, razón del trozo {chunk}", J8)
    return {**insight, "confianza": confianza, "fuente": {**insight["fuente"], "chunk": chunk}}


def test_recomendar_resume_a_raphinha_con_una_sola_opinion_de_sus_tres_insights_de_un_video(
    capsys, tmp_path
):
    trozos = [raphinha_en_trozo(1, 0.6), raphinha_en_trozo(2, 0.9), raphinha_en_trozo(3, 0.7)]
    guardar_en_base(*trozos)
    cliente = OpenAIFalso()

    recomendar_j8(capsys, tmp_path, cliente)

    [enviado] = [r["enviado"] for r in cliente.resumenes if r["jugador"] == "Raphinha"]
    assert sum(t["razon_corta"] in enviado for t in trozos) == 1


def test_la_ingesta_guarda_todos_los_insights_extraidos_aunque_repitan_jugador_en_un_video(capsys):
    otra_mencion = {**INSIGHT_RAFINA, "confianza": 0.6, "quote_original": "Rafiña otra vez"}
    cliente = OpenAIFalso(extraccion={"marcadoruno": [INSIGHT_RAFINA, otra_mencion]})

    ingesta(capsys, con=servicios(cliente_openai=cliente))

    assert resueltos_en_base() == [("Rafiña", "411295", "videouno01")] * 2


# --- La recomendación de cada jornada queda guardada en la base ---------------------------------

J9 = 9
MODELO_AGENTE = "modelo-agente-prueba"
AHORA = datetime(2026, 10, 24, 11, 30, tzinfo=ZoneInfo("Europe/Madrid"))
DESPUES = datetime(2026, 10, 24, 18, 0, tzinfo=ZoneInfo("Europe/Madrid"))
ID_OFICIAL = {nombre: identificador for identificador, nombre, _ in OFICIALES}


@pytest.fixture
def jornada_9(monkeypatch):
    """La jornada 9 con un insight normalizado de Raphinha y un modelo del agente reconocible."""
    monkeypatch.setenv("FANTASY_MODELO_AGENTE", MODELO_AGENTE)
    guardar_en_base(insight_de_raphinha("Raphinha llega en racha a la jornada 9", J9))


def plantilla_en(carpeta, nombre, plantilla=PLANTILLA):
    ruta = carpeta / nombre
    ruta.write_text(json.dumps(plantilla, ensure_ascii=False), encoding="utf-8")
    return ruta


def recomendar_j9(capsys, ruta, ahora=AHORA, cliente=None):
    con = replace(servicios(cliente_openai=cliente), ahora=lambda: ahora)
    return recomendar(capsys, ruta, jornada=J9, con=con)


def recomendaciones_guardadas():
    """Las filas de la tabla `recomendacion`, de la más antigua a la más reciente.

    `plantilla` es una lista de `{"jugador_id", "posicion"}`; `once`, una lista de `jugador_id`;
    `advertencias`, una lista de textos; `fecha`, el instante en que se hizo la recomendación.
    """
    return en_base.consultar(
        os.environ["FANTASY_BD_URL"],
        "SELECT temporada, jornada, plantilla, once, resumen, advertencias, proveedor, modelo,"
        " fecha FROM recomendacion ORDER BY fecha",
    )


class OpenAIConOnceVacio(OpenAIFalso):
    """Como `OpenAIFalso`, pero la recomendación final llega sin ningún jugador en el once."""

    def _crear(self, **peticion):
        esquema = (peticion.get("response_format") or {}).get("json_schema", {}).get("name")
        if esquema == "recomendacion_once":
            return _respuesta({"once_recomendado": [], "advertencias": [], "resumen": "Sin once"})
        return super()._crear(**peticion)


def test_recomendar_guarda_en_la_base_la_recomendacion_de_la_jornada_con_sus_datos(
    capsys, tmp_path, jornada_9
):
    recomendar_j9(capsys, plantilla_en(tmp_path, "plantilla.json"))

    [fila] = recomendaciones_guardadas()
    guardada = {
        **fila,
        "plantilla": sorted((j["jugador_id"], j["posicion"]) for j in fila["plantilla"]),
        "once": sorted(fila["once"]),
        "advertencias": ADVERTENCIA in fila["advertencias"],
    }
    assert guardada == {
        "temporada": TEMPORADA,
        "jornada": J9,
        "plantilla": sorted((ID_OFICIAL[j["nombre"]], j["posicion"]) for j in PLANTILLA),
        "once": sorted(ID_OFICIAL[j["nombre"]] for j in ONCE),
        "resumen": RESUMEN_FINAL,
        "advertencias": True,
        "proveedor": "openai",
        "modelo": MODELO_AGENTE,
        "fecha": AHORA,
    }


def test_repetir_recomendar_con_la_misma_plantilla_en_otro_orden_deja_solo_la_ultima(
    capsys, tmp_path, jornada_9
):
    recomendar_j9(capsys, plantilla_en(tmp_path, "a.json"), ahora=AHORA)
    reordenada = plantilla_en(tmp_path, "b.json", list(reversed(PLANTILLA)))

    recomendar_j9(capsys, reordenada, ahora=DESPUES)

    assert [fila["fecha"] for fila in recomendaciones_guardadas()] == [DESPUES]


def test_con_otra_plantilla_en_la_misma_jornada_se_guardan_las_dos_recomendaciones(
    capsys, tmp_path, jornada_9
):
    recomendar_j9(capsys, plantilla_en(tmp_path, "a.json", PLANTILLA), ahora=AHORA)

    recomendar_j9(capsys, plantilla_en(tmp_path, "b.json", PLANTILLA[:11]), ahora=DESPUES)

    assert [fila["fecha"] for fila in recomendaciones_guardadas()] == [AHORA, DESPUES]


@pytest.mark.parametrize(
    "cliente_que_falla",
    [
        pytest.param(OpenAIConOnceVacio, id="once_vacio"),
        pytest.param(lambda: OpenAIFalso(fallar=True), id="error_de_la_api"),
    ],
)
def test_si_la_recomendacion_falla_no_se_guarda_nada_y_la_anterior_sigue_igual(
    capsys, tmp_path, jornada_9, cliente_que_falla
):
    ruta = plantilla_en(tmp_path, "plantilla.json")
    recomendar_j9(capsys, ruta, ahora=AHORA)
    antes = recomendaciones_guardadas()
    assert len(antes) == 1, "La primera recomendación no se ha guardado"

    recomendar_j9(capsys, ruta, ahora=DESPUES, cliente=cliente_que_falla())

    assert recomendaciones_guardadas() == antes


# --- Base a la que le falta alguna migración ----------------------------------------------------


def lanzar_j9_sobre_la_primera_migracion(capsys, tmp_path, dejar, comando, con):
    """Deja la base solo con la primera migración y, para `recomendar`, con los insights
    normalizados de la jornada 9; después lanza el comando sobre la jornada 9."""
    dejar()
    if comando == "ingesta":
        return ingesta(capsys, jornada=J9, con=con)
    guardar_en_base(insight_de_raphinha("Raphinha llega en racha a la jornada 9", J9))
    return recomendar(capsys, plantilla_en(tmp_path, "p.json"), jornada=J9, con=con)


@COMANDOS
def test_si_a_la_base_le_falta_una_migracion_el_comando_termina_con_error_que_pide_migrar(
    capsys, tmp_path, dejar_solo_la_primera_migracion, comando
):
    resultado = lanzar_j9_sobre_la_primera_migracion(
        capsys, tmp_path, dejar_solo_la_primera_migracion, comando, con=servicios()
    )

    assert resultado.codigo == 1
    assert any("fantasy-copilot migrar" in linea for linea in lineas_de_error(resultado))
    assert "Traceback" not in resultado.errores


@COMANDOS
def test_si_a_la_base_le_falta_una_migracion_el_comando_no_hace_ninguna_peticion_externa(
    capsys, tmp_path, dejar_solo_la_primera_migracion, comando
):
    registro, anthropic_falso = Registro(), anthropic_que_responde()

    with contextlib.suppress(Exception):
        lanzar_j9_sobre_la_primera_migracion(
            capsys,
            tmp_path,
            dejar_solo_la_primera_migracion,
            comando,
            con=registro.servicios(anthropic_falso),
        )

    assert registro.peticiones + ["anthropic" for _ in anthropic_falso.peticiones] == []
