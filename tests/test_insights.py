import json
import os
import re
import unicodedata
from types import SimpleNamespace

import anthropic_falso as falso
import openai
import pytest
from sqlalchemy import create_engine, text

from fantasy_copilot.configuracion import cargar_configuracion
from fantasy_copilot.evaluacion import evaluar_extraccion
from fantasy_copilot.insights import extraer_insights

VIDEO_ID = "AT_UTIeNmtI"

SIN_CRITERIOS = {
    "forma_actual": None,
    "dinamica_equipo": None,
    "calendario_rival": None,
    "prediccion_puntos": None,
}

INSIGHT_RAFINA = {
    "jugador": "Rafiña",
    "accion": "alinear",
    "confianza": 0.9,
    "razon_corta": "En racha y con rival asequible",
    "criterios": {
        "forma_actual": "Tres goles en dos partidos",
        "dinamica_equipo": None,
        "calendario_rival": "Recibe al colista",
        "prediccion_puntos": None,
    },
    "quote_original": "Rafiña es fijo esta jornada",
}

INSIGHT_LAMINE = {
    "jugador": "la mine",
    "accion": "evitar",
    "confianza": 0.6,
    "razon_corta": "Duda por molestias",
    "criterios": SIN_CRITERIOS,
    "quote_original": None,
}

PALABRAS = [f"p{n:05d}" for n in range(1, 201)]
TEXTO_LARGO = " ".join(PALABRAS)
TEXTO_ENTERO = (PALABRAS[0], PALABRAS[-1])
PRIMERA_MITAD = PALABRAS[0]
SEGUNDA_MITAD = PALABRAS[-1]


@pytest.fixture(autouse=True)
def bd(base_migrada):
    """La extracción guarda en la base de tests, migrada y vacía al empezar cada test."""
    return base_migrada


def texto(marca, chunk=None, video_id=VIDEO_ID, jornada=12, contenido=None):
    """Un texto con el formato de `preparar_textos`. `marca` lo distingue en la petición."""
    return {
        "canal": "carrasco",
        "video_id": video_id,
        "titulo": f"Jornada {jornada}",
        "fecha": "2026-11-05",
        "jornada": jornada,
        "temporada": 2026,
        "url": f"https://youtube.com/watch?v={video_id}",
        "texto": contenido or f"El analista repasa sus recomendaciones {marca}",
        "chunk": chunk,
        "total_chunks": 1 if chunk is None else 2,
    }


def fuente(chunk=None, video_id=VIDEO_ID, jornada=12):
    return {
        "canal": "carrasco",
        "video_id": video_id,
        "titulo": f"Jornada {jornada}",
        "fecha": "2026-11-05",
        "jornada": jornada,
        "temporada": 2026,
        "url": f"https://youtube.com/watch?v={video_id}",
        "chunk": chunk,
    }


def insight(jugador, **cambios):
    return {**INSIGHT_LAMINE, "jugador": jugador, **cambios}


def _respuesta(contenido, motivo_fin):
    mensaje = SimpleNamespace(role="assistant", content=contenido, refusal=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason=motivo_fin)])


def completa(*insights):
    return _respuesta(json.dumps({"insights": list(insights)}, ensure_ascii=False), "stop")


def cortada(contenido='{"insights": [{"jugador": "Raf'):
    return _respuesta(contenido, "length")


def error_api():
    return openai.OpenAIError("fallo de conexión")


def rechazada():
    mensaje = SimpleNamespace(role="assistant", content=None, refusal="No puedo ayudar con eso")
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason="stop")])


def a_medias():
    return _respuesta('{"insights": [', "stop")


class OpenAIFalso:
    """Hace de cliente de OpenAI: responde a `chat.completions.create`.

    `reglas` es una lista de pares (marcas, respuesta). Se aplica la primera regla cuyas marcas
    aparecen todas en los mensajes de la petición. La respuesta puede ser una excepción, que se
    lanza, o una lista, de la que se consume un elemento por petición y se repite el último.
    """

    def __init__(self, reglas):
        self.reglas = [
            ((marcas,) if isinstance(marcas, str) else marcas, respuesta)
            for marcas, respuesta in reglas
        ]
        self.peticiones = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._crear))

    def _crear(self, **peticion):
        enviado = json.dumps(peticion.get("messages"), ensure_ascii=False, default=str)
        self.peticiones.append({"modelo": peticion.get("model"), "enviado": enviado})
        respuesta = next(
            (r for marcas, r in self.reglas if all(marca in enviado for marca in marcas)), None
        )
        if respuesta is None:
            raise AssertionError("Petición inesperada: ninguna regla coincide con su texto")
        if isinstance(respuesta, list):
            respuesta = respuesta.pop(0) if len(respuesta) > 1 else respuesta[0]
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta


