import os
from types import SimpleNamespace

import insights_en_base as en_base
import pytest

from fantasy_copilot.evaluacion import ErrorJornadaSinIngerir, evaluar_recuperacion
from fantasy_copilot.indice import TOP_K, Indice
from fantasy_copilot.normalizacion import leer_normalizados

JORNADA = 12
TEMPORADA = 2026

PEDRI = {
    "nombre": "Pedri",
    "jugador_id": "683840",
    "equipo": "FC Barcelona",
    "posicion": "Mediocentro",
}
RAPHINHA = {
    "nombre": "Raphinha",
    "jugador_id": "411295",
    "equipo": "FC Barcelona",
    "posicion": "Extremo derecho",
}
OBLAK = {
    "nombre": "Jan Oblak",
    "jugador_id": "121483",
    "equipo": "Atlético de Madrid",
    "posicion": "Portero",
}


@pytest.fixture(autouse=True)
def bd(base_migrada):
    """Los insights normalizados de la jornada se leen de la base de tests, vacía al empezar."""
    return base_migrada


class OpenAIFalso:
    """Hace de cliente de OpenAI: da el mismo vector a todo texto y guarda los textos pedidos."""

    def __init__(self):
        self.textos = []
        self.embeddings = SimpleNamespace(create=self._crear)

    def _crear(self, *, model, input):
        self.textos.extend(input)
        vector = [1.0] + [0.0] * 1535
        return SimpleNamespace(data=[SimpleNamespace(embedding=vector) for _ in input])


def nuevo_indice(cliente=None):
    return Indice(
        cliente=cliente or OpenAIFalso(),
        modelo="modelo-de-prueba",
        bd_url=os.environ["FANTASY_BD_URL"],
    )


class IndiceElegido:
    """Un `Indice` real cuya consulta devuelve, por jugador preguntado, los insights elegidos.

    `elegidos` asocia el nombre que aparece en la pregunta con los `video_id` de los insights
    que se recuperan, en orden y con repeticiones si las hay.
    """

    def __init__(self, elegidos):
        self.elegidos = elegidos
        self._real = nuevo_indice()

    def indexar(self, insights):
        self._real.indexar(insights)

    def consultar(self, pregunta, *, jornada, temporada, top_k=TOP_K):
        todos = self._real.consultar(pregunta, jornada=jornada, temporada=temporada, top_k=1000)
        por_url = {r["metadatos"]["url"]: r for r in todos}
        nombre = next((n for n in self.elegidos if n in pregunta), None)
        if nombre is None:
            return []
        return [por_url[url(video_id)] for video_id in self.elegidos[nombre]][:top_k]


def url(video_id):
    return f"https://youtube.com/watch?v={video_id}"


def insight(jugador, video_id, jornada=JORNADA, temporada=TEMPORADA):
    """Un insight normalizado. Dos insights del mismo jugador solo difieren en su vídeo."""
    return {
        "jugador": jugador["nombre"],
        "jugador_id": jugador["jugador_id"],
        "equipo": jugador["equipo"],
        "posicion": jugador["posicion"],
        "nombre_transcrito": jugador["nombre"],
        "accion": "alinear",
        "confianza": 0.9,
        "razon_corta": "En racha",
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
            "fecha": "2026-11-05",
            "jornada": jornada,
            "temporada": temporada,
            "url": url(video_id),
            "chunk": None,
        },
    }


def guardar_normalizados(insights):
    """Deja en la base la lista oficial y los insights, ya con su jugador."""
    bd_url = os.environ["FANTASY_BD_URL"]
    oficiales = [{**jugador, "id": jugador["jugador_id"]} for jugador in (PEDRI, RAPHINHA, OBLAK)]
    en_base.guardar_jugadores(bd_url, TEMPORADA, oficiales)
    en_base.guardar_insights(bd_url, insights)


def evaluar(plantilla, indice):
    return evaluar_recuperacion(
        plantilla,
        jornada=JORNADA,
        temporada=TEMPORADA,
        bd_url=os.environ["FANTASY_BD_URL"],
        indice=indice,
    )


def del_jugador(resultado, jugador):
    [entrada] = [j for j in resultado["jugadores"] if j["jugador_id"] == jugador["jugador_id"]]
    return entrada


JORNADA_BASE = [
    insight(PEDRI, "pedri1"),
    insight(PEDRI, "pedri2"),
    insight(PEDRI, "pedri3"),
    insight(RAPHINHA, "raphinha1"),
    insight(RAPHINHA, "raphinha2"),
    insight(OBLAK, "oblak1"),
]
ELEGIDOS_BASE = {
    "Pedri": ["pedri1", "raphinha1", "pedri2", "raphinha2", "oblak1"],
    "Raphinha": ["raphinha1", "raphinha2"],
}


def test_precision_y_cobertura_de_un_jugador_con_parte_de_lo_recuperado_ajeno():
    guardar_normalizados(JORNADA_BASE)

    resultado = evaluar([PEDRI], IndiceElegido(ELEGIDOS_BASE))

    pedri = del_jugador(resultado, PEDRI)
    assert (pedri["precision"], pedri["cobertura"]) == (pytest.approx(0.4), pytest.approx(2 / 3))


