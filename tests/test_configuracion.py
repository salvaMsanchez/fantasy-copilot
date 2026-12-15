import os
from pathlib import Path

import pytest

from fantasy_copilot.configuracion import ErrorConfiguracion, cargar_configuracion

VARIABLES = (
    "FANTASY_PROVEEDOR",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "YOUTUBE_API_KEY",
    "WEBSHARE_PROXY_USERNAME",
    "WEBSHARE_PROXY_PASSWORD",
    "FANTASY_DATOS_DIR",
    "FANTASY_MODELO_EXTRACCION",
    "FANTASY_MODELO_NORMALIZACION",
    "FANTASY_MODELO_AGENTE",
    "FANTASY_MODELO_EMBEDDINGS",
    "FANTASY_BD_URL",
)


@pytest.fixture(autouse=True)
def entorno_aislado(tmp_path, monkeypatch):
    """Sin variables del proyecto y en un directorio vacío, sin `.env`."""
    original = dict(os.environ)
    for variable in VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.chdir(tmp_path)
    yield
    os.environ.clear()
    os.environ.update(original)


def test_sin_variables_usa_los_valores_por_defecto(monkeypatch):
    monkeypatch.setenv("FANTASY_PROVEEDOR", "openai")
    config = cargar_configuracion()

    assert config.modelo_extraccion == "gpt-5.4-nano"
    assert config.modelo_normalizacion == "gpt-5.4-nano"
    assert config.modelo_agente == "gpt-5.4-mini"
    assert config.modelo_embeddings == "text-embedding-3-small"
    assert config.datos_dir == Path("datos")


def test_una_variable_cambia_su_valor_y_deja_el_resto_por_defecto(monkeypatch):
    monkeypatch.setenv("FANTASY_PROVEEDOR", "openai")
    monkeypatch.setenv("FANTASY_MODELO_AGENTE", "otro-modelo")
    monkeypatch.setenv("FANTASY_DATOS_DIR", "/tmp/fc")

    config = cargar_configuracion()

    assert config.modelo_agente == "otro-modelo"
    assert config.datos_dir == Path("/tmp/fc")
    assert config.modelo_extraccion == "gpt-5.4-nano"
    assert config.modelo_normalizacion == "gpt-5.4-nano"
    assert config.modelo_embeddings == "text-embedding-3-small"


