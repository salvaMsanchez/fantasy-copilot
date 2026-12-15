import os
from dataclasses import dataclass

import pytest
import requests
from sqlalchemy import text
from youtube_transcript_api import IpBlocked, NoTranscriptFound, TranscriptsDisabled
from youtube_transcript_api.proxies import WebshareProxyConfig

from fantasy_copilot.configuracion import Proxy, cargar_configuracion
from fantasy_copilot.transcripciones import obtener_transcripciones

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()


@pytest.fixture(autouse=True)
def base(base_migrada):
    """Las transcripciones se guardan en la base de tests, migrada y vacía al empezar."""
    return base_migrada


@dataclass
class Fragmento:
    text: str
    start: float
    duration: float


FRAGMENTOS = [
    Fragmento("hola a todos", 0.0, 2.5),
    Fragmento("vamos con la jornada", 2.5, 3.0),
]

TRANSCRIPCION_OK = {
    "estado": "ok",
    "motivo": None,
    "transcripcion_cruda": "hola a todos vamos con la jornada",
    "fragmentos": [
        {"texto": "hola a todos", "inicio": 0.0, "duracion": 2.5},
        {"texto": "vamos con la jornada", "inicio": 2.5, "duracion": 3.0},
    ],
}


def video(video_id):
    return {
        "canal": "carrasco",
        "video_id": video_id,
        "titulo": "Jornada 12",
        "fecha": "2026-11-05",
        "jornada": 12,
        "temporada": 2026,
        "url": f"https://youtube.com/watch?v={video_id}",
    }


class YouTubeFalso:
    """Hace de `YouTubeTranscriptApi`: se construye con `proxy_config` y responde a `fetch`.

    `respuestas` asocia cada vídeo con sus fragmentos en español o con la excepción que lanza.
    """

    def __init__(self, respuestas):
        self.respuestas = respuestas
        self.proxies = []
        self.consultados = []

    def __call__(self, proxy_config=None, **_):
        self.proxies.append(proxy_config)
        return self

    def fetch(self, video_id, languages=("en",), **_):
        self.consultados.append(video_id)
        respuesta = self.respuestas[video_id]
        if isinstance(respuesta, Exception):
            raise respuesta
        if "es" not in languages:
            raise NoTranscriptFound(video_id, languages, "solo hay subtítulos en español")
        return respuesta


class YouTubeSoloEnIngles:
    def __call__(self, proxy_config=None, **_):
        return self

    def fetch(self, video_id, languages=("en",), **_):
        if "en" in languages:
            return [Fragmento("hello everyone", 0.0, 2.5)]
        raise NoTranscriptFound(video_id, languages, "solo hay subtítulos en inglés")


def obtener(videos, youtube, proxy=None):
    return obtener_transcripciones(videos, bd_url=URL_TESTS, proxy=proxy, crear_cliente=youtube)


def guardadas(motor, video_id):
    """Las filas de `transcripcion` del vídeo."""
    with motor.connect() as conexion:
        filas = conexion.execute(
            text(
                "SELECT estado, motivo, transcripcion_cruda, fragmentos FROM transcripcion"
                " WHERE video_id = :video_id"
            ),
            {"video_id": video_id},
        )
        return [dict(fila) for fila in filas.mappings()]


def test_de_los_fragmentos_en_espanol_se_obtiene_el_texto_unido_y_cada_fragmento():
    youtube = YouTubeFalso({"AT_UTIeNmtI": FRAGMENTOS})

    [transcripcion] = obtener([video("AT_UTIeNmtI")], youtube)

    assert {clave: transcripcion[clave] for clave in TRANSCRIPCION_OK} == TRANSCRIPCION_OK


def test_una_transcripcion_ok_guardada_en_la_base_se_devuelve_sin_consultar_youtube():
    obtener([video("AT_UTIeNmtI")], YouTubeFalso({"AT_UTIeNmtI": FRAGMENTOS}))
    youtube = YouTubeFalso({"AT_UTIeNmtI": TranscriptsDisabled("AT_UTIeNmtI")})

    transcripciones = obtener([video("AT_UTIeNmtI")], youtube)

    assert transcripciones == [{**video("AT_UTIeNmtI"), **TRANSCRIPCION_OK}]
    assert youtube.consultados == []


def test_un_video_sin_subtitulos_en_espanol_queda_no_disponible_sin_probar_otro_idioma():
    [transcripcion] = obtener([video("AT_UTIeNmtI")], YouTubeSoloEnIngles())

    assert isinstance(transcripcion["motivo"], str) and transcripcion["motivo"].strip()
    assert {**transcripcion, "motivo": None} == {
        **video("AT_UTIeNmtI"),
        "estado": "no_disponible",
        "motivo": None,
        "transcripcion_cruda": None,
        "fragmentos": [],
    }


