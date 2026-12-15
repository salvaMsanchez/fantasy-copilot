"""Esquema inicial: jugadores, alias, jornadas, vídeos, trozos, insights, nombres y puntos."""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        """
        CREATE TABLE jugador (
            temporada integer NOT NULL,
            id text NOT NULL,
            nombre text NOT NULL,
            posicion text,
            equipo text,
            equipos jsonb NOT NULL DEFAULT '[]',
            PRIMARY KEY (temporada, id)
        );

        CREATE TABLE alias (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            temporada integer NOT NULL,
            jugador_id text NOT NULL,
            alias text NOT NULL,
            origen text NOT NULL CHECK (origen IN ('sembrado', 'confirmado', 'manual')),
            FOREIGN KEY (temporada, jugador_id) REFERENCES jugador (temporada, id),
            UNIQUE (temporada, jugador_id, alias)
        );

        CREATE TABLE jornada (
            temporada integer NOT NULL,
            numero integer NOT NULL CHECK (numero BETWEEN 1 AND 38),
            fecha_cierre date,
            PRIMARY KEY (temporada, numero)
        );

        CREATE TABLE video (
            video_id text PRIMARY KEY,
            canal text NOT NULL,
            titulo text NOT NULL,
            fecha date,
            url text,
            temporada integer NOT NULL,
            jornada integer NOT NULL,
            FOREIGN KEY (temporada, jornada) REFERENCES jornada (temporada, numero)
        );

        CREATE TABLE transcripcion (
            video_id text PRIMARY KEY REFERENCES video (video_id),
            estado text NOT NULL CHECK (estado IN ('ok', 'no_disponible')),
            motivo text,
            transcripcion_cruda text,
            fragmentos jsonb NOT NULL DEFAULT '[]'
        );

        CREATE TABLE trozo (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            video_id text NOT NULL REFERENCES video (video_id),
            chunk integer,
            estado text NOT NULL CHECK (estado IN ('procesado', 'fallido')),
            motivo text,
            UNIQUE NULLS NOT DISTINCT (video_id, chunk)
        );

        CREATE TABLE insight (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            video_id text NOT NULL REFERENCES video (video_id),
            chunk integer,
            nombre_transcrito text NOT NULL,
            accion text NOT NULL,
            confianza double precision NOT NULL,
            razon_corta text,
            forma_actual text,
            dinamica_equipo text,
            calendario_rival text,
            prediccion_puntos text,
            quote_original text,
            jugador_id text,
            embedding vector(1536),
            modelo_embedding text
        );

        CREATE TABLE nombre_eliminado (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            temporada integer NOT NULL,
            jornada integer NOT NULL,
            nombre text NOT NULL,
            quote text,
            motivo text NOT NULL
                CHECK (motivo IN ('sin_coincidencia', 'error_api', 'respuesta_no_valida')),
            UNIQUE (temporada, jornada, nombre)
        );

        CREATE TABLE puntos (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            temporada integer NOT NULL,
            jornada integer NOT NULL,
            jugador_id text,
            nombre text NOT NULL,
            equipo text,
            puntos integer NOT NULL,
            FOREIGN KEY (temporada, jugador_id) REFERENCES jugador (temporada, id)
        );
        """
    )
    # El jugador de un insight se valida contra la temporada de su vídeo, que el insight no
    # guarda: una clave ajena no puede expresarlo.
    op.execute(
        """
        CREATE FUNCTION insight_jugador_de_su_temporada() RETURNS trigger AS $$
        BEGIN
            IF NEW.jugador_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM jugador j JOIN video v ON v.temporada = j.temporada
                WHERE v.video_id = NEW.video_id AND j.id = NEW.jugador_id
            ) THEN
                RAISE EXCEPTION 'El jugador % no existe en la temporada del vídeo %',
                    NEW.jugador_id, NEW.video_id
                    USING ERRCODE = 'foreign_key_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER insight_jugador_de_su_temporada
            BEFORE INSERT OR UPDATE OF jugador_id, video_id ON insight
            FOR EACH ROW EXECUTE FUNCTION insight_jugador_de_su_temporada();
        """
    )


def downgrade() -> None:
    raise NotImplementedError("Las migraciones no se deshacen")
