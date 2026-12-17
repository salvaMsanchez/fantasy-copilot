"""`fantasy-copilot revisar`: los nombres eliminados de una jornada se revisan a mano en un
fichero y cada corrección se guarda como alias `manual` y recupera los insights del nombre.

El fichero de revisión que estos tests esperan:

    {"temporada": 2026, "jornada": 15, "nombres": [
        {"nombre": "Hazon", "cita": "...", "motivo": "sin_coincidencia",
         "candidatos": [{"id": "633306", "nombre": "Iván Azón", "equipo": "Real Zaragoza"}],
         "jugador_id": null}]}
"""

import json
import os
import re

import insights_en_base as en_base
import pytest
from sqlalchemy import create_engine, text
from test_comandos import (
    OFICIALES,
    OpenAIFalso,
    TransfermarktFalso,
    ejecutar,
    escribir_plantilla,
    recomendar,
    servicios,
)

TEMPORADA = 2026
JORNADA = 15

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
    return base_migrada


# --- Datos de la base --------------------------------------------------------------------------

AZON = ("633306", "Iván Azón", "Delantero centro", "Real Zaragoza")
OFICIALES_2026 = [(i, n, p, "FC Barcelona") for i, n, p in OFICIALES] + [AZON]
# Solo está en la lista oficial de la temporada anterior, con un nombre casi igual a «Hazon».
HAZON_2025 = ("888888", "Hazón", "Delantero centro", "Real Zaragoza")

RAZON_LAMIN = "Encara a su lateral en cada jugada y llega con el depósito lleno"

# (jornada, nombre, cita, motivo) de cada nombre eliminado; cada uno deja un insight sin jugador.
ELIMINADOS = [
    (JORNADA, "Hazon", "Hazon va a salir de inicio seguro", "sin_coincidencia"),
    (JORNADA, "Lamin", "Lamin está imparable por la derecha", "respuesta_no_valida"),
    (JORNADA, "Zzyzx Qwerty", "Zzyzx Qwerty puede dar la sorpresa", "error_api"),
    (14, "Hazon", "Hazon ya apuntaba maneras la semana pasada", "sin_coincidencia"),
]


def _url():
    return os.environ["FANTASY_BD_URL"]


def _guardar_oficiales(oficiales=OFICIALES_2026):
    for temporada, jugadores in ((TEMPORADA, oficiales), (TEMPORADA - 1, [HAZON_2025])):
        en_base.guardar_jugadores(
            _url(),
            temporada,
            [{"id": i, "nombre": n, "posicion": p, "equipo": e} for i, n, p, e in jugadores],
        )


def _insight_eliminado(jornada, nombre, cita):
    video_id = f"revision{jornada}"
    return {
        "jugador": nombre,
        "nombre_transcrito": nombre,
        "jugador_id": None,
        "accion": "alinear",
        "confianza": 0.8,
        "razon_corta": RAZON_LAMIN if nombre == "Lamin" else f"Razón de {nombre}",
        "quote_original": cita,
        "fuente": {
            "canal": "carrasco",
            "video_id": video_id,
            "titulo": f"J{jornada} onces probables",
            "fecha": "2026-12-01",
            "jornada": jornada,
            "temporada": TEMPORADA,
            "url": f"https://youtube.com/watch?v={video_id}",
            "chunk": None,
        },
    }


def preparar_base(eliminados=ELIMINADOS, oficiales=OFICIALES_2026):
    """La lista oficial y, por cada nombre eliminado, su insight sin jugador y su fila en la
    tabla de nombres eliminados, como los deja la ingesta."""
    _guardar_oficiales(oficiales)
    en_base.guardar_insights(_url(), [_insight_eliminado(j, n, c) for j, n, c, _ in eliminados])
    motor = create_engine(_url())
    try:
        with motor.begin() as conexion:
            for jornada, nombre, cita, motivo in eliminados:
                conexion.execute(
                    text(
                        "INSERT INTO nombre_eliminado (temporada, jornada, nombre, quote, motivo)"
                        " VALUES (:temporada, :jornada, :nombre, :quote, :motivo)"
                    ),
                    {
                        "temporada": TEMPORADA,
                        "jornada": jornada,
                        "nombre": nombre,
                        "quote": cita,
                        "motivo": motivo,
                    },
                )
    finally:
        motor.dispose()


def alias_en_base():
    filas = en_base.consultar(
        _url(), "SELECT temporada, jugador_id, alias, origen FROM alias ORDER BY alias"
    )
    return [(f["temporada"], f["jugador_id"], f["alias"], f["origen"]) for f in filas]


