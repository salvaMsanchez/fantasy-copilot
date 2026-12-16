import json
import os
import re
from types import SimpleNamespace

import anthropic_falso as falso
import insights_en_base as en_base
import openai
import pytest
from sqlalchemy import text

from fantasy_copilot.configuracion import cargar_configuracion
from fantasy_copilot.normalizacion import leer_normalizados, normalizar_insights

RAPHINHA = {
    "id": "411295",
    "nombre": "Raphinha",
    "posicion": "Extremo derecho",
    "equipo": "FC Barcelona",
}
LAMINE = {
    "id": "937958",
    "nombre": "Lamine Yamal",
    "posicion": "Extremo derecho",
    "equipo": "FC Barcelona",
}
GONZALO_MADRID = {
    "id": "111",
    "nombre": "Gonzalo García",
    "posicion": "Delantero centro",
    "equipo": "Real Madrid",
}
GONZALO_ESPANYOL = {
    "id": "222",
    "nombre": "Gonzalo García",
    "posicion": "Lateral izquierdo",
    "equipo": "RCD Espanyol",
}
VINICIUS_JR = {
    "id": "68290",
    "nombre": "Vinícius Júnior",
    "posicion": "Extremo izquierdo",
    "equipo": "Real Madrid",
}
OFICIALES = [RAPHINHA, LAMINE, GONZALO_MADRID, GONZALO_ESPANYOL, VINICIUS_JR]

RAPHINHA_RESUELTO = {
    "jugador": "Raphinha",
    "jugador_id": "411295",
    "equipo": "FC Barcelona",
    "posicion": "Extremo derecho",
    "nombre_transcrito": "Rafiña",
}

_ESCAPE_UNICODE = re.compile(r"\\+u([0-9a-fA-F]{4})")


@pytest.fixture(autouse=True)
def bd(base_migrada):
    """La normalización guarda en la base de tests, migrada y vacía al empezar cada test."""
    return base_migrada


def url_bd():
    return os.environ["FANTASY_BD_URL"]


def video_de(jornada):
    return "AT_UTIeNmtI" if jornada == 12 else f"VIDEO_J{jornada:02d}"


def insight(jugador, quote="Es fijo esta jornada", jornada=12, **cambios):
    """Un insight con el formato de `extraer_insights`, de un vídeo de la `jornada`."""
    video_id = video_de(jornada)
    return {
        "jugador": jugador,
        "accion": "alinear",
        "confianza": 0.9,
        "razon_corta": "En racha y con rival asequible",
        "criterios": {
            "forma_actual": "Tres goles en dos partidos",
            "dinamica_equipo": None,
            "calendario_rival": None,
            "prediccion_puntos": None,
        },
        "quote_original": quote,
        "fuente": {
            "canal": "carrasco",
            "video_id": video_id,
            "titulo": f"Jornada {jornada}",
            "fecha": "2026-11-05",
            "jornada": jornada,
            "temporada": 2026,
            "url": f"https://youtube.com/watch?v={video_id}",
            "chunk": None,
        },
        **cambios,
    }


def elige(jugador_id):
    mensaje = SimpleNamespace(
        role="assistant",
        content=json.dumps({"jugador_id": jugador_id}),
        refusal=None,
        tool_calls=None,
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason="stop")])


class OpenAIFalso:
    """Hace de cliente de OpenAI: responde a `chat.completions.create`.

    `reglas` es una lista de pares (marca, respuesta). Se aplica la primera regla cuya marca
    aparece en los mensajes de la petición. Si la respuesta es una excepción, se lanza.
    """

    def __init__(self, reglas):
        self.reglas = reglas
        self.peticiones = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._crear))

    def _crear(self, **peticion):
        enviado = json.dumps(peticion.get("messages"), ensure_ascii=False, default=str)
        enviado = _ESCAPE_UNICODE.sub(lambda escape: chr(int(escape.group(1), 16)), enviado)
        self.peticiones.append({"modelo": peticion.get("model"), "enviado": enviado})
        respuesta = next((r for marca, r in self.reglas if marca in enviado), None)
        if respuesta is None:
            raise AssertionError("Petición inesperada: ninguna regla coincide con su texto")
        if isinstance(respuesta, BaseException):
            raise respuesta
        return respuesta


def normalizar(
    insights,
    cliente,
    jornada=12,
    modelo="modelo-de-prueba",
    oficiales=OFICIALES,
    proveedor="openai",
):
    """Normaliza como en la ingesta, con la lista oficial y los insights extraídos en la base."""
    en_base.guardar_jugadores(url_bd(), 2026, oficiales)
    en_base.guardar_insights(url_bd(), insights)
    return normalizar_insights(
        insights,
        oficiales,
        jornada=jornada,
        temporada=2026,
        bd_url=url_bd(),
        modelo=modelo,
        cliente=cliente,
        proveedor=proveedor,
    )


def insights_en_base(nombre=None):
    """(nombre transcrito, jugador) de cada insight de la base, en el orden en que se guardaron."""
    filas = en_base.consultar(
        url_bd(), "SELECT nombre_transcrito, jugador_id FROM insight ORDER BY id"
    )
    return [
        (f["nombre_transcrito"], f["jugador_id"])
        for f in filas
        if nombre is None or f["nombre_transcrito"] == nombre
    ]


def resueltos_en_base():
    return [(nombre, jugador) for nombre, jugador in insights_en_base() if jugador is not None]


def eliminados_en_base():
    return en_base.consultar(
        url_bd(),
        "SELECT temporada, jornada, nombre, quote, motivo FROM nombre_eliminado ORDER BY nombre",
    )


def estado_de_la_base():
    return insights_en_base(), eliminados_en_base()


# --- Las decisiones de la jornada 8 quedan en la base -------------------------------------------

VINI_Y_PEPITO = [
    ("Vini", elige("68290")),
    ("Pepito", elige(None)),
]


def vini_y_pepito():
    return [
        insight("Vini", "Vini está imparable", jornada=8),
        insight("Pepito", "Pepito puede ser la sorpresa", jornada=8),
        insight("Vini", "Vini vuelve a ser titular", jornada=8),
    ]


