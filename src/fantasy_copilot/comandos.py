import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from anthropic import APIError

from fantasy_copilot import informe
from fantasy_copilot.agente import ErrorRecomendacion, recomendar_once
from fantasy_copilot.configuracion import ErrorConfiguracion, cargar_configuracion
from fantasy_copilot.evaluacion import (
    CONJUNTOS,
    ErrorConjunto,
    ErrorJornadaSinIngerir,
    evaluar_extraccion,
    evaluar_fidelidad,
    evaluar_fidelidad_insights,
    evaluar_nombres,
    evaluar_once,
    evaluar_once_guardado,
    evaluar_recuperacion,
    fichero_conjunto,
    leer_conjunto,
)
from fantasy_copilot.indice import ErrorInsightNoNormalizado, Indice
from fantasy_copilot.insights import extraer_insights
from fantasy_copilot.jugadores import ErrorTransfermarkt, leer_jugadores, obtener_jugadores
from fantasy_copilot.normalizacion import leer_normalizados, normalizar_insights
from fantasy_copilot.plantilla import (
    ErrorPlantilla,
    asignar_plantilla,
    leer_entradas,
    resolver_plantilla,
)
from fantasy_copilot.proveedores import ERRORES_API, describir_error
from fantasy_copilot.puntos import ErrorPuntos, obtener_puntos
from fantasy_copilot.recomendaciones import guardar_recomendacion, leer_recomendaciones
from fantasy_copilot.revision import (
    ErrorRevision,
    aplicar_revision,
    escribir_revision,
    leer_revision,
    ruta_revision,
)
from fantasy_copilot.textos import preparar_textos
from fantasy_copilot.transcripciones import obtener_transcripciones, separar_copias
from fantasy_copilot.videos import ErrorYouTube, obtener_videos

JORNADAS = range(1, 39)
AVISO = (
    "Aviso: los datos proceden de YouTube (transcripciones de vídeos de analistas) y de "
    "Transfermarkt (lista oficial de jugadores).\n"
    "Se usan con fines de uso educativo y no comercial; los derechos pertenecen a sus autores."
)
AVISO_EVALUACION = (
    "Aviso: los puntos de LaLiga Fantasy proceden de futbolfantasy.com y la lista oficial de "
    "jugadores, de Transfermarkt.\n"
    "Se usan con fines de uso educativo y no comercial; los derechos pertenecen a sus autores."
)
ERRORES_PREVISTOS = (
    ErrorConfiguracion,
    ErrorTransfermarkt,
    ErrorYouTube,
    ErrorInsightNoNormalizado,
    ErrorPlantilla,
    ErrorRecomendacion,
    ErrorConjunto,
    ErrorRevision,
    *ERRORES_API,
)


class _ErrorComando(Exception):
    pass


@dataclass
class Servicios:
    youtube: Callable[[str], Any]
    transcripciones: Any
    transfermarkt: Any
    openai: Callable[[str], Any]
    esperar: Callable[[float], None]
    anthropic: Callable[[str], Any] | None = None
    futbolfantasy: Any = None
    juez: Callable[[str, str], Any] | None = None
    ahora: Callable[[], datetime] | None = None


def _servicios_reales() -> Servicios:
    import requests
    from anthropic import Anthropic, AsyncAnthropic
    from googleapiclient.discovery import build
    from openai import AsyncOpenAI, OpenAI
    from youtube_transcript_api import YouTubeTranscriptApi

    def juez(clave: str, modelo: str):
        from fantasy_copilot.evaluacion import crear_juez

        if cargar_configuracion().proveedor == "anthropic":
            return crear_juez(modelo, AsyncAnthropic(api_key=clave), proveedor="anthropic")
        return crear_juez(modelo, AsyncOpenAI(api_key=clave))

    return Servicios(
        youtube=lambda clave: build("youtube", "v3", developerKey=clave, cache_discovery=False),
        transcripciones=YouTubeTranscriptApi,
        transfermarkt=requests,
        openai=lambda clave: OpenAI(api_key=clave),
        esperar=time.sleep,
        anthropic=lambda clave: Anthropic(api_key=clave),
        futbolfantasy=requests,
        juez=juez,
        ahora=lambda: datetime.now().astimezone(),
    )


