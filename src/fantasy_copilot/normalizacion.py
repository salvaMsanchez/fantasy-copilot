import json
from collections import Counter

from rapidfuzz import fuzz, process
from sqlalchemy import text

from fantasy_copilot.bd import crear_motor
from fantasy_copilot.insights import CRITERIOS
from fantasy_copilot.proveedores import (
    ERRORES_API,
    herramientas_anthropic,
    pedir_anthropic,
    texto_anthropic,
)
from fantasy_copilot.textos import CAMPOS_VIDEO, clave_nombre

MEDIDAS = (
    fuzz.WRatio,
    fuzz.token_sort_ratio,
    fuzz.token_set_ratio,
    fuzz.partial_ratio,
    fuzz.ratio,
)
CANDIDATOS_POR_MEDIDA = 5
PARECIDO_MINIMO = 30
MAXIMO_TOKENS_RESPUESTA = 500
TEMPERATURA = 0
MAXIMO_LLAMADAS_A_HERRAMIENTAS = 3
INTENTOS = 3
FIN_DE_HERRAMIENTAS = (
    "Ya no puedes usar herramientas. Con lo que has averiguado, devuelve la respuesta final."
)
PARECIDO_MINIMO_NOMBRE = 90
PARECIDO_MINIMO_EQUIPO = 60


def _herramienta(nombre: str, descripcion: str, argumento: str, descripcion_argumento: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": nombre,
            "description": descripcion,
            "parameters": {
                "type": "object",
                "properties": {argumento: {"type": "string", "description": descripcion_argumento}},
                "required": [argumento],
            },
        },
    }


HERRAMIENTAS = [
    _herramienta(
        "buscar_en_lista_oficial",
        "Busca si un nombre existe exactamente o casi exactamente en la lista oficial de "
        "jugadores de LaLiga.",
        "nombre",
        "Nombre a buscar en la lista oficial",
    ),
    _herramienta(
        "buscar_por_equipo",
        "Devuelve los jugadores de la lista oficial de un equipo. Úsala cuando la cita mencione "
        "un equipo de LaLiga.",
        "equipo",
        "Nombre del equipo mencionado en la cita",
    ),
]

ESQUEMA_JUGADOR = {
    "type": "json_schema",
    "json_schema": {
        "name": "jugador_resuelto",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"jugador_id": {"type": ["string", "null"]}},
            "required": ["jugador_id"],
            "additionalProperties": False,
        },
    },
}

INSTRUCCIONES = """Eres un experto lingüista y aficionado al fútbol español.

Una transcripción automática de YouTube ha generado un nombre de jugador que puede estar:
- Deformado fonéticamente (por ejemplo, "mastantono" por "Franco Mastantuono").
- En español coloquial (por ejemplo, "Rafiña" por "Raphinha").
- Reducido al apellido o a una parte (por ejemplo, "feng gruver" por "David Affengruber").
- Cortado o fragmentado por la transcripción.

Recibes el nombre transcrito, la cita en la que aparece y una lista de candidatos de la lista \
oficial de LaLiga, cada uno con su identificador, su nombre y su equipo. Devuelve en `jugador_id` \
el identificador del candidato al que se refiere el nombre, o null si ninguno encaja.

HERRAMIENTAS DISPONIBLES:
1. buscar_en_lista_oficial: úsala cuando no estés seguro de si el nombre existe tal cual.
2. buscar_por_equipo: úsala cuando la cita mencione un equipo de LaLiga.
Sus resultados también llevan el identificador de cada jugador, que puedes devolver aunque no \
esté entre los candidatos.

PROCESO:
1. Analiza el nombre transcrito completo: ¿tiene forma de nombre o apellido de persona?
2. Analiza los candidatos: ¿alguno contiene fonética o textualmente el nombre transcrito?
3. Analiza la cita: ¿confirma o contradice algún candidato? Si menciona un equipo, compáralo \
con el de cada candidato.
4. Si tienes dudas, usa las herramientas: como máximo 3 llamadas en total.

Devuelve null si:
- El nombre transcrito completo no tiene forma de nombre o apellido de persona, aunque alguna \
palabra suelta coincida con un jugador.
- No hay conexión clara entre el nombre transcrito completo y algún candidato: una coincidencia \
parcial de una sola palabra no basta.
- La cita no es coherente con una recomendación sobre un futbolista real.
- Tienes cualquier duda razonable.

Es mejor eliminar un nombre que resolverlo mal."""


