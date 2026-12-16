from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError

_MIGRACIONES = Path(__file__).parent / "migraciones"
SEGUNDOS_PARA_CONECTAR = 10


class ErrorConexion(Exception):
    pass


class ErrorSinMigrar(Exception):
    pass


def crear_motor(url: str) -> Engine:
    return create_engine(url, connect_args={"connect_timeout": SEGUNDOS_PARA_CONECTAR})


def _error_conexion(url: str) -> ErrorConexion:
    destino = make_url(url)
    return ErrorConexion(
        "No se puede conectar con la base de datos "
        f"{destino.database} en {destino.host}:{destino.port or 5432}"
    )


def comprobar_base(url: str) -> None:
    """Falla si no se puede conectar con la base de `url` o si no se le ha aplicado `migrar`."""
    motor = crear_motor(url)
    try:
        with motor.connect() as conexion:
            if not inspect(conexion).has_table("alembic_version"):
                raise ErrorSinMigrar(
                    "La base de datos no tiene el esquema: ejecuta antes fantasy-copilot migrar"
                )
            aplicadas = set(MigrationContext.configure(conexion).get_current_heads())
            if aplicadas != set(_ultimas_migraciones()):
                raise ErrorSinMigrar(
                    "A la base de datos le faltan migraciones: ejecuta antes fantasy-copilot migrar"
                )
    except OperationalError as error:
        raise _error_conexion(url) from error
    finally:
        motor.dispose()


def _configuracion_alembic() -> Config:
    configuracion = Config()
    configuracion.set_main_option("script_location", str(_MIGRACIONES))
    return configuracion


def _ultimas_migraciones() -> tuple[str, ...]:
    return ScriptDirectory.from_config(_configuracion_alembic()).get_heads()


def migrar(url: str) -> None:
    """Aplica las migraciones pendientes a la base de `url`."""
    configuracion = _configuracion_alembic()
    motor = crear_motor(url)
    try:
        with motor.begin() as conexion:
            configuracion.attributes["connection"] = conexion
            command.upgrade(configuracion, "head")
    except OperationalError as error:
        destino = make_url(url)
        raise ErrorConexion(
            "No se puede conectar con la base de datos "
            f"{destino.database} en {destino.host}:{destino.port or 5432}"
        ) from error
    finally:
        motor.dispose()
