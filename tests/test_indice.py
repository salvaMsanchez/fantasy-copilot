import os
from types import SimpleNamespace

import insights_en_base as en_base
import pytest
from sqlalchemy import create_engine, text

from fantasy_copilot.configuracion import cargar_configuracion
from fantasy_copilot.indice import ErrorInsightNoNormalizado, Indice
from fantasy_copilot.normalizacion import leer_normalizados

DIMENSIONES = 1536

RAPHINHA = {
    "jugador": "Raphinha",
    "jugador_id": "411295",
    "equipo": "FC Barcelona",
    "posicion": "Extremo derecho",
    "nombre_transcrito": "Rafiña",
}
LAMINE = {
    "jugador": "Lamine Yamal",
    "jugador_id": "937958",
    "equipo": "FC Barcelona",
    "posicion": "Extremo derecho",
    "nombre_transcrito": "la mine",
}
OBLAK = {
    "jugador": "Jan Oblak",
    "jugador_id": "121483",
    "equipo": "Atlético de Madrid",
    "posicion": "Portero",
    "nombre_transcrito": "Oblak",
}
PEDRI = {
    "jugador": "Pedri",
    "jugador_id": "683840",
    "equipo": "FC Barcelona",
    "posicion": "Mediocentro",
    "nombre_transcrito": "Pedri",
}
RAPHINHA_SIN_POSICION = {**RAPHINHA, "posicion": None}
OFICIALES = (RAPHINHA, LAMINE, OBLAK, PEDRI)


def vector(*inicio):
    return [*inicio, *[0.0] * (DIMENSIONES - len(inicio))]


