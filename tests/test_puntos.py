import json
import os
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from fantasy_copilot.puntos import ErrorPuntos, obtener_puntos

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()
MADRID = ZoneInfo("Europe/Madrid")
DESPUES_DE_LA_JORNADA = datetime(2026, 10, 20, 12, 0, tzinfo=MADRID)

ADRIAN_NINO = {
    "id": "100",
    "nombre": "Adrián Niño",
    "posicion": "Delantero centro",
    "equipo": "Málaga CF",
    "equipos": ["Málaga CF"],
}
ALEX_NINO = {
    "id": "101",
    "nombre": "Álex Niño",
    "posicion": "Lateral derecho",
    "equipo": "Málaga CF",
    "equipos": ["Málaga CF"],
}
ALFONSO_HERRERO = {
    "id": "200",
    "nombre": "Alfonso Herrero",
    "posicion": "Portero",
    "equipo": "Málaga CF",
    "equipos": ["Málaga CF"],
}
ISI_PALAZON = {
    "id": "300",
    "nombre": "Isi Palazón",
    "posicion": "Extremo derecho",
    "equipo": "Rayo Vallecano",
    "equipos": ["Rayo Vallecano"],
}
ARAMBARRI = {
    "id": "400",
    "nombre": "Mauro Arambarri",
    "posicion": "Pivote",
    "equipo": "Getafe CF",
    "equipos": ["Getafe CF"],
}
LISTA_OFICIAL = [ADRIAN_NINO, ALFONSO_HERRERO, ISI_PALAZON, ARAMBARRI]


@pytest.fixture
def bd(base_migrada, tmp_path, monkeypatch):
    """La base de tests migrada y vacía; el directorio de trabajo y el de datos, en `tmp_path`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_DATOS_DIR", str(tmp_path / "datos"))
    return base_migrada


def url_puntos(anio_fin, jornada):
    return f"https://www.futbolfantasy.com/laliga/puntos/{anio_fin}/{jornada}/laliga-fantasy"


URL_J8_2026 = url_puntos(2027, 8)


def fila(nombre_corto, ficha, puntos, comunio="4", comunio_primero=False, cambio=None):
    """`cambio` es `(tipo, minuto)`, p. ej. `("Entrada", "61'")`, si el jugador entra o sale."""
    caja = "racha-box columna_puntos mx-auto point"
    laliga = f'<span class="{caja} high laliga-fantasy ">{puntos}</span>'
    otro = f'<span class="{caja} low comunio scale2">{comunio}</span>'
    spans = otro + laliga if comunio_primero else laliga + otro
    icono = ""
    if cambio:
        tipo, minuto = cambio
        archivo = "icono_entra.png" if tipo == "Entrada" else "icono_sale.png"
        icono = (
            f'\n    <img title="{tipo}" alt="{tipo}" src="{archivo}">'
            f' <span class="minuto">{minuto}</span>'
        )
    return f"""
<tr class="plegado plegable">
  <td class="name" data-posicion-laliga-fantasy="Delantero">
    <i class="fa fa-plus desplegar" aria-hidden="true"></i>
    <i class="fa fa-minus plegar" aria-hidden="true"></i> {nombre_corto}{icono}
  </td>
  <td class="data bold d-flex">
    {spans}
  </td>
</tr>
<tr class="desglose">
  <td colspan="3">
    <div class="desg laliga-fantasy">
      <a class="link" href="https://www.futbolfantasy.com/jugadores/{ficha}/laliga-26-27">Ver la ficha del jugador</a>
    </div>
  </td>
</tr>"""  # noqa: E501


def bloque(equipo, *filas):
    return f"""
<h2 class="title">Puntos <span class="game"></span> del {equipo}</h2>
<table><tbody>{"".join(filas)}</tbody></table>"""


def partido(fecha, *bloques, jornada=8):
    return f"""
<div class="col-6 col-lg-2">
    <div class="local score">1</div>
    <div class="visitante score">1</div>
</div>
<div class="fecha">
    Jornada {jornada}. {fecha} a las 21:00h