class ResolucionFallida(Exception):
    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


def normalizar_insights(
    insights: list[dict],
    jugadores: list[dict],
    *,
    jornada: int,
    temporada: int,
    bd_url: str,
    modelo: str,
    cliente,
    proveedor: str = "openai",
) -> dict:
    """Resuelve cada nombre de la jornada y guarda la decisión en la base en cuanto la toma: el
    jugador en los insights de ese nombre, o el nombre en `nombre_eliminado`."""
    motor = crear_motor(bd_url)
    try:
        por_alias = _leer_alias(motor, temporada)
        resultado = _normalizar(
            insights,
            jugadores,
            _Decisiones(motor, jornada, temporada, insights),
            modelo=modelo,
            cliente=cliente,
            proveedor=proveedor,
            por_alias=por_alias,
        )
        _confirmar_alias(motor, temporada, {i["nombre_transcrito"] for i in resultado["insights"]})
        return resultado
    finally:
        motor.dispose()


def _leer_alias(motor, temporada: int) -> dict[str, set[str]]:
    """Los jugadores de cada alias `confirmado` o `manual` de la temporada, por `clave_nombre`."""
    with motor.connect() as conexion:
        filas = conexion.execute(
            text(
                "SELECT alias, jugador_id FROM alias WHERE temporada = :temporada "
                "AND origen IN ('confirmado', 'manual')"
            ),
            {"temporada": temporada},
        ).all()
    por_alias: dict[str, set[str]] = {}
    for alias, jugador_id in filas:
        por_alias.setdefault(clave_nombre(alias), set()).add(jugador_id)
    return por_alias


def _confirmar_alias(motor, temporada: int, nombres: set[str]) -> None:
    """Guarda como alias `confirmado` cada nombre que la temporada tiene resuelto al mismo
    jugador en al menos dos vídeos y a ningún otro jugador (D39)."""
    claves = {clave_nombre(nombre): nombre for nombre in nombres}
    if not claves:
        return
    with motor.begin() as conexion:
        filas = conexion.execute(
            text(
                "SELECT DISTINCT i.nombre_transcrito, i.jugador_id, i.video_id FROM insight i "
                "JOIN video v USING (video_id) "
                "WHERE v.temporada = :temporada AND i.jugador_id IS NOT NULL"
            ),
            {"temporada": temporada},
        ).all()
        videos: dict[str, dict[str, set[str]]] = {}
        for nombre, jugador_id, video_id in filas:
            clave = clave_nombre(nombre)
            if clave in claves:
                videos.setdefault(clave, {}).setdefault(jugador_id, set()).add(video_id)
        for clave, por_jugador in videos.items():
            if len(por_jugador) != 1:
                continue
            ((jugador_id, de_videos),) = por_jugador.items()
            if len(de_videos) >= 2:
                conexion.execute(
                    text(
                        "INSERT INTO alias (temporada, jugador_id, alias, origen) "
                        "VALUES (:temporada, :jugador_id, :alias, 'confirmado') "
                        "ON CONFLICT (temporada, jugador_id, alias) DO NOTHING"
                    ),
                    {"temporada": temporada, "jugador_id": jugador_id, "alias": claves[clave]},
                )