# Vector fijo según el jugador que aparece en el texto. Lamine está más cerca de Raphinha
# que Oblak, así que una pregunta sobre Raphinha los ordena Raphinha, Lamine, Oblak. No son
# unitarios: la distancia coseno no depende de la longitud del vector.
VECTORES = {
    "Raphinha": vector(2.0, 0.0, 0.0, 0.0),
    "Lamine Yamal": vector(1.2, 1.6, 0.0, 0.0),
    "Jan Oblak": vector(0.0, 0.0, 3.0, 0.0),
}
# Lo que devolvería otro modelo de embeddings para los mismos textos.
VECTORES_OTRO_MODELO = {
    "Raphinha": vector(0.0, 0.0, 0.0, 0.0, 1.0),
    "Lamine Yamal": vector(0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
    "Jan Oblak": vector(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
}
VECTOR_POR_DEFECTO = vector(0.0, 0.0, 0.0, 1.0)


class OpenAIFalso:
    """Hace de cliente de OpenAI: responde a `embeddings.create` con vectores fijos."""

    def __init__(self, vectores=None):
        self.vectores = vectores or VECTORES
        self.peticiones = []
        self.embeddings = SimpleNamespace(create=self._crear)

    def _crear(self, *, model, input):
        self.peticiones.append({"modelo": model, "textos": list(input)})
        return SimpleNamespace(
            data=[SimpleNamespace(embedding=self._vector(texto)) for texto in input]
        )

    def _vector(self, texto):
        return next(
            (vector for nombre, vector in self.vectores.items() if nombre in texto),
            VECTOR_POR_DEFECTO,
        )

    def textos(self):
        return [texto for peticion in self.peticiones for texto in peticion["textos"]]


@pytest.fixture(autouse=True)
def bd_url(base_migrada):
    """El índice guarda y consulta en la base de tests, migrada y vacía al empezar."""
    return os.environ["FANTASY_BD_URL"]


def normalizado(
    jugador=RAPHINHA, jornada=12, temporada=2026, video_id="AT_UTIeNmtI", razon="En racha"
):
    """Un insight con el formato de `normalizar_insights`."""
    return {
        "jugador": jugador["jugador"],
        "accion": "alinear",
        "confianza": 0.9,
        "razon_corta": razon,
        "criterios": {
            "forma_actual": "Tres goles en dos partidos",
            "dinamica_equipo": None,
            "calendario_rival": None,
            "prediccion_puntos": None,
        },
        "quote_original": f"{jugador['nombre_transcrito']} es fijo, lo dicen en {video_id}",
        "fuente": {
            "canal": "carrasco",
            "video_id": video_id,
            "titulo": f"Jornada {jornada}",
            "fecha": "2026-11-05",
            "jornada": jornada,
            "temporada": temporada,
            "url": f"https://youtube.com/watch?v={video_id}",
            "chunk": None,
        },
        **jugador,
    }


def sin_jugador(jornada=12, temporada=2026, video_id="sinjugador1"):
    """Un insight cuyo nombre no se resolvió: está en la base sin jugador."""
    insight = normalizado(
        jornada=jornada, temporada=temporada, video_id=video_id, razon="Nadie sabe quién es"
    )
    return {**insight, "jugador_id": None, "nombre_transcrito": "Zzyzx Qwerty"}


def guardar(insights, oficiales=OFICIALES):
    """Deja en la base la lista oficial de cada temporada y los insights."""
    url = os.environ["FANTASY_BD_URL"]
    jugadores = [
        {
            "id": j["jugador_id"],
            "nombre": j["jugador"],
            "posicion": j["posicion"],
            "equipo": j["equipo"],
        }
        for j in oficiales
    ]
    for temporada in {insight["fuente"]["temporada"] for insight in insights}:
        en_base.guardar_jugadores(url, temporada, jugadores)
    en_base.guardar_insights(url, insights)


def nuevo_indice(cliente=None, modelo="modelo-de-prueba"):
    return Indice(
        cliente=cliente or OpenAIFalso(), modelo=modelo, bd_url=os.environ["FANTASY_BD_URL"]
    )


def indexar_jornada(indice, jornada=12, temporada=2026):
    """Indexa los insights normalizados de la jornada tal como los lee la recomendación."""
    indice.indexar(leer_normalizados(os.environ["FANTASY_BD_URL"], jornada, temporada))


def embeddings_guardados():
    """Por cada insight con jugador de la base, su jugador, su embedding y su modelo."""
    filas = en_base.consultar(
        os.environ["FANTASY_BD_URL"],
        "SELECT jugador_id, embedding::text AS embedding, modelo_embedding FROM insight"
        " WHERE jugador_id IS NOT NULL ORDER BY id",
    )
    return [
        (
            fila["jugador_id"],
            None
            if fila["embedding"] is None
            else [float(x) for x in fila["embedding"].strip("[]").split(",")],
            fila["modelo_embedding"],
        )
        for fila in filas
    ]


def vector_de(jugador, vectores=VECTORES):
    return vectores[jugador["jugador"]]


# --- Texto y metadatos de cada resultado -------------------------------------------------------


def test_cada_resultado_tiene_id_texto_metadatos_y_distancia():
    guardar([normalizado(RAPHINHA)])
    indice = nuevo_indice()
    indexar_jornada(indice)

    [resultado] = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert set(resultado) == {"id", "texto", "metadatos", "distancia"}


def test_el_texto_indexado_lleva_el_nombre_oficial_y_no_el_oido():
    guardar([normalizado(RAPHINHA)])
    indice = nuevo_indice()
    indexar_jornada(indice)

    [resultado] = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert "Raphinha" in resultado["texto"]
    assert "Rafiña" not in resultado["texto"]


def test_los_metadatos_son_los_del_insight_normalizado():
    guardar([normalizado(RAPHINHA)])
    indice = nuevo_indice()
    indexar_jornada(indice)

    [resultado] = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert resultado["metadatos"] == {
        "jugador": "Raphinha",
        "jugador_id": "411295",
        "equipo": "FC Barcelona",
        "posicion": "Extremo derecho",
        "accion": "alinear",
        "confianza": 0.9,
        "canal": "carrasco",
        "fecha": "2026-11-05",
        "jornada": 12,
        "temporada": 2026,
        "url": "https://youtube.com/watch?v=AT_UTIeNmtI",
    }


def test_un_jugador_sin_posicion_se_recupera_con_los_11_metadatos_y_posicion_vacia():
    guardar([normalizado(RAPHINHA_SIN_POSICION)], oficiales=[RAPHINHA_SIN_POSICION])
    indice = nuevo_indice()
    indexar_jornada(indice)

    [resultado] = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert resultado["metadatos"] == {
        "jugador": "Raphinha",
        "jugador_id": "411295",
        "equipo": "FC Barcelona",
        "posicion": "",
        "accion": "alinear",
        "confianza": 0.9,
        "canal": "carrasco",
        "fecha": "2026-11-05",
        "jornada": 12,
        "temporada": 2026,
        "url": "https://youtube.com/watch?v=AT_UTIeNmtI",
    }


def test_el_texto_de_un_jugador_sin_posicion_empieza_por_su_nombre_sin_mencionar_none():
    guardar([normalizado(RAPHINHA_SIN_POSICION)], oficiales=[RAPHINHA_SIN_POSICION])
    indice = nuevo_indice()
    indexar_jornada(indice)

    [resultado] = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert resultado["texto"].startswith("Raphinha.")
    assert "None" not in resultado["texto"]


def test_el_texto_de_un_jugador_con_posicion_empieza_por_su_nombre_y_su_posicion():
    guardar([normalizado(PEDRI)])
    indice = nuevo_indice()
    indexar_jornada(indice)

    [resultado] = indice.consultar("Pedri", jornada=12, temporada=2026)

    assert resultado["texto"].startswith("Pedri, Mediocentro.")


# --- Insights que no se pueden indexar ----------------------------------------------------------


def test_un_insight_sin_jugador_id_produce_un_error():
    guardar([normalizado(RAPHINHA)])
    [leido] = leer_normalizados(os.environ["FANTASY_BD_URL"], 12, 2026)
    del leido["jugador_id"]

    with pytest.raises(ErrorInsightNoNormalizado):
        nuevo_indice().indexar([leido])


def test_si_un_insight_no_tiene_jugador_id_no_se_indexa_ninguno_de_la_llamada():
    guardar([normalizado(RAPHINHA), normalizado(LAMINE, video_id="lamine1")])
    leidos = leer_normalizados(os.environ["FANTASY_BD_URL"], 12, 2026)
    del next(i for i in leidos if i["jugador"] == "Lamine Yamal")["jugador_id"]
    indice = nuevo_indice()

    with pytest.raises(ErrorInsightNoNormalizado):
        indice.indexar(leidos)

    assert indice.consultar("Raphinha", jornada=12, temporada=2026) == []


def test_un_insight_sin_jugador_no_se_envia_a_openai_para_su_embedding():
    guardar([normalizado(RAPHINHA, jornada=8), sin_jugador(jornada=8)])
    openai_falso = OpenAIFalso()

    indexar_jornada(nuevo_indice(openai_falso), jornada=8)

    assert len(openai_falso.textos()) == 1


def test_un_insight_sin_jugador_no_aparece_en_la_consulta_aunque_tenga_embedding_guardado():
    guardar([normalizado(RAPHINHA, jornada=8), sin_jugador(jornada=8)])
    motor = create_engine(os.environ["FANTASY_BD_URL"])
    with motor.begin() as conexion:
        conexion.execute(
            text(
                "UPDATE insight SET embedding = CAST(:embedding AS vector),"
                " modelo_embedding = 'modelo-de-prueba' WHERE jugador_id IS NULL"
            ),
            {"embedding": "[" + ",".join(map(str, VECTORES["Raphinha"])) + "]"},
        )
    motor.dispose()
    indice = nuevo_indice()
    indexar_jornada(indice, jornada=8)

    resultados = indice.consultar("Raphinha", jornada=8, temporada=2026)

    assert [r["metadatos"]["jugador_id"] for r in resultados] == ["411295"]


# --- Consulta: filtros, orden y distancia -------------------------------------------------------


def test_consultar_una_jornada_sin_insights_devuelve_una_lista_vacia():
    guardar([normalizado(RAPHINHA, jornada=12)])
    indice = nuevo_indice()
    indexar_jornada(indice)

    assert indice.consultar("Raphinha", jornada=14, temporada=2026) == []


def test_la_distancia_es_0_con_el_mismo_vector_y_1_con_un_vector_perpendicular():
    guardar([normalizado(RAPHINHA), normalizado(OBLAK, video_id="oblak1")])
    indice = nuevo_indice()
    indexar_jornada(indice)

    resultados = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert [r["distancia"] for r in resultados] == [
        pytest.approx(0.0, abs=1e-6),
        pytest.approx(1.0, abs=1e-6),
    ]


def test_la_consulta_devuelve_top_k_resultados_del_mas_al_menos_parecido():
    guardar(
        [
            normalizado(OBLAK, video_id="oblak1"),
            normalizado(LAMINE, video_id="lamine1"),
            normalizado(RAPHINHA, video_id="raphinha1"),
        ]
    )
    indice = nuevo_indice()
    indexar_jornada(indice)

    resultados = indice.consultar("Raphinha", jornada=12, temporada=2026, top_k=2)

    assert [r["metadatos"]["jugador"] for r in resultados] == ["Raphinha", "Lamine Yamal"]


def jornada_8_con_otras():
    """12 insights de la jornada 8 de 2026 y, más parecidos a Raphinha, otros de la jornada 7
    de 2026 y de la jornada 8 de 2025. Se guardan intercalados para que el orden de la base no
    coincida con el de la distancia."""
    jugadores = [OBLAK, LAMINE, RAPHINHA] * 4
    j8 = [normalizado(j, jornada=8, video_id=f"j8v{n:02d}") for n, j in enumerate(jugadores)]
    otras = [normalizado(RAPHINHA, jornada=7, video_id=f"j7v{n}") for n in range(3)] + [
        normalizado(RAPHINHA, jornada=8, temporada=2025, video_id=f"t25v{n}") for n in range(3)
    ]
    guardar(j8 + otras)
    indice = nuevo_indice()
    for jornada, temporada in ((8, 2026), (7, 2026), (8, 2025)):
        indexar_jornada(indice, jornada=jornada, temporada=temporada)
    return indice


def test_sin_top_k_la_consulta_devuelve_10_resultados():
    indice = jornada_8_con_otras()

    resultados = indice.consultar("Raphinha", jornada=8, temporada=2026)

    assert len(resultados) == 10


def test_la_consulta_solo_devuelve_insights_de_su_jornada_y_temporada():
    indice = jornada_8_con_otras()

    resultados = indice.consultar("Raphinha", jornada=8, temporada=2026)

    assert {(r["metadatos"]["jornada"], r["metadatos"]["temporada"]) for r in resultados} == {
        (8, 2026)
    }


def test_los_resultados_van_de_menor_a_mayor_distancia():
    indice = jornada_8_con_otras()

    distancias = [r["distancia"] for r in indice.consultar("Raphinha", jornada=8, temporada=2026)]

    assert distancias == sorted(distancias)
    assert distancias[0] < distancias[-1]


# --- Una opinión por vídeo y jugador en la búsqueda ----------------------------------------------


def en_trozo(jugador, chunk, video_id="AT_UTIeNmtI", confianza=0.9):
    insight = normalizado(jugador, video_id=video_id, razon=f"Razón del trozo {chunk}")
    return {**insight, "confianza": confianza, "fuente": {**insight["fuente"], "chunk": chunk}}


def indexar_todos(insights):
    """Guarda e indexa todos los insights, como los que quedaron con embedding en la base antes
    de agruparlos por opinión."""
    guardar(insights)
    indice = nuevo_indice()
    indice.indexar(insights)
    return indice


def test_la_busqueda_devuelve_un_solo_resultado_por_video_y_jugador():
    indice = indexar_todos(
        [
            en_trozo(RAPHINHA, 1, confianza=0.6),
            en_trozo(RAPHINHA, 2, confianza=0.9),
            en_trozo(RAPHINHA, 3, confianza=0.7),
            en_trozo(RAPHINHA, 1, video_id="otrovideo01"),
        ]
    )

    resultados = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert sorted(r["metadatos"]["url"] for r in resultados) == [
        "https://youtube.com/watch?v=AT_UTIeNmtI",
        "https://youtube.com/watch?v=otrovideo01",
    ]


def test_los_insights_repetidos_de_un_video_no_quitan_sitio_a_otros_jugadores_en_el_top_k():
    indice = indexar_todos(
        [
            *(en_trozo(RAPHINHA, chunk) for chunk in (1, 2, 3)),
            en_trozo(LAMINE, 1),
            en_trozo(OBLAK, 1),
        ]
    )

    resultados = indice.consultar("Raphinha", jornada=12, temporada=2026, top_k=2)

    assert [r["metadatos"]["jugador"] for r in resultados] == ["Raphinha", "Lamine Yamal"]


def test_indexar_otra_jornada_conserva_los_insights_de_la_anterior():
    guardar(
        [
            normalizado(RAPHINHA, jornada=12, video_id="r12"),
            normalizado(LAMINE, jornada=12, video_id="l12"),
            normalizado(RAPHINHA, jornada=13, video_id="r13"),
            normalizado(LAMINE, jornada=13, video_id="l13"),
        ]
    )
    indice = nuevo_indice()
    indexar_jornada(indice, jornada=12)
    indexar_jornada(indice, jornada=13)

    resultados = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert sorted(r["metadatos"]["jugador"] for r in resultados) == ["Lamine Yamal", "Raphinha"]


def test_volver_a_indexar_una_jornada_no_duplica_entradas():
    guardar([normalizado(RAPHINHA), normalizado(LAMINE, video_id="lamine1")])
    indice = nuevo_indice()
    indexar_jornada(indice)
    indexar_jornada(indice)

    resultados = indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert len(resultados) == 2


# --- Embeddings guardados en la base -------------------------------------------------------------


def jornada_8_con_120_insights():
    jugadores = [RAPHINHA, LAMINE, OBLAK] * 40
    guardar([normalizado(j, jornada=8, video_id=f"v{n:03d}") for n, j in enumerate(jugadores)])
    return jugadores


def test_los_embeddings_usan_el_modelo_de_la_configuracion(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_MODELO_EMBEDDINGS", "modelo-e")
    guardar([normalizado(RAPHINHA)])
    openai_falso = OpenAIFalso()
    indice = nuevo_indice(openai_falso, modelo=cargar_configuracion().modelo_embeddings)

    indexar_jornada(indice)
    indice.consultar("Raphinha", jornada=12, temporada=2026)

    assert {peticion["modelo"] for peticion in openai_falso.peticiones} == {"modelo-e"}


def test_los_embeddings_de_120_insights_se_piden_en_dos_lotes_de_100_y_20():
    jornada_8_con_120_insights()
    openai_falso = OpenAIFalso()

    indexar_jornada(nuevo_indice(openai_falso), jornada=8)

    assert sorted(len(p["textos"]) for p in openai_falso.peticiones) == [20, 100]


def test_cada_insight_queda_en_la_base_con_su_embedding_y_el_modelo_configurado(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FANTASY_MODELO_EMBEDDINGS", raising=False)
    jugadores = jornada_8_con_120_insights()
    indice = nuevo_indice(modelo=cargar_configuracion().modelo_embeddings)

    indexar_jornada(indice, jornada=8)

    assert embeddings_guardados() == [
        (j["jugador_id"], vector_de(j), "text-embedding-3-small") for j in jugadores
    ]


def test_un_segundo_indice_no_pide_los_embeddings_ya_guardados_con_el_mismo_modelo():
    guardar([normalizado(RAPHINHA, jornada=8), normalizado(LAMINE, jornada=8, video_id="l8")])
    indexar_jornada(nuevo_indice(modelo="text-embedding-3-small"), jornada=8)
    segundo = OpenAIFalso()

    indexar_jornada(nuevo_indice(segundo, modelo="text-embedding-3-small"), jornada=8)

    assert segundo.textos() == []


def con_embeddings_de_text_embedding_3_small():
    """Insights de la jornada 8 ya indexados con `text-embedding-3-small`."""
    guardar([normalizado(RAPHINHA, jornada=8), normalizado(LAMINE, jornada=8, video_id="l8")])
    indexar_jornada(nuevo_indice(modelo="text-embedding-3-small"), jornada=8)


def indice_de_la_configuracion(cliente, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_MODELO_EMBEDDINGS", "text-embedding-ada-002")
    return nuevo_indice(cliente, modelo=cargar_configuracion().modelo_embeddings)


def test_con_otro_modelo_configurado_se_vuelven_a_pedir_los_embeddings_guardados(
    tmp_path, monkeypatch
):
    con_embeddings_de_text_embedding_3_small()
    otro = OpenAIFalso(VECTORES_OTRO_MODELO)

    indexar_jornada(indice_de_la_configuracion(otro, tmp_path, monkeypatch), jornada=8)

    assert len(otro.textos()) == 2


def test_con_otro_modelo_configurado_los_insights_quedan_con_el_embedding_y_el_modelo_nuevos(
    tmp_path, monkeypatch
):
    con_embeddings_de_text_embedding_3_small()
    otro = OpenAIFalso(VECTORES_OTRO_MODELO)

    indexar_jornada(indice_de_la_configuracion(otro, tmp_path, monkeypatch), jornada=8)

    assert embeddings_guardados() == [
        (j["jugador_id"], vector_de(j, VECTORES_OTRO_MODELO), "text-embedding-ada-002")
        for j in (RAPHINHA, LAMINE)
    ]
