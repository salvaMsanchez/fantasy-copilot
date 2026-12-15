import json
import os
from dataclasses import dataclass

import pytest
from sqlalchemy import MetaData, Table, text

from fantasy_copilot.jugadores import ErrorTransfermarkt, extraer_jugadores, obtener_jugadores

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()
BASE = "https://www.transfermarkt.es"

BELLINGHAM = {
    "id": "581678",
    "nombre": "Jude Bellingham",
    "posicion": "Mediocentro ofensivo",
    "equipo": "Real Madrid",
}
MBAPPE = {
    "id": "342229",
    "nombre": "Kylian Mbappé",
    "posicion": "Delantero centro",
    "equipo": "Real Madrid",
}
ARAMBARRI = {
    "id": "256178",
    "nombre": "Mauro Arambarri",
    "posicion": "Pivote",
    "equipo": "Getafe CF",
}
LISTA_DE_LA_TEMPORADA = [
    {**BELLINGHAM, "equipos": ["Real Madrid"]},
    {**MBAPPE, "equipos": ["Real Madrid"]},
    {**ARAMBARRI, "equipos": ["Getafe CF"]},
]

PLANTILLA_REAL_MADRID = """
<table class="items"><tbody>
  <tr>
    <td class="posrela">
      <table class="inline-table">
        <tr><td rowspan="2"><img src="x.png"></td><td class="hauptlink"><a href="/jude-bellingham/profil/spieler/581678">Jude Bellingham</a></td></tr>
        <tr><td>Mediocentro ofensivo</td></tr>
      </table>
    </td>
  </tr>
  <tr>
    <td class="posrela">
      <table class="inline-table">
        <tr><td rowspan="2"><img src="y.png"></td><td class="hauptlink"><a href="/kylian-mbappe/profil/spieler/342229">Kylian Mbappé</a></td></tr>
        <tr><td>Delantero centro</td></tr>
      </table>
    </td>
  </tr>
</tbody></table>
"""  # noqa: E501


def fila(ruta, nombre, posicion="Pivote"):
    celda_posicion = "" if posicion is None else f"<tr><td>{posicion}</td></tr>"
    return f"""
  <tr>
    <td class="posrela">
      <table class="inline-table">
        <tr><td rowspan="2"><img src="x.png"></td><td class="hauptlink"><a href="{ruta}">{nombre}</a></td></tr>
        {celda_posicion}
      </table>
    </td>
  </tr>"""  # noqa: E501


def plantilla(*filas):
    return f'<table class="items"><tbody>{"".join(filas)}</tbody></table>'


PLANTILLA_GETAFE = plantilla(fila("/mauro-arambarri/profil/spieler/256178", "Mauro Arambarri"))


def url_liga(temporada):
    return f"{BASE}/laliga/startseite/wettbewerb/ES1/plus/?saison_id={temporada}"


def url_real_madrid(temporada):
    return f"{BASE}/real-madrid/kader/verein/418/saison_id/{temporada}"


def url_getafe(temporada):
    return f"{BASE}/getafe-cf/kader/verein/3709/saison_id/{temporada}"


def pagina_liga(temporada):
    return f"""
<table class="items"><tbody>
  <tr><td class="hauptlink"><a href="/real-madrid/startseite/verein/418/saison_id/{temporada}">Real Madrid</a></td></tr>
  <tr><td class="hauptlink"><a href="/getafe-cf/startseite/verein/3709/saison_id/{temporada}">Getafe CF</a></td></tr>
</tbody></table>
"""  # noqa: E501


def paginas(temporada):
    return {
        url_liga(temporada): pagina_liga(temporada),
        url_real_madrid(temporada): PLANTILLA_REAL_MADRID,
        url_getafe(temporada): PLANTILLA_GETAFE,
    }


@dataclass
class Respuesta:
    status_code: int
    text: str


class TransfermarktFalso:
    """Sustituye al cliente HTTP y a la espera. Cada página es un HTML, un código o un error."""

    def __init__(self, paginas):
        self.paginas = paginas
        self.eventos = []

    def get(self, url, headers=None, **_):
        self.eventos.append(("get", url, dict(headers or {})))
        pagina = self.paginas.get(url, 404)
        if isinstance(pagina, Exception):
            raise pagina
        if isinstance(pagina, int):
            return Respuesta(pagina, "")
        return Respuesta(200, pagina)

    def esperar(self, segundos):
        self.eventos.append(("esperar", segundos))

    @property
    def urls(self):
        return [evento[1] for evento in self.eventos if evento[0] == "get"]