@pytest.mark.parametrize(
    "fallo",
    [TranscriptsDisabled("segundo"), requests.ConnectionError("conexión rechazada")],
    ids=["subtitulos_desactivados", "error_de_red"],
)
def test_si_falla_la_descarga_de_un_video_queda_no_disponible_y_los_demas_se_procesan(fallo):
    youtube = YouTubeFalso({"primero": FRAGMENTOS, "segundo": fallo, "tercero": FRAGMENTOS})

    transcripciones = obtener([video("primero"), video("segundo"), video("tercero")], youtube)

    assert [t["estado"] for t in transcripciones] == ["ok", "no_disponible", "ok"]
    assert isinstance(transcripciones[1]["motivo"], str) and transcripciones[1]["motivo"].strip()


def test_un_video_guardado_en_la_base_como_no_disponible_se_vuelve_a_consultar():
    obtener([video("AT_UTIeNmtI")], YouTubeFalso({"AT_UTIeNmtI": TranscriptsDisabled("x")}))
    youtube = YouTubeFalso({"AT_UTIeNmtI": FRAGMENTOS})

    transcripciones = obtener([video("AT_UTIeNmtI")], youtube)

    assert transcripciones == [{**video("AT_UTIeNmtI"), **TRANSCRIPCION_OK}]


def test_sin_proxy_configurado_la_descarga_se_hace_sin_proxy():
    youtube = YouTubeFalso({"AT_UTIeNmtI": FRAGMENTOS})

    obtener([video("AT_UTIeNmtI")], youtube, proxy=None)

    assert youtube.consultados == ["AT_UTIeNmtI"]
    assert set(youtube.proxies) == {None}


def test_con_proxy_configurado_la_descarga_usa_webshare_con_sus_credenciales(monkeypatch):
    monkeypatch.setenv("WEBSHARE_PROXY_USERNAME", "usuario")
    monkeypatch.setenv("WEBSHARE_PROXY_PASSWORD", "secreto")
    youtube = YouTubeFalso({"AT_UTIeNmtI": FRAGMENTOS})

    obtener([video("AT_UTIeNmtI")], youtube, proxy=cargar_configuracion().proxy)

    assert youtube.consultados == ["AT_UTIeNmtI"]
    assert {(type(p), p.proxy_username, p.proxy_password) for p in youtube.proxies} == {
        (WebshareProxyConfig, "usuario", "secreto")
    }


@pytest.mark.parametrize(
    "fragmentos",
    [[], [Fragmento("", 0.0, 2.5), Fragmento("   ", 2.5, 3.0)]],
    ids=["cero_fragmentos", "fragmentos_en_blanco"],
)
def test_una_transcripcion_sin_texto_queda_no_disponible(fragmentos):
    youtube = YouTubeFalso({"AT_UTIeNmtI": fragmentos})

    [transcripcion] = obtener([video("AT_UTIeNmtI")], youtube)

    assert isinstance(transcripcion["motivo"], str) and transcripcion["motivo"].strip()
    assert {**transcripcion, "motivo": None} == {
        **video("AT_UTIeNmtI"),
        "estado": "no_disponible",
        "motivo": None,
        "transcripcion_cruda": None,
        "fragmentos": [],
    }


def test_el_resultado_no_disponible_se_guarda_en_la_base_con_el_motivo_devuelto(base):
    youtube = YouTubeFalso({"AT_UTIeNmtI": TranscriptsDisabled("AT_UTIeNmtI")})

    [transcripcion] = obtener([video("AT_UTIeNmtI")], youtube)

    assert transcripcion["motivo"]
    assert guardadas(base, "AT_UTIeNmtI") == [
        {
            "estado": "no_disponible",
            "motivo": transcripcion["motivo"],
            "transcripcion_cruda": None,
            "fragmentos": [],
        }
    ]


def test_un_video_no_disponible_en_la_base_pasa_a_ok_sin_duplicarse_al_descargarse_bien(base):
    obtener([video("AT_UTIeNmtI")], YouTubeFalso({"AT_UTIeNmtI": TranscriptsDisabled("x")}))

    obtener([video("AT_UTIeNmtI")], YouTubeFalso({"AT_UTIeNmtI": FRAGMENTOS}))

    assert guardadas(base, "AT_UTIeNmtI") == [TRANSCRIPCION_OK]