def test_devuelve_las_claves_definidas_en_el_entorno(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-prueba")
    monkeypatch.setenv("YOUTUBE_API_KEY", "yt-prueba")

    config = cargar_configuracion()

    assert config.clave_openai == "sk-prueba"
    assert config.clave_youtube == "yt-prueba"


def test_pedir_una_clave_no_definida_da_error_con_el_nombre_de_la_variable():
    config = cargar_configuracion()

    with pytest.raises(ErrorConfiguracion, match="YOUTUBE_API_KEY"):
        config.clave_youtube


def test_pedir_una_clave_vacia_da_error_con_el_nombre_de_la_variable(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    config = cargar_configuracion()

    with pytest.raises(ErrorConfiguracion, match="OPENAI_API_KEY"):
        config.clave_openai


def test_pedir_una_clave_con_solo_espacios_da_error_con_el_nombre_de_la_variable(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "   ")
    config = cargar_configuracion()

    with pytest.raises(ErrorConfiguracion, match="YOUTUBE_API_KEY"):
        config.clave_youtube


def test_sin_variables_de_proxy_no_hay_proxy():
    config = cargar_configuracion()

    assert config.proxy is None


def test_con_usuario_y_contrasena_devuelve_el_proxy(monkeypatch):
    monkeypatch.setenv("WEBSHARE_PROXY_USERNAME", "usuario-prueba")
    monkeypatch.setenv("WEBSHARE_PROXY_PASSWORD", "contrasena-prueba")

    proxy = cargar_configuracion().proxy

    assert (proxy.usuario, proxy.contrasena) == ("usuario-prueba", "contrasena-prueba")


@pytest.mark.parametrize(
    ("definida", "falta"),
    [
        ("WEBSHARE_PROXY_USERNAME", "WEBSHARE_PROXY_PASSWORD"),
        ("WEBSHARE_PROXY_PASSWORD", "WEBSHARE_PROXY_USERNAME"),
    ],
)
def test_proxy_a_medias_da_error_con_la_variable_que_falta(monkeypatch, definida, falta):
    monkeypatch.setenv(definida, "valor-prueba")
    config = cargar_configuracion()

    with pytest.raises(ErrorConfiguracion, match=falta):
        config.proxy


def test_lee_las_variables_de_un_env_en_el_directorio_de_trabajo(tmp_path):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-del-fichero\n", encoding="utf-8")

    config = cargar_configuracion()

    assert config.clave_openai == "sk-del-fichero"


def test_el_entorno_tiene_prioridad_sobre_el_env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("FANTASY_MODELO_AGENTE=del-fichero\n", encoding="utf-8")
    monkeypatch.setenv("FANTASY_MODELO_AGENTE", "del-entorno")

    config = cargar_configuracion()

    assert config.modelo_agente == "del-entorno"


def test_el_texto_de_la_configuracion_no_contiene_secretos(monkeypatch):
    secretos = {
        "OPENAI_API_KEY": "sk-secreto-openai",
        "YOUTUBE_API_KEY": "yt-secreto-youtube",
        "WEBSHARE_PROXY_PASSWORD": "secreto-contrasena-proxy",
    }
    for variable, valor in secretos.items():
        monkeypatch.setenv(variable, valor)
    monkeypatch.setenv("WEBSHARE_PROXY_USERNAME", "usuario-prueba")

    config = cargar_configuracion()
    texto = f"{config!s} {config!r}"

    for valor in secretos.values():
        assert valor not in texto


def test_los_atributos_de_la_configuracion_como_diccionario_no_contienen_secretos(monkeypatch):
    secretos = {
        "OPENAI_API_KEY": "sk-secreto-openai",
        "YOUTUBE_API_KEY": "yt-secreto-youtube",
        "WEBSHARE_PROXY_PASSWORD": "secreto-contrasena-proxy",
    }
    for variable, valor in secretos.items():
        monkeypatch.setenv(variable, valor)
    monkeypatch.setenv("WEBSHARE_PROXY_USERNAME", "usuario-prueba")

    texto = str(vars(cargar_configuracion()))

    for valor in secretos.values():
        assert valor not in texto


def test_el_texto_del_proxy_no_contiene_la_contrasena(monkeypatch):
    monkeypatch.setenv("WEBSHARE_PROXY_USERNAME", "usuario-prueba")
    monkeypatch.setenv("WEBSHARE_PROXY_PASSWORD", "secreto-contrasena-proxy")

    proxy = cargar_configuracion().proxy
    texto = f"{proxy!s} {proxy!r}"

    assert "secreto-contrasena-proxy" not in texto


# --- Proveedor de los modelos de texto ----------------------------------------------------------


@pytest.mark.parametrize(
    ("valor", "proveedor"),
    [(None, "anthropic"), ("", "anthropic"), ("openai", "openai"), (" Anthropic ", "anthropic")],
    ids=["sin_variable", "vacia", "openai", "mayusculas_y_espacios"],
)
def test_el_proveedor_es_anthropic_por_defecto_y_se_lee_sin_mayusculas_ni_espacios(
    monkeypatch, valor, proveedor
):
    if valor is not None:
        monkeypatch.setenv("FANTASY_PROVEEDOR", valor)

    assert cargar_configuracion().proveedor == proveedor


def test_con_anthropic_y_sin_modelos_definidos_usa_los_modelos_por_defecto_de_anthropic():
    config = cargar_configuracion()

    assert {
        "extraccion": config.modelo_extraccion,
        "normalizacion": config.modelo_normalizacion,
        "agente": config.modelo_agente,
        "embeddings": config.modelo_embeddings,
    } == {
        "extraccion": "claude-sonnet-5-5",
        "normalizacion": "claude-sonnet-5-5",
        "agente": "claude-opus-5-5",
        "embeddings": "text-embedding-3-small",
    }


def test_con_anthropic_el_modelo_del_agente_definido_sustituye_solo_al_del_agente(monkeypatch):
    monkeypatch.setenv("FANTASY_MODELO_AGENTE", "claude-haiku-de-prueba")

    config = cargar_configuracion()

    assert (config.modelo_agente, config.modelo_extraccion, config.modelo_normalizacion) == (
        "claude-haiku-de-prueba",
        "claude-sonnet-5-5",
        "claude-sonnet-5-5",
    )


def test_con_anthropic_fantasy_modelo_embeddings_cambia_el_modelo_de_embeddings(monkeypatch):
    monkeypatch.setenv("FANTASY_MODELO_EMBEDDINGS", "text-embedding-3-large")

    assert cargar_configuracion().modelo_embeddings == "text-embedding-3-large"


def test_la_clave_de_anthropic_se_lee_pero_no_aparece_en_la_representacion_de_la_configuracion(
    monkeypatch,
):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "clave-anthropic-de-prueba")

    config = cargar_configuracion()
    texto = f"{config!s} {config!r} {vars(config)}"

    assert config.clave_anthropic == "clave-anthropic-de-prueba"
    assert "clave-anthropic-de-prueba" not in texto


def test_sin_fantasy_bd_url_usa_la_base_local_de_docker_compose():
    assert (
        cargar_configuracion().bd_url
        == "postgresql+psycopg://fantasy:fantasy@localhost:5432/fantasy"
    )


def test_fantasy_bd_url_cambia_la_base_de_datos(monkeypatch):
    monkeypatch.setenv("FANTASY_BD_URL", "postgresql+psycopg://otro:clave@db:5433/pruebas")

    assert cargar_configuracion().bd_url == "postgresql+psycopg://otro:clave@db:5433/pruebas"