def main(argv: list[str] | None = None, servicios: Servicios | None = None) -> int:
    parser = _parser()
    argumentos = parser.parse_args(argv)
    if argumentos.comando == "recomendar" and not argumentos.plantilla.is_file():
        parser.error(f"--plantilla: no existe el fichero {argumentos.plantilla}")
    if (
        argumentos.comando == "revisar"
        and argumentos.aplicar is None
        and (argumentos.jornada is None or argumentos.temporada is None)
    ):
        parser.error("revisar necesita --jornada y --temporada, o --aplicar")

    servicios = servicios or _servicios_reales()
    try:
        if argumentos.comando == "ingesta":
            _ingesta(argumentos.jornada, argumentos.temporada, servicios)
        elif argumentos.comando == "evaluar":
            _evaluar(servicios)
        elif argumentos.comando == "migrar":
            _migrar()
        elif argumentos.comando == "importar":
            _importar()
        elif argumentos.comando == "revisar":
            _revisar(argumentos)
        else:
            _recomendar(argumentos.jornada, argumentos.temporada, argumentos.plantilla, servicios)
    except (_ErrorComando, *ERRORES_PREVISTOS) as error:
        mensaje = describir_error(error) if isinstance(error, APIError) else error
        print(f"Error: {mensaje}", file=sys.stderr)
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fantasy-copilot",
        description="Recomienda alineaciones de LaLiga Fantasy a partir de vídeos de YouTube.",
    )
    subcomandos = parser.add_subparsers(dest="comando", required=True)
    ingesta = subcomandos.add_parser("ingesta", help="Prepara los datos de una jornada")
    recomendar = subcomandos.add_parser("recomendar", help="Recomienda el once de una plantilla")
    for subcomando in (ingesta, recomendar):
        subcomando.add_argument("--jornada", type=_jornada, required=True)
        subcomando.add_argument(
            "--temporada", type=int, required=True, help="Año en que empieza la temporada"
        )
    recomendar.add_argument("--plantilla", type=Path, required=True)
    subcomandos.add_parser("migrar", help="Crea o actualiza el esquema de la base de datos")
    subcomandos.add_parser(
        "importar", help="Carga en la base de datos las jornadas ya ingeridas en JSON"
    )
    subcomandos.add_parser(
        "evaluar", help="Evalúa el pipeline con los conjuntos etiquetados y escribe un informe"
    )
    revisar = subcomandos.add_parser(
        "revisar", help="Escribe los nombres eliminados de una jornada o aplica su revisión"
    )
    revisar.add_argument("--jornada", type=_jornada)
    revisar.add_argument("--temporada", type=int, help="Año en que empieza la temporada")
    revisar.add_argument("--aplicar", type=Path, help="Fichero de revisión ya rellenado")
    return parser


def _jornada(valor: str) -> int:
    try:
        jornada = int(valor)
    except ValueError:
        jornada = None
    if jornada not in JORNADAS:
        raise argparse.ArgumentTypeError(
            f"la jornada debe ser un número de {JORNADAS.start} a {JORNADAS.stop - 1}: {valor!r}"
        )
    return jornada


def _clientes(configuracion, servicios: Servicios) -> tuple[Any, Any, str]:
    """Clientes de OpenAI (embeddings) y de los modelos de texto, y la clave de estos."""
    if configuracion.proveedor == "anthropic":
        clave = configuracion.clave_anthropic
        openai = servicios.openai(configuracion.clave_openai)
        return openai, servicios.anthropic(clave), clave
    openai = servicios.openai(configuracion.clave_openai)
    return openai, openai, configuracion.clave_openai


