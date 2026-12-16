"""Recomendación de cada jornada, una por plantilla."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE recomendacion (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            temporada integer NOT NULL,
            jornada integer NOT NULL CHECK (jornada BETWEEN 1 AND 38),
            clave_plantilla text NOT NULL,
            plantilla jsonb NOT NULL,
            once jsonb NOT NULL,
            resumen text NOT NULL,
            advertencias jsonb NOT NULL DEFAULT '[]',
            proveedor text NOT NULL,
            modelo text NOT NULL,
            fecha timestamptz NOT NULL,
            UNIQUE (temporada, jornada, clave_plantilla)
        );
        """
    )


def downgrade() -> None:
    raise NotImplementedError("Las migraciones no se deshacen")
