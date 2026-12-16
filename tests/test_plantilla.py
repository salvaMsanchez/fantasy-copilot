import json
import re

import anthropic_falso as falso
import pytest

from fantasy_copilot.plantilla import ErrorPlantilla, cargar_plantilla


def oficial(id, nombre, posicion, equipo):
    return {"id": id, "nombre": nombre, "posicion": posicion, "equipo": equipo, "equipos": [equipo]}


JUGADORES_OFICIALES = [
    oficial("1", "Augusto Batalla", "Portero", "Rayo Vallecano"),
    oficial("2", "Andrei Ratiu", "Lateral derecho", "Rayo Vallecano"),
    oficial("3", "Florian Lejeune", "Defensa central", "Rayo Vallecano"),
    oficial("4", "Pep Chavarría", "Lateral izquierdo", "Rayo Vallecano"),
    oficial("5", "Pathé Ciss", "Pivote", "Rayo Vallecano"),
    oficial("6", "Óscar Valentín", "Pivote", "Rayo Vallecano"),
    oficial("7", "Isi Palazón", "Extremo derecho", "Rayo Vallecano"),
    oficial("8", "Jorge de Frutos", "Extremo izquierdo", "Rayo Vallecano"),
    oficial("9", "Gonçalo Guedes", "Extremo izquierdo", "Real Sociedad"),
    oficial("10", "Vedat Muriqi", "Delantero centro", "RCD Mallorca"),
    oficial("11", "Alemão", "Delantero centro", "Rayo Vallecano"),
    oficial("12", "Gonzalo García", "Delantero centro", "Real Madrid"),
    oficial("13", "Gonzalo García", "Mediocentro", "Real Zaragoza"),
    oficial("14", "Unai López", "Mediocentro", "Rayo Vallecano"),
]

PLANTILLA_VALIDA = [
    {"nombre": "Augusto Batalla", "posicion": "portero"},
    {"nombre": "Andrei Ratiu", "posicion": "defensa"},
    {"nombre": "Florian Lejeune", "posicion": "defensa"},
    {"nombre": "Pep Chavarría", "posicion": "defensa"},
    {"nombre": "Pathé Ciss", "posicion": "centrocampista"},
    {"nombre": "Óscar Valentín", "posicion": "centrocampista"},
    {"nombre": "Isi Palazón", "posicion": "centrocampista"},
    {"nombre": "Jorge de Frutos", "posicion": "delantero"},
    {"nombre": "Gonçalo Guedes", "posicion": "delantero"},
    {"nombre": "Vedat Muriqi", "posicion": "delantero"},
    {"nombre": "Alemão", "posicion": "delantero"},
]


def escribir(tmp_path, plantilla):
    ruta = tmp_path / "plantilla.json"
    ruta.write_text(json.dumps(plantilla, ensure_ascii=False), encoding="utf-8")
    return ruta


def cargar(tmp_path, plantilla):
    return cargar_plantilla(escribir(tmp_path, plantilla), JUGADORES_OFICIALES)


def mensaje_de_error(tmp_path, plantilla):
    ruta = escribir(tmp_path, plantilla)
    with pytest.raises(ErrorPlantilla) as error:
        cargar_plantilla(ruta, JUGADORES_OFICIALES)
    return str(error.value).replace(str(ruta), "")


def test_una_plantilla_valida_devuelve_cada_jugador_oficial_con_la_posicion_del_fichero(tmp_path):
    plantilla = cargar(tmp_path, PLANTILLA_VALIDA)

    assert plantilla[:2] == [
        {
            "nombre": "Augusto Batalla",
            "jugador_id": "1",
            "equipo": "Rayo Vallecano",
            "posicion": "portero",
        },
        {
            "nombre": "Andrei Ratiu",
            "jugador_id": "2",
            "equipo": "Rayo Vallecano",
            "posicion": "defensa",
        },
    ]
    assert [j["jugador_id"] for j in plantilla] == [str(i) for i in range(1, 12)]