def test_al_resolver_un_nombre_todos_sus_insights_quedan_en_la_base_con_su_jugador():
    normalizar(vini_y_pepito(), OpenAIFalso(VINI_Y_PEPITO), jornada=8)

    assert insights_en_base("Vini") == [("Vini", "68290"), ("Vini", "68290")]


def test_los_insights_de_un_nombre_sin_coincidencia_siguen_en_la_base_sin_jugador():
    normalizar(vini_y_pepito(), OpenAIFalso(VINI_Y_PEPITO), jornada=8)

    assert insights_en_base("Pepito") == [("Pepito", None)]


def test_un_nombre_sin_coincidencia_queda_en_nombre_eliminado_con_su_cita_su_jornada_y_motivo():
    normalizar(vini_y_pepito(), OpenAIFalso(VINI_Y_PEPITO), jornada=8)

    assert eliminados_en_base() == [
        {
            "temporada": 2026,
            "jornada": 8,
            "nombre": "Pepito",
            "quote": "Pepito puede ser la sorpresa",
            "motivo": "sin_coincidencia",
        }
    ]


def test_un_nombre_resuelto_en_la_jornada_7_se_vuelve_a_consultar_en_la_jornada_8():
    normalizar([insight("Vini", "Vini en la jornada 7", jornada=7)], OpenAIFalso(VINI_Y_PEPITO), 7)
    openai_falso = OpenAIFalso(VINI_Y_PEPITO)

    normalizar([insight("Vini", "Vini en la jornada 8", jornada=8)], openai_falso, jornada=8)

    assert ["Vini en la jornada 8" in p["enviado"] for p in openai_falso.peticiones] == [True]


# --- Resolución de cada nombre -------------------------------------------------------------------


def test_un_nombre_resuelto_deja_el_insight_con_los_datos_del_jugador_oficial():
    oido = insight("Rafiña", "Rafiña es fijo esta jornada")
    openai_falso = OpenAIFalso([("Rafiña", elige("411295"))])

    resultado = normalizar([oido], openai_falso)

    assert resultado["insights"] == [{**oido, **RAPHINHA_RESUELTO}]


def test_un_nombre_sin_jugador_no_aparece_en_los_insights():
    openai_falso = OpenAIFalso([("75 kg para Moreno", elige(None)), ("Rafiña", elige("411295"))])

    resultado = normalizar([insight("75 kg para Moreno"), insight("Rafiña")], openai_falso)

    assert [i["nombre_transcrito"] for i in resultado["insights"]] == ["Rafiña"]


def test_un_nombre_sin_jugador_queda_eliminado_con_su_cita_y_sin_coincidencia():
    openai_falso = OpenAIFalso([("75 kg para Moreno", elige(None))])

    resultado = normalizar([insight("75 kg para Moreno", "Pesa 75 kg para Moreno")], openai_falso)

    assert resultado["eliminados"] == [
        {
            "nombre": "75 kg para Moreno",
            "quote": "Pesa 75 kg para Moreno",
            "motivo": "sin_coincidencia",
        }
    ]


def test_un_identificador_que_no_esta_en_la_lista_oficial_elimina_el_nombre():
    openai_falso = OpenAIFalso([("Rafiña", elige("999999"))])

    resultado = normalizar([insight("Rafiña", "Rafiña es fijo")], openai_falso)

    assert resultado == {
        "insights": [],
        "eliminados": [
            {"nombre": "Rafiña", "quote": "Rafiña es fijo", "motivo": "sin_coincidencia"}
        ],
    }


def test_la_decision_de_un_nombre_se_aplica_a_todos_sus_insights():
    openai_falso = OpenAIFalso([("Rafiña", elige("411295"))])
    oidos = [insight("Rafiña", f"Cita {n}") for n in (1, 2, 3)]

    resultado = normalizar(oidos, openai_falso)

    assert [(i["jugador_id"], i["quote_original"]) for i in resultado["insights"]] == [
        ("411295", "Cita 1"),
        ("411295", "Cita 2"),
        ("411295", "Cita 3"),
    ]


def test_un_nombre_repetido_en_tres_insights_se_consulta_una_sola_vez():
    openai_falso = OpenAIFalso([("Rafiña", elige("411295"))])
    oidos = [insight("Rafiña", f"Cita {n}") for n in (1, 2, 3)]

    normalizar(oidos, openai_falso)

    assert len(openai_falso.peticiones) == 1


def test_la_cita_de_un_nombre_eliminado_es_la_del_primer_insight_en_que_aparece():
    openai_falso = OpenAIFalso([("75 kg para Moreno", elige(None))])
    oidos = [
        insight("75 kg para Moreno", "Primera cita"),
        insight("75 kg para Moreno", "Segunda cita"),
    ]

    resultado = normalizar(oidos, openai_falso)

    assert resultado["eliminados"] == [
        {"nombre": "75 kg para Moreno", "quote": "Primera cita", "motivo": "sin_coincidencia"}
    ]


def test_entre_dos_jugadores_con_el_mismo_nombre_se_asigna_el_del_identificador_elegido():
    openai_falso = OpenAIFalso([("Gonzalo García", elige("222"))])

    resultado = normalizar([insight("Gonzalo García")], openai_falso)

    assert [(i["jugador_id"], i["equipo"], i["posicion"]) for i in resultado["insights"]] == [
        ("222", "RCD Espanyol", "Lateral izquierdo")
    ]


def test_el_modelo_recibe_los_identificadores_de_los_dos_jugadores_con_el_mismo_nombre():
    openai_falso = OpenAIFalso([("Gonzalo García", elige("222"))])

    normalizar([insight("Gonzalo García")], openai_falso)

    enviado = openai_falso.peticiones[0]["enviado"]
    assert "111" in enviado and "222" in enviado


def test_el_modelo_recibe_el_equipo_de_cada_candidato():
    openai_falso = OpenAIFalso([("Gonzalo García", elige("222"))])

    normalizar([insight("Gonzalo García")], openai_falso)

    enviado = openai_falso.peticiones[0]["enviado"]
    assert "Real Madrid" in enviado and "RCD Espanyol" in enviado