def registrar_videos(textos):
    """Deja en la base el vídeo de cada texto, como hace la ingesta antes de extraer."""
    motor = create_engine(os.environ["FANTASY_BD_URL"])
    try:
        with motor.begin() as conexion:
            for t in textos:
                conexion.execute(
                    text(
                        "INSERT INTO jornada (temporada, numero) VALUES (:temporada, :jornada)"
                        " ON CONFLICT DO NOTHING"
                    ),
                    t,
                )
                conexion.execute(
                    text(
                        "INSERT INTO video (video_id, canal, titulo, fecha, url, temporada,"
                        " jornada) VALUES (:video_id, :canal, :titulo, CAST(:fecha AS date),"
                        " :url, :temporada, :jornada) ON CONFLICT DO NOTHING"
                    ),
                    t,
                )
    finally:
        motor.dispose()


def extraer(textos, cliente, jornada=12, modelo="modelo-de-prueba"):
    registrar_videos(textos)
    return extraer_insights(
        textos,
        jornada=jornada,
        temporada=2026,
        bd_url=os.environ["FANTASY_BD_URL"],
        modelo=modelo,
        cliente=cliente,
        esperar=lambda segundos: None,
    )


def jugadores(resultado):
    return sorted(i["jugador"] for i in resultado["insights"])


def palabras_enteras_en(enviado):
    return [palabra for palabra in PALABRAS if re.search(rf"\b{palabra}\b", enviado)]


def consultar(bd, sql):
    with bd.connect() as conexion:
        return [dict(fila) for fila in conexion.execute(text(sql)).mappings()]


def test_cada_insight_de_la_respuesta_se_devuelve_con_sus_campos_y_la_fuente_del_texto():
    openai_falso = OpenAIFalso([("TEXTO_A", completa(INSIGHT_RAFINA, INSIGHT_LAMINE))])

    resultado = extraer([texto("TEXTO_A", chunk=1)], openai_falso)

    assert resultado["insights"] == [
        {**INSIGHT_RAFINA, "fuente": fuente(chunk=1)},
        {**INSIGHT_LAMINE, "fuente": fuente(chunk=1)},
    ]


def test_una_respuesta_con_lista_vacia_deja_el_texto_procesado_y_sin_insights():
    openai_falso = OpenAIFalso([("TEXTO_A", completa())])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert resultado == {
        "insights": [],
        "procesados": [{"video_id": VIDEO_ID, "chunk": None}],
        "fallidos": [],
    }


def test_un_texto_que_da_lista_vacia_se_consulta_una_sola_vez():
    openai_falso = OpenAIFalso([("TEXTO_A", completa())])

    extraer([texto("TEXTO_A")], openai_falso)

    assert len(openai_falso.peticiones) == 1


@pytest.mark.parametrize(
    "cambio",
    [{"accion": "fichar"}, {"confianza": 1.4}, {"confianza": -0.1}],
    ids=["accion_fichar", "confianza_mayor_que_uno", "confianza_negativa"],
)
def test_un_insight_no_valido_se_descarta_y_los_demas_de_la_respuesta_se_conservan(cambio):
    respuesta = completa(INSIGHT_RAFINA, insight("Pedri", **cambio), INSIGHT_LAMINE)
    openai_falso = OpenAIFalso([("TEXTO_A", respuesta)])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert jugadores(resultado) == ["Rafiña", "la mine"]


def test_las_confianzas_cero_y_uno_son_validas():
    respuesta = completa(insight("Pedri", confianza=0), insight("Gavi", confianza=1))
    openai_falso = OpenAIFalso([("TEXTO_A", respuesta)])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert jugadores(resultado) == ["Gavi", "Pedri"]


