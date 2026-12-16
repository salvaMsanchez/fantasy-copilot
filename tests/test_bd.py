import os
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, Table, create_engine, inspect, text
from sqlalchemy.exc import DataError, IntegrityError

import fantasy_copilot.bd
from fantasy_copilot.comandos import main

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()

TABLAS = {
    "jugador",
    "alias",
    "jornada",
    "video",
    "transcripcion",
    "trozo",
    "insight",
    "nombre_eliminado",
    "puntos",
}

VIDEO_ID = "abc123"

requiere_bd = pytest.mark.skipif(
    not URL_TESTS, reason="FANTASY_BD_TESTS_URL no está definida: se saltan los tests de base"
)


@pytest.fixture(autouse=True)
def directorio_vacio(tmp_path, monkeypatch):
    """Sin `.env` ni `alembic.ini` en el directorio de trabajo."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def motor():
    """La base de tests vacía al empezar y al terminar cada test."""
    motor = create_engine(URL_TESTS)

    def vaciar():
        with motor.begin() as conexion:
            conexion.execute(text("DROP SCHEMA public CASCADE"))
            conexion.execute(text("CREATE SCHEMA public"))

    vaciar()
    yield motor
    vaciar()
    motor.dispose()


def migrar(monkeypatch, url):
    monkeypatch.setenv("FANTASY_BD_URL", url)
    return main(["migrar"])


@pytest.fixture
def bd(motor, monkeypatch):
    assert migrar(monkeypatch, URL_TESTS) == 0
    return motor


def insertar(motor, tabla, **valores):
    with motor.begin() as conexion:
        reflejada = Table(tabla, MetaData(), autoload_with=conexion)
        conexion.execute(reflejada.insert().values(**valores))


def jugador(motor, temporada=2026, id="68290"):
    insertar(
        motor,
        "jugador",
        temporada=temporada,
        id=id,
        nombre="Raphinha",
        posicion="Delantero",
        equipo="FC Barcelona",
        equipos=["FC Barcelona"],
    )


def video(motor):
    insertar(motor, "jornada", temporada=2026, numero=12)
    insertar(
        motor,
        "video",
        video_id=VIDEO_ID,
        canal="carrasco",
        titulo="Jornada 12",
        fecha=date(2026, 11, 5),
        url=f"https://youtube.com/watch?v={VIDEO_ID}",
        temporada=2026,
        jornada=12,
    )


def insight(motor, video_id=VIDEO_ID, **cambios):
    insertar(
        motor,
        "insight",
        video_id=video_id,
        chunk=0,
        nombre_transcrito="Rafiña",
        accion="alinear",
        confianza=0.9,
        razon_corta="En racha",
        quote_original="Rafiña es fijo esta jornada",
        **cambios,
    )


def insight_con_embedding(motor, dimensiones):
    vector = "[" + ",".join(["0.1"] * dimensiones) + "]"
    with motor.begin() as conexion:
        conexion.execute(
            text(
                "INSERT INTO insight (video_id, chunk, nombre_transcrito, accion, confianza,"
                " razon_corta, quote_original, embedding, modelo_embedding)"
                " VALUES (:video_id, 0, 'Rafiña', 'alinear', 0.9, 'En racha', 'Es fijo',"
                " CAST(:embedding AS vector), 'text-embedding-3-small')"
            ),
            {"video_id": VIDEO_ID, "embedding": vector},
        )


@requiere_bd
def test_migrar_sobre_una_base_vacia_crea_todas_las_tablas_del_esquema(motor, monkeypatch):
    codigo = migrar(monkeypatch, URL_TESTS)

    assert codigo == 0
    assert TABLAS <= set(inspect(motor).get_table_names())


@requiere_bd
def test_un_segundo_migrar_termina_bien_y_conserva_los_datos_guardados(bd, monkeypatch):
    jugador(bd)

    codigo = migrar(monkeypatch, URL_TESTS)

    assert codigo == 0
    with bd.connect() as conexion:
        jugadores = conexion.execute(text("SELECT temporada, id FROM jugador")).all()
    assert [tuple(fila) for fila in jugadores] == [(2026, "68290")]


def test_sin_conexion_con_la_base_termina_con_error_que_lo_dice(monkeypatch, capsys):
    codigo = migrar(monkeypatch, "postgresql+psycopg://fantasy:secreta@localhost:1/fantasy")

    lineas = capsys.readouterr().err.splitlines()
    assert codigo == 1
    errores = [linea.lower() for linea in lineas if linea.startswith("Error:")]
    assert any("conectar" in linea and "base de datos" in linea for linea in errores)


def test_sin_conexion_con_la_base_no_muestra_la_contrasena_ni_una_traza(monkeypatch, capsys):
    migrar(monkeypatch, "postgresql+psycopg://fantasy:secreta@localhost:1/fantasy")

    capturado = capsys.readouterr()
    salida = capturado.out + capturado.err
    assert "secreta" not in salida
    assert "Traceback" not in salida


def migrar_hasta(motor, version):
    """Deja la base con el esquema de una versión anterior, como la dejó un `migrar` antiguo."""
    configuracion = Config()
    configuracion.set_main_option(
        "script_location", str(Path(fantasy_copilot.bd.__file__).parent / "migraciones")
    )
    with motor.begin() as conexion:
        configuracion.attributes["connection"] = conexion
        command.upgrade(configuracion, version)


@requiere_bd
def test_migrar_una_base_con_el_esquema_anterior_crea_la_tabla_de_recomendaciones(
    motor, monkeypatch
):
    migrar_hasta(motor, "0001")

    codigo = migrar(monkeypatch, URL_TESTS)

    assert (codigo, "recomendacion" in inspect(motor).get_table_names()) == (0, True)


@requiere_bd
def test_migrar_una_base_con_el_esquema_anterior_conserva_los_datos_que_tenia(motor, monkeypatch):
    migrar_hasta(motor, "0001")
    jugador(motor)

    migrar(monkeypatch, URL_TESTS)

    with motor.connect() as conexion:
        jugadores = conexion.execute(text("SELECT temporada, id FROM jugador")).all()
    assert [tuple(fila) for fila in jugadores] == [(2026, "68290")]


@requiere_bd
def test_la_base_rechaza_el_mismo_jugador_dos_veces_en_una_temporada(bd):
    jugador(bd, temporada=2026)

    with pytest.raises(IntegrityError):
        jugador(bd, temporada=2026)


@requiere_bd
def test_la_base_acepta_el_mismo_jugador_en_dos_temporadas(bd):
    jugador(bd, temporada=2025)
    jugador(bd, temporada=2026)

    with bd.connect() as conexion:
        temporadas = conexion.execute(
            text("SELECT temporada FROM jugador WHERE id = '68290' ORDER BY temporada")
        ).scalars()
        assert list(temporadas) == [2025, 2026]


@requiere_bd
def test_la_base_acepta_un_insight_sin_jugador(bd):
    video(bd)

    insight(bd)

    with bd.connect() as conexion:
        jugadores = conexion.execute(text("SELECT jugador_id FROM insight")).scalars()
        assert list(jugadores) == [None]


@requiere_bd
def test_la_base_rechaza_un_insight_de_un_video_que_no_existe(bd):
    with pytest.raises(IntegrityError):
        insight(bd, video_id="no_existe")


@requiere_bd
def test_el_embedding_de_un_insight_acepta_un_vector_de_1536_numeros(bd):
    video(bd)

    insight_con_embedding(bd, 1536)

    with bd.connect() as conexion:
        dimensiones = conexion.execute(text("SELECT vector_dims(embedding) FROM insight"))
        assert dimensiones.scalar_one() == 1536


@requiere_bd
def test_la_base_rechaza_un_embedding_de_3_numeros(bd):
    video(bd)

    with pytest.raises(DataError):
        insight_con_embedding(bd, 3)