def jugador_de_insights():
    filas = en_base.consultar(_url(), "SELECT video_id, nombre_transcrito, jugador_id FROM insight")
    return {(f["video_id"], f["nombre_transcrito"]): f["jugador_id"] for f in filas}


def eliminados_en_base():
    filas = en_base.consultar(
        _url(), "SELECT temporada, jornada, nombre FROM nombre_eliminado ORDER BY jornada, nombre"
    )
    return [(f["temporada"], f["jornada"], f["nombre"]) for f in filas]


def estado_de_la_base():
    return alias_en_base(), jugador_de_insights(), eliminados_en_base()


# --- Ejecución ---------------------------------------------------------------------------------


def ruta_de_revision(datos, jornada=JORNADA):
    return datos / "revision" / f"{TEMPORADA}-{jornada}.json"


def revisar(capsys, jornada=JORNADA):
    return ejecutar(capsys, "revisar", "--jornada", str(jornada), "--temporada", str(TEMPORADA))


def aplicar(capsys, ruta):
    return ejecutar(capsys, "revisar", "--aplicar", str(ruta))


def leer(ruta):
    return json.loads(ruta.read_text(encoding="utf-8"))


def escribir(ruta, contenido):
    ruta.write_text(json.dumps(contenido, ensure_ascii=False), encoding="utf-8")


def revisado(capsys, datos, correcciones):
    """Escribe la revisión de la jornada y rellena el `jugador_id` de los nombres indicados."""
    revisar(capsys)
    ruta = ruta_de_revision(datos)
    contenido = leer(ruta)
    for entrada in contenido["nombres"]:
        if entrada["nombre"] in correcciones:
            entrada["jugador_id"] = correcciones[entrada["nombre"]]
    escribir(ruta, contenido)
    return ruta


def cifra_sin_ruta(salida, ruta):
    """Los números sueltos de la salida, sin contar los de la ruta del fichero."""
    return re.findall(r"\b\d+\b", salida.replace(str(ruta), ""))


# --- Escribir el fichero de revisión ------------------------------------------------------------


def test_revisar_escribe_una_entrada_por_nombre_eliminado_de_la_jornada_sin_jugador_elegido(
    capsys, datos
):
    preparar_base()

    revisar(capsys)

    entradas = leer(ruta_de_revision(datos))["nombres"]
    assert sorted((e["nombre"], e["cita"], e["motivo"], e["jugador_id"]) for e in entradas) == [
        ("Hazon", "Hazon va a salir de inicio seguro", "sin_coincidencia", None),
        ("Lamin", "Lamin está imparable por la derecha", "respuesta_no_valida", None),
        ("Zzyzx Qwerty", "Zzyzx Qwerty puede dar la sorpresa", "error_api", None),
    ]


def test_los_candidatos_son_como_mucho_cinco_jugadores_de_la_lista_oficial_de_la_temporada(
    capsys, datos
):
    preparar_base()
    oficiales = {(i, n, e) for i, n, _, e in OFICIALES_2026}

    revisar(capsys)

    candidatos = [
        [(c["id"], c["nombre"], c["equipo"]) for c in entrada["candidatos"]]
        for entrada in leer(ruta_de_revision(datos))["nombres"]
    ]
    fuera = [c for lista in candidatos for c in lista if c not in oficiales]
    assert (max(len(lista) for lista in candidatos) <= 5, fuera) == (True, [])


# Jugadores reales de LaLiga cuyo nombre completo comparte letras con «Hazon» o «Lamin». Comparar
# solo el nombre completo con `rapidfuzz.fuzz.WRatio` deja a Iván Azón fuera de los 5 primeros
# para «Hazon», ordene la lista por inserción, identificador o nombre: Sazonov (72), Suazo (67,5)
# y Thorgan Hazard (64) lo superan, y Abdelkarim y Palazón empatan con él (60) y van antes.
DISTRACTORES = [
    ("500001", "Saba Sazonov", "Defensa central", "Sevilla FC"),
    ("500002", "Gabriel Suazo", "Lateral izquierdo", "Sevilla FC"),
    ("500003", "Thorgan Hazard", "Extremo izquierdo", "RSC Anderlecht"),
    ("500004", "Hamza Abdelkarim", "Delantero centro", "Al-Ahly"),
    ("500005", "Isi Palazón", "Extremo derecho", "Rayo Vallecano"),
    ("500006", "Tajon Buchanan", "Extremo derecho", "Villarreal CF"),
    ("500007", "Andriy Lunin", "Portero", "Real Madrid"),
    ("500008", "Amine Harit", "Mediapunta", "Olympique de Marsella"),
]
OFICIALES_CON_DISTRACTORES = OFICIALES_2026[:-1] + DISTRACTORES + [AZON]