def test_las_peticiones_usan_el_modelo_de_extraccion_de_la_configuracion(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_MODELO_EXTRACCION", "modelo-x")
    openai_falso = OpenAIFalso([("TEXTO_A", completa(INSIGHT_RAFINA))])

    extraer(
        [texto("TEXTO_A")],
        openai_falso,
        modelo=cargar_configuracion().modelo_extraccion,
    )

    assert [peticion["modelo"] for peticion in openai_falso.peticiones] == ["modelo-x"]


def test_de_una_respuesta_cortada_no_se_usa_el_contenido_y_se_devuelven_los_insights_de_las_mitades():  # noqa: E501
    contenido_cortado = json.dumps({"insights": [insight("Fantasma")]})
    openai_falso = OpenAIFalso(
        [
            (TEXTO_ENTERO, cortada(contenido_cortado)),
            (PRIMERA_MITAD, completa(INSIGHT_RAFINA)),
            (SEGUNDA_MITAD, completa(INSIGHT_LAMINE)),
        ]
    )

    resultado = extraer([texto("TEXTO_A", contenido=TEXTO_LARGO)], openai_falso)

    assert jugadores(resultado) == ["Rafiña", "la mine"]


def test_las_dos_mitades_de_un_texto_cortado_lo_reparten_sin_partir_ni_perder_palabras():
    openai_falso = OpenAIFalso(
        [
            (TEXTO_ENTERO, cortada()),
            (PRIMERA_MITAD, completa()),
            (SEGUNDA_MITAD, completa()),
        ]
    )

    extraer([texto("TEXTO_A", contenido=TEXTO_LARGO)], openai_falso)

    _, una, otra = (palabras_enteras_en(p["enviado"]) for p in openai_falso.peticiones)
    assert sorted(set(una) | set(otra)) == PALABRAS
    assert 80 <= len(una) <= 120
    assert 80 <= len(otra) <= 120


def test_si_una_mitad_vuelve_a_llegar_cortada_el_texto_queda_fallido_y_no_aporta_insights():
    openai_falso = OpenAIFalso(
        [
            (TEXTO_ENTERO, cortada()),
            (PRIMERA_MITAD, completa(INSIGHT_RAFINA)),
            (SEGUNDA_MITAD, cortada()),
        ]
    )

    resultado = extraer([texto("TEXTO_A", contenido=TEXTO_LARGO)], openai_falso)

    assert resultado == {
        "insights": [],
        "procesados": [],
        "fallidos": [{"video_id": VIDEO_ID, "chunk": None, "motivo": "respuesta_cortada"}],
    }


def test_si_la_peticion_falla_dos_veces_y_acierta_a_la_tercera_se_devuelven_sus_insights():
    openai_falso = OpenAIFalso([("TEXTO_A", [error_api(), error_api(), completa(INSIGHT_RAFINA)])])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert jugadores(resultado) == ["Rafiña"]


def test_si_falla_el_tercer_intento_el_texto_queda_fallido_por_error_de_api_sin_mas_peticiones():
    openai_falso = OpenAIFalso([("TEXTO_A", error_api())])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert resultado["fallidos"] == [{"video_id": VIDEO_ID, "chunk": None, "motivo": "error_api"}]
    assert len(openai_falso.peticiones) == 3


@pytest.mark.parametrize(
    "no_valida", [rechazada, a_medias], ids=["contenido_nulo", "json_a_medias"]
)
def test_si_el_contenido_no_es_el_json_esperado_en_los_tres_intentos_el_texto_queda_fallido(
    no_valida,
):
    openai_falso = OpenAIFalso([("TEXTO_A", no_valida())])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert resultado == {
        "insights": [],
        "procesados": [],
        "fallidos": [{"video_id": VIDEO_ID, "chunk": None, "motivo": "respuesta_no_valida"}],
    }
    assert len(openai_falso.peticiones) == 3


@pytest.mark.parametrize(
    ("intentos", "motivo"),
    [
        ([error_api, error_api, a_medias], "respuesta_no_valida"),
        ([a_medias, rechazada, error_api], "error_api"),
    ],
    ids=["tercero_no_valido", "tercero_con_error"],
)
def test_los_errores_y_las_respuestas_no_validas_suman_intentos_y_el_motivo_es_el_del_tercero(
    intentos, motivo
):
    respuestas = [*(intento() for intento in intentos), completa(INSIGHT_RAFINA)]
    openai_falso = OpenAIFalso([("TEXTO_A", respuestas)])

    resultado = extraer([texto("TEXTO_A")], openai_falso)

    assert resultado["fallidos"] == [{"video_id": VIDEO_ID, "chunk": None, "motivo": motivo}]
    assert len(openai_falso.peticiones) == 3


def test_un_texto_fallido_no_impide_procesar_los_siguientes():
    openai_falso = OpenAIFalso([("TEXTO_A", error_api()), ("TEXTO_B", completa(INSIGHT_RAFINA))])

    resultado = extraer([texto("TEXTO_A", chunk=1), texto("TEXTO_B", chunk=2)], openai_falso)

    assert resultado["insights"] == [{**INSIGHT_RAFINA, "fuente": fuente(chunk=2)}]


# --- Textos que dejan de formar parte de la entrada -----------------------------------------
# Un `OpenAIFalso([])` hace fallar el test en cuanto recibe cualquier petición.

J8 = 8
VIDEO_A = "videoAAAAAA"
VIDEO_B = "videoBBBBBB"
VIDEO_C = "videoCCCCCC"
VIDEO_D = "videoDDDDDD"


def texto_j8(marca, video_id):
    return texto(marca, video_id=video_id, jornada=J8)


TEXTO_A = texto_j8("TEXTO_A", VIDEO_A)
TEXTO_B = texto_j8("TEXTO_B", VIDEO_B)


def extraer_j8(textos, cliente):
    return extraer(textos, cliente, jornada=J8)


def primera_extraccion_de_a_y_b():
    """A da dos insights (Rafiña y la mine) y B uno (Pedri)."""
    openai_falso = OpenAIFalso(
        [
            ("TEXTO_A", completa(INSIGHT_RAFINA, INSIGHT_LAMINE)),
            ("TEXTO_B", completa(insight("Pedri"))),
        ]
    )
    extraer_j8([TEXTO_A, TEXTO_B], openai_falso)


def test_una_extraccion_sin_un_texto_ya_extraido_no_devuelve_sus_insights():
    primera_extraccion_de_a_y_b()

    resultado = extraer_j8([TEXTO_A], OpenAIFalso([]))

    assert jugadores(resultado) == ["Rafiña", "la mine"]


def test_una_extraccion_sin_un_texto_ya_extraido_no_lo_da_como_procesado():
    primera_extraccion_de_a_y_b()

    resultado = extraer_j8([TEXTO_A], OpenAIFalso([]))

    assert resultado["procesados"] == [{"video_id": VIDEO_A, "chunk": None}]


def test_un_texto_fallido_que_ya_no_esta_en_la_entrada_no_se_da_como_fallido_ni_se_reintenta():
    openai_falso = OpenAIFalso([("TEXTO_A", completa(INSIGHT_RAFINA)), ("TEXTO_C", error_api())])
    extraer_j8([TEXTO_A, texto_j8("TEXTO_C", VIDEO_C)], openai_falso)

    resultado = extraer_j8([TEXTO_A], OpenAIFalso([]))

    assert resultado["fallidos"] == []


def test_un_texto_que_vuelve_a_la_entrada_recupera_sus_insights_sin_pedirlos_otra_vez():
    primera_extraccion_de_a_y_b()
    extraer_j8([TEXTO_A], OpenAIFalso([]))

    resultado = extraer_j8([TEXTO_A, TEXTO_B], OpenAIFalso([]))

    assert jugadores(resultado) == ["Pedri", "Rafiña", "la mine"]


def test_con_un_texto_nuevo_se_pide_solo_ese_y_se_devuelven_los_insights_de_la_entrada():
    primera_extraccion_de_a_y_b()
    openai_falso = OpenAIFalso([("TEXTO_D", completa(insight("Gavi")))])

    resultado = extraer_j8([TEXTO_A, texto_j8("TEXTO_D", VIDEO_D)], openai_falso)

    assert jugadores(resultado) == ["Gavi", "Rafiña", "la mine"]


# --- Insights y trozos en la base -----------------------------------------------------------
# Los trozos 0 y 1 del vídeo `v1` de la jornada 8 de 2026 dan dos insights cada uno.

V1 = "v1"
INSIGHT_PEDRI = {
    "jugador": "Pedri",
    "accion": "alinear",
    "confianza": 0.75,
    "razon_corta": "Vuelve a ser titular",
    "criterios": {
        "forma_actual": None,
        "dinamica_equipo": "El equipo gana en casa",
        "calendario_rival": None,
        "prediccion_puntos": "Más de ocho puntos",
    },
    "quote_original": "Pedri vuelve al once",
}
INSIGHT_GAVI = insight("Gavi", confianza=0.4, razon_corta="Viene de lesión")

TROZO_0 = texto("TROZO_CERO", chunk=0, video_id=V1, jornada=J8)
TROZO_1 = texto("TROZO_UNO", chunk=1, video_id=V1, jornada=J8)
DEL_TROZO = {0: (INSIGHT_RAFINA, INSIGHT_LAMINE), 1: (INSIGHT_PEDRI, INSIGHT_GAVI)}
EXTRAIDOS_DE_V1 = [
    {**i, "fuente": fuente(chunk=chunk, video_id=V1, jornada=J8)}
    for chunk in (0, 1)
    for i in DEL_TROZO[chunk]
]


def extraer_v1(textos, cliente):
    return extraer(textos, cliente, jornada=J8)


def openai_de_los_dos_trozos():
    return OpenAIFalso(
        [("TROZO_CERO", completa(*DEL_TROZO[0])), ("TROZO_UNO", completa(*DEL_TROZO[1]))]
    )


def fila_de_insight(extraido, chunk):
    return {
        "video_id": V1,
        "chunk": chunk,
        "nombre_transcrito": extraido["jugador"],
        "accion": extraido["accion"],
        "confianza": extraido["confianza"],
        "razon_corta": extraido["razon_corta"],
        **extraido["criterios"],
        "quote_original": extraido["quote_original"],
        "jugador_id": None,
    }


def por_trozo_y_nombre(filas):
    return sorted(filas, key=lambda fila: (fila["chunk"], fila["nombre_transcrito"]))


def insights_en_la_base(bd):
    return consultar(bd, "SELECT count(*) AS n FROM insight")[0]["n"]


def nombres_en_la_base(bd):
    return sorted(f["nombre_transcrito"] for f in consultar(bd, "SELECT * FROM insight"))


def trozos_en_la_base(bd):
    return consultar(bd, "SELECT video_id, chunk, estado, motivo FROM trozo ORDER BY chunk")


def test_cada_insight_extraido_queda_en_la_base_con_su_video_trozo_y_campos_y_sin_jugador(bd):
    extraer_v1([TROZO_0, TROZO_1], openai_de_los_dos_trozos())

    guardados = consultar(
        bd,
        "SELECT video_id, chunk, nombre_transcrito, accion, confianza, razon_corta,"
        " forma_actual, dinamica_equipo, calendario_rival, prediccion_puntos, quote_original,"
        " jugador_id FROM insight",
    )
    esperados = [fila_de_insight(i, chunk) for chunk in (0, 1) for i in DEL_TROZO[chunk]]
    assert por_trozo_y_nombre(guardados) == por_trozo_y_nombre(esperados)


def test_los_trozos_extraidos_quedan_en_la_base_como_procesados(bd):
    extraer_v1([TROZO_0, TROZO_1], openai_de_los_dos_trozos())

    assert [(f["video_id"], f["chunk"], f["estado"]) for f in trozos_en_la_base(bd)] == [
        (V1, 0, "procesado"),
        (V1, 1, "procesado"),
    ]


def test_la_extraccion_guardada_en_la_base_devuelve_insights_procesados_y_fallidos_como_antes():
    resultado = extraer_v1([TROZO_0, TROZO_1], openai_de_los_dos_trozos())

    assert resultado == {
        "insights": EXTRAIDOS_DE_V1,
        "procesados": [{"video_id": V1, "chunk": 0}, {"video_id": V1, "chunk": 1}],
        "fallidos": [],
    }


def test_repetir_la_extraccion_de_los_mismos_textos_no_hace_ninguna_peticion_a_openai():
    extraer_v1([TROZO_0, TROZO_1], openai_de_los_dos_trozos())
    sin_peticiones = OpenAIFalso([])

    extraer_v1([TROZO_0, TROZO_1], sin_peticiones)

    assert sin_peticiones.peticiones == []


def test_repetir_la_extraccion_devuelve_los_mismos_insights_leidos_de_la_base():
    extraer_v1([TROZO_0, TROZO_1], openai_de_los_dos_trozos())

    resultado = extraer_v1([TROZO_0, TROZO_1], OpenAIFalso([]))

    assert resultado["insights"] == EXTRAIDOS_DE_V1


def test_repetir_la_extraccion_no_duplica_los_insights_de_la_base(bd):
    extraer_v1([TROZO_0, TROZO_1], openai_de_los_dos_trozos())

    extraer_v1([TROZO_0, TROZO_1], OpenAIFalso([]))

    assert insights_en_la_base(bd) == 4


def test_un_trozo_en_el_que_openai_falla_en_todos_los_intentos_queda_fallido_por_error_api(bd):
    extraer_v1([TROZO_0], OpenAIFalso([("TROZO_CERO", error_api())]))

    assert trozos_en_la_base(bd) == [
        {"video_id": V1, "chunk": 0, "estado": "fallido", "motivo": "error_api"}
    ]


def test_de_un_trozo_fallido_no_se_guarda_en_la_base_lo_que_llego_a_extraerse(bd):
    largo = texto("TROZO_CERO", chunk=0, video_id=V1, jornada=J8, contenido=TEXTO_LARGO)
    openai_falso = OpenAIFalso(
        [
            (TEXTO_ENTERO, cortada()),
            (PRIMERA_MITAD, completa(INSIGHT_RAFINA)),
            (SEGUNDA_MITAD, error_api()),
        ]
    )

    extraer_v1([largo], openai_falso)

    assert insights_en_la_base(bd) == 0


def test_un_trozo_fallido_que_responde_al_repetir_pasa_a_procesado_y_deja_de_estar_fallido(bd):
    extraer_v1([TROZO_0], OpenAIFalso([("TROZO_CERO", error_api())]))

    extraer_v1([TROZO_0], OpenAIFalso([("TROZO_CERO", completa(INSIGHT_RAFINA))]))

    assert trozos_en_la_base(bd) == [
        {"video_id": V1, "chunk": 0, "estado": "procesado", "motivo": None}
    ]


def test_un_trozo_fallido_que_responde_al_repetir_guarda_sus_insights_en_la_base(bd):
    extraer_v1([TROZO_0], OpenAIFalso([("TROZO_CERO", error_api())]))

    extraer_v1([TROZO_0], OpenAIFalso([("TROZO_CERO", completa(INSIGHT_RAFINA))]))

    assert nombres_en_la_base(bd) == ["Rafiña"]


def extraccion_interrumpida_en_el_trozo_1():
    openai_falso = OpenAIFalso(
        [
            ("TROZO_CERO", completa(*DEL_TROZO[0])),
            ("TROZO_UNO", RuntimeError("error inesperado")),
        ]
    )
    with pytest.raises(RuntimeError):
        extraer_v1([TROZO_0, TROZO_1], openai_falso)


def test_si_la_extraccion_se_interrumpe_tras_el_trozo_0_sus_insights_quedan_en_la_base(bd):
    extraccion_interrumpida_en_el_trozo_1()

    assert nombres_en_la_base(bd) == ["Rafiña", "la mine"]


def test_tras_una_interrupcion_la_siguiente_extraccion_solo_envia_el_trozo_pendiente():
    extraccion_interrumpida_en_el_trozo_1()
    openai_falso = OpenAIFalso([("TROZO_UNO", completa(*DEL_TROZO[1]))])

    extraer_v1([TROZO_0, TROZO_1], openai_falso)

    assert len(openai_falso.peticiones) == 1


def test_repetir_la_extraccion_de_un_texto_sin_trocear_no_hace_ninguna_peticion_a_openai():
    sin_trocear = texto("SIN_TROCEAR", chunk=None, video_id=V1, jornada=J8)
    extraer_v1([sin_trocear], OpenAIFalso([("SIN_TROCEAR", completa(INSIGHT_RAFINA))]))
    sin_peticiones = OpenAIFalso([])

    extraer_v1([sin_trocear], sin_peticiones)

    assert sin_peticiones.peticiones == []


# --- Con el proveedor Anthropic -----------------------------------------------------------------

INSIGHT_RAPHINHA = insight("Raphinha", accion="alinear", confianza=0.9)


def extraer_con_anthropic(textos, anthropic_falso):
    registrar_videos(textos)
    return extraer_insights(
        textos,
        jornada=12,
        temporada=2026,
        bd_url=os.environ["FANTASY_BD_URL"],
        modelo="claude-sonnet-5-5",
        cliente=anthropic_falso.cliente(),
        proveedor="anthropic",
        esperar=lambda segundos: None,
    )


def test_con_anthropic_el_json_de_insights_tras_el_razonamiento_da_los_mismos_insights():
    anthropic_falso = falso.AnthropicFalso(
        falso.por_marcas([("TEXTO_A", falso.en_json({"insights": [INSIGHT_RAPHINHA]}))])
    )

    resultado = extraer_con_anthropic([texto("TEXTO_A", chunk=1)], anthropic_falso)

    assert resultado["insights"] == [{**INSIGHT_RAPHINHA, "fuente": fuente(chunk=1)}]


def test_con_anthropic_una_respuesta_con_max_tokens_se_trata_como_cortada():
    contenido_cortado = json.dumps({"insights": [insight("Fantasma")]})
    anthropic_falso = falso.AnthropicFalso(
        falso.por_marcas(
            [
                (TEXTO_ENTERO, falso.cortada(contenido_cortado)),
                (PRIMERA_MITAD, falso.en_json({"insights": [INSIGHT_RAFINA]})),
                (SEGUNDA_MITAD, falso.en_json({"insights": [INSIGHT_LAMINE]})),
            ]
        )
    )

    resultado = extraer_con_anthropic([texto("TEXTO_A", contenido=TEXTO_LARGO)], anthropic_falso)

    assert jugadores(resultado) == ["Rafiña", "la mine"]


def test_con_anthropic_los_errores_de_la_api_y_de_conexion_se_reintentan():
    respuestas = [
        falso.error_api(),
        falso.sin_conexion(),
        falso.en_json({"insights": [INSIGHT_RAPHINHA]}),
    ]
    anthropic_falso = falso.AnthropicFalso(falso.por_marcas([("TEXTO_A", respuestas)]))

    resultado = extraer_con_anthropic([texto("TEXTO_A")], anthropic_falso)

    assert jugadores(resultado) == ["Raphinha"]


def test_con_anthropic_un_error_de_la_api_que_persiste_deja_el_texto_fallido_por_error_api():
    anthropic_falso = falso.AnthropicFalso(falso.por_marcas([("TEXTO_A", falso.error_api())]))

    resultado = extraer_con_anthropic([texto("TEXTO_A")], anthropic_falso)

    assert resultado["fallidos"] == [{"video_id": VIDEO_ID, "chunk": None, "motivo": "error_api"}]
    assert len(anthropic_falso.peticiones) == 3


@pytest.mark.parametrize(
    "no_valida", [falso.rechazada, falso.no_es_json], ids=["rechazo", "texto_que_no_es_json"]
)
def test_con_anthropic_un_rechazo_o_un_texto_no_json_deja_el_texto_fallido_por_respuesta_no_valida(
    no_valida,
):
    anthropic_falso = falso.AnthropicFalso(falso.por_marcas([("TEXTO_A", no_valida())]))

    resultado = extraer_con_anthropic([texto("TEXTO_A")], anthropic_falso)

    assert resultado["fallidos"] == [
        {"video_id": VIDEO_ID, "chunk": None, "motivo": "respuesta_no_valida"}
    ]


# --- El criterio de qué es una recomendación en las instrucciones ------------------------------
# Se mira lo que recibe el modelo, no su redacción: solo que nombra cada término del criterio.
# El texto del vídeo es neutro, así que ningún término llega desde él.


def _cadenas(valor):
    if isinstance(valor, str):
        return [valor]
    if isinstance(valor, dict):
        return [c for v in valor.values() for c in _cadenas(v)]
    if isinstance(valor, list):
        return [c for v in valor for c in _cadenas(v)]
    return []


def _normalizado(valor):
    """Todo el texto de `valor` en minúsculas, sin tildes y con los espacios colapsados."""
    unido = " ".join(_cadenas(valor))
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFKD", unido) if not unicodedata.combining(c)
    )
    return re.sub(r"\s+", " ", sin_tildes.lower())