@pytest.mark.parametrize(
    "escrito, jugador_id, nombre_oficial",
    [
        pytest.param("goncalo guedes", "9", "Gonçalo Guedes", id="sin_tildes_ni_mayusculas"),
        pytest.param("VEDAT MURIQI", "10", "Vedat Muriqi", id="en_mayusculas"),
    ],
)
def test_el_nombre_se_asocia_sin_distinguir_mayusculas_ni_diacriticos(
    tmp_path, escrito, jugador_id, nombre_oficial
):
    entradas = [
        {**entrada, "nombre": escrito} if entrada["nombre"] == nombre_oficial else entrada
        for entrada in PLANTILLA_VALIDA
    ]

    plantilla = cargar(tmp_path, entradas)

    asociado = next(j for j in plantilla if j["jugador_id"] == jugador_id)
    assert asociado["nombre"] == nombre_oficial


def test_un_nombre_que_no_es_de_ningun_jugador_oficial_produce_un_error_que_lo_nombra(tmp_path):
    entradas = [*PLANTILLA_VALIDA, {"nombre": "Jugador Inventado", "posicion": "delantero"}]

    assert "Jugador Inventado" in mensaje_de_error(tmp_path, entradas)


def test_un_nombre_de_dos_jugadores_oficiales_produce_un_error_de_ambiguedad(tmp_path):
    entradas = [*PLANTILLA_VALIDA, {"nombre": "Gonzalo García", "posicion": "delantero"}]

    mensaje = mensaje_de_error(tmp_path, entradas)

    assert "Gonzalo García" in mensaje
    assert re.search(r"(?i)ambig[uü]", mensaje)


def test_un_jugador_repetido_en_el_fichero_produce_un_error_que_lo_nombra(tmp_path):
    entradas = [*PLANTILLA_VALIDA, {"nombre": "Andrei Ratiu", "posicion": "defensa"}]

    assert "Andrei Ratiu" in mensaje_de_error(tmp_path, entradas)


def test_un_jugador_repetido_con_otra_escritura_tambien_produce_error(tmp_path):
    entradas = [*PLANTILLA_VALIDA, {"nombre": "ANDREI RATIU", "posicion": "centrocampista"}]

    assert "andrei ratiu" in mensaje_de_error(tmp_path, entradas).lower()


def test_una_posicion_no_valida_produce_un_error_con_el_jugador_y_la_posicion(tmp_path):
    entradas = [
        {**entrada, "posicion": "extremo"} if entrada["nombre"] == "Isi Palazón" else entrada
        for entrada in PLANTILLA_VALIDA
    ]

    mensaje = mensaje_de_error(tmp_path, entradas)

    assert "Isi Palazón" in mensaje
    assert "extremo" in mensaje


def test_una_plantilla_de_menos_de_once_jugadores_indica_cuantos_tiene_y_cuantos_faltan(tmp_path):
    mensaje = mensaje_de_error(tmp_path, PLANTILLA_VALIDA[:10])

    assert re.search(r"\b10\b", mensaje)
    assert re.search(r"\b11\b", mensaje)


OFICIALES_CON_LETRAS_ESPECIALES = [
    *JUGADORES_OFICIALES,
    oficial("20", "Alexander Sørloth", "Delantero centro", "Atlético de Madrid"),
    oficial("21", "Łukasz Kowalski", "Mediocentro", "Real Betis"),
    oficial("22", "Luka Đurić", "Defensa central", "Getafe CF"),
]


@pytest.mark.parametrize(
    "escrito, jugador_id, nombre_oficial",
    [
        pytest.param("Alexander Sorloth", "20", "Alexander Sørloth", id="o_en_lugar_de_o_barrada"),
        pytest.param("lukasz kowalski", "21", "Łukasz Kowalski", id="l_en_lugar_de_l_barrada"),
        pytest.param("Luka Duric", "22", "Luka Đurić", id="d_en_lugar_de_d_barrada"),
        pytest.param("Alexander Sørloth", "20", "Alexander Sørloth", id="con_la_letra_especial"),
    ],
)
def test_el_nombre_se_asocia_aunque_se_escriba_sin_letras_barradas(
    tmp_path, escrito, jugador_id, nombre_oficial
):
    entradas = [*PLANTILLA_VALIDA, {"nombre": escrito, "posicion": "delantero"}]

    plantilla = cargar_plantilla(escribir(tmp_path, entradas), OFICIALES_CON_LETRAS_ESPECIALES)

    asociado = plantilla[-1]
    assert (asociado["nombre"], asociado["jugador_id"]) == (nombre_oficial, jugador_id)


