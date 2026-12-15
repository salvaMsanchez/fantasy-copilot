"""Doble de la API de mensajes de Anthropic para los tests.

Las peticiones las hace el SDK oficial (`anthropic.Anthropic` o `anthropic.AsyncAnthropic`), que
valida los parámetros y convierte las respuestas y los errores igual que con la API real; solo se
sustituye el transporte HTTP por uno en memoria. Atiende peticiones normales y en streaming.
"""

import json

import anthropic

try:
    import httpx2 as httpx
except ImportError:  # versiones del SDK anteriores a httpx2
    import httpx

CLAVE_DE_PRUEBA = "sk-ant-prueba"


class ErrorDeApi:
    """Respuesta de error de la API. En `mensaje`, `{clave}` se sustituye por la clave recibida."""

    def __init__(self, estado, tipo, mensaje):
        self.estado, self.tipo, self.mensaje = estado, tipo, mensaje


class SinConexion:
    """La petición no llega a la API: el SDK lanza `APIConnectionError`."""


def texto(contenido, *, razonamiento=True, motivo_fin="end_turn"):
    """Respuesta con un bloque de texto, precedido de uno de razonamiento si `razonamiento`."""
    bloques = [{"type": "thinking", "thinking": "", "signature": "abc"}] if razonamiento else []
    return {
        "content": [*bloques, {"type": "text", "text": contenido}],
        "stop_reason": motivo_fin,
    }


def en_json(contenido, **opciones):
    return texto(json.dumps(contenido, ensure_ascii=False), **opciones)


def cortada(contenido='{"insights": [{"jugador": "Raph'):
    return texto(contenido, motivo_fin="max_tokens")


def rechazada():
    return {"content": [], "stop_reason": "refusal"}


def no_es_json():
    return texto("Aquí tienes los insights que me pides")


def pide(*llamadas):
    """Petición de herramientas: cada llamada es (id, herramienta, argumentos)."""
    return {
        "content": [
            {"type": "tool_use", "id": identificador, "name": herramienta, "input": argumentos}
            for identificador, herramienta, argumentos in llamadas
        ],
        "stop_reason": "tool_use",
    }


def error_api():
    return ErrorDeApi(500, "api_error", "Internal server error")


def sin_conexion():
    return SinConexion()


def autenticacion_fallida():
    return ErrorDeApi(401, "authentication_error", "invalid x-api-key: {clave}")


def error_de_autenticacion(clave):
    """La excepción que lanza el SDK cuando la API rechaza la clave y la repite en su mensaje."""
    peticion = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    cuerpo = {
        "type": "error",
        "error": {"type": "authentication_error", "message": f"invalid x-api-key: {clave}"},
    }
    return anthropic.AuthenticationError(
        f"Error code: 401 - {cuerpo}",
        response=httpx.Response(401, json=cuerpo, request=peticion),
        body=cuerpo,
    )


def enviado(peticion):
    """El texto de los mensajes de la petición, sin las instrucciones de sistema."""
    return json.dumps(peticion.get("messages", []), ensure_ascii=False)


def todo_el_texto(peticion):
    """El texto de la petición entera: sistema, mensajes, herramientas y formato de salida."""
    return json.dumps(peticion, ensure_ascii=False)


def ofrece_herramientas(peticion):
    return bool(peticion.get("tools")) and (peticion.get("tool_choice") or {}).get("type") != "none"


def nombres_de_herramientas(peticion):
    return {herramienta.get("name") for herramienta in peticion.get("tools") or []}


def resultados(peticiones):
    """Lo que el modelo ha recibido de cada herramienta, por identificador de llamada."""
    recibido = {}
    for peticion in peticiones:
        for mensaje in peticion.get("messages", []):
            if mensaje.get("role") != "user" or isinstance(mensaje.get("content"), str):
                continue
            for bloque in mensaje["content"]:
                if bloque.get("type") == "tool_result":
                    recibido[bloque["tool_use_id"]] = _texto_de(bloque.get("content"))
    return recibido


def _texto_de(contenido):
    if contenido is None or isinstance(contenido, str):
        return contenido or ""
    return " ".join(bloque.get("text", "") for bloque in contenido)


def por_marcas(reglas):
    """Responde con la primera regla cuyas marcas aparecen todas en los mensajes.

    `reglas` es una lista de pares (marcas, respuesta). Una respuesta que es una lista se consume
    de una en una por petición y se repite la última.
    """
    reglas = [((m,) if isinstance(m, str) else m, r) for m, r in reglas]

    def responder(peticion):
        texto_enviado = enviado(peticion)
        respuesta = next(
            (r for marcas, r in reglas if all(marca in texto_enviado for marca in marcas)), None
        )
        if respuesta is None:
            raise AssertionError("Petición inesperada: ninguna regla coincide con su texto")
        if isinstance(respuesta, list):
            return respuesta.pop(0) if len(respuesta) > 1 else respuesta[0]
        return respuesta

    return responder


def en_orden(*respuestas):
    """Devuelve las respuestas una a una y repite la última."""
    pendientes = list(respuestas)

    def responder(peticion):
        return pendientes.pop(0) if len(pendientes) > 1 else pendientes[0]

    return responder


def etapa(peticion):
    """La etapa del pipeline de una petición, por los campos de la respuesta que se piden.

    Toda petición tiene que decir al modelo, en algún sitio (instrucciones, mensajes, esquema de
    salida o herramientas), los campos que espera: con ellos se distingue la etapa.
    """
    completo = todo_el_texto(peticion)
    if "once_recomendado" in completo:
        return "recomendacion_once"
    if "accion_recomendada" in completo:
        return "resumen_jugador"
    if "buscar_en_lista_oficial" in nombres_de_herramientas(peticion):
        return "jugador_resuelto"
    if "quote_original" in completo:
        return "insights_extraidos"
    raise AssertionError("Petición de una etapa desconocida")