def test_un_error_de_la_api_elimina_ese_nombre_con_error_api():
    openai_falso = OpenAIFalso([("la mine", openai.OpenAIError("fallo de conexión"))])

    resultado = normalizar([insight("la mine", "la mine es duda")], openai_falso)

    assert resultado["eliminados"] == [
        {"nombre": "la mine", "quote": "la mine es duda", "motivo": "error_api"}
    ]


def test_tras_un_error_de_la_api_los_demas_nombres_se_siguen_resolviendo():
    openai_falso = OpenAIFalso(
        [("la mine", openai.OpenAIError("fallo de conexión")), ("Rafiña", elige("411295"))]
    )

    resultado = normalizar([insight("la mine"), insight("Rafiña")], openai_falso)

    assert [i["jugador_id"] for i in resultado["insights"]] == ["411295"]


def test_las_peticiones_usan_el_modelo_de_normalizacion_de_la_configuracion(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_MODELO_NORMALIZACION", "modelo-y")
    openai_falso = OpenAIFalso([("Rafiña", elige("411295"))])

    normalizar(
        [insight("Rafiña")],
        openai_falso,
        modelo=cargar_configuracion().modelo_normalizacion,
    )

    assert [peticion["modelo"] for peticion in openai_falso.peticiones] == ["modelo-y"]


def oficial(identificador, nombre, posicion, *equipos):
    """Un jugador con el formato de la lista oficial: `equipo` es el primero de `equipos`."""
    return {
        "id": identificador,
        "nombre": nombre,
        "posicion": posicion,
        "equipo": equipos[0],
        "equipos": list(equipos),
    }


PEPELU = oficial("500101", "Pepelu", "Pivote", "Valencia CF")
GERARD_MORENO = oficial("500202", "Gerard Moreno", "Delantero centro", "Villarreal CF")
MAYORAL = oficial("500303", "Borja Mayoral", "Delantero centro", "Getafe CF", "Real Betis Balompié")
DJENE = oficial("500404", "Djené", "Defensa central", "Getafe CF")
ISCO = oficial("500505", "Isco", "Mediapunta", "Real Betis Balompié")
CON_EQUIPOS = [
    oficial("411295", "Raphinha", "Extremo derecho", "FC Barcelona"),
    PEPELU,
    GERARD_MORENO,
    MAYORAL,
    DJENE,
    ISCO,
]

MAXIMO_DE_PETICIONES = 10


def pide(*llamadas):
    """Respuesta del modelo que pide herramientas: cada llamada es (id, herramienta, argumentos).

    Si `argumentos` es un texto se envía tal cual, para poder mandar JSON mal formado.
    """
    tool_calls = [
        SimpleNamespace(
            id=identificador,
            type="function",
            function=SimpleNamespace(
                name=herramienta,
                arguments=argumentos
                if isinstance(argumentos, str)
                else json.dumps(argumentos, ensure_ascii=False),
            ),
        )
        for identificador, herramienta, argumentos in llamadas
    ]
    mensaje = SimpleNamespace(role="assistant", content=None, refusal=None, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=mensaje, finish_reason="tool_calls")])


def ofrece_herramientas(peticion):
    return bool(peticion.get("tools")) and peticion.get("tool_choice") != "none"


class OpenAIConGuion:
    """Hace de cliente de OpenAI y guarda cada petición tal como se envió.

    `responder` recibe la petición y devuelve la respuesta. Corta con un error si la
    conversación no termina.
    """

    def __init__(self, responder):
        self.responder = responder
        self.peticiones = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._crear))

    def _crear(self, **peticion):
        if len(self.peticiones) >= MAXIMO_DE_PETICIONES:
            raise AssertionError("La resolución del nombre no termina")
        self.peticiones.append({**peticion, "messages": list(peticion["messages"])})
        return self.responder(peticion)

    def resultados(self):
        """Lo que el modelo ha recibido de cada herramienta, por identificador de llamada."""
        recibido = {}
        for peticion in self.peticiones:
            for mensaje in peticion["messages"]:
                if isinstance(mensaje, dict) and mensaje.get("role") == "tool":
                    recibido[mensaje["tool_call_id"]] = mensaje["content"]
        return recibido


def en_orden(*respuestas):
    """Devuelve las respuestas una a una y repite la última."""
    pendientes = list(respuestas)

    def responder(peticion):
        return pendientes.pop(0) if len(pendientes) > 1 else pendientes[0]

    return responder


def pide_equipo_mientras_se_ofrezcan_herramientas(final):
    turnos = iter(range(MAXIMO_DE_PETICIONES + 1))

    def responder(peticion):
        if not ofrece_herramientas(peticion):
            return final
        return pide((f"llamada_{next(turnos)}", "buscar_por_equipo", {"equipo": "Getafe"}))

    return responder


def resultado_de(herramienta, argumentos, oficiales=CON_EQUIPOS):
    """Lo que recibe el modelo al pedir una sola herramienta mientras resuelve un nombre."""
    openai_falso = OpenAIConGuion(
        en_orden(pide(("llamada_1", herramienta, argumentos)), elige(None))
    )
    normalizar([insight("Rafiña")], openai_falso, oficiales=oficiales)
    return openai_falso.resultados()["llamada_1"]


def mencionados(texto, campo, oficiales=CON_EQUIPOS):
    return {jugador[campo] for jugador in oficiales if jugador[campo] in texto}


def test_si_el_modelo_no_pide_herramientas_el_nombre_se_resuelve_con_una_sola_peticion():
    openai_falso = OpenAIConGuion(en_orden(elige("411295")))

    resultado = normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    assert [i["jugador_id"] for i in resultado["insights"]] == ["411295"]
    assert len(openai_falso.peticiones) == 1


def test_al_modelo_se_le_ofrecen_las_dos_herramientas_con_sus_argumentos():
    openai_falso = OpenAIConGuion(en_orden(elige("411295")))

    normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    ofrecidas = {
        herramienta["function"]["name"]: sorted(herramienta["function"]["parameters"]["properties"])
        for herramienta in openai_falso.peticiones[0].get("tools") or []
    }
    assert ofrecidas == {"buscar_en_lista_oficial": ["nombre"], "buscar_por_equipo": ["equipo"]}