def _conjunto_de_un_texto(carpeta):
    fichero = carpeta / "evaluacion" / "extraccion.json"
    fichero.parent.mkdir(parents=True)
    del_conjunto = {**texto("TEXTO_A", chunk=0), "insights_esperados": []}
    fichero.write_text(json.dumps({"textos": [del_conjunto]}, ensure_ascii=False), "utf-8")
    return carpeta


def instrucciones(ruta, proveedor, carpeta):
    """Lo que recibe el modelo de extracción (sin el esquema de salida), normalizado.

    `ruta` es `ingesta` (la extracción que guarda en la base) o `evaluacion` (la extracción del
    conjunto etiquetado).
    """
    if proveedor == "openai":
        doble = OpenAIFalso([("TEXTO_A", completa())])
        cliente = doble
    else:
        sin_insights = falso.en_json({"insights": []})
        doble = falso.AnthropicFalso(falso.por_marcas([("TEXTO_A", sin_insights)]))
        cliente = doble.cliente()

    if ruta == "ingesta":
        textos = [texto("TEXTO_A")]
        registrar_videos(textos)
        extraer_insights(
            textos,
            jornada=12,
            temporada=2026,
            bd_url=os.environ["FANTASY_BD_URL"],
            modelo="modelo-de-prueba",
            cliente=cliente,
            proveedor=proveedor,
            esperar=lambda segundos: None,
        )
    else:
        evaluar_extraccion(
            datos_dir=_conjunto_de_un_texto(carpeta),
            modelo="modelo-de-prueba",
            cliente=cliente,
            proveedor=proveedor,
            esperar=lambda segundos: None,
        )

    if proveedor == "openai":
        recibido = [json.loads(p["enviado"]) for p in doble.peticiones]
    else:
        recibido = [[p.get("system"), p.get("messages")] for p in doble.peticiones]
    assert recibido, "El modelo de extracción no recibió ninguna petición"
    return _normalizado(recibido)


