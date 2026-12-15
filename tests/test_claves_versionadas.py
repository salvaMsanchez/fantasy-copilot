import re
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
# Claves de Anthropic (`sk-ant-…`) y de OpenAI (`sk-proj-…`) con 20 caracteres o más tras el
# prefijo. Las cadenas cortas de los tests, como `sk-ant-prueba`, no tienen esa forma.
FORMA_DE_CLAVE = re.compile(rb"sk-(?:ant|proj)-[A-Za-z0-9_-]{20,}")


# Los ejemplos se componen por partes para que este archivo no contenga ninguna clave entera.
@pytest.mark.parametrize(
    ("cadena", "es_clave"),
    [
        ("sk-ant-" + "api03-AbCdEfGhIjKlMnOpQrSt", True),
        ("sk-proj-" + "A" * 20, True),
        ("sk-ant-prueba", False),
        ("sk-ant-" + "A" * 19, False),
    ],
    ids=["anthropic_larga", "openai_de_20", "anthropic_corta", "anthropic_de_19"],
)
def test_solo_se_detectan_las_cadenas_con_20_caracteres_o_mas_tras_el_prefijo(cadena, es_clave):
    texto = f'CLAVE = "{cadena}"\n'.encode()

    assert bool(FORMA_DE_CLAVE.search(texto)) is es_clave


def test_ningun_archivo_versionado_contiene_una_cadena_con_forma_de_clave():
    versionados = subprocess.run(
        ["git", "ls-files", "-z"], cwd=RAIZ, capture_output=True, check=True
    ).stdout.split(b"\0")

    con_clave = [
        nombre.decode()
        for nombre in versionados
        if nombre
        and (RAIZ / nombre.decode()).is_file()
        and FORMA_DE_CLAVE.search((RAIZ / nombre.decode()).read_bytes())
    ]

    assert con_clave == []