def test_buscar_en_lista_oficial_devuelve_el_jugador_con_identificador_nombre_y_equipo():
    recibido = resultado_de("buscar_en_lista_oficial", {"nombre": "Pepelu"})

    assert mencionados(recibido, "id") == {"500101"}
    assert "Pepelu" in recibido and "Valencia CF" in recibido


def test_buscar_en_lista_oficial_no_devuelve_ningun_jugador_si_el_nombre_no_se_parece():
    recibido = resultado_de("buscar_en_lista_oficial", {"nombre": "75 kg para Moreno"})

    assert mencionados(recibido, "id") == set()
    assert mencionados(recibido, "nombre") == set()


def test_buscar_por_equipo_devuelve_identificador_y_nombre_de_los_jugadores_del_equipo():
    recibido = resultado_de("buscar_por_equipo", {"equipo": "Getafe"})

    assert mencionados(recibido, "id") == {"500303", "500404"}
    assert mencionados(recibido, "nombre") == {"Borja Mayoral", "Djené"}


def test_buscar_por_equipo_incluye_al_jugador_que_figura_en_ese_equipo_sin_ser_el_primero():
    recibido = resultado_de("buscar_por_equipo", {"equipo": "Betis"})

    assert mencionados(recibido, "id") == {"500303", "500505"}


def test_buscar_por_equipo_no_devuelve_ningun_jugador_si_el_equipo_no_se_parece():
    recibido = resultado_de("buscar_por_equipo", {"equipo": "Xyzzy"})

    assert mencionados(recibido, "id") == set()
    assert mencionados(recibido, "nombre") == set()


def test_tras_tres_llamadas_la_siguiente_peticion_ya_no_ofrece_herramientas():
    openai_falso = OpenAIConGuion(pide_equipo_mientras_se_ofrezcan_herramientas(elige("411295")))

    normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    assert [ofrece_herramientas(p) for p in openai_falso.peticiones] == [True, True, True, False]


def test_agotadas_las_llamadas_el_nombre_se_resuelve_con_la_respuesta_final():
    openai_falso = OpenAIConGuion(pide_equipo_mientras_se_ofrezcan_herramientas(elige("411295")))

    resultado = normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    assert [i["jugador_id"] for i in resultado["insights"]] == ["411295"]
    assert len(openai_falso.resultados()) == 3


def dos_turnos_de_dos_llamadas():
    return en_orden(
        pide(
            ("llamada_1", "buscar_en_lista_oficial", {"nombre": "Raphinha"}),
            ("llamada_2", "buscar_en_lista_oficial", {"nombre": "Gerard Moreno"}),
        ),
        pide(
            ("llamada_3", "buscar_en_lista_oficial", {"nombre": "Pepelu"}),
            ("llamada_4", "buscar_por_equipo", {"equipo": "Getafe"}),
        ),
        elige("411295"),
    )


def test_con_dos_llamadas_por_turno_la_tercera_se_ejecuta():
    openai_falso = OpenAIConGuion(dos_turnos_de_dos_llamadas())

    normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    assert mencionados(openai_falso.resultados()["llamada_3"], "id") == {"500101"}


def test_con_dos_llamadas_por_turno_la_cuarta_no_se_ejecuta():
    openai_falso = OpenAIConGuion(dos_turnos_de_dos_llamadas())

    normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    recibido = openai_falso.resultados()
    assert {"llamada_1", "llamada_2", "llamada_3"} <= set(recibido)
    assert mencionados(" ".join(recibido.values()), "id") == {"411295", "500202", "500101"}


GRIEZMANN = oficial("600101", "Antoine Griezmann", "Delantero centro", "Atlético de Madrid")
KOKE = oficial("600202", "Koke", "Mediocentro", "Atlético de Madrid")
VINICIUS = oficial("600303", "Vinicius Junior", "Extremo izquierdo", "Real Madrid CF")
VALVERDE = oficial("600404", "Federico Valverde", "Mediocentro", "Real Madrid CF")
CON_MADRILENOS = [*CON_EQUIPOS, GRIEZMANN, KOKE, VINICIUS, VALVERDE]

ARGUMENTOS_MAL_FORMADOS = pytest.mark.parametrize(
    "argumentos",
    ['{"equipo":', {"nombre": "Getafe"}],
    ids=["json_no_valido", "falta_el_argumento_equipo"],
)


def pide_mal_formado_mientras_se_ofrezcan_herramientas(final):
    turnos = iter(range(MAXIMO_DE_PETICIONES + 1))

    def responder(peticion):
        if not ofrece_herramientas(peticion):
            return final
        return pide((f"llamada_{next(turnos)}", "buscar_por_equipo", '{"equipo":'))

    return responder


@pytest.mark.parametrize("nombre", ["pepelu", "PEPELU"])
def test_buscar_en_lista_oficial_encuentra_al_jugador_sin_distinguir_mayusculas(nombre):
    recibido = resultado_de("buscar_en_lista_oficial", {"nombre": nombre})

    assert mencionados(recibido, "id") == {"500101"}
    assert "Pepelu" in recibido and "Valencia CF" in recibido


@pytest.mark.parametrize("equipo", ["GETAFE", "getafe"])
def test_buscar_por_equipo_encuentra_el_equipo_sin_distinguir_mayusculas(equipo):
    recibido = resultado_de("buscar_por_equipo", {"equipo": equipo})

    assert mencionados(recibido, "id") == {"500303", "500404"}
    assert mencionados(recibido, "nombre") == {"Borja Mayoral", "Djené"}


def test_buscar_por_equipo_devuelve_solo_el_equipo_mas_parecido_si_no_hay_empate():
    recibido = resultado_de("buscar_por_equipo", {"equipo": "Real Madrid"}, CON_MADRILENOS)

    assert mencionados(recibido, "id", CON_MADRILENOS) == {"600303", "600404"}


def test_buscar_por_equipo_devuelve_los_jugadores_de_todos_los_equipos_empatados():
    recibido = resultado_de("buscar_por_equipo", {"equipo": "Madrid"}, CON_MADRILENOS)

    assert mencionados(recibido, "id", CON_MADRILENOS) == {"600101", "600202", "600303", "600404"}