def _ingesta(jornada: int, temporada: int, servicios: Servicios) -> None:
    print(AVISO)
    configuracion = cargar_configuracion()
    _comprobar_base(configuracion)
    _, texto, _ = _clientes(configuracion, servicios)
    youtube = servicios.youtube(configuracion.clave_youtube)

    jugadores = obtener_jugadores(
        temporada,
        bd_url=configuracion.bd_url,
        cliente=servicios.transfermarkt,
        esperar=servicios.esperar,
    )
    videos = obtener_videos(jornada, temporada, cliente=youtube)
    if not videos:
        raise _ErrorComando(f"No hay vídeos de la jornada {jornada} de la temporada {temporada}")
    transcripciones = obtener_transcripciones(
        videos,
        bd_url=configuracion.bd_url,
        proxy=configuracion.proxy,
        crear_cliente=servicios.transcripciones,
    )
    sin_copias, copias = separar_copias(transcripciones)
    extraccion = extraer_insights(
        preparar_textos(sin_copias),
        jornada=jornada,
        temporada=temporada,
        bd_url=configuracion.bd_url,
        modelo=configuracion.modelo_extraccion,
        cliente=texto,
        proveedor=configuracion.proveedor,
        esperar=servicios.esperar,
    )
    normalizacion = normalizar_insights(
        extraccion["insights"],
        jugadores,
        jornada=jornada,
        temporada=temporada,
        bd_url=configuracion.bd_url,
        modelo=configuracion.modelo_normalizacion,
        cliente=texto,
        proveedor=configuracion.proveedor,
    )

    obtenidas = sum(1 for transcripcion in transcripciones if transcripcion["estado"] == "ok")
    print(
        f"\nResumen de la jornada {jornada} de la temporada {temporada}\n"
        f"Vídeos encontrados: {len(videos)}\n"
        f"Transcripciones obtenidas: {obtenidas}\n"
        f"Transcripciones no disponibles: {len(transcripciones) - obtenidas}\n"
        f"Transcripciones duplicadas: {len(copias)}\n"
        f"Insights extraídos: {len(extraccion['insights'])}\n"
        f"Textos fallidos: {len(extraccion['fallidos'])}\n"
        f"Insights normalizados: {len(normalizacion['insights'])}\n"
        f"Nombres eliminados: {len(normalizacion['eliminados'])}"
    )


def _recomendar(jornada: int, temporada: int, ruta_plantilla: Path, servicios: Servicios) -> None:
    configuracion = cargar_configuracion()
    _comprobar_base(configuracion)
    normalizados = leer_normalizados(configuracion.bd_url, jornada, temporada)
    if not normalizados:
        raise _ErrorComando(
            f"No hay datos de la jornada {jornada} de la temporada {temporada}: ejecuta antes "
            f"fantasy-copilot ingesta --jornada {jornada} --temporada {temporada}"
        )
    openai, texto, _ = _clientes(configuracion, servicios)
    jugadores = obtener_jugadores(
        temporada,
        bd_url=configuracion.bd_url,
        cliente=servicios.transfermarkt,
        esperar=servicios.esperar,
    )
    plantilla, aproximados = asignar_plantilla(
        leer_entradas(ruta_plantilla),
        jugadores,
        origen=ruta_plantilla,
        modelo=configuracion.modelo_normalizacion,
        cliente=texto,
        proveedor=configuracion.proveedor,
    )
    if aproximados:
        print("Nombres de la plantilla asignados a jugadores oficiales:")
        for asignado in aproximados:
            print(f"{asignado['escrito']} → {asignado['nombre']} ({asignado['equipo']})")
        print()

    indice = Indice(
        cliente=openai, modelo=configuracion.modelo_embeddings, bd_url=configuracion.bd_url
    )
    indice.indexar(normalizados)
    recomendacion = recomendar_once(
        plantilla,
        jornada=jornada,
        temporada=temporada,
        indice=indice,
        modelo=configuracion.modelo_agente,
        cliente=texto,
        proveedor=configuracion.proveedor,
        esperar=servicios.esperar,
    )["recomendacion"]
    if recomendacion["once_recomendado"]:
        guardar_recomendacion(
            configuracion.bd_url,
            recomendacion,
            plantilla,
            jornada=jornada,
            temporada=temporada,
            proveedor=configuracion.proveedor,
            modelo=configuracion.modelo_agente,
            fecha=servicios.ahora() if servicios.ahora else datetime.now().astimezone(),
        )

    print(f"Once recomendado para la jornada {jornada} de la temporada {temporada}\n")
    for jugador in recomendacion["once_recomendado"]:
        print(
            f"- {jugador['jugador']} ({jugador['posicion']}) · confianza "
            f"{jugador['confianza']:.2f} · {jugador['justificacion']}"
        )
    if recomendacion["advertencias"]:
        print("\nAdvertencias:")
        for advertencia in recomendacion["advertencias"]:
            print(f"- {advertencia}")
    print(f"\nResumen: {recomendacion['resumen']}")