def test_dos_oficiales_que_solo_difieren_en_una_letra_barrada_producen_error_de_ambiguedad(
    tmp_path,
):
    oficiales = [
        *JUGADORES_OFICIALES,
        oficial("30", "Martin Ødegaard", "Mediapunta", "Real Madrid"),
        oficial("31", "Martin Odegaard", "Mediapunta", "Real Sociedad"),
    ]
    entradas = [*PLANTILLA_VALIDA, {"nombre": "Martin Odegaard", "posicion": "centrocampista"}]
    ruta = escribir(tmp_path, entradas)

    with pytest.raises(ErrorPlantilla) as error:
        cargar_plantilla(ruta, oficiales)

    mensaje = str(error.value).replace(str(ruta), "")
    assert "Martin Odegaard" in mensaje
    assert re.search(r"(?i)ambig[uü]", mensaje)


# --- Nombres aproximados: se resuelven con la resolución de nombres de la ingesta ----------------

VINICIUS = oficial("100", "Vinícius Júnior", "Extremo izquierdo", "Real Madrid CF")
KUBO = oficial("101", "Takefusa Kubo", "Extremo derecho", "Real Sociedad")
RAUL_OSASUNA = oficial("102", "Raúl García", "Delantero centro", "CA Osasuna")
RAUL_BETIS = oficial("103", "Raúl García", "Delantero centro", "Real Betis")
OFICIALES_CON_APROXIMADOS = [*JUGADORES_OFICIALES, VINICIUS, KUBO, RAUL_OSASUNA, RAUL_BETIS]


def elige(jugador_id):
    return falso.en_json({"jugador_id": jugador_id})


def ruta_y_cargar(tmp_path, extra, responder):
    """Carga la plantilla válida más las entradas `extra`, con el modelo de Anthropic falso."""
    anthropic_falso = falso.AnthropicFalso(responder)
    ruta = escribir(tmp_path, [*PLANTILLA_VALIDA, *extra])

    def cargar_con_modelo():
        return cargar_plantilla(
            ruta,
            OFICIALES_CON_APROXIMADOS,
            modelo="claude-de-prueba",
            cliente=anthropic_falso.cliente(),
            proveedor="anthropic",
        )

    return ruta, cargar_con_modelo, anthropic_falso


def cargar_con_modelo(tmp_path, extra, responder):
    _, cargar_con, anthropic_falso = ruta_y_cargar(tmp_path, extra, responder)
    return cargar_con(), anthropic_falso


def error_con_modelo(tmp_path, extra, responder):
    ruta, cargar_con, _ = ruta_y_cargar(tmp_path, extra, responder)
    with pytest.raises(ErrorPlantilla) as error:
        cargar_con()
    return str(error.value).replace(str(ruta), "")


def test_un_nombre_que_coincide_sin_mayusculas_ni_tildes_se_resuelve_sin_llamar_al_modelo(
    tmp_path,
):
    _, anthropic_falso = cargar_con_modelo(
        tmp_path,
        [{"nombre": "vinicius junior", "posicion": "delantero"}],
        falso.en_orden(elige("100")),
    )

    assert anthropic_falso.peticiones == []


def test_un_nombre_aproximado_se_resuelve_al_jugador_que_devuelve_la_resolucion_de_nombres(
    tmp_path,
):
    responder = falso.por_marcas([("Vini Jr", elige("100")), ("Kubo", elige("101"))])

    plantilla, _ = cargar_con_modelo(
        tmp_path,
        [
            {"nombre": "Vini Jr", "posicion": "delantero"},
            {"nombre": "Kubo", "posicion": "centrocampista"},
        ],
        responder,
    )

    assert [(j["jugador_id"], j["nombre"]) for j in plantilla[-2:]] == [
        ("100", "Vinícius Júnior"),
        ("101", "Takefusa Kubo"),
    ]


