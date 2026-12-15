import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from fantasy_copilot.proveedores import PROVEEDORES

_SECRETAS = (
    "ANTHROPIC_API_KEY",
    "FANTASY_BD_URL",
    "OPENAI_API_KEY",
    "YOUTUBE_API_KEY",
    "WEBSHARE_PROXY_USERNAME",
    "WEBSHARE_PROXY_PASSWORD",
)


_MODELOS_POR_DEFECTO = {
    "anthropic": {
        "extraccion": "claude-sonnet-5-5",
        "normalizacion": "claude-sonnet-5-5",
        "agente": "claude-opus-5-5",
    },
    "openai": {
        "extraccion": "gpt-5.4-nano",
        "normalizacion": "gpt-5.4-nano",
        "agente": "gpt-5.4-mini",
    },
}


BD_URL_POR_DEFECTO = "postgresql+psycopg://fantasy:fantasy@localhost:5432/fantasy"


class ErrorConfiguracion(Exception):
    pass


class _Secretos:
    def __init__(self, valores: Mapping[str, str]) -> None:
        self._valores = dict(valores)

    def get(self, variable: str) -> str:
        return self._valores.get(variable, "")

    def __eq__(self, otro: object) -> bool:
        return isinstance(otro, _Secretos) and self._valores == otro._valores

    def __hash__(self) -> int:
        return hash(tuple(sorted(self._valores.items())))

    def __repr__(self) -> str:
        return "<oculto>"


@dataclass(frozen=True)
class Proxy:
    usuario: str
    contrasena: str = field(repr=False)


@dataclass(frozen=True)
class Configuracion:
    datos_dir: Path
    proveedor: str
    modelo_extraccion: str
    modelo_normalizacion: str
    modelo_agente: str
    modelo_embeddings: str
    _secretos: _Secretos = field(repr=False)

    @property
    def bd_url(self) -> str:
        return self._secretos.get("FANTASY_BD_URL") or BD_URL_POR_DEFECTO

    @property
    def clave_anthropic(self) -> str:
        return self._obligatoria("ANTHROPIC_API_KEY")

    @property
    def clave_openai(self) -> str:
        return self._obligatoria("OPENAI_API_KEY")

    @property
    def clave_youtube(self) -> str:
        return self._obligatoria("YOUTUBE_API_KEY")

    @property
    def proxy(self) -> Proxy | None:
        usuario = self._secretos.get("WEBSHARE_PROXY_USERNAME")
        contrasena = self._secretos.get("WEBSHARE_PROXY_PASSWORD")
        if not usuario and not contrasena:
            return None
        return Proxy(
            usuario=self._obligatoria("WEBSHARE_PROXY_USERNAME"),
            contrasena=self._obligatoria("WEBSHARE_PROXY_PASSWORD"),
        )

    def _obligatoria(self, variable: str) -> str:
        valor = self._secretos.get(variable)
        if not valor:
            raise ErrorConfiguracion(f"Falta la variable de entorno {variable}")
        return valor


def cargar_configuracion() -> Configuracion:
    entorno = {**dotenv_values(Path.cwd() / ".env"), **os.environ}

    def valor(variable: str, por_defecto: str = "") -> str:
        return (entorno.get(variable) or "").strip() or por_defecto

    recibido = valor("FANTASY_PROVEEDOR", "anthropic")
    proveedor = recibido.lower()
    if proveedor not in PROVEEDORES:
        raise ErrorConfiguracion(
            f"FANTASY_PROVEEDOR no admite {recibido!r}: los valores posibles son "
            + " y ".join(PROVEEDORES)
        )
    modelos = _MODELOS_POR_DEFECTO[proveedor]

    return Configuracion(
        datos_dir=Path(valor("FANTASY_DATOS_DIR", "datos")),
        proveedor=proveedor,
        modelo_extraccion=valor("FANTASY_MODELO_EXTRACCION", modelos["extraccion"]),
        modelo_normalizacion=valor("FANTASY_MODELO_NORMALIZACION", modelos["normalizacion"]),
        modelo_agente=valor("FANTASY_MODELO_AGENTE", modelos["agente"]),
        modelo_embeddings=valor("FANTASY_MODELO_EMBEDDINGS", "text-embedding-3-small"),
        _secretos=_Secretos({variable: valor(variable) for variable in _SECRETAS}),
    )