@pytest.fixture
def bd(base_migrada, tmp_path, monkeypatch):
    """La base de tests migrada y vacía; el directorio de trabajo y el de datos, en `tmp_path`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_DATOS_DIR", str(tmp_path / "datos"))
    return base_migrada


def obtener(temporada, web):
    return obtener_jugadores(temporada, bd_url=URL_TESTS, cliente=web, esperar=web.esperar)


def ficheros(carpeta):
    return [ruta for ruta in carpeta.rglob("*") if ruta.is_file()]


def guardar(motor, temporada, jugador):
    with motor.begin() as conexion:
        tabla = Table("jugador", MetaData(), autoload_with=conexion)
        conexion.execute(tabla.insert().values(temporada=temporada, **jugador))


def jugadores_en_la_base(motor, temporada):
    with motor.connect() as conexion:
        filas = conexion.execute(
            text(
                "SELECT temporada, id, nombre, posicion, equipo, equipos FROM jugador"
                " WHERE temporada = :temporada ORDER BY id"
            ),
            {"temporada": temporada},
        )
        return [tuple(fila) for fila in filas]


def por_id(jugadores):
    return sorted(jugadores, key=lambda jugador: jugador["id"])


def test_de_la_pagina_de_plantilla_se_obtienen_los_jugadores_con_su_identificador():
    assert extraer_jugadores(PLANTILLA_REAL_MADRID, "Real Madrid") == [BELLINGHAM, MBAPPE]


def test_una_fila_de_cabecera_no_produce_ningun_jugador():
    html = plantilla(
        "<tr><th>Jugador</th></tr>",
        fila("/mauro-arambarri/profil/spieler/256178", "Mauro Arambarri"),
    )

    assert extraer_jugadores(html, "Getafe CF") == [ARAMBARRI]


def test_una_fila_cuyo_enlace_no_es_un_perfil_de_jugador_se_ignora():
    html = plantilla(
        fila("/getafe-cf/startseite/verein/3709", "Getafe CF"),
        fila("/mauro-arambarri/profil/spieler/256178", "Mauro Arambarri"),
    )

    assert extraer_jugadores(html, "Getafe CF") == [ARAMBARRI]


@pytest.mark.parametrize(
    "posicion",
    [pytest.param(None, id="sin_fila_de_posicion"), pytest.param("  ", id="celda_vacia")],
)
def test_un_jugador_sin_posicion_se_devuelve_con_posicion_nula(posicion):
    html = plantilla(fila("/mauro-arambarri/profil/spieler/256178", "Mauro Arambarri", posicion))

    assert extraer_jugadores(html, "Getafe CF") == [{**ARAMBARRI, "posicion": None}]


def test_dos_jugadores_con_el_mismo_nombre_y_distinto_identificador_se_conservan():
    html = plantilla(
        fila("/gonzalo-garcia/profil/spieler/111", "Gonzalo García"),
        fila("/gonzalo-garcia/profil/spieler/222", "Gonzalo García"),
    )

    jugadores = extraer_jugadores(html, "Real Madrid")

    assert [(j["id"], j["nombre"]) for j in jugadores] == [
        ("111", "Gonzalo García"),
        ("222", "Gonzalo García"),
    ]


def test_un_identificador_repetido_en_la_pagina_se_devuelve_una_sola_vez():
    html = plantilla(
        fila("/gonzalo-garcia/profil/spieler/111", "Gonzalo García"),
        fila("/gonzalo-garcia/profil/spieler/111", "Gonzalo García"),
    )

    jugadores = extraer_jugadores(html, "Real Madrid")

    assert [j["id"] for j in jugadores] == ["111"]


def test_devuelve_los_jugadores_de_todos_los_equipos_de_la_liga(bd):
    web = TransfermarktFalso(paginas(2026))

    jugadores = obtener(2026, web)

    assert jugadores == LISTA_DE_LA_TEMPORADA


@pytest.mark.parametrize("temporada", [2025, 2026])
def test_la_pagina_de_la_liga_se_consulta_con_la_temporada_pedida(bd, temporada):
    web = TransfermarktFalso(paginas(temporada))

    obtener(temporada, web)

    assert web.urls[0] == url_liga(temporada)


def test_con_la_base_vacia_guarda_en_la_base_cada_jugador_de_la_temporada(bd):
    web = TransfermarktFalso(paginas(2026))

    obtener(2026, web)

    assert jugadores_en_la_base(bd, 2026) == [
        (2026, j["id"], j["nombre"], j["posicion"], j["equipo"], j["equipos"])
        for j in por_id(LISTA_DE_LA_TEMPORADA)
    ]


def test_con_la_base_vacia_no_escribe_el_fichero_de_la_temporada(bd, tmp_path):
    web = TransfermarktFalso(paginas(2026))

    obtener(2026, web)

    assert ficheros(tmp_path) == []


def test_con_la_lista_en_la_base_obtenerla_de_nuevo_no_hace_ninguna_peticion(bd):
    obtener(2026, TransfermarktFalso(paginas(2026)))
    web = TransfermarktFalso(paginas(2026))

    obtener(2026, web)

    assert web.urls == []


def test_con_la_lista_en_la_base_obtenerla_de_nuevo_devuelve_los_mismos_jugadores(bd):
    primera = obtener(2026, TransfermarktFalso(paginas(2026)))

    segunda = obtener(2026, TransfermarktFalso({}))

    assert por_id(segunda) == por_id(primera)


def test_los_equipos_de_un_jugador_de_la_base_vuelven_en_el_mismo_orden(bd):
    jugador = {**ARAMBARRI, "equipo": "Getafe", "equipos": ["Getafe", "Real Madrid"]}
    guardar(bd, 2026, jugador)

    jugadores = obtener(2026, TransfermarktFalso({}))

    assert [j["equipos"] for j in jugadores if j["id"] == ARAMBARRI["id"]] == [
        ["Getafe", "Real Madrid"]
    ]


def test_con_solo_la_lista_de_2025_en_la_base_la_de_2026_se_descarga_sin_jugadores_de_2025(bd):
    guardar(bd, 2025, {"id": "999", "nombre": "De 2025", "posicion": None, "equipo": "Getafe CF"})

    jugadores = obtener(2026, TransfermarktFalso(paginas(2026)))

    assert por_id(jugadores) == por_id(LISTA_DE_LA_TEMPORADA)


def test_un_fichero_de_la_temporada_con_la_base_vacia_no_se_usa(bd, tmp_path):
    guardado = [{"id": "999", "nombre": "Ya Guardado", "posicion": None, "equipo": "Getafe CF"}]
    fichero = tmp_path / "datos" / "jugadores_2026.json"
    fichero.parent.mkdir(parents=True)
    fichero.write_text(json.dumps(guardado), encoding="utf-8")

    jugadores = obtener(2026, TransfermarktFalso(paginas(2026)))

    assert por_id(jugadores) == por_id(LISTA_DE_LA_TEMPORADA)


def test_si_la_pagina_de_un_equipo_responde_503_el_error_nombra_al_equipo(bd):
    web = TransfermarktFalso({**paginas(2025), url_getafe(2025): 503})

    with pytest.raises(ErrorTransfermarkt, match="Getafe CF"):
        obtener(2025, web)


def test_si_la_pagina_de_un_equipo_da_error_de_red_el_error_nombra_al_equipo(bd):
    web = TransfermarktFalso({**paginas(2025), url_getafe(2025): ConnectionError("sin conexión")})

    with pytest.raises(ErrorTransfermarkt, match="Getafe CF"):
        obtener(2025, web)


def test_si_la_pagina_de_la_liga_falla_el_error_nombra_la_liga(bd):
    web = TransfermarktFalso({**paginas(2025), url_liga(2025): 500})

    with pytest.raises(ErrorTransfermarkt, match="(?i)laliga"):
        obtener(2025, web)


def test_si_falla_el_segundo_equipo_la_base_queda_sin_jugadores_de_esa_temporada(bd):
    web = TransfermarktFalso({**paginas(2025), url_getafe(2025): 503})

    with pytest.raises(ErrorTransfermarkt):
        obtener(2025, web)

    assert jugadores_en_la_base(bd, 2025) == []


def test_tras_fallar_el_segundo_equipo_la_siguiente_vez_se_descarga_la_lista_entera(bd):
    with pytest.raises(ErrorTransfermarkt):
        obtener(2025, TransfermarktFalso({**paginas(2025), url_getafe(2025): 503}))
    web = TransfermarktFalso(paginas(2025))

    obtener(2025, web)

    assert sorted(web.urls) == sorted(paginas(2025))


LIGA_SIN_EQUIPOS = "<html><body>Acceso denegado</body></html>"
PLANTILLA_SIN_JUGADORES = '<table class="items"><tbody></tbody></table>'


def test_si_la_pagina_de_la_liga_no_contiene_equipos_el_error_nombra_la_liga(bd):
    web = TransfermarktFalso({**paginas(2025), url_liga(2025): LIGA_SIN_EQUIPOS})

    with pytest.raises(ErrorTransfermarkt, match="LaLiga"):
        obtener(2025, web)


def test_si_la_plantilla_de_un_equipo_no_contiene_jugadores_el_error_nombra_al_equipo(bd):
    web = TransfermarktFalso({**paginas(2025), url_getafe(2025): PLANTILLA_SIN_JUGADORES})

    with pytest.raises(ErrorTransfermarkt, match="Getafe CF"):
        obtener(2025, web)


def test_todas_las_peticiones_llevan_user_agent_de_navegador(bd):
    web = TransfermarktFalso(paginas(2026))

    obtener(2026, web)

    agentes = [
        {clave.lower(): valor for clave, valor in evento[2].items()}.get("user-agent", "")
        for evento in web.eventos
        if evento[0] == "get"
    ]
    assert len(agentes) == 3
    assert all("Mozilla" in agente for agente in agentes)


def test_entre_la_peticion_de_un_equipo_y_la_del_siguiente_se_espera_un_segundo(bd):
    web = TransfermarktFalso(paginas(2026))

    obtener(2026, web)

    pasos = [evento[:2] for evento in web.eventos]
    primero = pasos.index(("get", url_real_madrid(2026)))
    segundo = pasos.index(("get", url_getafe(2026)))
    espera = sum(paso[1] for paso in pasos[primero:segundo] if paso[0] == "esperar")
    assert espera >= 1


RUTAS_DE_EQUIPO = {
    "FC Barcelona": "fc-barcelona/{}/verein/131",
    "Girona FC": "girona-fc/{}/verein/12321",
}
RUTA_TER_STEGEN = "/marc-ter-stegen/profil/spieler/74857"
FILA_TER_STEGEN = fila(RUTA_TER_STEGEN, "Marc ter Stegen", "Portero")


def web_con_plantillas(temporada, plantillas):
    """La página de la liga lista los equipos en el orden del diccionario `plantillas`."""
    enlaces, paginas_web = [], {}
    for equipo, html in plantillas.items():
        ruta = f"{RUTAS_DE_EQUIPO[equipo]}/saison_id/{temporada}"
        inicio = ruta.format("startseite")
        enlaces.append(f'<tr><td class="hauptlink"><a href="/{inicio}">{equipo}</a></td></tr>')
        paginas_web[f"{BASE}/{ruta.format('kader')}"] = html
    paginas_web[url_liga(temporada)] = (
        f'<table class="items"><tbody>{"".join(enlaces)}</tbody></table>'
    )
    return TransfermarktFalso(paginas_web)


def test_un_jugador_en_dos_plantillas_aparece_una_sola_vez_con_sus_dos_equipos(bd):
    web = web_con_plantillas(
        2025,
        {"FC Barcelona": plantilla(FILA_TER_STEGEN), "Girona FC": plantilla(FILA_TER_STEGEN)},
    )

    jugadores = obtener(2025, web)

    assert jugadores == [
        {
            "id": "74857",
            "nombre": "Marc ter Stegen",
            "posicion": "Portero",
            "equipo": "FC Barcelona",
            "equipos": ["FC Barcelona", "Girona FC"],
        }
    ]


def test_los_equipos_de_un_jugador_siguen_el_orden_de_la_pagina_de_la_liga(bd):
    web = web_con_plantillas(
        2025,
        {"Girona FC": plantilla(FILA_TER_STEGEN), "FC Barcelona": plantilla(FILA_TER_STEGEN)},
    )

    jugadores = obtener(2025, web)

    assert [(j["equipo"], j["equipos"]) for j in jugadores] == [
        ("Girona FC", ["Girona FC", "FC Barcelona"])
    ]


def test_el_jugador_repetido_ocupa_el_lugar_de_su_primera_aparicion(bd):
    web = web_con_plantillas(
        2025,
        {
            "FC Barcelona": plantilla(FILA_TER_STEGEN, fila("/cien/profil/spieler/100", "Cien")),
            "Girona FC": plantilla(
                fila("/doscientos/profil/spieler/200", "Doscientos"),
                FILA_TER_STEGEN,
                fila("/trescientos/profil/spieler/300", "Trescientos"),
            ),
        },
    )

    jugadores = obtener(2025, web)

    assert [j["id"] for j in jugadores] == ["74857", "100", "200", "300"]


def test_el_nombre_y_la_posicion_de_un_jugador_repetido_son_los_de_su_primera_plantilla(bd):
    web = web_con_plantillas(
        2025,
        {
            "FC Barcelona": plantilla(FILA_TER_STEGEN),
            "Girona FC": plantilla(fila(RUTA_TER_STEGEN, "M. ter Stegen", None)),
        },
    )

    jugadores = obtener(2025, web)

    assert [(j["nombre"], j["posicion"]) for j in jugadores] == [("Marc ter Stegen", "Portero")]


def test_la_base_guarda_al_jugador_repetido_una_sola_vez_con_sus_dos_equipos(bd):
    web = web_con_plantillas(
        2025,
        {"FC Barcelona": plantilla(FILA_TER_STEGEN), "Girona FC": plantilla(FILA_TER_STEGEN)},
    )

    obtener(2025, web)

    assert jugadores_en_la_base(bd, 2025) == [
        (2025, "74857", "Marc ter Stegen", "Portero", "FC Barcelona", ["FC Barcelona", "Girona FC"])
    ]