def test_un_nombre_que_la_resolucion_no_encuentra_rechaza_la_plantilla_nombrando_la_entrada(
    tmp_path,
):
    mensaje = error_con_modelo(
        tmp_path, [{"nombre": "Pepito", "posicion": "delantero"}], falso.en_orden(elige(None))
    )

    assert "Pepito" in mensaje


def test_si_la_api_falla_tras_sus_reintentos_la_plantilla_se_rechaza_nombrando_la_entrada(
    tmp_path,
):
    mensaje = error_con_modelo(
        tmp_path, [{"nombre": "Pepito", "posicion": "delantero"}], falso.en_orden(falso.error_api())
    )

    assert "Pepito" in mensaje


def test_dos_entradas_que_se_resuelven_al_mismo_jugador_rechazan_la_plantilla(tmp_path):
    mensaje = error_con_modelo(
        tmp_path,
        [
            {"nombre": "Kubo", "posicion": "centrocampista"},
            {"nombre": "Takefusa Kubo", "posicion": "centrocampista"},
        ],
        falso.por_marcas([("Kubo", elige("101"))]),
    )

    assert "Kubo" in mensaje


def test_una_entrada_con_equipo_se_resuelve_al_jugador_de_ese_equipo(tmp_path):
    # Si el modelo ve los dos Raúl García, elige el del Betis: solo acierta si se usa el equipo.
    def responder(peticion):
        enviado = falso.enviado(peticion)
        solo_osasuna = "CA Osasuna" in enviado and "Real Betis" not in enviado
        return elige("102" if solo_osasuna else "103")

    plantilla, _ = cargar_con_modelo(
        tmp_path,
        [{"nombre": "Raúl García", "posicion": "delantero", "equipo": "CA Osasuna"}],
        responder,
    )

    assert plantilla[-1]["jugador_id"] == "102"


RAUL_TRASPASADO = {
    "id": "110",
    "nombre": "Raúl García",
    "posicion": "Delantero centro",
    "equipo": "Real Betis",
    "equipos": ["Real Betis", "CA Osasuna"],
}


def cargar_con_traspasado(tmp_path, entrada, responder):
    ruta = escribir(tmp_path, [*PLANTILLA_VALIDA, entrada])
    return cargar_plantilla(
        ruta,
        [*JUGADORES_OFICIALES, RAUL_TRASPASADO],
        modelo="claude-de-prueba",
        cliente=falso.AnthropicFalso(responder).cliente(),
        proveedor="anthropic",
    )


def test_un_jugador_traspasado_se_resuelve_con_el_equipo_que_no_es_el_actual(tmp_path):
    plantilla = cargar_con_traspasado(
        tmp_path,
        {"nombre": "Raúl García", "posicion": "delantero", "equipo": "CA Osasuna"},
        falso.en_orden(elige("110")),
    )

    assert plantilla[-1]["jugador_id"] == "110"


def test_un_nombre_aproximado_de_un_jugador_traspasado_se_resuelve_con_su_equipo_anterior(
    tmp_path,
):
    # El modelo solo elige al jugador si se lo ofrecen como candidato.
    def responder(peticion):
        return elige("110" if "Raúl García" in falso.enviado(peticion) else None)

    plantilla = cargar_con_traspasado(
        tmp_path,
        {"nombre": "R. García", "posicion": "delantero", "equipo": "CA Osasuna"},
        responder,
    )

    assert plantilla[-1]["jugador_id"] == "110"


def test_si_el_jugador_resuelto_es_de_otro_equipo_la_plantilla_se_rechaza_nombrando_la_entrada(
    tmp_path,
):
    mensaje = error_con_modelo(
        tmp_path,
        [{"nombre": "Kubo", "posicion": "centrocampista", "equipo": "CA Osasuna"}],
        falso.en_orden(elige("101")),
    )

    assert "Kubo" in mensaje