def test_buscar_por_equipo_dice_el_equipo_de_los_jugadores_cuando_hay_empate():
    recibido = resultado_de("buscar_por_equipo", {"equipo": "Madrid"}, CON_MADRILENOS)

    assert mencionados(recibido, "equipo", CON_MADRILENOS) == {
        "Atlético de Madrid",
        "Real Madrid CF",
    }


@ARGUMENTOS_MAL_FORMADOS
def test_tras_una_llamada_con_argumentos_mal_formados_el_nombre_se_resuelve_con_la_respuesta_final(
    argumentos,
):
    openai_falso = OpenAIConGuion(
        en_orden(pide(("llamada_1", "buscar_por_equipo", argumentos)), elige("411295"))
    )

    resultado = normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    assert [i["jugador_id"] for i in resultado["insights"]] == ["411295"]
    assert resultado["eliminados"] == []


@ARGUMENTOS_MAL_FORMADOS
def test_una_llamada_con_argumentos_mal_formados_recibe_un_resultado_sin_jugadores(argumentos):
    openai_falso = OpenAIConGuion(
        en_orden(pide(("llamada_1", "buscar_por_equipo", argumentos)), elige("411295"))
    )

    normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    recibido = openai_falso.resultados()
    assert set(recibido) == {"llamada_1"}
    assert recibido["llamada_1"].strip()
    assert mencionados(recibido["llamada_1"], "id") == set()
    assert mencionados(recibido["llamada_1"], "nombre") == set()


def test_tres_llamadas_con_argumentos_mal_formados_agotan_el_tope_de_herramientas():
    openai_falso = OpenAIConGuion(
        pide_mal_formado_mientras_se_ofrezcan_herramientas(elige("411295"))
    )

    normalizar([insight("Rafiña")], openai_falso, oficiales=CON_EQUIPOS)

    assert [ofrece_herramientas(p) for p in openai_falso.peticiones] == [True, True, True, False]


# --- Reanudación desde la base -------------------------------------------------------------------

DECISIONES_PRIMERA = [("75 kg para Moreno", elige(None)), ("Rafiña", elige("411295"))]
# Si se volviera a consultar, estas respuestas cambiarían el resultado de la primera ejecución.
OTRAS_DECISIONES = [("75 kg para Moreno", elige("411295")), ("Rafiña", elige("937958"))]


def rafina(quote="Rafiña es fijo esta jornada"):
    return insight("Rafiña", quote)


def kilos():
    return insight("75 kg para Moreno", "Pesa 75 kg para Moreno")


def de_otro_video(oido):
    fuente = {
        **oido["fuente"],
        "video_id": "OTRO_VIDEO1",
        "url": "https://youtube.com/watch?v=OTRO_VIDEO1",
    }
    return {**oido, "fuente": fuente}


def primera_ejecucion(insights, reglas=DECISIONES_PRIMERA):
    return normalizar(insights, OpenAIFalso(reglas))


def test_una_segunda_ejecucion_con_los_mismos_insights_no_hace_ninguna_peticion():
    primera_ejecucion([kilos(), rafina()])
    openai_falso = OpenAIFalso(OTRAS_DECISIONES)

    normalizar([kilos(), rafina()], openai_falso)

    assert openai_falso.peticiones == []


def test_una_segunda_ejecucion_con_los_mismos_insights_devuelve_el_mismo_resultado():
    primero = primera_ejecucion([kilos(), rafina()])

    segundo = normalizar([kilos(), rafina()], OpenAIFalso(OTRAS_DECISIONES))

    assert segundo == primero


def test_una_segunda_ejecucion_con_los_mismos_insights_deja_la_base_igual():
    primera_ejecucion([kilos(), rafina()])
    antes = estado_de_la_base()

    normalizar([kilos(), rafina()], OpenAIFalso(OTRAS_DECISIONES))

    assert estado_de_la_base() == antes


def test_un_insight_nuevo_con_un_nombre_ya_resuelto_queda_resuelto_al_mismo_jugador():
    primera_ejecucion([rafina()])

    resultado = normalizar([rafina(), de_otro_video(rafina())], OpenAIFalso(OTRAS_DECISIONES))

    assert [(i["fuente"]["video_id"], i["jugador_id"]) for i in resultado["insights"]] == [
        ("AT_UTIeNmtI", "411295"),
        ("OTRO_VIDEO1", "411295"),
    ]


def test_en_una_segunda_ejecucion_solo_se_consulta_el_nombre_nuevo():
    primera_ejecucion([kilos(), rafina()])
    openai_falso = OpenAIFalso([("la mine", elige("937958"))])

    normalizar([kilos(), rafina(), insight("la mine", "la mine es duda")], openai_falso)

    assert ["la mine" in p["enviado"] for p in openai_falso.peticiones] == [True]


def primera_con_error_api():
    primera_ejecucion([rafina()], [("Rafiña", openai.OpenAIError("fallo de conexión"))])


def test_un_nombre_eliminado_por_error_api_y_resuelto_despues_deja_sus_insights_con_su_jugador():
    primera_con_error_api()

    normalizar([rafina()], OpenAIFalso([("Rafiña", elige("411295"))]))

    assert resueltos_en_base() == [("Rafiña", "411295")]


def test_un_nombre_eliminado_por_error_api_y_resuelto_despues_deja_de_estar_eliminado():
    primera_con_error_api()

    normalizar([rafina()], OpenAIFalso([("Rafiña", elige("411295"))]))

    assert eliminados_en_base() == []


def test_si_el_identificador_guardado_ya_no_esta_en_la_lista_oficial_se_vuelve_a_consultar():
    primera_ejecucion([rafina()])
    nueva_lista = [{**RAPHINHA, "id": "999001"}, LAMINE, GONZALO_MADRID, GONZALO_ESPANYOL]

    resultado = normalizar(
        [rafina()], OpenAIFalso([("Rafiña", elige("999001"))]), oficiales=nueva_lista
    )

    assert [i["jugador_id"] for i in resultado["insights"]] == ["999001"]


# --- Interrupción --------------------------------------------------------------------------------

