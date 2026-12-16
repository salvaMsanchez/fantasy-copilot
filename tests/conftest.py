import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

import fantasy_copilot.bd
from fantasy_copilot.bd import migrar

URL_TESTS = os.environ.get("FANTASY_BD_TESTS_URL", "").strip()


def _vaciar(motor):
    with motor.begin() as conexion:
        conexion.execute(text("DROP SCHEMA public CASCADE"))
        conexion.execute(text("CREATE SCHEMA public"))


@pytest.fixture
def base_sin_migrar(monkeypatch):
    """La base de tests sin esquema y en `FANTASY_BD_URL`; se vacía también al terminar.

    Sin `FANTASY_BD_TESTS_URL`, el test se salta.
    """
    if not URL_TESTS:
        pytest.skip("FANTASY_BD_TESTS_URL no está definida: se saltan los tests de base")
    monkeypatch.setenv("FANTASY_BD_URL", URL_TESTS)
    motor = create_engine(URL_TESTS)
    _vaciar(motor)
    yield motor
    _vaciar(motor)
    motor.dispose()


@pytest.fixture
def base_migrada(base_sin_migrar):
    """La base de tests con el esquema creado y sin datos."""
    migrar(URL_TESTS)
    return base_sin_migrar


@pytest.fixture
def quitar_esquema(base_sin_migrar):
    """Deja la base de tests como si nunca se hubiera ejecutado `fantasy-copilot migrar`."""
    return lambda: _vaciar(base_sin_migrar)


@pytest.fixture
def dejar_solo_la_primera_migracion(base_sin_migrar):
    """Deja la base de tests vacía y migrada solo hasta la primera migración del paquete, como
    la dejó un `fantasy-copilot migrar` de una versión anterior."""

    def dejar():
        _vaciar(base_sin_migrar)
        configuracion = Config()
        configuracion.set_main_option(
            "script_location", str(Path(fantasy_copilot.bd.__file__).parent / "migraciones")
        )
        with base_sin_migrar.begin() as conexion:
            configuracion.attributes["connection"] = conexion
            command.upgrade(configuracion, "0001")

    return dejar
