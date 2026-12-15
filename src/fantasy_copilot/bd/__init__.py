from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

_MIGRACIONES = Path(__file__).parent / "migraciones"
SEGUNDOS_PARA_CONECTAR = 10


class ErrorConexion(Exception):
    pass


def migrar(url: str) -> None:
    """Aplica las migraciones pendientes a la base de `url`."""
    configuracion = Config()
    configuracion.set_main_option("script_location", str(_MIGRACIONES))
    motor = create_engine(url, connect_args={"connect_timeout": SEGUNDOS_PARA_CONECTAR})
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