def _normalizar(insights, jugadores, guardadas, *, modelo, cliente, proveedor, por_alias) -> dict:
    decisiones = guardadas.leer()
    por_id = {jugador["id"]: jugador for jugador in jugadores}
    citas = {}
    for insight in insights:
        citas.setdefault(insight["jugador"], insight.get("quote_original") or "")

    resueltos = {}
    eliminados = {}
    for nombre, cita in citas.items():
        decidido = decisiones.get(nombre, "")
        if decidido is None:
            eliminados[nombre] = {"nombre": nombre, "quote": cita, "motivo": "sin_coincidencia"}
        elif decidido in por_id:
            resueltos[nombre] = por_id[decidido]
        elif len(de_alias := por_alias.get(clave_nombre(nombre), set())) == 1 and (
            next(iter(de_alias)) in por_id
        ):
            resueltos[nombre] = por_id[next(iter(de_alias))]
        else:
            try:
                jugador_id = resolver_con_reintentos(
                    nombre, cita, jugadores, modelo=modelo, cliente=cliente, proveedor=proveedor
                )
            except ResolucionFallida as fallo:
                eliminados[nombre] = {"nombre": nombre, "quote": cita, "motivo": fallo.motivo}
            else:
                if jugador_id in por_id:
                    resueltos[nombre] = por_id[jugador_id]
                else:
                    eliminados[nombre] = {
                        "nombre": nombre,
                        "quote": cita,
                        "motivo": "sin_coincidencia",
                    }
        guardadas.guardar(nombre, resueltos.get(nombre), eliminados.get(nombre))

    normalizados = [
        {
            **insight,
            "jugador": resueltos[insight["jugador"]]["nombre"],
            "jugador_id": resueltos[insight["jugador"]]["id"],
            "equipo": resueltos[insight["jugador"]]["equipo"],
            "posicion": resueltos[insight["jugador"]]["posicion"],
            "nombre_transcrito": insight["jugador"],
        }
        for insight in insights
        if insight["jugador"] in resueltos
    ]
    descartados = [eliminados[nombre] for nombre in citas if nombre in eliminados]
    guardadas.olvidar_lo_que_no_llega()
    return {"insights": normalizados, "eliminados": descartados}


_VIDEOS_DE_LA_JORNADA = (
    "SELECT video_id FROM video WHERE temporada = :temporada AND jornada = :jornada"
)


_EN_LA_ENTRADA = (
    "EXISTS (SELECT 1 FROM unnest(CAST(:videos AS text[]), CAST(:chunks AS integer[])) "
    "AS e(video_id, chunk) WHERE e.video_id = insight.video_id "
    "AND e.chunk IS NOT DISTINCT FROM insight.chunk)"
)


class _Decisiones:
    """Las decisiones de una jornada: valen solo para ella."""

    def __init__(self, motor, jornada: int, temporada: int, insights: list[dict]) -> None:
        self._motor = motor
        self._jornada = {"jornada": jornada, "temporada": temporada}
        claves = sorted(
            {(i["fuente"]["video_id"], i["fuente"]["chunk"]) for i in insights},
            key=lambda clave: (clave[0], -1 if clave[1] is None else clave[1]),
        )
        self._entrada = {
            "videos": [video_id for video_id, _ in claves],
            "chunks": [chunk for _, chunk in claves],
        }

    def leer(self) -> dict:
        with self._motor.connect() as conexion:
            resueltos = conexion.execute(
                text(
                    "SELECT DISTINCT nombre_transcrito, jugador_id FROM insight "
                    f"WHERE jugador_id IS NOT NULL AND video_id IN ({_VIDEOS_DE_LA_JORNADA})"
                ),
                self._jornada,
            ).all()
            sin_coincidencia = conexion.execute(
                text(
                    "SELECT nombre FROM nombre_eliminado WHERE temporada = :temporada "
                    "AND jornada = :jornada AND motivo = 'sin_coincidencia'"
                ),
                self._jornada,
            ).scalars()
            decisiones = {fila.nombre_transcrito: fila.jugador_id for fila in resueltos}
            decisiones.update({nombre: None for nombre in sin_coincidencia})
        return decisiones

    def guardar(self, nombre: str, jugador: dict | None, eliminado: dict | None) -> None:
        with self._motor.begin() as conexion:
            conexion.execute(
                text(
                    "UPDATE insight SET jugador_id = :jugador_id WHERE nombre_transcrito = :nombre "
                    f"AND video_id IN ({_VIDEOS_DE_LA_JORNADA}) AND {_EN_LA_ENTRADA}"
                ),
                {
                    **self._jornada,
                    **self._entrada,
                    "nombre": nombre,
                    "jugador_id": jugador and jugador["id"],
                },
            )
            conexion.execute(
                text(
                    "DELETE FROM nombre_eliminado WHERE temporada = :temporada "
                    "AND jornada = :jornada AND nombre = :nombre"
                ),
                {**self._jornada, "nombre": nombre},
            )
            if eliminado:
                conexion.execute(
                    text(
                        "INSERT INTO nombre_eliminado (temporada, jornada, nombre, quote, motivo) "
                        "VALUES (:temporada, :jornada, :nombre, :quote, :motivo)"
                    ),
                    {**self._jornada, **eliminado},
                )

    def olvidar_lo_que_no_llega(self) -> None:
        """Un texto de la jornada que ya no llega (un vídeo que deja de extraerse) no aporta
        insights normalizados."""
        with self._motor.begin() as conexion:
            conexion.execute(
                text(
                    "UPDATE insight SET jugador_id = NULL WHERE jugador_id IS NOT NULL "
                    f"AND video_id IN ({_VIDEOS_DE_LA_JORNADA}) AND NOT {_EN_LA_ENTRADA}"
                ),
                {**self._jornada, **self._entrada},
            )