def _revisar(argumentos) -> None:
    configuracion = cargar_configuracion()
    _comprobar_base(configuracion)

    def jugadores_de(temporada: int) -> list[dict]:
        jugadores = leer_jugadores(configuracion.bd_url, temporada)
        if not jugadores:
            raise _ErrorComando(
                f"La base no tiene la lista oficial de la temporada {temporada}: "
                "ejecuta antes la ingesta de alguna de sus jornadas"
            )
        return jugadores

    if argumentos.aplicar is not None:
        revision = leer_revision(argumentos.aplicar)
        aplicadas = aplicar_revision(
            configuracion.bd_url,
            revision,
            jugadores=jugadores_de(revision["temporada"]),
            origen=argumentos.aplicar,
        )
        print(f"Correcciones aplicadas: {aplicadas}")
        return
    ruta = ruta_revision(
        Path(configuracion.datos_dir), argumentos.jornada, argumentos.temporada
    ).resolve()
    escritos = escribir_revision(
        configuracion.bd_url,
        ruta,
        jornada=argumentos.jornada,
        temporada=argumentos.temporada,
        jugadores=jugadores_de(argumentos.temporada),
    )
    if not escritos:
        print("No hay nombres eliminados en esa jornada: no se escribe ningún fichero")
        return
    print(f"Nombres eliminados para revisar: {escritos}, en {ruta}")


def _comprobar_base(configuracion) -> None:
    from fantasy_copilot.bd import ErrorConexion, ErrorSinMigrar, comprobar_base

    try:
        comprobar_base(configuracion.bd_url)
    except (ErrorConexion, ErrorSinMigrar) as error:
        raise _ErrorComando(str(error)) from None


def _migrar() -> None:
    from fantasy_copilot.bd import ErrorConexion, migrar

    try:
        migrar(cargar_configuracion().bd_url)
    except ErrorConexion as error:
        raise _ErrorComando(str(error)) from None
    print("El esquema de la base de datos está al día")


def _importar() -> None:
    from sqlalchemy.exc import IntegrityError, OperationalError

    from fantasy_copilot.bd import ErrorSinMigrar
    from fantasy_copilot.bd.importar import ErrorImportacion, importar

    configuracion = cargar_configuracion()
    try:
        cifras = importar(Path(configuracion.datos_dir), configuracion.bd_url)
    except (ErrorImportacion, ErrorSinMigrar) as error:
        raise _ErrorComando(str(error)) from None
    except OperationalError:
        raise _ErrorComando("No se puede conectar con la base de datos") from None
    except IntegrityError as error:
        raise _ErrorComando(
            "Los ficheros no cuadran entre sí y no se ha importado nada: "
            + str(error.orig).splitlines()[0]
        ) from None
    print("Importado: " + ", ".join(f"{n} {tabla}" for tabla, n in cifras.items()))