@pytest.mark.parametrize(
    ("eliminado", "esperado"),
    [("Hazon", ("633306", "Iván Azón")), ("Lamin", ("937958", "Lamine Yamal"))],
)
def test_los_candidatos_incluyen_al_jugador_oficial_cuyo_nombre_mas_se_parece_al_eliminado(
    capsys, datos, eliminado, esperado
):
    preparar_base(oficiales=OFICIALES_CON_DISTRACTORES)

    revisar(capsys)

    entrada = next(e for e in leer(ruta_de_revision(datos))["nombres"] if e["nombre"] == eliminado)
    assert esperado in [(c["id"], c["nombre"]) for c in entrada["candidatos"]]


# --- Temporada sin lista oficial en la base ------------------------------------------------------

TEMPORADA_SIN_LISTA = 2030


class TransfermarktQueCuenta(TransfermarktFalso):
    def __init__(self):
        super().__init__()
        self.urls = []

    def get(self, url, headers=None, **otros):
        self.urls.append(url)
        return super().get(url, headers=headers, **otros)


def preparar_eliminado_sin_lista():
    """Un nombre eliminado en la jornada de una temporada cuya lista oficial no está en la base."""
    _guardar_oficiales()
    insight = _insight_eliminado(JORNADA, "Hazon", "Hazon va a salir de inicio seguro")
    insight["fuente"]["temporada"] = TEMPORADA_SIN_LISTA
    en_base.guardar_insights(_url(), [insight])
    motor = create_engine(_url())
    try:
        with motor.begin() as conexion:
            conexion.execute(
                text(
                    "INSERT INTO nombre_eliminado (temporada, jornada, nombre, quote, motivo)"
                    " VALUES (:temporada, :jornada, 'Hazon', 'Hazon va a salir de inicio seguro',"
                    " 'sin_coincidencia')"
                ),
                {"temporada": TEMPORADA_SIN_LISTA, "jornada": JORNADA},
            )
    finally:
        motor.dispose()


def test_sin_lista_oficial_en_la_base_revisar_termina_con_1_sin_pedir_nada_a_transfermarkt(
    capsys,
):
    preparar_eliminado_sin_lista()
    web = TransfermarktQueCuenta()

    resultado = ejecutar(
        capsys,
        "revisar",
        "--jornada",
        str(JORNADA),
        "--temporada",
        str(TEMPORADA_SIN_LISTA),
        con=servicios(web=web),
    )

    assert (resultado.codigo, str(TEMPORADA_SIN_LISTA) in resultado.errores, web.urls) == (
        1,
        True,
        [],
    )


def test_sin_lista_oficial_en_la_base_aplicar_termina_con_1_sin_pedir_nada_a_transfermarkt(
    capsys, tmp_path
):
    preparar_eliminado_sin_lista()
    ruta = tmp_path / "revision.json"
    escribir(
        ruta,
        {
            "temporada": TEMPORADA_SIN_LISTA,
            "jornada": JORNADA,
            "nombres": [
                {
                    "nombre": "Hazon",
                    "cita": "Hazon va a salir de inicio seguro",
                    "motivo": "sin_coincidencia",
                    "candidatos": [],
                    "jugador_id": AZON[0],
                }
            ],
        },
    )
    web = TransfermarktQueCuenta()

    resultado = ejecutar(capsys, "revisar", "--aplicar", str(ruta), con=servicios(web=web))

    assert (resultado.codigo, str(TEMPORADA_SIN_LISTA) in resultado.errores, web.urls) == (
        1,
        True,
        [],
    )


def test_revisar_termina_diciendo_cuantos_nombres_ha_escrito_y_la_ruta(capsys, datos):
    preparar_base()
    ruta = ruta_de_revision(datos)

    resultado = revisar(capsys)

    assert (str(ruta) in resultado.salida, cifra_sin_ruta(resultado.salida, ruta)) == (
        True,
        ["3"],
    )


def test_sin_nombres_eliminados_en_la_jornada_revisar_no_escribe_fichero_y_lo_dice(capsys, datos):
    preparar_base([e for e in ELIMINADOS if e[0] != JORNADA])

    resultado = revisar(capsys)

    assert (ruta_de_revision(datos).exists(), resultado.codigo, resultado.salida != "") == (
        False,
        0,
        True,
    )


def test_si_el_fichero_de_revision_ya_existe_revisar_no_lo_sobrescribe(capsys, datos):
    preparar_base()
    ruta = ruta_de_revision(datos)
    ruta.parent.mkdir(parents=True)
    ruta.write_text("revisión a medias", encoding="utf-8")

    revisar(capsys)

    assert ruta.read_text(encoding="utf-8") == "revisión a medias"