NORMALIZADOS_DE_LA_JORNADA = (
    "SELECT i.*, v.canal, v.titulo, v.fecha, v.url, v.temporada, v.jornada, "
    "j.nombre, j.equipo, j.posicion FROM insight i "
    "JOIN video v USING (video_id) "
    "JOIN jugador j ON j.temporada = v.temporada AND j.id = i.jugador_id "
    "WHERE v.temporada = :temporada AND v.jornada = :jornada"
)


def leer_normalizados(bd_url: str, jornada: int, temporada: int) -> list[dict]:
    """Los insights de la jornada que tienen jugador, con la forma que da `normalizar_insights`."""
    motor = crear_motor(bd_url)
    try:
        with motor.connect() as conexion:
            filas = conexion.execute(
                text(NORMALIZADOS_DE_LA_JORNADA + " ORDER BY i.id"),
                {"temporada": temporada, "jornada": jornada},
            ).mappings()
            return agrupar_opiniones([normalizado_de_fila(fila) for fila in filas])
    finally:
        motor.dispose()


def agrupar_opiniones(insights: list[dict]) -> list[dict]:
    """Deja una opinión por vídeo y jugador oficial: la acción más repetida y, de ella, el insight
    de más confianza. Los empates los decide la confianza y después el trozo posterior. Conserva
    el orden en que aparece cada opinión."""
    grupos: dict[tuple, list[dict]] = {}
    for insight in insights:
        grupos.setdefault((insight["fuente"]["video_id"], insight["jugador_id"]), []).append(
            insight
        )
    opiniones = []
    for grupo in grupos.values():
        veces = Counter(insight["accion"] for insight in grupo)
        opiniones.append(
            max(
                grupo, key=lambda i: (veces[i["accion"]], i["confianza"], i["fuente"]["chunk"] or 0)
            )
        )
    return opiniones


def normalizado_de_fila(fila) -> dict:
    fuente = {campo: fila[campo] for campo in CAMPOS_VIDEO}
    fuente["fecha"] = fila["fecha"].isoformat() if fila["fecha"] else None
    return {
        "jugador": fila["nombre"],
        "accion": fila["accion"],
        "confianza": fila["confianza"],
        "razon_corta": fila["razon_corta"],
        "criterios": {criterio: fila[criterio] for criterio in CRITERIOS},
        "quote_original": fila["quote_original"],
        "fuente": {**fuente, "chunk": fila["chunk"]},
        "jugador_id": fila["jugador_id"],
        "equipo": fila["equipo"],
        "posicion": fila["posicion"],
        "nombre_transcrito": fila["nombre_transcrito"],
    }