TCHOUAMENI = {
    "id": "413112",
    "nombre": "Aurélien Tchouaméni",
    "posicion": "Pivote",
    "equipo": "Real Madrid",
}
PEDRI = {"id": "683840", "nombre": "Pedri", "posicion": "Mediocentro", "equipo": "FC Barcelona"}
CON_PEDRI = [*OFICIALES, TCHOUAMENI, PEDRI]

# Las citas identifican cada consulta: los nombres pueden aparecer también en las
# instrucciones o entre los candidatos.
CITAS = {"Rafiña": "Primera cita", "Chamenamení": "Segunda cita", "Pedri": "Tercera cita"}


def tres_nombres():
    return [insight(nombre, cita) for nombre, cita in CITAS.items()]


def respuestas(chamenameni="413112", interrumpe_en=None, error_api_en=None):
    decisiones = {"Rafiña": "411295", "Chamenamení": chamenameni, "Pedri": "683840"}
    reglas = []
    for nombre, cita in CITAS.items():
        respuesta = elige(decisiones[nombre])
        if nombre == error_api_en:
            respuesta = openai.OpenAIError("fallo de conexión")
        if nombre == interrumpe_en:
            respuesta = KeyboardInterrupt()
        reglas.append((cita, respuesta))
    return reglas


def resolver_tres(openai_falso):
    return normalizar(tres_nombres(), openai_falso, oficiales=CON_PEDRI)


def interrumpida(interrumpe_en="Pedri", **cambios):
    try:
        resolver_tres(OpenAIFalso(respuestas(interrumpe_en=interrumpe_en, **cambios)))
    except KeyboardInterrupt:
        pass


def consultados(openai_falso):
    return [
        next((nombre for nombre, cita in CITAS.items() if cita in p["enviado"]), None)
        for p in openai_falso.peticiones
    ]


def olvidar_decisiones(bd):
    """Deja la base como antes de normalizar: los insights extraídos, sin jugador ni eliminados."""
    with bd.begin() as conexion:
        conexion.execute(text("UPDATE insight SET jugador_id = NULL"))
        conexion.execute(text("DELETE FROM nombre_eliminado"))


def test_si_se_interrumpe_en_el_tercer_nombre_quedan_en_la_base_los_insights_de_los_dos_primeros():
    interrumpida()

    assert resueltos_en_base() == [("Rafiña", "411295"), ("Chamenamení", "413112")]


def test_si_se_interrumpe_en_el_tercer_nombre_queda_en_la_base_el_eliminado_antes():
    interrumpida(chamenameni=None)

    assert eliminados_en_base() == [
        {
            "temporada": 2026,
            "jornada": 12,
            "nombre": "Chamenamení",
            "quote": "Segunda cita",
            "motivo": "sin_coincidencia",
        }
    ]


def test_tras_una_interrupcion_la_siguiente_ejecucion_solo_consulta_el_nombre_que_faltaba():
    interrumpida()
    openai_falso = OpenAIFalso(respuestas())

    resolver_tres(openai_falso)

    assert consultados(openai_falso) == ["Pedri"]


def test_reanudar_tras_una_interrupcion_da_lo_mismo_que_una_ejecucion_sin_interrumpir(bd):
    interrumpida(chamenameni=None)
    reanudado = resolver_tres(OpenAIFalso(respuestas(chamenameni=None)))
    tras_reanudar = estado_de_la_base()
    olvidar_decisiones(bd)

    seguido = resolver_tres(OpenAIFalso(respuestas(chamenameni=None)))

    assert (reanudado, tras_reanudar) == (seguido, estado_de_la_base())


def test_si_se_interrumpe_en_el_primer_nombre_la_siguiente_ejecucion_consulta_los_tres():
    interrumpida(interrumpe_en="Rafiña")
    openai_falso = OpenAIFalso(respuestas())

    resolver_tres(openai_falso)

    assert consultados(openai_falso) == ["Rafiña", "Chamenamení", "Pedri"]


def test_un_nombre_con_error_api_antes_de_la_interrupcion_se_vuelve_a_consultar():
    interrumpida(error_api_en="Rafiña")
    openai_falso = OpenAIFalso(respuestas())

    resolver_tres(openai_falso)

    assert consultados(openai_falso) == ["Rafiña", "Pedri"]


# --- Con el proveedor Anthropic -----------------------------------------------------------------

RAPHINHA_123 = oficial("123", "Raphinha", "Extremo izquierdo", "FC Barcelona")
CON_RAPHINHA_123 = [*CON_EQUIPOS, RAPHINHA_123]


def normalizar_con_anthropic(insights, responder, oficiales=CON_RAPHINHA_123):
    anthropic_falso = falso.AnthropicFalso(responder)
    resultado = normalizar(
        insights,
        anthropic_falso.cliente(),
        modelo="claude-sonnet-5-5",
        oficiales=oficiales,
        proveedor="anthropic",
    )
    return resultado, anthropic_falso


def pide_lista_oficial_y_elige_123():
    return falso.en_orden(
        falso.pide(("toolu_01", "buscar_en_lista_oficial", {"nombre": "Rafiña"})),
        falso.en_json({"jugador_id": "123"}),
    )


def test_con_anthropic_tras_buscar_en_la_lista_oficial_el_nombre_queda_resuelto_al_elegido():
    resultado, _ = normalizar_con_anthropic([insight("Rafiña")], pide_lista_oficial_y_elige_123())

    assert [i["jugador_id"] for i in resultado["insights"]] == ["123"]


def test_con_anthropic_el_modelo_recibe_el_resultado_de_la_herramienta_que_pide():
    responder = falso.en_orden(
        falso.pide(("toolu_01", "buscar_en_lista_oficial", {"nombre": "Pepelu"})),
        falso.en_json({"jugador_id": None}),
    )

    _, anthropic_falso = normalizar_con_anthropic([insight("Rafiña")], responder)

    recibido = falso.resultados(anthropic_falso.peticiones)["toolu_01"]
    assert mencionados(recibido, "id", CON_RAPHINHA_123) == {"500101"}