</div>
{"".join(bloques)}"""


def pagina(*filas_malaga, otros_del_lunes=()):
    """Jornada 8 de 2026: el partido del lunes 12 aparece antes que el del viernes 9."""
    lunes = partido(
        "Lunes, 12 de octubre del 2026",
        bloque("Málaga", *filas_malaga),
        bloque("Rayo", fila("Isi", "isi-palazon", "5")),
        *otros_del_lunes,
    )
    viernes = partido(
        "Viernes, 09 de octubre del 2026",
        bloque("Getafe", fila("Arambarri", "mauro-arambarri", "3")),
        bloque("Elche"),
    )
    return f"<html><body>{lunes}{viernes}</body></html>"


def pagina_con(*bloques):
    return f"<html><body>{partido('Lunes, 12 de octubre del 2026', *bloques)}</body></html>"


def oficial(id_, nombre, equipo):
    return {
        "id": id_,
        "nombre": nombre,
        "posicion": "Mediocentro",
        "equipo": equipo,
        "equipos": [equipo],
    }


PAGINA_J8 = pagina(
    fila("Niño", "adrian-nino", "9"),
    fila("Herrero", "alfonso-herrero", "6", comunio="2", comunio_primero=True),
)
# Ningún jugador de Osasuna está en la lista oficial: Ibáñez queda sin asociar.
PAGINA_J8_CON_SIN_ASOCIAR = pagina(
    fila("Niño", "adrian-nino", "9"),
    fila("Herrero", "alfonso-herrero", "6"),
    otros_del_lunes=[bloque("Osasuna", fila("Ibáñez", "pablo-ibanez", "4"))],
)
PAGINA_SIN_JUGADORES = "<html><body><p>La jornada aún no se ha disputado</p></body></html>"


@dataclass
class Respuesta:
    status_code: int
    text: str


class FutbolFantasyFalso:
    """Sustituye al cliente HTTP. Cada página es un HTML, un código o un error."""

    def __init__(self, paginas):
        self.paginas = paginas
        self.urls = []

    def get(self, url, headers=None, **_):
        self.urls.append(url)
        pagina = self.paginas.get(url, 404)
        if isinstance(pagina, Exception):
            raise pagina
        if isinstance(pagina, int):
            return Respuesta(pagina, "")
        return Respuesta(200, pagina)


def guardar_jugadores(motor, temporada, jugadores):
    """La lista oficial de la temporada ya está en la base cuando se piden los puntos."""
    with motor.begin() as conexion:
        for jugador in jugadores:
            conexion.execute(
                text(
                    "INSERT INTO jugador (temporada, id, nombre, posicion, equipo, equipos)"
                    " VALUES (:temporada, :id, :nombre, :posicion, :equipo,"
                    " CAST(:equipos AS jsonb)) ON CONFLICT DO NOTHING"
                ),
                {**jugador, "temporada": temporada, "equipos": json.dumps(jugador["equipos"])},
            )


def obtener(web, bd, *, jornada=8, temporada=2026, jugadores=None, ahora=None):
    jugadores = LISTA_OFICIAL if jugadores is None else jugadores
    guardar_jugadores(bd, temporada, jugadores)
    return obtener_puntos(
        jornada,
        temporada,
        jugadores=jugadores,
        bd_url=URL_TESTS,
        cliente=web,
        ahora=DESPUES_DE_LA_JORNADA if ahora is None else ahora,
    )


def guardar_fila_sin_asociar(motor, temporada, jornada, nombre, equipo, puntos):
    with motor.begin() as conexion:
        conexion.execute(
            text(
                "INSERT INTO puntos (temporada, jornada, jugador_id, nombre, equipo, puntos)"
                " VALUES (:temporada, :jornada, NULL, :nombre, :equipo, :puntos)"
            ),
            {
                "temporada": temporada,
                "jornada": jornada,
                "nombre": nombre,
                "equipo": equipo,
                "puntos": puntos,
            },
        )


def filas_de(motor, temporada, jornada):
    with motor.connect() as conexion:
        filas = conexion.execute(
            text(
                "SELECT jugador_id, nombre, equipo, puntos FROM puntos"
                " WHERE temporada = :temporada AND jornada = :jornada"
                " ORDER BY jugador_id NULLS LAST, nombre"
            ),
            {"temporada": temporada, "jornada": jornada},
        )
        return [tuple(fila) for fila in filas]


def asociados_en_la_base(motor, temporada, jornada):
    return [
        (jugador_id, nombre, puntos)
        for jugador_id, nombre, _, puntos in filas_de(motor, temporada, jornada)
        if jugador_id is not None
    ]


def sin_asociar_en_la_base(motor, temporada, jornada):
    return [
        (nombre, equipo, puntos)
        for jugador_id, nombre, equipo, puntos in filas_de(motor, temporada, jornada)
        if jugador_id is None
    ]


def por_id(resultado):
    return {p["jugador_id"]: p for p in resultado["puntos"]}


def ficheros(carpeta):
    return [ruta for ruta in carpeta.rglob("*") if ruta.is_file()]


@pytest.mark.parametrize(
    "jornada, temporada, url",
    [
        pytest.param(8, 2026, url_puntos(2027, 8), id="jornada_8_de_2026"),
        pytest.param(12, 2025, url_puntos(2026, 12), id="jornada_12_de_2025"),
    ],
)
def test_pide_una_sola_vez_la_pagina_de_la_jornada_con_el_anio_en_que_acaba_la_temporada(
    bd, jornada, temporada, url
):
    web = FutbolFantasyFalso({url: PAGINA_J8})

    obtener(web, bd, jornada=jornada, temporada=temporada)

    assert web.urls == [url]


def test_cada_jugador_queda_con_el_id_y_el_nombre_oficial_y_sus_puntos_de_laliga_fantasy(bd):
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8})

    resultado = obtener(web, bd)

    puntos = por_id(resultado)
    assert puntos["100"] == {"jugador_id": "100", "nombre": "Adrián Niño", "puntos": 9}
    assert puntos["200"] == {"jugador_id": "200", "nombre": "Alfonso Herrero", "puntos": 6}


def test_con_dos_jugadores_del_mismo_equipo_con_el_mismo_apellido_cada_ficha_va_a_su_jugador(bd):
    html = pagina(fila("Niño", "adrian-nino", "9"), fila("Niño", "alex-nino", "1"))
    web = FutbolFantasyFalso({URL_J8_2026: html})

    resultado = obtener(web, bd, jugadores=[ALEX_NINO, *LISTA_OFICIAL])

    puntos = por_id(resultado)
    assert (puntos["100"]["puntos"], puntos["101"]["puntos"]) == (9, 1)


@pytest.mark.parametrize(
    "equipo_pagina, ficha, jugador",
    [
        pytest.param(
            "Celta",
            "lvaro-nunez",
            oficial("600", "Álvaro Núñez", "RC Celta de Vigo"),
            id="pierde_la_letra_acentuada_inicial",
        ),
        pytest.param(
            "Real Madrid",
            "arda-gler",
            oficial("601", "Arda Güler", "Real Madrid CF"),
            id="pierde_una_letra_acentuada_interior",
        ),
        pytest.param(
            "Getafe",
            "jesus-martinez-1",
            oficial("602", "Jesús Martínez", "Getafe CF"),
            id="acaba_en_numero_de_homonimo",
        ),
    ],
)
def test_una_ficha_escrita_distinta_que_la_lista_oficial_se_asocia_a_su_jugador(
    bd, equipo_pagina, ficha, jugador
):
    web = FutbolFantasyFalso(
        {URL_J8_2026: pagina_con(bloque(equipo_pagina, fila("X", ficha, "4")))}
    )

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, jugador])

    assert resultado["puntos"] == [
        {"jugador_id": jugador["id"], "nombre": jugador["nombre"], "puntos": 4}
    ]


def test_una_ficha_con_una_letra_no_acentuada_de_menos_queda_sin_asociar(bd):
    web = FutbolFantasyFalso({URL_J8_2026: pagina_con(bloque("Betis", fila("Marc", "marc", "3")))})
    marco = oficial("700", "Marco", "Real Betis Balompié")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, marco])

    assert (resultado["puntos"], resultado["sin_asociar"]) == (
        [],
        [{"nombre": "marc", "equipo": "Betis", "puntos": 3}],
    )


def test_una_ficha_con_un_nombre_de_mas_que_la_lista_oficial_se_asocia_a_su_jugador(bd):
    html = pagina_con(
        bloque("Betis", fila("Isco", "isco-alarcon", "18")),
        bloque("Barcelona", fila("Pedri", "pedri-gonzalez", "7")),
    )
    web = FutbolFantasyFalso({URL_J8_2026: html})
    isco = oficial("900", "Isco", "Real Betis Balompié")
    pedri = oficial("901", "Pedri", "FC Barcelona")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, isco, pedri])

    assert por_id(resultado) == {
        "900": {"jugador_id": "900", "nombre": "Isco", "puntos": 18},
        "901": {"jugador_id": "901", "nombre": "Pedri", "puntos": 7},
    }


def test_una_ficha_con_un_nombre_de_menos_que_la_lista_oficial_se_asocia_a_su_jugador(bd):
    web = FutbolFantasyFalso(
        {URL_J8_2026: pagina_con(bloque("Getafe", fila("Terrats", "terrats", "5")))}
    )
    terrats = oficial("910", "Ramón Terrats", "Getafe CF")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, terrats])

    assert resultado["puntos"] == [{"jugador_id": "910", "nombre": "Ramón Terrats", "puntos": 5}]


def test_una_ficha_que_contiene_el_nombre_oficial_no_se_asocia_si_el_nombre_corto_lo_contradice(
    bd,
):
    web = FutbolFantasyFalso(
        {URL_J8_2026: pagina_con(bloque("Málaga", fila("Céspedes", "andres-cespedes", "4")))}
    )
    andres = oficial("920", "Andrés", "Málaga CF")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, andres])

    assert (resultado["puntos"], resultado["sin_asociar"]) == (
        [],
        [{"nombre": "andres cespedes", "equipo": "Málaga", "puntos": 4}],
    )


def test_el_minuto_de_salida_no_impide_asociar_una_ficha_con_un_nombre_de_mas(bd):
    html = pagina_con(bloque("Betis", fila("Isco", "isco-alarcon", "18", cambio=("Salida", "75'"))))
    web = FutbolFantasyFalso({URL_J8_2026: html})
    isco = oficial("900", "Isco", "Real Betis Balompié")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, isco])

    assert resultado["puntos"] == [{"jugador_id": "900", "nombre": "Isco", "puntos": 18}]


def test_el_minuto_de_entrada_no_impide_asociar_una_ficha_con_un_nombre_de_menos(bd):
    html = pagina_con(bloque("Getafe", fila("Terrats", "terrats", "5", cambio=("Entrada", "61'"))))
    web = FutbolFantasyFalso({URL_J8_2026: html})
    terrats = oficial("910", "Ramón Terrats", "Getafe CF")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, terrats])

    assert resultado["puntos"] == [{"jugador_id": "910", "nombre": "Ramón Terrats", "puntos": 5}]


def test_con_minuto_de_entrada_el_nombre_corto_que_contradice_la_ficha_sigue_dejandola_sin_asociar(
    bd,
):
    html = pagina_con(
        bloque("Málaga", fila("Céspedes", "andres-cespedes", "4", cambio=("Entrada", "46'")))
    )
    web = FutbolFantasyFalso({URL_J8_2026: html})
    andres = oficial("920", "Andrés", "Málaga CF")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, andres])

    assert (resultado["puntos"], resultado["sin_asociar"]) == (
        [],
        [{"nombre": "andres cespedes", "equipo": "Málaga", "puntos": 4}],
    )


def test_una_ficha_con_un_nombre_de_menos_que_encaja_con_dos_jugadores_del_equipo_queda_sin_asociar(
    bd,
):
    web = FutbolFantasyFalso(
        {URL_J8_2026: pagina_con(bloque("Getafe", fila("Terrats", "terrats", "5")))}
    )
    ramon = oficial("910", "Ramón Terrats", "Getafe CF")
    pau = oficial("911", "Pau Terrats", "Getafe CF")

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, ramon, pau])

    assert (resultado["puntos"], resultado["sin_asociar"]) == (
        [],
        [{"nombre": "terrats", "equipo": "Getafe", "puntos": 5}],
    )


def test_con_dos_equipos_que_encajan_con_el_nombre_corto_cada_bloque_va_a_su_equipo(bd):
    html = pagina_con(
        bloque("Deportivo", fila("Lucas Pérez", "lucas-perez", "8")),
        bloque("Alavés", fila("Lucas Pérez", "lucas-perez", "2")),
    )
    web = FutbolFantasyFalso({URL_J8_2026: html})
    del_deportivo = oficial("800", "Lucas Pérez", "RC Deportivo A Coruña")
    del_alaves = oficial("801", "Lucas Pérez", "Deportivo Alavés")

    resultado = obtener(web, bd, jugadores=[del_alaves, del_deportivo, *LISTA_OFICIAL])

    puntos = por_id(resultado)
    assert (puntos["800"]["puntos"], puntos["801"]["puntos"]) == (8, 2)


def test_los_puntos_negativos_se_conservan(bd):
    web = FutbolFantasyFalso({URL_J8_2026: pagina(fila("Herrero", "alfonso-herrero", "-2"))})

    resultado = obtener(web, bd)

    assert por_id(resultado)["200"]["puntos"] == -2


def test_un_convocado_que_no_jugo_queda_con_cero_puntos(bd):
    web = FutbolFantasyFalso({URL_J8_2026: pagina(fila("Herrero", "alfonso-herrero", "-"))})

    resultado = obtener(web, bd)

    assert por_id(resultado)["200"]["puntos"] == 0


def test_un_jugador_que_no_esta_en_su_equipo_de_la_lista_oficial_queda_aparte(bd):
    html = pagina(fila("Niño", "adrian-nino", "9"), fila("Céspedes", "andres-cespedes", "-"))
    web = FutbolFantasyFalso({URL_J8_2026: html})
    cespedes_de_otro_equipo = {
        "id": "500",
        "nombre": "Andrés Céspedes",
        "posicion": "Pivote",
        "equipo": "Getafe CF",
        "equipos": ["Getafe CF"],
    }

    resultado = obtener(web, bd, jugadores=[*LISTA_OFICIAL, cespedes_de_otro_equipo])

    assert resultado["sin_asociar"] == [
        {"nombre": "andres cespedes", "equipo": "Málaga", "puntos": 0}
    ]
    assert "500" not in por_id(resultado)


# --- Guardado en la base ------------------------------------------------------------------------


def test_los_puntos_definitivos_dejan_en_la_base_cada_jugador_asociado_con_su_id_nombre_y_puntos(
    bd,
):
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8_CON_SIN_ASOCIAR})

    obtener(web, bd)

    assert asociados_en_la_base(bd, 2026, 8) == [
        ("100", "Adrián Niño", 9),
        ("200", "Alfonso Herrero", 6),
        ("300", "Isi Palazón", 5),
        ("400", "Mauro Arambarri", 3),
    ]


def test_los_puntos_definitivos_dejan_en_la_base_sin_jugador_la_fila_sin_asociar(bd):
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8_CON_SIN_ASOCIAR})

    obtener(web, bd)

    assert sin_asociar_en_la_base(bd, 2026, 8) == [("pablo ibanez", "Osasuna", 4)]


def test_los_puntos_definitivos_no_escriben_ningun_fichero(bd, tmp_path):
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8_CON_SIN_ASOCIAR})

    obtener(web, bd)

    assert ficheros(tmp_path) == []


def test_con_los_puntos_de_la_jornada_en_la_base_obtenerlos_de_nuevo_no_hace_ninguna_peticion(bd):
    obtener(FutbolFantasyFalso({URL_J8_2026: PAGINA_J8_CON_SIN_ASOCIAR}), bd)
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8_CON_SIN_ASOCIAR})

    obtener(web, bd)

    assert web.urls == []


def test_con_los_puntos_en_la_base_obtenerlos_de_nuevo_devuelve_los_mismos_como_definitivos(bd):
    primera = obtener(FutbolFantasyFalso({URL_J8_2026: PAGINA_J8_CON_SIN_ASOCIAR}), bd)

    segunda = obtener(FutbolFantasyFalso({}), bd)

    assert (por_id(segunda), segunda["sin_asociar"], segunda["provisional"]) == (
        por_id(primera),
        primera["sin_asociar"],
        False,
    )


def test_los_puntos_de_la_misma_jornada_de_otra_temporada_no_evitan_la_descarga(bd):
    guardar_fila_sin_asociar(bd, 2025, 8, "pablo ibanez", "Osasuna", 4)
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8})

    obtener(web, bd)

    assert web.urls == [URL_J8_2026]


def test_un_fichero_de_puntos_de_la_jornada_con_la_base_vacia_no_evita_la_descarga(bd, tmp_path):
    guardado = {
        "puntos": [{"jugador_id": "100", "nombre": "Adrián Niño", "puntos": 7}],
        "sin_asociar": [],
    }
    carpeta = tmp_path / "datos" / "2026" / "j08"
    carpeta.mkdir(parents=True)
    (carpeta / "puntos.json").write_text(json.dumps(guardado), encoding="utf-8")
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8})

    obtener(web, bd)

    assert web.urls == [URL_J8_2026]


def test_antes_de_tres_dias_desde_el_ultimo_partido_los_puntos_son_provisionales(bd):
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8})

    resultado = obtener(web, bd, ahora=datetime(2026, 10, 15, 20, 59, tzinfo=MADRID))

    assert resultado["provisional"] is True


def test_los_puntos_provisionales_no_dejan_ninguna_fila_de_la_jornada_en_la_base(bd):
    html = (
        "<html><body>"
        + partido(
            "Martes, 20 de octubre del 2026",
            bloque("Málaga", fila("Niño", "adrian-nino", "9")),
            jornada=3,
        )
        + "</body></html>"
    )
    web = FutbolFantasyFalso({url_puntos(2027, 3): html})

    obtener(web, bd, jornada=3, ahora=datetime(2026, 10, 21, 12, 0, tzinfo=MADRID))

    assert filas_de(bd, 2026, 3) == []


def test_a_los_tres_dias_del_ultimo_partido_los_puntos_son_definitivos_y_se_guardan(bd):
    web = FutbolFantasyFalso({URL_J8_2026: PAGINA_J8})

    resultado = obtener(web, bd, ahora=datetime(2026, 10, 15, 21, 0, tzinfo=MADRID))

    guardados = [jugador_id for jugador_id, _, _ in asociados_en_la_base(bd, 2026, 8)]
    assert (resultado["provisional"], guardados) == (False, ["100", "200", "300", "400"])


@pytest.mark.parametrize(
    "jornada, pagina_web",
    [
        pytest.param(8, 500, id="codigo_distinto_de_200"),
        pytest.param(8, ConnectionError("sin conexión"), id="error_de_red"),
        pytest.param(12, PAGINA_SIN_JUGADORES, id="pagina_sin_jugadores"),
    ],
)
def test_si_no_se_obtienen_puntos_el_error_nombra_la_jornada_y_la_temporada(
    bd, jornada, pagina_web
):
    web = FutbolFantasyFalso({url_puntos(2027, jornada): pagina_web})

    with pytest.raises(ErrorPuntos, match=rf"(?s)(?=.*\b{jornada}\b)(?=.*\b2026\b)"):
        obtener(web, bd, jornada=jornada)


def test_si_la_pagina_no_tiene_jugadores_no_se_guarda_ninguna_fila_de_la_jornada(bd):
    web = FutbolFantasyFalso({url_puntos(2027, 12): PAGINA_SIN_JUGADORES})

    with pytest.raises(ErrorPuntos):
        obtener(web, bd, jornada=12)

    assert filas_de(bd, 2026, 12) == []