def _candidatos(nombre: str, jugadores: list[dict]) -> list[dict]:
    nombres = [jugador["nombre"] for jugador in jugadores]
    candidatos = {}
    for medida in MEDIDAS:
        parecidos = process.extract(
            nombre,
            nombres,
            scorer=medida,
            limit=CANDIDATOS_POR_MEDIDA,
            score_cutoff=PARECIDO_MINIMO,
        )
        for _, _, indice in parecidos:
            jugador = jugadores[indice]
            candidatos[jugador["id"]] = {
                "id": jugador["id"],
                "nombre": jugador["nombre"],
                "equipo": jugador["equipo"],
            }
    return list(candidatos.values())


def resolver_con_reintentos(nombre, cita, jugadores, *, modelo, cliente, proveedor):
    # Con OpenAI se conserva el comportamiento anterior: un solo intento y siempre error_api.
    con_anthropic = proveedor == "anthropic"
    for _ in range(INTENTOS if con_anthropic else 1):
        try:
            return resolver_nombre(
                nombre, cita, jugadores, modelo=modelo, cliente=cliente, proveedor=proveedor
            )
        except ERRORES_API:
            motivo = "error_api"
        except (ValueError, TypeError, KeyError):
            motivo = "respuesta_no_valida" if con_anthropic else "error_api"
    raise ResolucionFallida(motivo)


def resolver_nombre(
    nombre: str, cita: str, jugadores: list[dict], *, modelo: str, cliente, proveedor="openai"
):
    peticion = {
        "nombre_transcrito": nombre,
        "cita": cita or "No disponible",
        "candidatos": _candidatos(nombre, jugadores),
    }
    contenido = json.dumps(peticion, ensure_ascii=False, indent=2)
    if proveedor == "anthropic":
        return _resolver_anthropic(contenido, jugadores, modelo=modelo, cliente=cliente)
    mensajes = [
        {"role": "system", "content": INSTRUCCIONES},
        {"role": "user", "content": contenido},
    ]
    opciones = {
        "model": modelo,
        "response_format": ESQUEMA_JUGADOR,
        "max_completion_tokens": MAXIMO_TOKENS_RESPUESTA,
        "temperature": TEMPERATURA,
    }

    ejecutadas = 0
    while ejecutadas < MAXIMO_LLAMADAS_A_HERRAMIENTAS:
        respuesta = cliente.chat.completions.create(
            messages=mensajes, tools=HERRAMIENTAS, **opciones
        )
        mensaje = respuesta.choices[0].message
        if not mensaje.tool_calls:
            return json.loads(mensaje.content)["jugador_id"]
        mensajes.append(
            {
                "role": "assistant",
                "content": mensaje.content,
                "tool_calls": [
                    {
                        "id": llamada.id,
                        "type": "function",
                        "function": {
                            "name": llamada.function.name,
                            "arguments": llamada.function.arguments,
                        },
                    }
                    for llamada in mensaje.tool_calls
                ],
            }
        )
        # Toda llamada pedida necesita su mensaje de respuesta, también las que ya no se ejecutan.
        for llamada in mensaje.tool_calls:
            if ejecutadas < MAXIMO_LLAMADAS_A_HERRAMIENTAS:
                ejecutadas += 1
                resultado = _ejecutar_herramienta(
                    llamada.function.name, llamada.function.arguments, jugadores
                )
            else:
                resultado = "No ejecutada: se ha alcanzado el máximo de llamadas a herramientas."
            mensajes.append({"role": "tool", "tool_call_id": llamada.id, "content": resultado})

    mensajes.append({"role": "user", "content": FIN_DE_HERRAMIENTAS})
    respuesta = cliente.chat.completions.create(messages=mensajes, **opciones)
    return json.loads(respuesta.choices[0].message.content)["jugador_id"]