def _evaluar(servicios: Servicios) -> None:
    print(AVISO_EVALUACION)
    configuracion = cargar_configuracion()
    _comprobar_base(configuracion)
    openai, texto, clave_texto = _clientes(configuracion, servicios)
    datos_dir = Path(configuracion.datos_dir)
    ficheros = {conjunto: fichero_conjunto(datos_dir, conjunto) for conjunto in CONJUNTOS}
    if not any(fichero.exists() for fichero in ficheros.values()):
        raise _ErrorComando(
            "No hay ningún conjunto etiquetado; se esperaban "
            + ", ".join(str(fichero) for fichero in ficheros.values())
        )
    # Se validan todos los conjuntos antes de pedir nada a los modelos, salvo los nombres
    # aproximados de las plantillas, que necesitan el de nombres.
    conjuntos = {
        conjunto: leer_conjunto(datos_dir, conjunto)
        for conjunto, fichero in ficheros.items()
        if fichero.exists()
    }

    def jugadores_de(temporada: int) -> list[dict]:
        return obtener_jugadores(
            temporada,
            bd_url=configuracion.bd_url,
            cliente=servicios.transfermarkt,
            esperar=servicios.esperar,
        )

    casos = None
    if "recomendacion" in conjuntos:
        casos = []
        for posicion, caso in enumerate(conjuntos["recomendacion"], start=1):
            jugadores = jugadores_de(caso["temporada"])
            try:
                plantilla = resolver_plantilla(
                    caso["plantilla"],
                    jugadores,
                    origen=f"{ficheros['recomendacion']}",
                    modelo=configuracion.modelo_normalizacion,
                    cliente=texto,
                    proveedor=configuracion.proveedor,
                )
            except ErrorPlantilla as error:
                raise ErrorConjunto(
                    f"La plantilla del caso {posicion} del conjunto "
                    f"{ficheros['recomendacion']} no vale: {error}"
                ) from error
            casos.append({**caso, "plantilla": plantilla, "jugadores": jugadores})

    juez = None
    if "extraccion" in conjuntos or casos:
        try:
            juez = servicios.juez(clave_texto, configuracion.modelo_agente)
        except ImportError as error:
            raise _ErrorComando(
                f'Evaluar necesita el extra eval: pip install -e ".[eval]" ({error})'
            ) from error

    nombres = None
    if "nombres" in conjuntos:
        nombres = evaluar_nombres(
            datos_dir=datos_dir,
            jugadores_de=jugadores_de,
            modelo=configuracion.modelo_normalizacion,
            cliente=texto,
            proveedor=configuracion.proveedor,
        )
    extraccion = fidelidad_insights = None
    if "extraccion" in conjuntos:
        extraccion = evaluar_extraccion(
            datos_dir=datos_dir,
            modelo=configuracion.modelo_extraccion,
            cliente=texto,
            proveedor=configuracion.proveedor,
            esperar=servicios.esperar,
        )
        fidelidad_insights = evaluar_fidelidad_insights(extraccion, juez=juez)
    evaluados = None
    if casos is not None:
        evaluados = [
            _evaluar_caso(caso, datos_dir, configuracion, (openai, texto), juez, servicios)
            for caso in casos
        ]

    guardadas = [
        _evaluar_guardada(guardada, jugadores_de, configuracion, servicios)
        for guardada in leer_recomendaciones(configuracion.bd_url)
    ]

    resultado = {
        "fecha": servicios.ahora().date().isoformat(),
        "modelos": {
            "proveedor": configuracion.proveedor,
            "extraccion": configuracion.modelo_extraccion,
            "normalizacion": configuracion.modelo_normalizacion,
            "agente": configuracion.modelo_agente,
            "embeddings": configuracion.modelo_embeddings,
        },
        "ficheros": ficheros,
        "nombres": nombres,
        "extraccion": extraccion,
        "fidelidad_insights": fidelidad_insights,
        "casos": evaluados,
        "guardadas": guardadas,
    }
    ruta = datos_dir / "evaluacion" / "informes" / f"{resultado['fecha']}.md"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(informe.redactar(resultado), encoding="utf-8")
    print(informe.resumen(resultado, ruta))