def faltan(terminos, texto_normalizado):
    return [t for t in terminos if not re.search(t, texto_normalizado)]


def test_las_instrucciones_excluyen_los_consejos_de_mercado(tmp_path):
    recibido = instrucciones("ingesta", "openai", tmp_path)

    assert faltan([r"vender", r"fichar", r"blindar", r"clausula"], recibido) == []


def test_las_instrucciones_excluyen_las_alineaciones_probables_con_el_ejemplo_de_prati(tmp_path):
    recibido = instrucciones("ingesta", "openai", tmp_path)

    assert faltan([r"alineaci\w* probables?", r"prati volveria al once"], recibido) == []


def test_las_instrucciones_dicen_que_entrenadores_y_presentadores_no_son_jugadores(tmp_path):
    recibido = instrucciones("ingesta", "openai", tmp_path)

    assert faltan([r"\bequipos\b", r"entrenador", r"presentador"], recibido) == []


def test_las_instrucciones_dan_las_etiquetas_de_canal_que_equivalen_a_alinear_y_evitar(tmp_path):
    recibido = instrucciones("ingesta", "openai", tmp_path)

    assert faltan([r"capitan", r"ariete", r"joker", r"pufo", r"riesgo"], recibido) == []


def test_las_instrucciones_conservan_las_reglas_de_nombre_confianza_nulos_y_lista_vacia(tmp_path):
    recibido = instrucciones("ingesta", "openai", tmp_path)

    reglas = [
        r"transcripcion",
        r"corregi|corrij|corrig",
        r"confianza",
        r"\bnull\b",
        r"lista vacia|\[\]",
    ]
    assert faltan(reglas, recibido) == []


@pytest.mark.parametrize("proveedor", ["openai", "anthropic"])
@pytest.mark.parametrize("ruta", ["ingesta", "evaluacion"])
def test_el_criterio_llega_al_modelo_con_cada_proveedor_en_la_ingesta_y_en_la_evaluacion(
    ruta, proveedor, tmp_path
):
    recibido = instrucciones(ruta, proveedor, tmp_path)

    criterio = [r"vender", r"prati volveria al once", r"presentador", r"pufo", r"joker"]
    assert faltan(criterio, recibido) == []