def _resolver_anthropic(contenido: str, jugadores: list[dict], *, modelo: str, cliente):
    mensajes = [{"role": "user", "content": contenido}]
    opciones = {
        "modelo": modelo,
        "system": INSTRUCCIONES,
        "esquema": ESQUEMA_JUGADOR,
        "tools": herramientas_anthropic(HERRAMIENTAS),
    }

    ejecutadas = 0
    while ejecutadas < MAXIMO_LLAMADAS_A_HERRAMIENTAS:
        respuesta = pedir_anthropic(cliente, messages=mensajes, **opciones)
        llamadas = [bloque for bloque in respuesta.content if bloque.type == "tool_use"]
        if not llamadas:
            return json.loads(texto_anthropic(respuesta))["jugador_id"]
        mensajes.append({"role": "assistant", "content": respuesta.content})
        resultados = []
        for llamada in llamadas:
            if ejecutadas < MAXIMO_LLAMADAS_A_HERRAMIENTAS:
                ejecutadas += 1
                resultado = _ejecutar_herramienta(
                    llamada.name, json.dumps(llamada.input, ensure_ascii=False), jugadores
                )
            else:
                resultado = "No ejecutada: se ha alcanzado el máximo de llamadas a herramientas."
            resultados.append(
                {"type": "tool_result", "tool_use_id": llamada.id, "content": resultado}
            )
        mensajes.append({"role": "user", "content": resultados})

    mensajes[-1]["content"].append({"type": "text", "text": FIN_DE_HERRAMIENTAS})
    respuesta = pedir_anthropic(
        cliente, messages=mensajes, tool_choice={"type": "none"}, **opciones
    )
    return json.loads(texto_anthropic(respuesta))["jugador_id"]


def _ejecutar_herramienta(nombre: str, argumentos: str, jugadores: list[dict]) -> str:
    try:
        if nombre == "buscar_en_lista_oficial":
            return _buscar_en_lista_oficial(json.loads(argumentos)["nombre"], jugadores)
        if nombre == "buscar_por_equipo":
            return _buscar_por_equipo(json.loads(argumentos)["equipo"], jugadores)
    except (ValueError, KeyError, TypeError, AttributeError):
        return "Los argumentos de la llamada no son válidos."
    return "Herramienta no reconocida."


def _buscar_en_lista_oficial(nombre: str, jugadores: list[dict]) -> str:
    encontrados = [jugador for jugador in jugadores if jugador["nombre"].lower() == nombre.lower()]
    if not encontrados:
        parecido = process.extractOne(
            nombre,
            [jugador["nombre"] for jugador in jugadores],
            scorer=fuzz.WRatio,
            processor=str.lower,
            score_cutoff=PARECIDO_MINIMO_NOMBRE,
        )
        if parecido is None:
            return "No hay ninguna coincidencia en la lista oficial."
        encontrados = [jugadores[parecido[2]]]
    return json.dumps(
        [
            {"id": jugador["id"], "nombre": jugador["nombre"], "equipo": jugador["equipo"]}
            for jugador in encontrados
        ],
        ensure_ascii=False,
    )


def _buscar_por_equipo(equipo: str, jugadores: list[dict]) -> str:
    parecidos = process.extract(
        equipo,
        sorted({nombre for jugador in jugadores for nombre in jugador["equipos"]}),
        scorer=fuzz.WRatio,
        processor=str.lower,
        score_cutoff=PARECIDO_MINIMO_EQUIPO,
        limit=None,
    )
    if not parecidos:
        return "El equipo no se ha encontrado en la lista oficial."
    mayor = max(parecido for _, parecido, _ in parecidos)
    return json.dumps(
        [
            {
                "equipo": nombre,
                "jugadores": [
                    {"id": jugador["id"], "nombre": jugador["nombre"]}
                    for jugador in jugadores
                    if nombre in jugador["equipos"]
                ],
            }
            for nombre, parecido, _ in parecidos
            if parecido == mayor
        ],
        ensure_ascii=False,
    )
