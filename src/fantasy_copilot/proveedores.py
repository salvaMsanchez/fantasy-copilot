import anthropic
from anthropic import transform_schema
from openai import OpenAIError

PROVEEDORES = ("anthropic", "openai")
ERRORES_API = (OpenAIError, anthropic.APIError)

# Con Claude el razonamiento no se puede desactivar y gasta del mismo límite que la respuesta.
MAXIMO_TOKENS_ANTHROPIC = 16000
_FALLBACK = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


class RespuestaRechazada(ValueError):
    pass


def pedir(
    cliente,
    proveedor: str,
    *,
    modelo: str,
    instrucciones: str,
    contenido: str,
    esquema: dict,
    maximo_tokens: int,
    temperatura: float,
) -> tuple[str, bool]:
    """Devuelve el texto de la respuesta y si llegó cortada por el límite de tokens."""
    if proveedor == "anthropic":
        respuesta = pedir_anthropic(
            cliente,
            modelo=modelo,
            system=instrucciones,
            messages=[{"role": "user", "content": contenido}],
            esquema=esquema,
        )
        return texto_anthropic(respuesta), respuesta.stop_reason == "max_tokens"
    respuesta = cliente.chat.completions.create(
        model=modelo,
        messages=[
            {"role": "system", "content": instrucciones},
            {"role": "user", "content": contenido},
        ],
        response_format=esquema,
        max_completion_tokens=maximo_tokens,
        temperature=temperatura,
    )
    eleccion = respuesta.choices[0]
    return eleccion.message.content, eleccion.finish_reason == "length"


def pedir_anthropic(cliente, *, modelo: str, system: str, messages: list, esquema: dict, **otros):
    respuesta = cliente.beta.messages.create(
        model=modelo,
        max_tokens=MAXIMO_TOKENS_ANTHROPIC,
        system=system,
        messages=messages,
        output_config={"format": formato_anthropic(esquema)},
        **_FALLBACK,
        **otros,
    )
    if respuesta.stop_reason == "refusal":
        raise RespuestaRechazada("el modelo rechazó la petición")
    return respuesta


def texto_anthropic(respuesta) -> str:
    return "".join(bloque.text for bloque in respuesta.content if bloque.type == "text")


def formato_anthropic(esquema: dict) -> dict:
    """Convierte un formato de respuesta de OpenAI (`json_schema`) al de Anthropic."""
    return {"type": "json_schema", "schema": transform_schema(esquema["json_schema"]["schema"])}


def herramientas_anthropic(herramientas: list[dict]) -> list[dict]:
    return [
        {
            "name": herramienta["function"]["name"],
            "description": herramienta["function"]["description"],
            "input_schema": herramienta["function"]["parameters"],
        }
        for herramienta in herramientas
    ]


async def pedir_anthropic_asincrono(cliente, *, modelo: str, prompt: str, modelo_respuesta) -> str:
    respuesta = await cliente.beta.messages.create(
        model=modelo,
        max_tokens=MAXIMO_TOKENS_ANTHROPIC,
        messages=[{"role": "user", "content": prompt}],
        output_config={
            "format": {"type": "json_schema", "schema": transform_schema(modelo_respuesta)}
        },
        **_FALLBACK,
    )
    if respuesta.stop_reason == "refusal":
        raise RespuestaRechazada("el modelo rechazó la petición")
    return texto_anthropic(respuesta)


def describir_error(error: Exception) -> str:
    """Describe un error sin su mensaje si viene de la API, que puede repetir la clave."""
    if isinstance(error, anthropic.APIStatusError):
        return f"{type(error).__name__} (HTTP {error.status_code})"
    if isinstance(error, anthropic.APIError):
        return type(error).__name__
    return f"{type(error).__name__}: {error}"
