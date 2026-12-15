import json
import os
from datetime import date

import pytest
from sqlalchemy import create_engine, text

from fantasy_copilot.comandos import main

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not URL_TESTS, reason="FANTASY_BD_TESTS_URL no está definida: se saltan los tests de base"
)

TABLAS = (
    "jugador",
    "jornada",
    "video",
    "transcripcion",
    "insight",
    "nombre_eliminado",
    "puntos",
    "trozo",
)


@pytest.fixture
def motor(tmp_path, monkeypatch):
    """La base de tests vacía al empezar y al terminar cada test."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FANTASY_BD_URL", URL_TESTS)
    motor = create_engine(URL_TESTS)

    def vaciar():
        with motor.begin() as conexion:
            conexion.execute(text("DROP SCHEMA public CASCADE"))
            conexion.execute(text("CREATE SCHEMA public"))

    vaciar()
    yield motor
    vaciar()
    motor.dispose()


@pytest.fixture
def bd(motor):
    assert main(["migrar"]) == 0
    return motor


def escribir(ruta, contenido):
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(contenido, ensure_ascii=False), encoding="utf-8")


def fuente(video_id, chunk, canal="carrasco", titulo="Jornada 8", fecha="2026-10-20"):
    return {
        "canal": canal,
        "video_id": video_id,
        "titulo": titulo,
        "fecha": fecha,
        "jornada": 8,
        "temporada": 2026,
        "url": f"https://youtube.com/watch?v={video_id}",
        "chunk": chunk,
    }


def insight(jugador, fuente_):
    return {
        "jugador": jugador,
        "accion": "alinear",
        "confianza": 0.8,
        "razon_corta": "En racha",
        "criterios": {
            "forma_actual": "buena",
            "dinamica_equipo": "gana",
            "calendario_rival": "fácil",
            "prediccion_puntos": "alta",
        },
        "quote_original": f"{jugador} es fijo",
        "fuente": fuente_,
    }


def normalizado(original, oficial, jugador_id, equipo, posicion):
    return {
        **original,
        "jugador": oficial,
        "jugador_id": jugador_id,
        "equipo": equipo,
        "posicion": posicion,
        "nombre_transcrito": original["jugador"],
    }


def transcripcion(video_id, estado):
    return {
        "canal": "carrasco",
        "video_id": video_id,
        "titulo": f"Jornada 8 {video_id}",
        "fecha": "2026-10-20",
        "jornada": 8,
        "temporada": 2026,
        "url": f"https://youtube.com/watch?v={video_id}",
        "estado": estado,
        "motivo": None if estado == "ok" else "sin subtítulos",
        "transcripcion_cruda": "Rafiña es fijo" if estado == "ok" else None,
        "fragmentos": (
            [{"texto": "Rafiña es fijo", "inicio": 0.0, "duracion": 2.0}] if estado == "ok" else []
        ),
    }


@pytest.fixture
def datos(tmp_path, monkeypatch):
    """Directorio de datos con la jornada 8 de 2026 ingerida en JSON."""
    raiz = tmp_path / "datos"
    monkeypatch.setenv("FANTASY_DATOS_DIR", str(raiz))

    escribir(
        raiz / "jugadores_2026.json",
        [
            {
                "id": "1",
                "nombre": "Raphinha",
                "posicion": "Delantero",
                "equipo": "FC Barcelona",
                "equipos": ["FC Barcelona"],
            },
            {
                "id": "2",
                "nombre": "Vinícius Júnior",
                "posicion": "Delantero",
                "equipo": "Real Madrid",
                "equipos": ["Real Madrid"],
            },
            {
                "id": "3",
                "nombre": "Budimir",
                "posicion": "Delantero",
                "equipo": "Osasuna",
                "equipos": ["Osasuna"],
            },
        ],
    )
    escribir(raiz / "transcripciones" / "aaa.json", transcripcion("aaa", "ok"))
    escribir(raiz / "transcripciones" / "bbb.json", transcripcion("bbb", "no_disponible"))

    rafinha = insight("Rafiña", fuente("aaa", 0))
    vini = insight("Vini", fuente("aaa", 0))
    fulanito = insight(
        "Fulanito",
        fuente("ccc", None, canal="laliga_tips", titulo="Consejos J8", fecha="2026-10-18"),
    )
    jornada = raiz / "2026" / "j08"
    escribir(
        jornada / "insights.json",
        {
            "insights": [rafinha, vini, fulanito],
            "procesados": [{"video_id": "aaa", "chunk": 0}, {"video_id": "ccc", "chunk": None}],
            "fallidos": [{"video_id": "aaa", "chunk": 1, "motivo": "error_api"}],
        },
    )
    escribir(
        jornada / "insights_normalizados.json",
        [
            normalizado(rafinha, "Raphinha", "1", "FC Barcelona", "Delantero"),
            normalizado(vini, "Vinícius Júnior", "2", "Real Madrid", "Delantero"),
        ],
    )
    escribir(
        jornada / "nombres_eliminados.json",
        [{"nombre": "Fulanito", "quote": "Fulanito es fijo", "motivo": "sin_coincidencia"}],
    )
    escribir(
        jornada / "puntos.json",
        {
            "puntos": [
                {"jugador_id": "1", "nombre": "Raphinha", "puntos": 9},
                {"jugador_id": "2", "nombre": "Vinícius Júnior", "puntos": 2},
            ],
            "sin_asociar": [{"nombre": "Pablo Ibanez", "equipo": "Osasuna", "puntos": 4}],
        },
    )
    return raiz


def cifras(motor):
    with motor.connect() as conexion:
        return {
            tabla: conexion.execute(text(f"SELECT count(*) FROM {tabla}")).scalar_one()
            for tabla in TABLAS
        }


def filas(motor, consulta):
    with motor.connect() as conexion:
        return [tuple(fila) for fila in conexion.execute(text(consulta))]


def test_importar_la_jornada_ingerida_deja_en_la_base_cada_cosa_una_vez(bd, datos):
    codigo = main(["importar"])

    assert codigo == 0
    resultado = cifras(bd)
    del resultado["trozo"]
    assert resultado == {
        "jugador": 3,
        "jornada": 1,
        "video": 3,
        "transcripcion": 2,
        "insight": 3,
        "nombre_eliminado": 1,
        "puntos": 3,
    }


def test_el_video_sin_transcripcion_toma_sus_datos_de_la_fuente_de_su_insight(bd, datos):
    main(["importar"])

    video = filas(bd, "SELECT canal, titulo, fecha, url FROM video WHERE video_id = 'ccc'")

    assert video == [
        ("laliga_tips", "Consejos J8", date(2026, 10, 18), "https://youtube.com/watch?v=ccc")
    ]


def test_el_insight_normalizado_guarda_el_jugador_oficial_y_el_nombre_transcrito(bd, datos):
    main(["importar"])

    assert filas(
        bd,
        "SELECT nombre_transcrito, jugador_id FROM insight"
        " WHERE video_id = 'aaa' ORDER BY nombre_transcrito",
    ) == [("Rafiña", "1"), ("Vini", "2")]


def test_el_insight_que_no_se_normalizo_queda_sin_jugador(bd, datos):
    main(["importar"])

    insights = filas(bd, "SELECT nombre_transcrito, jugador_id FROM insight WHERE video_id = 'ccc'")

    assert insights == [("Fulanito", None)]


def test_los_trozos_quedan_como_procesados_o_fallidos_con_su_motivo(bd, datos):
    main(["importar"])

    assert filas(
        bd, "SELECT chunk, estado, motivo FROM trozo WHERE video_id = 'aaa' ORDER BY chunk"
    ) == [(0, "procesado", None), (1, "fallido", "error_api")]


def test_un_trozo_con_chunk_nulo_se_guarda_sin_numero_de_trozo(bd, datos):
    main(["importar"])

    assert filas(bd, "SELECT chunk, estado FROM trozo WHERE video_id = 'ccc'") == [
        (None, "procesado")
    ]


def test_los_puntos_sin_asociar_quedan_en_su_jornada_sin_jugador(bd, datos):
    main(["importar"])

    assert filas(
        bd,
        "SELECT temporada, jornada, jugador_id, nombre, equipo, puntos FROM puntos"
        " WHERE jugador_id IS NULL",
    ) == [(2026, 8, None, "Pablo Ibanez", "Osasuna", 4)]


def test_importar_dos_veces_deja_las_mismas_cifras_que_una(bd, datos):
    main(["importar"])
    primera = cifras(bd)

    codigo = main(["importar"])

    assert codigo == 0
    assert cifras(bd) == primera


DAÑADOS = pytest.mark.parametrize(
    "contenido", ["{no es json", json.dumps({"insights": 3})], ids=["no_json", "insights_no_lista"]
)


@DAÑADOS
def test_un_fichero_danado_termina_con_error_que_lo_nombra(bd, datos, contenido, capsys):
    danado = datos / "2026" / "j03" / "insights.json"
    danado.parent.mkdir(parents=True)
    danado.write_text(contenido, encoding="utf-8")

    codigo = main(["importar"])

    lineas = capsys.readouterr().err.splitlines()
    errores = [linea for linea in lineas if linea.startswith("Error:")]
    assert codigo == 1
    assert any(os.path.join("2026", "j03", "insights.json") in linea for linea in errores)


@DAÑADOS
def test_un_fichero_danado_no_importa_nada_ni_de_los_ficheros_correctos(bd, datos, contenido):
    danado = datos / "2026" / "j03" / "insights.json"
    danado.parent.mkdir(parents=True)
    danado.write_text(contenido, encoding="utf-8")

    main(["importar"])

    assert set(cifras(bd).values()) == {0}


def test_sin_migrar_la_base_termina_con_error_que_pide_ejecutar_migrar(motor, datos, capsys):
    codigo = main(["importar"])

    err = capsys.readouterr().err
    errores = [linea for linea in err.splitlines() if linea.startswith("Error:")]
    assert codigo == 1
    assert any("fantasy-copilot migrar" in linea for linea in errores)
    assert "Traceback" not in err