MENSAJE_LARGO = "\n".join(["fallo de red al pedir los subtitulos del video " + "x" * 52] * 10) + "."


@pytest.mark.parametrize(
    "fallo",
    [IpBlocked("AT_UTIeNmtI"), requests.ConnectionError(MENSAJE_LARGO)],
    ids=["peticion_bloqueada", "mensaje_de_mil_caracteres"],
)
def test_el_motivo_de_un_fallo_es_una_sola_linea_de_200_caracteres_como_maximo(fallo):
    youtube = YouTubeFalso({"AT_UTIeNmtI": fallo})

    [transcripcion] = obtener([video("AT_UTIeNmtI")], youtube)

    motivo = transcripcion["motivo"]
    assert motivo.strip()
    assert "\n" not in motivo and "\r" not in motivo
    assert len(motivo) <= 200


def motivos_del_fallo(motor, fallo, proxy):
    """Devuelve el motivo devuelto y el guardado en la base."""
    youtube = YouTubeFalso({"AT_UTIeNmtI": fallo})

    [transcripcion] = obtener([video("AT_UTIeNmtI")], youtube, proxy=proxy)

    [guardada] = guardadas(motor, "AT_UTIeNmtI")
    return [transcripcion["motivo"], guardada["motivo"]]


def test_el_motivo_no_contiene_las_credenciales_del_proxy(base):
    fallo = requests.exceptions.ProxyError(
        "ProxyError: cannot connect to http://fantasy123-rotate:s3cr3to@p.webshare.io:80/"
    )

    motivos = motivos_del_fallo(base, fallo, Proxy("fantasy123", "s3cr3to"))

    for motivo in motivos:
        assert "fantasy123" not in motivo
        assert "s3cr3to" not in motivo


SIN_DIRECCION = (
    Proxy("fantasy123", "s3cr3to"),
    "407 Proxy Authentication Required for user fantasy123-rotate with password s3cr3to",
)
SIN_PROXY = (None, "cannot connect to http://otro:cl4ve@proxy.example.com:8080/")
CODIFICADA = (
    Proxy("fantasy123", "p@ss w/rd#1"),
    "cannot connect to http://fantasy123-rotate:p%40ss%20w%2Frd%231@p.webshare.io:80/",
)
CON_ARROBA = (
    Proxy("fantasy123", "s3@cr3to"),
    "cannot connect to http://fantasy123-rotate:s3@cr3to@p.webshare.io:80/",
)


def test_el_motivo_conserva_completa_una_direccion_sin_credenciales(base):
    direccion = "https://www.youtube.com/watch?v=AT_UTIeNmtI"
    fallo = requests.exceptions.ConnectionError(f"could not retrieve {direccion}")

    motivos = motivos_del_fallo(base, fallo, Proxy("fantasy123", "s3cr3to"))

    for motivo in motivos:
        assert direccion in motivo


@pytest.mark.parametrize(
    ("proxy", "mensaje", "prohibidos"),
    [
        (*SIN_DIRECCION, ["fantasy123", "s3cr3to"]),
        (*SIN_PROXY, ["otro", "cl4ve"]),
        (*CODIFICADA, ["fantasy123", "p%40ss%20w%2Frd%231"]),
        (*CON_ARROBA, ["fantasy123", "s3@cr3to", "cr3to"]),
    ],
    ids=[
        "credenciales_fuera_de_una_direccion",
        "direccion_con_credenciales_sin_proxy_configurado",
        "contrasena_codificada_en_la_direccion",
        "contrasena_con_arroba",
    ],
)
def test_el_motivo_no_contiene_credenciales(base, proxy, mensaje, prohibidos):
    motivos = motivos_del_fallo(base, requests.exceptions.ProxyError(mensaje), proxy)

    for motivo in motivos:
        for prohibido in prohibidos:
            assert prohibido not in motivo


@pytest.mark.parametrize(
    ("proxy", "mensaje", "servidor"),
    [
        (*SIN_PROXY, "proxy.example.com"),
        (*CODIFICADA, "p.webshare.io"),
        (*CON_ARROBA, "p.webshare.io"),
    ],
    ids=["sin_proxy_configurado", "contrasena_codificada", "contrasena_con_arroba"],
)
def test_el_motivo_conserva_el_servidor_de_una_direccion_con_credenciales(
    base, proxy, mensaje, servidor
):
    motivos = motivos_del_fallo(base, requests.exceptions.ProxyError(mensaje), proxy)

    for motivo in motivos:
        assert servidor in motivo