def test_si_el_fichero_de_revision_ya_existe_revisar_termina_con_error_que_dice_la_ruta(
    capsys, datos
):
    preparar_base()
    ruta = ruta_de_revision(datos)
    ruta.parent.mkdir(parents=True)
    ruta.write_text("revisión a medias", encoding="utf-8")

    resultado = revisar(capsys)

    assert (resultado.codigo != 0, str(ruta) in resultado.errores) == (True, True)


# --- Aplicar el fichero revisado ----------------------------------------------------------------


def test_aplicar_guarda_cada_correccion_como_alias_manual_del_jugador_en_la_temporada(
    capsys, datos
):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306"})

    aplicar(capsys, ruta)

    assert alias_en_base() == [(TEMPORADA, "633306", "Hazon", "manual")]


def test_aplicar_deja_el_nombre_con_su_jugador_en_los_insights_de_esa_jornada_y_no_de_otras(
    capsys, datos
):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306"})

    aplicar(capsys, ruta)

    insights = jugador_de_insights()
    assert (insights[("revision15", "Hazon")], insights[("revision14", "Hazon")]) == (
        "633306",
        None,
    )


def test_aplicar_saca_el_nombre_corregido_de_los_nombres_eliminados_de_esa_jornada(capsys, datos):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306"})

    aplicar(capsys, ruta)

    assert eliminados_en_base() == [
        (TEMPORADA, 14, "Hazon"),
        (TEMPORADA, JORNADA, "Lamin"),
        (TEMPORADA, JORNADA, "Zzyzx Qwerty"),
    ]


def test_aplicar_termina_diciendo_cuantas_correcciones_ha_aplicado(capsys, datos):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306", "Lamin": "937958"})

    resultado = aplicar(capsys, ruta)

    assert cifra_sin_ruta(resultado.salida, ruta) == ["2"]


def test_un_fichero_sin_ningun_jugador_id_rellenado_no_cambia_nada_en_la_base(capsys, datos):
    preparar_base()
    ruta = revisado(capsys, datos, {})
    antes = estado_de_la_base()

    aplicar(capsys, ruta)

    assert estado_de_la_base() == antes


def test_un_jugador_id_fuera_de_la_lista_oficial_termina_con_codigo_1_y_nombra_la_entrada(
    capsys, datos
):
    preparar_base()
    ruta = revisado(capsys, datos, {"Lamin": HAZON_2025[0]})

    resultado = aplicar(capsys, ruta)

    assert (resultado.codigo, "Lamin" in resultado.errores) == (1, True)


def test_un_jugador_id_fuera_de_la_lista_oficial_impide_aplicar_las_demas_correcciones(
    capsys, datos
):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306", "Lamin": HAZON_2025[0]})
    antes = estado_de_la_base()

    aplicar(capsys, ruta)

    assert estado_de_la_base() == antes


def test_un_fichero_sin_el_formato_de_revisar_termina_con_codigo_1_y_lo_nombra(capsys, tmp_path):
    preparar_base()
    ruta = tmp_path / "revision.json"
    escribir(ruta, ["Hazon", "633306"])

    resultado = aplicar(capsys, ruta)

    assert (resultado.codigo, str(ruta) in resultado.errores) == (1, True)


def test_una_entrada_sin_el_formato_de_revisar_impide_aplicar_las_demas_correcciones(capsys, datos):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306", "Lamin": "937958"})
    contenido = leer(ruta)
    lamin = next(e for e in contenido["nombres"] if e["nombre"] == "Lamin")
    del lamin["nombre"]
    escribir(ruta, contenido)
    antes = estado_de_la_base()

    aplicar(capsys, ruta)

    assert estado_de_la_base() == antes


def test_aplicar_dos_veces_el_mismo_fichero_deja_la_base_igual_que_aplicarlo_una_vez(capsys, datos):
    preparar_base()
    ruta = revisado(capsys, datos, {"Hazon": "633306", "Lamin": "937958"})
    aplicar(capsys, ruta)
    una_vez = estado_de_la_base()

    aplicar(capsys, ruta)

    assert estado_de_la_base() == una_vez


def test_tras_aplicar_recomendar_resume_al_jugador_corregido_con_sus_insights_recuperados(
    capsys, datos, tmp_path
):
    preparar_base()
    aplicar(capsys, revisado(capsys, datos, {"Lamin": "937958"}))
    cliente = OpenAIFalso()

    recomendar(
        capsys,
        escribir_plantilla(tmp_path),
        jornada=JORNADA,
        con=servicios(cliente_openai=cliente),
    )

    enviados = [r["enviado"] for r in cliente.resumenes if r["jugador"] == "Lamine Yamal"]
    assert any(RAZON_LAMIN in enviado for enviado in enviados)
