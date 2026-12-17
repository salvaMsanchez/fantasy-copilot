# Fantasy Copilot — Agente analista con IA

Recomienda alineaciones de LaLiga Fantasy a partir de lo que dicen los analistas en YouTube.

## ¿Qué hace?

Para una jornada, busca los vídeos de los canales de análisis fantasy, descarga sus transcripciones y extrae con un modelo de lenguaje (Claude de Anthropic por defecto, u OpenAI) recomendaciones estructuradas por jugador (alinear o evitar, con confianza y motivo). Los nombres que deforman los subtítulos automáticos ("Rafiña") se resuelven a jugadores oficiales de la lista de Transfermarkt. Con tu plantilla, resume lo que se dice de cada jugador y propone el once.

## Pipeline

```mermaid
flowchart TD
    TM[Transfermarkt] --> J[Lista oficial de jugadores]
    YT[YouTube] --> V[Vídeos de la jornada]
    V --> T[Transcripciones]
    T --> I[Insights]
    I --> N[Nombres resueltos]
    J --> N
    N --> IX[(Postgres con pgvector)]
    P[Tu plantilla] --> PV[Plantilla validada]
    J --> PV
    PV --> A[Agente]
    IX --> A
    A --> O[Once recomendado]
```

## Requisitos

- Python 3.11 o posterior.
- Clave de [Anthropic](https://platform.claude.com), que se crea en la Console, en *API Keys* (no hace falta con el proveedor `openai`).
- Clave de [OpenAI](https://platform.openai.com), siempre: los embeddings del índice son de OpenAI.
- Clave de [YouTube Data API v3](https://console.cloud.google.com), de Google Cloud.
- Un motor de contenedores con `docker compose`, para la base de datos: Docker Desktop, o [Colima](https://github.com/abiosoft/colima) en macOS.
- Opcional: proxy residencial de [Webshare](https://www.webshare.io), si YouTube bloquea la descarga de transcripciones desde tu IP.

## Instalación

```bash
git clone https://github.com/salvaMsanchez/fantasy-copilot.git
cd fantasy-copilot
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
```

Después, rellena las claves en `.env`. Las claves van solo en `.env` o en el entorno, nunca en un archivo versionado: `.env` está en `.gitignore`, y el CI falla si algún archivo del repositorio contiene algo con forma de clave de Anthropic (`sk-ant-…`) u OpenAI (`sk-proj-…`).

## Base de datos

Postgres con pgvector corre en un contenedor. Desde la raíz del repositorio:

```bash
colima start          # solo con Colima, antes de cualquier comando de docker
docker compose up -d  # levanta Postgres en localhost:5432
docker compose down   # lo para y conserva los datos
fantasy-copilot migrar  # crea o actualiza el esquema; repetirlo no cambia nada
```

`ingesta`, `recomendar` y `evaluar` necesitan la base levantada y migrada: la lista oficial de jugadores de cada temporada se descarga de Transfermarkt la primera vez y queda guardada en ella.

Para pasar a la base las jornadas que ya se ingirieron en JSON, sin volver a llamar a los modelos, ejecuta `fantasy-copilot importar` después de `fantasy-copilot migrar`. Lee `FANTASY_DATOS_DIR`, no toca sus ficheros y se puede repetir: deja lo mismo que una sola vez. Si algún fichero está dañado, lo nombra y no importa nada.

Crea dos bases, `fantasy` (de trabajo) y `fantasy_tests` (solo para los tests), con el usuario `fantasy` y la contraseña `fantasy`, que son credenciales de desarrollo. Los datos se guardan en un volumen y sobreviven a `docker compose down`. `docker compose down -v` borra el volumen, y al volver a levantarla las dos bases se crean vacías.

### Revisar los nombres eliminados

Los nombres que la resolución no asigna a ningún jugador se eliminan con sus insights. Para corregirlos a mano:

```bash
fantasy-copilot revisar --jornada 15 --temporada 2026
```

escribe `datos/revision/2026-15.json` con cada nombre eliminado, su cita, el motivo y hasta cinco candidatos de la lista oficial. Rellena `jugador_id` (el identificador de Transfermarkt que aparece en los candidatos) en los que sepas y deja `null` en el resto; después:

```bash
fantasy-copilot revisar --aplicar datos/revision/2026-15.json
```

guarda cada corrección como alias del jugador en la temporada (las jornadas siguientes ya no preguntan al modelo por ese nombre) y recupera sus insights en esa jornada. No llama a ningún modelo y se puede repetir.

## Variables de entorno

Se leen del entorno o del fichero `.env` del directorio desde el que se ejecuta el comando.

| Variable | Obligatoria | Uso | Por defecto |
|----------|-------------|-----|-------------|
| `FANTASY_PROVEEDOR` | No | Proveedor de los modelos de texto: `anthropic` u `openai` | `anthropic` |
| `ANTHROPIC_API_KEY` | Sí, con el proveedor `anthropic` | Extracción, resolución de nombres, recomendación y juez de la evaluación | — |
| `OPENAI_API_KEY` | Sí | Embeddings; con el proveedor `openai`, también los modelos de texto | — |
| `YOUTUBE_API_KEY` | Sí, para `ingesta` | Búsqueda de vídeos | — |
| `WEBSHARE_PROXY_USERNAME` | No | Proxy para las transcripciones; se definen las dos o ninguna | — |
| `WEBSHARE_PROXY_PASSWORD` | No | Proxy para las transcripciones; se definen las dos o ninguna | — |
| `FANTASY_BD_URL` | No | Base de datos de trabajo | `postgresql+psycopg://fantasy:fantasy@localhost:5432/fantasy` |
| `FANTASY_BD_TESTS_URL` | No | Base de los tests de base de datos; sin ella, esos tests se saltan | — |
| `FANTASY_DATOS_DIR` | No | Carpeta donde se guardan los datos | `datos` |
| `FANTASY_MODELO_EXTRACCION` | No | Modelo que extrae los insights | `claude-sonnet-5-5` · `gpt-5.4-nano` |
| `FANTASY_MODELO_NORMALIZACION` | No | Modelo que resuelve los nombres | `claude-sonnet-5-5` · `gpt-5.4-nano` |
| `FANTASY_MODELO_AGENTE` | No | Modelo que resume, recomienda el once y juzga la fidelidad | `claude-opus-5-5` · `gpt-5.4-mini` |
| `FANTASY_MODELO_EMBEDDINGS` | No | Modelo de embeddings del índice, siempre de OpenAI | `text-embedding-3-small` |

Los modelos por defecto dependen del proveedor (Anthropic · OpenAI). Si se define uno, se usa ese con cualquier proveedor; para cambiar de proveedor basta con cambiar `FANTASY_PROVEEDOR` y dejar los modelos vacíos.

## Uso

La temporada es el año en que empieza: la 2026-27 es `2026`. La jornada va de 1 a 38.

### 1. Ingesta de una jornada

```bash
fantasy-copilot ingesta --jornada 12 --temporada 2026
```

Descarga la lista oficial de jugadores de la temporada (solo la primera vez), busca los vídeos de la jornada, descarga sus transcripciones, extrae los insights y resuelve los nombres. Todo queda en la base de datos: jugadores, vídeos, transcripciones, insights (con su jugador cuando el nombre se resuelve) y nombres eliminados. Las transcripciones de un mismo canal que repiten el contenido de otra (un directo subido dos veces, un podcast con otro título) solo se extraen una vez. Termina con un resumen de cifras: vídeos, transcripciones obtenidas, no disponibles y duplicadas, insights extraídos, textos fallidos, insights normalizados y nombres eliminados.

Si se vuelve a ejecutar para la misma jornada, cada etapa aprovecha lo que ya guardó: solo se procesa lo nuevo y lo que falló.

### 2. Recomendación del once

```bash
cp plantilla.ejemplo.json plantilla.json
fantasy-copilot recomendar --jornada 12 --temporada 2026 --plantilla plantilla.json
```

Necesita haber ejecutado antes la ingesta de esa jornada y temporada. Imprime los once jugadores con su posición, confianza y justificación, seguidos de las advertencias y de un resumen. La recomendación queda guardada en la base, una por jornada, temporada y plantilla: repetir el comando con la misma plantilla la sustituye.

### Formato de la plantilla

Un fichero JSON con la lista de jugadores de tu equipo, como `plantilla.ejemplo.json`:

```json
[
  {"nombre": "Augusto Batalla", "posicion": "portero"},
  {"nombre": "Andrei Ratiu", "posicion": "defensa"},
  {"nombre": "Aleix Febas", "posicion": "centrocampista"},
  {"nombre": "Iván Azón", "posicion": "delantero"}
]
```

- Al menos 11 jugadores, sin repetir ninguno.
- `posicion` es la de fantasy: `portero`, `defensa`, `centrocampista` o `delantero`.
- `nombre` puede ser aproximado (`"Vini Jr"`, `"Kubo"`): si no coincide con el oficial sin contar mayúsculas ni tildes, se resuelve con el mismo modelo que los nombres de la ingesta, y `recomendar` escribe a qué jugador se ha asignado (`Vini Jr → Vinícius Júnior (Real Madrid CF)`).
- `equipo` es opcional, con el nombre que figura en la lista oficial (`"CA Osasuna"`): limita la búsqueda a ese equipo y deshace los nombres repetidos.
- `nombre` se compara primero con la lista oficial de Transfermarkt sin distinguir mayúsculas ni tildes: `"goncalo guedes"` vale por `Gonçalo Guedes`. Si un nombre no se resuelve, coincide con dos jugadores o se repite, el comando termina con un mensaje que lo indica.

### 3. Evaluación

```bash
pip install -e ".[eval]"
fantasy-copilot evaluar
```

Mide cada etapa contra conjuntos etiquetados a mano y escribe un informe en `datos/evaluacion/informes/<AAAA-MM-DD>.md` (si se repite el mismo día, lo sustituye). Necesita el extra `eval` (RAGAS) y hace peticiones de pago al proveedor elegido (y a OpenAI para los embeddings): extrae los textos, resuelve los nombres, recomienda cada caso y usa el modelo del agente como juez de la fidelidad. También descarga de futbolfantasy.com los puntos que falten de cada jornada evaluada y de las anteriores, y la lista oficial de Transfermarkt si no está.

Los conjuntos van en `datos/evaluacion/`, fuera de git. Basta con uno; los que falten se indican en el informe:

- `nombres.json`: la temporada y los nombres transcritos con su jugador correcto (`null` si no es ningún jugador).

  ```json
  {"temporada": 2026, "nombres": [{"nombre_transcrito": "Rafiña", "cita": "Rafiña está en un momento brutal", "jugador_id": "411295"}]}
  ```

- `extraccion.json`: textos de vídeos con los insights que deberían salir de cada uno.

  ```json
  {"textos": [{"canal": "carrasco", "video_id": "abc123def45", "titulo": "ONCE IDEAL JORNADA 8", "fecha": "2026-10-15", "jornada": 8, "temporada": 2026, "url": "https://www.youtube.com/watch?v=abc123def45", "chunk": 0, "texto": "…", "insights_esperados": [{"jugador": "Pedri", "accion": "alinear"}]}]}
  ```

- `recomendacion.json`: casos de una jornada ya ingerida y una plantilla con el formato de `--plantilla`. Un caso de una jornada sin ingesta se salta con un aviso.

  ```json
  {"casos": [{"temporada": 2026, "jornada": 8, "plantilla": [{"nombre": "Augusto Batalla", "posicion": "portero"}]}]}
  ```

El informe da la precisión y la cobertura de los nombres y de la extracción, el porcentaje de nombres eliminados, la recuperación del índice, los puntos del once recomendado frente al mejor once posible y a una elección simple por media de puntos, la fidelidad de los insights y de los resúmenes, y las afirmaciones que el juez no ve respaldadas.

Además mide cada recomendación que guardó `recomendar` cuya jornada ya tiene puntos definitivos, sin volver a llamar al modelo: sus puntos frente al mejor once y a la elección simple, y la proporción media. Las que aún no tienen puntos definitivos se saltan con un aviso.

## Fuentes de datos y uso

- **Transcripciones:** proceden de vídeos públicos de YouTube de los canales de análisis [Carrasco](https://www.youtube.com/channel/UCu7ZOzCUgWpvvJzYAdnw0_Q) y [Jornada Perfecta](https://www.youtube.com/channel/UCvMw41zGXyYYPDvyXcHZfug). Cada insight guarda el enlace al vídeo del que sale.
- **Jugadores:** la lista oficial de jugadores de LaLiga procede de [Transfermarkt](https://www.transfermarkt.es), una vez por temporada y con pausas entre peticiones.
- **Puntos:** los puntos de LaLiga Fantasy de cada jornada, para evaluar las recomendaciones, proceden de [futbolfantasy.com](https://www.futbolfantasy.com), con una sola petición por jornada que se guarda para no repetirla.
- **Uso:** educativo y no comercial, dentro de un programa de formación. No se cobra por nada.
- **Sin redistribución:** el repositorio no incluye transcripciones ni datos descargados; cada uno los obtiene al ejecutar la ingesta, y quedan en su base de datos local y en `datos/`, excluida de git.
- **Autoría:** los análisis y opiniones son de sus creadores. Este proyecto solo los resume y enlaza a los vídeos originales.

## Notebook original

`agente_analista.ipynb` es el prototipo con el que empezó el proyecto, pensado para Google Colab, y la base del paquete actual. Se conserva como referencia: incluye un chat con Gradio que todavía no está en el paquete. Para ejecutar el proyecto se usan los comandos de arriba.

## Desarrollo

```bash
pip install -e ".[dev,eval]"
python -m pytest
ruff check src tests
```

Los tests de base de datos usan `FANTASY_BD_TESTS_URL` y nunca `FANTASY_BD_URL`, y vacían esa base en cada test: con `docker compose`, `postgresql+psycopg://fantasy:fantasy@localhost:5432/fantasy_tests`.

## Tecnologías

- Python · argparse
- Anthropic: API de mensajes con salida estructurada y herramientas
- OpenAI: chat completions con salida estructurada y herramientas, embeddings
- Postgres con pgvector · SQLAlchemy · Alembic
- YouTube Data API v3 (`google-api-python-client`) · `youtube-transcript-api` · Webshare
- Transfermarkt (`requests` y Beautiful Soup) · RapidFuzz

## Autor

Salvador Moreno Sánchez  
Programa Técnico Avanzado en Ingeniería de IA