def test_las_medias_son_las_de_cada_jugador_y_no_las_del_total():
    guardar_normalizados(JORNADA_BASE)

    resultado = evaluar([PEDRI, RAPHINHA], IndiceElegido(ELEGIDOS_BASE))

    assert (resultado["precision"], resultado["cobertura"]) == (
        pytest.approx(0.7),
        pytest.approx(5 / 6),
    )


def test_un_jugador_sin_insights_en_la_jornada_no_entra_en_las_medias():
    guardar_normalizados(JORNADA_BASE[:5])
    elegidos = {"Pedri": ELEGIDOS_BASE["Pedri"][:4] + ["pedri3"], "Oblak": ["pedri1"]}
    # Pedri: 5 recuperados, 3 suyos de 3 → precisión 0,6 y cobertura 1.

    resultado = evaluar([PEDRI, OBLAK], IndiceElegido(elegidos))

    assert (resultado["precision"], resultado["cobertura"]) == (
        pytest.approx(0.6),
        pytest.approx(1.0),
    )


def test_un_jugador_sin_insights_en_la_jornada_aparece_como_sin_insights():
    guardar_normalizados(JORNADA_BASE[:5])

    elegidos = {"Pedri": ["pedri1", "raphinha1"], "Oblak": ["pedri1"]}

    resultado = evaluar([PEDRI, OBLAK], IndiceElegido(elegidos))

    assert del_jugador(resultado, OBLAK)["sin_insights"] is True
    assert del_jugador(resultado, PEDRI)["sin_insights"] is False


def test_si_ningun_jugador_tiene_insights_las_medias_son_nulas():
    guardar_normalizados([insight(PEDRI, "pedri1")])

    resultado = evaluar([OBLAK], IndiceElegido({"Oblak": ["pedri1"]}))

    assert (resultado["precision"], resultado["cobertura"]) == (None, None)


def test_un_insight_recuperado_dos_veces_cuenta_una_y_dos_insights_distintos_cuentan_dos():
    guardar_normalizados(JORNADA_BASE[:3])

    resultado = evaluar([PEDRI], IndiceElegido({"Pedri": ["pedri1", "pedri1"]}))

    assert del_jugador(resultado, PEDRI)["cobertura"] == pytest.approx(1 / 3)


def test_se_pregunta_al_indice_con_el_mismo_texto_que_la_recomendacion():
    guardar_normalizados([insight(PEDRI, "pedri1")])
    openai_falso = OpenAIFalso()

    evaluar([PEDRI], nuevo_indice(openai_falso))

    assert "¿Qué dicen los expertos sobre Pedri en fantasy football?" in openai_falso.textos


def test_solo_se_recuperan_insights_de_la_jornada_y_temporada_evaluadas():
    guardar_normalizados(
        [
            insight(PEDRI, "pedri1"),
            insight(PEDRI, "otra_jornada", jornada=JORNADA + 1),
        ]
    )
    oficiales = [{**PEDRI, "id": PEDRI["jugador_id"]}]
    en_base.guardar_jugadores(os.environ["FANTASY_BD_URL"], TEMPORADA - 1, oficiales)
    en_base.guardar_insights(
        os.environ["FANTASY_BD_URL"], [insight(PEDRI, "otra_temporada", temporada=TEMPORADA - 1)]
    )
    indice = nuevo_indice()
    indice.indexar(
        leer_normalizados(os.environ["FANTASY_BD_URL"], JORNADA + 1, TEMPORADA)
        + leer_normalizados(os.environ["FANTASY_BD_URL"], JORNADA, TEMPORADA - 1)
    )

    resultado = evaluar([PEDRI], indice)

    assert del_jugador(resultado, PEDRI)["precision"] == pytest.approx(1.0)


def test_solo_cuentan_los_insights_normalizados_de_la_jornada_evaluada():
    guardar_normalizados([insight(PEDRI, "pedri1"), insight(PEDRI, "j13", jornada=JORNADA + 1)])

    resultado = evaluar([PEDRI], IndiceElegido({"Pedri": ["pedri1"]}))

    assert del_jugador(resultado, PEDRI)["cobertura"] == pytest.approx(1.0)


def test_se_recuperan_como_mucho_10_insights_por_jugador():
    guardar_normalizados([insight(PEDRI, f"pedri{n:02d}") for n in range(12)])

    resultado = evaluar([PEDRI], nuevo_indice())

    assert del_jugador(resultado, PEDRI)["cobertura"] == pytest.approx(10 / 12)


def test_sin_insights_normalizados_en_la_base_se_lanza_un_error_que_pide_ejecutar_la_ingesta():
    with pytest.raises(ErrorJornadaSinIngerir) as error:
        evaluar([PEDRI], IndiceElegido(ELEGIDOS_BASE))

    mensaje = str(error.value)
    assert "12" in mensaje and "2026" in mensaje and "ingesta" in mensaje.lower()