def como_openai(openai_falso):
    """Responde como lo haría el doble de OpenAI `openai_falso` a la misma etapa y el mismo texto.

    Un error de OpenAI que lance el doble se convierte en un error de la API de Anthropic.
    """
    import openai

    def responder(peticion):
        try:
            respuesta = openai_falso.chat.completions.create(
                model=peticion.get("model"),
                messages=[{"role": "user", "content": enviado(peticion)}],
                response_format={"type": "json_schema", "json_schema": {"name": etapa(peticion)}},
            )
        except openai.OpenAIError:
            return error_api()
        return texto(respuesta.choices[0].message.content)

    return responder


class AnthropicFalso:
    """Hace de API de mensajes de Anthropic.

    `responder` recibe el cuerpo de cada petición como diccionario y devuelve la respuesta (un
    diccionario con `content` y `stop_reason`), un `ErrorDeApi` o un `SinConexion`. Como la API
    real, rechaza una conversación en la que una petición de herramienta no recibe su resultado.
    """

    def __init__(self, responder):
        self.responder = responder
        self.peticiones = []

    def cliente(self, clave=CLAVE_DE_PRUEBA):
        transporte = httpx.MockTransport(self._atender)
        return anthropic.Anthropic(
            api_key=clave, max_retries=0, http_client=httpx.Client(transport=transporte)
        )

    def cliente_asincrono(self, clave=CLAVE_DE_PRUEBA):
        transporte = httpx.MockTransport(self._atender)
        return anthropic.AsyncAnthropic(
            api_key=clave, max_retries=0, http_client=httpx.AsyncClient(transport=transporte)
        )

    def modelos(self):
        return [peticion.get("model") for peticion in self.peticiones]

    def _atender(self, request):
        if request.url.path != "/v1/messages":
            raise AssertionError(f"Ruta inesperada de la API de Anthropic: {request.url.path}")
        peticion = json.loads(request.content)
        self.peticiones.append(peticion)
        clave = request.headers.get("x-api-key") or request.headers.get(
            "authorization", ""
        ).removeprefix("Bearer ")
        if not _resultados_completos(peticion):
            return _error(ErrorDeApi(400, "invalid_request_error", "tool_use sin tool_result"), "")
        respuesta = self.responder(peticion)
        if isinstance(respuesta, SinConexion):
            raise httpx.ConnectError("Connection refused", request=request)
        if isinstance(respuesta, ErrorDeApi):
            return _error(respuesta, clave)
        mensaje = {
            "id": f"msg_{len(self.peticiones):02d}",
            "type": "message",
            "role": "assistant",
            "model": peticion.get("model"),
            "stop_sequence": None,
            "usage": {"input_tokens": 120, "output_tokens": 15},
            **respuesta,
        }
        if peticion.get("stream"):
            return _en_streaming(mensaje)
        return httpx.Response(200, json=mensaje)


def _resultados_completos(peticion):
    mensajes = peticion.get("messages", [])
    for posicion, mensaje in enumerate(mensajes):
        if mensaje.get("role") != "assistant" or isinstance(mensaje.get("content"), str):
            continue
        pedidas = {b.get("id") for b in mensaje["content"] if b.get("type") == "tool_use"}
        if not pedidas:
            continue
        siguiente = mensajes[posicion + 1] if posicion + 1 < len(mensajes) else None
        if siguiente is None:
            return False
        contenido = siguiente.get("content")
        devueltas = (
            set()
            if isinstance(contenido, str)
            else {b.get("tool_use_id") for b in contenido if b.get("type") == "tool_result"}
        )
        if not pedidas <= devueltas:
            return False
    return True


def _error(error, clave):
    cuerpo = {
        "type": "error",
        "error": {"type": error.tipo, "message": error.mensaje.replace("{clave}", clave)},
    }
    return httpx.Response(error.estado, json=cuerpo)


def _en_streaming(mensaje):
    eventos = [("message_start", {"message": {**mensaje, "content": [], "stop_reason": None}})]
    for indice, bloque in enumerate(mensaje["content"]):
        if bloque["type"] == "text":
            inicio = {**bloque, "text": ""}
            deltas = [{"type": "text_delta", "text": bloque["text"]}]
        elif bloque["type"] == "thinking":
            inicio = {"type": "thinking", "thinking": "", "signature": ""}
            deltas = [
                {"type": "thinking_delta", "thinking": bloque["thinking"]},
                {"type": "signature_delta", "signature": bloque["signature"]},
            ]
        else:
            inicio = {**bloque, "input": {}}
            deltas = [{"type": "input_json_delta", "partial_json": json.dumps(bloque["input"])}]
        eventos.append(("content_block_start", {"index": indice, "content_block": inicio}))
        eventos.extend(("content_block_delta", {"index": indice, "delta": d}) for d in deltas)
        eventos.append(("content_block_stop", {"index": indice}))
    eventos.append(
        (
            "message_delta",
            {
                "delta": {"stop_reason": mensaje["stop_reason"], "stop_sequence": None},
                "usage": {"output_tokens": mensaje["usage"]["output_tokens"]},
            },
        )
    )
    eventos.append(("message_stop", {}))
    cuerpo = "".join(
        f"event: {nombre}\ndata: {json.dumps({'type': nombre, **datos})}\n\n"
        for nombre, datos in eventos
    )
    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=cuerpo.encode()
    )