def test_con_anthropic_con_dos_llamadas_por_turno_la_cuarta_no_se_ejecuta():
    responder = falso.en_orden(
        falso.pide(
            ("toolu_01", "buscar_en_lista_oficial", {"nombre": "Raphinha"}),
            ("toolu_02", "buscar_en_lista_oficial", {"nombre": "Gerard Moreno"}),
        ),
        falso.pide(
            ("toolu_03", "buscar_en_lista_oficial", {"nombre": "Pepelu"}),
            ("toolu_04", "buscar_por_equipo", {"equipo": "Getafe"}),
        ),
        falso.en_json({"jugador_id": "123"}),
    )

    _, anthropic_falso = normalizar_con_anthropic([insight("Rafiña")], responder)

    recibido = falso.resultados(anthropic_falso.peticiones)
    assert mencionados(recibido.get("toolu_03", ""), "id", CON_RAPHINHA_123) == {"500101"}
    assert mencionados(recibido.get("toolu_04", ""), "id", CON_RAPHINHA_123) == set()


def test_con_anthropic_agotadas_las_llamadas_se_pide_la_respuesta_final_y_resuelve_el_nombre():
    turnos = iter(range(MAXIMO_DE_PETICIONES))

    def responder(peticion):
        if not falso.ofrece_herramientas(peticion):
            return falso.en_json({"jugador_id": "123"})
        turno = next(turnos, None)
        if turno is None:
            raise AssertionError("La resolución del nombre no termina")
        return falso.pide((f"toolu_{turno}", "buscar_por_equipo", {"equipo": "Getafe"}))

    resultado, anthropic_falso = normalizar_con_anthropic([insight("Rafiña")], responder)

    ejecutadas = [
        r
        for r in falso.resultados(anthropic_falso.peticiones).values()
        if mencionados(r, "id", CON_RAPHINHA_123)
    ]
    assert [i["jugador_id"] for i in resultado["insights"]] == ["123"]
    assert len(ejecutadas) == 3


def test_con_anthropic_un_error_de_la_api_al_resolver_un_nombre_se_reintenta():
    responder = falso.en_orden(falso.error_api(), falso.en_json({"jugador_id": "123"}))

    resultado, _ = normalizar_con_anthropic([insight("Rafiña")], responder)

    assert [i["jugador_id"] for i in resultado["insights"]] == ["123"]


def test_con_anthropic_un_error_de_la_api_que_persiste_elimina_el_nombre_con_error_api():
    resultado, _ = normalizar_con_anthropic(
        [insight("la mine", "la mine es duda")], falso.en_orden(falso.sin_conexion())
    )

    assert resultado["eliminados"] == [
        {"nombre": "la mine", "quote": "la mine es duda", "motivo": "error_api"}
    ]


@pytest.mark.parametrize(
    "no_valida", [falso.rechazada, falso.no_es_json], ids=["rechazo", "texto_que_no_es_json"]
)
def test_con_anthropic_un_rechazo_o_un_texto_no_json_elimina_el_nombre_por_respuesta_no_valida(
    no_valida,
):
    resultado, _ = normalizar_con_anthropic(
        [insight("la mine", "la mine es duda")], falso.en_orden(no_valida())
    )

    assert resultado["eliminados"] == [
        {"nombre": "la mine", "quote": "la mine es duda", "motivo": "respuesta_no_valida"}
    ]


# --- Una opinión por vídeo y jugador oficial al leer los normalizados ----------------------------

OTRO_VIDEO = "OTRO_VIDEO1"


def resuelto(chunk, confianza, accion="alinear", jugador=RAPHINHA, oido=None, video_id=None):
    """Un insight de la jornada 12 ya resuelto a `jugador`, del trozo `chunk` de su vídeo."""
    oido = oido or jugador["nombre"]
    video_id = video_id or video_de(12)
    base = insight(oido, f"Cita de {oido} en el trozo {chunk} de {video_id}")
    return {
        **base,
        "accion": accion,
        "confianza": confianza,
        "razon_corta": f"Razón de {oido} en el trozo {chunk} de {video_id}",
        "jugador_id": jugador["id"],
        "nombre_transcrito": oido,
        "fuente": {
            **base["fuente"],
            "video_id": video_id,
            "url": f"https://youtube.com/watch?v={video_id}",
            "chunk": chunk,
        },
    }


def opiniones(*insights):
    """Guarda los insights en la base, en ese orden, y lee los normalizados de la jornada 12."""
    en_base.guardar_jugadores(url_bd(), 2026, OFICIALES)
    en_base.guardar_insights(url_bd(), list(insights))
    return leer_normalizados(url_bd(), 12, 2026)


def test_tres_insights_de_un_jugador_en_un_video_dan_una_opinion_con_los_datos_del_mas_confiado():
    trozos = [resuelto(1, 0.6), resuelto(2, 0.9), resuelto(3, 0.7)]

    [opinion] = opiniones(*trozos)

    assert (
        opinion["accion"],
        opinion["confianza"],
        opinion["razon_corta"],
        opinion["quote_original"],
    ) == ("alinear", 0.9, trozos[1]["razon_corta"], trozos[1]["quote_original"])


def test_un_jugador_repetido_en_dos_videos_queda_en_una_opinion_por_video():
    resultado = opiniones(
        resuelto(1, 0.8),
        resuelto(2, 0.7),
        resuelto(1, 0.8, video_id=OTRO_VIDEO),
        resuelto(2, 0.6, video_id=OTRO_VIDEO),
    )

    assert sorted(o["fuente"]["video_id"] for o in resultado) == [video_de(12), OTRO_VIDEO]


def test_dos_jugadores_repetidos_en_un_video_quedan_en_una_opinion_por_jugador():
    resultado = opiniones(
        resuelto(1, 0.8),
        resuelto(1, 0.7, jugador=LAMINE),
        resuelto(2, 0.6),
        resuelto(2, 0.9, jugador=LAMINE),
    )

    assert sorted(o["jugador_id"] for o in resultado) == sorted([RAPHINHA["id"], LAMINE["id"]])


def test_dos_nombres_transcritos_resueltos_al_mismo_jugador_en_un_video_quedan_en_una_opinion():
    resultado = opiniones(resuelto(1, 0.8, oido="Rafiña"), resuelto(2, 0.7, oido="Raphinha"))

    assert len(resultado) == 1


