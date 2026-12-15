import json
import re
from datetime import date

from sqlalchemy import text
from youtube_transcript_api import NoTranscriptFound, YouTubeTranscriptApi
from youtube_transcript_api.proxies import WebshareProxyConfig

from fantasy_copilot.bd import crear_motor
from fantasy_copilot.configuracion import Proxy

IDIOMA = "es"
LONGITUD_MAXIMA_MOTIVO = 200
PALABRAS_POR_SECUENCIA = 3
PARECIDO_MINIMO_COPIA = 0.5


def separar_copias(transcripciones: list[dict]) -> tuple[list[dict], list[dict]]:
    """Separa las transcripciones obtenidas que repiten el contenido de otra del mismo canal.

    De cada grupo de copias se conserva la del vídeo publicado antes. El parecido es la parte
    de las secuencias de tres palabras de la más corta que aparecen también en la otra.
    """
    obtenidas = [
        (posicion, transcripcion)
        for posicion, transcripcion in enumerate(transcripciones)
        if transcripcion["estado"] == "ok"
    ]
    # La lista llega del vídeo más reciente al más antiguo: a igual fecha, va antes el de detrás.
    obtenidas.sort(key=lambda par: (par[1]["fecha"], -par[0]))

    conservadas: list[tuple[dict, set]] = []
    copias = []
    for _, transcripcion in obtenidas:
        secuencias = _secuencias(transcripcion["transcripcion_cruda"])
        if any(
            otra["canal"] == transcripcion["canal"]
            and _parecido(secuencias, secuencias_otra) >= PARECIDO_MINIMO_COPIA
            for otra, secuencias_otra in conservadas
        ):
            copias.append(transcripcion)
        else:
            conservadas.append((transcripcion, secuencias))

    ids_copias = {id(copia) for copia in copias}
    return [t for t in transcripciones if id(t) not in ids_copias], copias


def _secuencias(texto: str) -> set[tuple[str, ...]]:
    palabras = re.findall(r"\w+", texto.lower())
    n = PALABRAS_POR_SECUENCIA
    return {tuple(palabras[i : i + n]) for i in range(len(palabras) - n + 1)}


def _parecido(unas: set, otras: set) -> float:
    if not unas or not otras:
        return 0.0
    return len(unas & otras) / min(len(unas), len(otras))


def obtener_transcripciones(
    videos: list[dict],
    *,
    bd_url: str,
    proxy: Proxy | None = None,
    crear_cliente=YouTubeTranscriptApi,
) -> list[dict]:
    """Reutiliza las transcripciones `ok` de la base y pide las demás, guardando cada una al
    obtenerla para que una ingesta detenida no tenga que volver a pedirla."""
    proxy_config = None
    if proxy is not None:
        proxy_config = WebshareProxyConfig(
            proxy_username=proxy.usuario, proxy_password=proxy.contrasena
        )
    cliente = crear_cliente(proxy_config=proxy_config)

    motor = crear_motor(bd_url)
    try:
        transcripciones = []
        for video in videos:
            with motor.begin() as conexion:
                _guardar_video(conexion, video)
                guardada = _leer_ok(conexion, video["video_id"])
            if guardada is None:
                guardada = _descargar(cliente, video["video_id"], proxy)
                with motor.begin() as conexion:
                    _guardar_transcripcion(conexion, video["video_id"], guardada)
            transcripciones.append({**video, **guardada})
        return transcripciones
    finally:
        motor.dispose()


def _guardar_video(conexion, video: dict) -> None:
    conexion.execute(
        text(
            "INSERT INTO jornada (temporada, numero) VALUES (:temporada, :jornada) "
            "ON CONFLICT DO NOTHING"
        ),
        video,
    )
    conexion.execute(
        text(
            "INSERT INTO video (video_id, canal, titulo, fecha, url, temporada, jornada) "
            "VALUES (:video_id, :canal, :titulo, :fecha, :url, :temporada, :jornada) "
            "ON CONFLICT (video_id) DO UPDATE SET canal = EXCLUDED.canal, "
            "titulo = EXCLUDED.titulo, fecha = EXCLUDED.fecha, url = EXCLUDED.url, "
            "temporada = EXCLUDED.temporada, jornada = EXCLUDED.jornada"
        ),
        {
            **video,
            "fecha": date.fromisoformat(video["fecha"]) if video.get("fecha") else None,
            "url": video.get("url"),
        },
    )


def _leer_ok(conexion, video_id: str) -> dict | None:
    fila = (
        conexion.execute(
            text(
                "SELECT estado, motivo, transcripcion_cruda, fragmentos FROM transcripcion "
                "WHERE video_id = :video_id AND estado = 'ok'"
            ),
            {"video_id": video_id},
        )
        .mappings()
        .first()
    )
    return dict(fila) if fila else None


def _guardar_transcripcion(conexion, video_id: str, transcripcion: dict) -> None:
    conexion.execute(
        text(
            "INSERT INTO transcripcion (video_id, estado, motivo, transcripcion_cruda, fragmentos) "
            "VALUES (:video_id, :estado, :motivo, :transcripcion_cruda, "
            "CAST(:fragmentos AS jsonb)) "
            "ON CONFLICT (video_id) DO UPDATE SET estado = EXCLUDED.estado, "
            "motivo = EXCLUDED.motivo, transcripcion_cruda = EXCLUDED.transcripcion_cruda, "
            "fragmentos = EXCLUDED.fragmentos"
        ),
        {
            **transcripcion,
            "video_id": video_id,
            "fragmentos": json.dumps(transcripcion["fragmentos"], ensure_ascii=False),
        },
    )


def _descargar(cliente, video_id: str, proxy: Proxy | None) -> dict:
    try:
        fragmentos = [
            {"texto": fragmento.text, "inicio": fragmento.start, "duracion": fragmento.duration}
            for fragmento in cliente.fetch(video_id, languages=[IDIOMA])
        ]
    except NoTranscriptFound:
        return _no_disponible("El vídeo no tiene subtítulos en español")
    except Exception as error:
        causa = getattr(error, "cause", None) or str(error)
        return _no_disponible(_motivo(f"{type(error).__name__}: {causa}", proxy))
    if not any(fragmento["texto"].strip() for fragmento in fragmentos):
        return _no_disponible("La transcripción no tiene texto")
    return {
        "estado": "ok",
        "motivo": None,
        "transcripcion_cruda": " ".join(fragmento["texto"] for fragmento in fragmentos),
        "fragmentos": fragmentos,
    }


def _motivo(mensaje: str, proxy: Proxy | None) -> str:
    if proxy is not None:
        for secreto in (proxy.usuario, proxy.contrasena):
            if secreto:
                mensaje = mensaje.replace(secreto, "***")
    mensaje = re.sub(r"://[^/\s]+@", "://***@", mensaje)
    mensaje = " ".join(mensaje.split())
    if len(mensaje) > LONGITUD_MAXIMA_MOTIVO:
        mensaje = mensaje[: LONGITUD_MAXIMA_MOTIVO - 1] + "…"
    return mensaje


def _no_disponible(motivo: str) -> dict:
    return {
        "estado": "no_disponible",
        "motivo": motivo,
        "transcripcion_cruda": None,
        "fragmentos": [],
    }
