import re
import subprocess
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
# Claves de Anthropic (`sk-ant-…`) y de OpenAI (`sk-proj-…`) con 20 caracteres o más tras el
# prefijo. Las cadenas cortas de los tests, como `sk-ant-prueba`, no tienen esa forma.
FORMA_DE_CLAVE = re.compile(rb"sk-(?:ant|proj)-[A-Za-z0-9_-]{20,}")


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