def test_con_dos_alinear_y_un_evitar_mas_confiado_la_opinion_es_alinear():
    [opinion] = opiniones(
        resuelto(1, 0.6, "alinear"), resuelto(2, 0.95, "evitar"), resuelto(3, 0.7, "alinear")
    )

    assert opinion["accion"] == "alinear"


def test_con_un_alinear_y_un_evitar_gana_el_de_mayor_confianza_aunque_sea_de_un_trozo_anterior():
    [opinion] = opiniones(resuelto(1, 0.8, "evitar"), resuelto(2, 0.6, "alinear"))

    assert opinion["accion"] == "evitar"


def test_con_un_alinear_y_un_evitar_de_igual_confianza_gana_el_del_trozo_posterior():
    # Se guarda primero el del trozo posterior: el orden de la base no es el de los trozos.
    [opinion] = opiniones(resuelto(2, 0.7, "evitar"), resuelto(1, 0.7, "alinear"))

    assert opinion["accion"] == "evitar"


# --- Alias por temporada -------------------------------------------------------------------------

CITA_CON_ALIAS = "Cita del nombre con alias"


def alias_en_base():
    return [
        (f["temporada"], f["jugador_id"], f["alias"], f["origen"])
        for f in en_base.consultar(
            url_bd(), "SELECT temporada, jugador_id, alias, origen FROM alias ORDER BY id"
        )
    ]


def guardar_alias(bd, temporada, jugador, alias, origen="confirmado"):
    en_base.guardar_jugadores(url_bd(), temporada, [jugador])
    with bd.begin() as conexion:
        conexion.execute(
            text(
                "INSERT INTO alias (temporada, jugador_id, alias, origen)"
                " VALUES (:temporada, :jugador_id, :alias, :origen)"
            ),
            {"temporada": temporada, "jugador_id": jugador["id"], "alias": alias, "origen": origen},
        )


def en_jornada(jornada, oido="Rafiña", cita=CITA_CON_ALIAS):
    return insight(oido, cita, jornada=jornada)


def test_una_sola_resolucion_no_crea_ningun_alias():
    normalizar([rafina()], OpenAIFalso([("Rafiña", elige("411295"))]))

    assert alias_en_base() == []


def test_dos_resoluciones_del_mismo_video_no_crean_ningun_alias():
    normalizar(
        [rafina("Primera cita"), rafina("Segunda cita")],
        OpenAIFalso([("Rafiña", elige("411295"))]),
    )

    assert alias_en_base() == []


def test_un_nombre_resuelto_igual_en_dos_videos_de_jornadas_distintas_queda_como_alias_confirmado():
    normalizar([en_jornada(7)], OpenAIFalso([("Rafiña", elige("411295"))]), jornada=7)
    normalizar([en_jornada(8)], OpenAIFalso([("Rafiña", elige("411295"))]), jornada=8)

    assert alias_en_base() == [(2026, "411295", "Rafiña", "confirmado")]


def test_un_nombre_resuelto_igual_en_dos_videos_de_la_misma_jornada_queda_como_alias_confirmado():
    normalizar([rafina(), de_otro_video(rafina())], OpenAIFalso([("Rafiña", elige("411295"))]))

    assert alias_en_base() == [(2026, "411295", "Rafiña", "confirmado")]


def test_un_nombre_resuelto_a_jugadores_distintos_en_dos_videos_no_crea_ningun_alias():
    normalizar([en_jornada(7)], OpenAIFalso([("Rafiña", elige("411295"))]), jornada=7)
    normalizar([en_jornada(8)], OpenAIFalso([("Rafiña", elige("937958"))]), jornada=8)

    assert alias_en_base() == []


@pytest.mark.parametrize("origen", ["confirmado", "manual"])
def test_un_nombre_con_alias_en_su_temporada_deja_sus_insights_con_el_jugador_del_alias(bd, origen):
    guardar_alias(bd, 2026, RAPHINHA, "Rafiña", origen)

    normalizar([en_jornada(9)], OpenAIFalso([(CITA_CON_ALIAS, elige("937958"))]), jornada=9)

    assert insights_en_base() == [("Rafiña", "411295")]


def test_un_nombre_con_alias_confirmado_no_se_pregunta_al_modelo(bd):
    guardar_alias(bd, 2026, RAPHINHA, "Rafiña")
    openai_falso = OpenAIFalso([(CITA_CON_ALIAS, elige("411295"))])

    normalizar([en_jornada(9)], openai_falso, jornada=9)

    assert openai_falso.peticiones == []


@pytest.mark.parametrize(
    "alias, oido, jugador",
    [
        ("Rafiña", "rafiña", RAPHINHA),
        ("Rafiña", "Rafína", RAPHINHA),
        ("Vini Junior", "Vini   Junior", VINICIUS_JR),
    ],
    ids=["mayusculas", "tildes", "espacios_repetidos"],
)
def test_el_alias_se_usa_sin_distinguir_mayusculas_tildes_ni_espacios_repetidos(
    bd, alias, oido, jugador
):
    guardar_alias(bd, 2026, jugador, alias)

    normalizar(
        [en_jornada(9, oido=oido)], OpenAIFalso([(CITA_CON_ALIAS, elige("937958"))]), jornada=9
    )

    assert insights_en_base() == [(oido, jugador["id"])]


def test_un_alias_de_la_temporada_2025_no_se_usa_en_la_temporada_2026(bd):
    guardar_alias(bd, 2025, RAPHINHA, "Rafiña")

    normalizar([en_jornada(9)], OpenAIFalso([(CITA_CON_ALIAS, elige("937958"))]), jornada=9)

    assert insights_en_base() == [("Rafiña", "937958")]


def test_un_nombre_con_alias_de_dos_jugadores_en_la_temporada_se_pregunta_al_modelo(bd):
    guardar_alias(bd, 2026, RAPHINHA, "Rafiña")
    guardar_alias(bd, 2026, LAMINE, "Rafiña")
    openai_falso = OpenAIFalso([(CITA_CON_ALIAS, elige("411295"))])

    normalizar([en_jornada(9)], openai_falso, jornada=9)

    assert [CITA_CON_ALIAS in p["enviado"] for p in openai_falso.peticiones] == [True]