def _puntos_hasta(jornada, temporada, jugadores, configuracion, servicios) -> str | None:
    """Pide los puntos que falten de la jornada y de las anteriores. Devuelve por qué no se
    puede evaluar la jornada, o None si sus puntos son definitivos."""
    ahora = servicios.ahora()
    for previa in range(1, jornada + 1):
        try:
            puntos = obtener_puntos(
                previa,
                temporada,
                jugadores=jugadores,
                bd_url=configuracion.bd_url,
                cliente=servicios.futbolfantasy,
                ahora=ahora,
            )
        except ErrorPuntos as error:
            if previa == jornada:
                return str(error)
            print(f"Aviso: {error}", file=sys.stderr)
            continue
        if previa == jornada and puntos["provisional"]:
            return "sus puntos aún son provisionales"
    return None


def _evaluar_guardada(guardada, jugadores_de, configuracion, servicios) -> dict:
    jornada, temporada = guardada["jornada"], guardada["temporada"]
    evaluada = {"jornada": jornada, "temporada": temporada}
    motivo = _puntos_hasta(jornada, temporada, jugadores_de(temporada), configuracion, servicios)
    if not motivo:
        try:
            return {
                **evaluada,
                "once": evaluar_once_guardado(guardada, bd_url=configuracion.bd_url),
            }
        except (ErrorPuntos, ErrorPlantilla) as error:
            motivo = str(error)
    print(
        f"Aviso: se salta la recomendación guardada de la jornada {jornada} de la temporada "
        f"{temporada}: {motivo}",
        file=sys.stderr,
    )
    return {**evaluada, "aviso": motivo}


def _evaluar_caso(caso, datos_dir, configuracion, clientes, juez, servicios) -> dict:
    openai, texto = clientes
    jornada, temporada, plantilla = caso["jornada"], caso["temporada"], caso["plantilla"]
    evaluado = {"jornada": jornada, "temporada": temporada}

    def saltar(motivo: str) -> dict:
        aviso = f"se salta el caso de la jornada {jornada} de la temporada {temporada}: {motivo}"
        print(f"Aviso: {aviso}", file=sys.stderr)
        return {**evaluado, "aviso": motivo}

    indice = Indice(
        cliente=openai, modelo=configuracion.modelo_embeddings, bd_url=configuracion.bd_url
    )
    try:
        recuperacion = evaluar_recuperacion(
            plantilla,
            jornada=jornada,
            temporada=temporada,
            bd_url=configuracion.bd_url,
            indice=indice,
        )
    except ErrorJornadaSinIngerir as error:
        return saltar(str(error))

    motivo = _puntos_hasta(jornada, temporada, caso["jugadores"], configuracion, servicios)
    if motivo:
        return saltar(motivo)

    try:
        recomendacion = recomendar_once(
            plantilla,
            jornada=jornada,
            temporada=temporada,
            indice=indice,
            modelo=configuracion.modelo_agente,
            cliente=texto,
            proveedor=configuracion.proveedor,
            esperar=servicios.esperar,
        )
        once = evaluar_once(
            plantilla,
            jornada=jornada,
            temporada=temporada,
            bd_url=configuracion.bd_url,
            indice=indice,
            modelo=configuracion.modelo_agente,
            cliente=texto,
            proveedor=configuracion.proveedor,
            recomendacion=recomendacion,
        )
    except (ErrorRecomendacion, ErrorPuntos, ErrorPlantilla) as error:
        return saltar(str(error))
    return {
        **evaluado,
        "recuperacion": recuperacion,
        "once": once,
        "fidelidad": evaluar_fidelidad(recomendacion, juez=juez),
    }
