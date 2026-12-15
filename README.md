# job-radar

Pipeline de ofertas de empleo y radar de skills. Recoge ofertas de varias fuentes (alertas de LinkedIn por correo,
APIs de ATS y scraping solo donde esté permitido), las guarda limpias, validadas y sin duplicados en DuckDB/Parquet,
envía un digest diario por Telegram y compara las skills que piden las ofertas con tu nivel real.

## Estado

| Fase | Contenido | Estado |
|---|---|---|
| 1. Ingesta y datos | IMAP solo lectura, alertas de LinkedIn, esquema normalizado, `id_hash`, DuckDB + Parquet | ✅ |
| 2. Calidad y automatización | Fuente ATS ✅ · Great Expectations ✅ · systemd timer en la EC2 ✅ | ✅ |
| 3. Radar y digest | Skills por diccionario ✅ · roles y radar ✅ · digest 09:30 y 20:30 y bot de Telegram ✅ | ✅ |
| 4. Scraping, match y cierre | Playwright donde se permita, `profile_skills.yaml`, informe semanal | ⏳ |

## Instalación desde cero

**Guía completa paso a paso: [docs/SETUP.md](docs/SETUP.md)** (Oracle Cloud gratis, AWS EC2, Mac con OrbStack o
Docker). En resumen:

1. Crear un bot en @BotFather y sacar tu chat id.
2. Una máquina (Ubuntu o Docker), clonar el repo, rellenar `.env` (token y chat id) y `config/profile.yaml`.
3. `./scripts/install_systemd.sh` o `docker compose up -d --build`.
4. Todo lo demás, desde el bot: tu CV, las empresas (`/empresas`) y qué vacantes buscas (`/familias`).
5. Opcional: el agente de n8n para hablarle en lenguaje normal.

## Uso

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
cp .env.example .env          # solo una vez: IMAP_USER + contraseña de aplicación de Gmail

.venv/bin/python -m job_radar ingest                 # todas las fuentes + validaciones (código 1 si algo falla)
.venv/bin/python -m job_radar ingest --source ats    # una sola fuente: linkedin_email | ats
.venv/bin/python -m job_radar validate               # solo Great Expectations
.venv/bin/python -m job_radar stats                  # conteos, duplicados y últimas corridas
.venv/bin/python -m job_radar radar                  # skills más pedidas por familia de roles (últimos 30 días)
.venv/bin/python -m job_radar radar --role qa_sdet --top 20 --days 90
.venv/bin/python -m job_radar digest --dry-run        # ver el digest sin enviarlo ni marcar nada
.venv/bin/python -m job_radar digest                  # enviarlo por Telegram
.venv/bin/python -m job_radar bot                     # bot de Telegram (Ctrl+C para parar)
.venv/bin/python -m job_radar profile --from-cv cv.md  # skills de tu CV -> config/profile.yaml
.venv/bin/python -m pytest -q
```

Consultar con SQL:

```bash
.venv/bin/python -c "import duckdb; print(duckdb.sql(\"SELECT company, count(*) FROM 'data/parquet/jobs.parquet' GROUP BY 1 ORDER BY 2 DESC LIMIT 10\"))"
```

## Cambiar el enfoque y las empresas desde el bot (sin tocar YAML)

| En el bot | Qué hace | Dónde se guarda (fuera de git) |
|---|---|---|
| `/empresas` | Lista tus empresas con las vacantes guardadas de cada una; 🗑 para borrar (pide confirmación) | `config/empresas.yaml` |
| `/empresa Nombre URL` | Detecta el portal (Greenhouse, Lever, Ashby, Workday, Eightfold, Amazon, sitemap…), prueba que responde y la añade | `config/empresas.yaml` |
| `/familias` (`/familias qa_sdet`) | Las familias de vacantes, sus títulos y búsquedas, y si son ⭐ objetivo, ➕ adyacente o fuera | — |
| `/familia qa_sdet titulos + playwright` | Añade (`+`) o quita (`-`) títulos, `excluir` o `busquedas`; `general` = los de ninguna familia; una familia nueva se crea al darle títulos | `config/roles.local.yaml` |
| `/familia qa_sdet objetivo` · `adyacente` · `fuera` · `borrar` | Cuánto puntúa la familia (o la borra) | `config/profile.yaml` |

`config/sources.yaml` y `config/roles.yaml` (en git) son solo el punto de partida: la primera vez se copian a esos
archivos y desde entonces mandan los tuyos. Así `git pull` nunca choca con lo que cambies en el bot. El filtro de
títulos de la ingesta sale de los títulos de todas las familias más los de `general`. Las pruebas usan copias fijas
(`tests/fixtures/roles.yaml`), así que cambiar tus familias no las rompe.

## Diseño

```
fuente (correo, ATS…) ──▶ parser propio ──▶ normalize.build_job() ──▶ Job (esquema validado)
                                                                        │
                                       store.save(): dedupe por id_hash y URL canónica, upsert en DuckDB
                                                                        │
                                       data/jobs.duckdb ──▶ data/parquet/{jobs,ingest_runs}.parquet
```

**Esquema** (`schema.py`): título, empresa, ubicación, modalidad (`remote/hybrid/onsite/unknown`), jornada
(`part_time/full_time/unknown`), horas semanales, salario (mín., máx., moneda, periodo), descripción, fuente,
id en la fuente, URL canónica, `complete`, fechas. Una fila no entra si falta título, URL o `id_hash`, o si la
modalidad o la jornada tienen un valor fuera de la lista.

### Fuentes

| Fuente | Qué trae | Configuración |
|---|---|---|
| `linkedin_email` | Alertas de LinkedIn por IMAP: título, empresa, ubicación (sin descripción) | `.env` |
| `greenhouse`, `lever`, `ashby`, `recruitee`, `pinpoint` | API pública del portal de empleo de cada empresa: descripción completa, modalidad y jornada estructuradas | `config/sources.yaml` |
| `workday` | La API JSON que usa la propia página de empleo (HP, BBVA, Santander), filtrada por país | `config/sources.yaml` |
| `eightfold` | La API JSON que usa la página de empleo de HP, filtrada por país | `config/sources.yaml` |
| `manfred` | Portal de empleo tech: su sitemap de ofertas y el JSON de cada página (empresa, ciudad, remoto, salario) | `config/sources.yaml` |
| `remotive`, `jobicy`, `getonboard`, `remoteok` | Portales de empleo remoto (API pública), solo ofertas abiertas a tu región | `config/sources.yaml` → `boards` |
| `usal`, `ecyl` | Bolsa de empleo y prácticas de la USAL (RSS) y ofertas del ECYL (datos abiertos de la Junta de CyL) | `config/sources.yaml` → `boards` |
| `manual` | Ofertas que le mandas al bot: enlace y, si quieres, título y descripción | Telegram |
| `sitemap` | El índice para buscadores del sitio (SuccessFactors, WordPress…: Deloitte, KPMG, EY, Indra…). Solo se descargan las páginas nuevas que pasan los filtros, respetando robots.txt | `config/sources.yaml` |
| `rss` | El RSS de la categoría de empleo de una web (WordPress: `…/category/empleo/feed/`) | `config/sources.yaml` |

De los ATS solo se guardan las ofertas de España/Europa o remotas y de las familias de roles del radar
(data, QA/SDET, IA…), **en todos los niveles**: el radar mide la demanda del mercado y el digest filtrará después.
El correo se ingiere primero: si la misma oferta llega luego por el ATS, se completa la fila existente.

### Validaciones (Great Expectations)

Se ejecutan al final de cada ingesta y quedan en la tabla `validation_runs`:

| Suite | Expectativa |
|---|---|
| `jobs` | `id_hash` y `url` únicos · campos obligatorios no nulos · modalidad, jornada y fuente dentro de su lista · URL `https://` · `id_hash` de 16 caracteres |
| `jobs` | Fechas coherentes: `posted_at ≤ ingested_at ≤ last_seen_at` |
| `jobs` | Rangos: `salary_min ≤ salary_max` · horas semanales entre 1 y 60 · toda oferta completa tiene descripción |
| `volume_24h` | Cada fuente leyó un mínimo de ofertas en las últimas 24 h (correo ≥ 1, ATS ≥ 10): una fuente caída o un cambio de formato se detectan aunque no lancen error |

### Radar de skills

Cada ingesta termina recalculando dos tablas derivadas a partir de `jobs` y de dos diccionarios en YAML:

| Tabla | Contenido | Regla |
|---|---|---|
| `job_roles` | Una familia por oferta (las de `config/roles.yaml`, u `other`) | Por el **título**, con `config/roles.yaml`: la primera familia del archivo cuyo `include` coincide y cuyo `exclude` no |
| `job_skills` | Una fila por skill encontrada en la descripción | Con `config/skills.yaml`: palabra completa, una vez por oferta, sin contar el nombre de la empresa que publica |

- **Derivadas, no guardadas en `jobs`:** si cambias un YAML, la siguiente corrida reclasifica todo el histórico.
  No hay migraciones ni datos viejos con reglas viejas.
- **El % de cada skill se calcula sobre las ofertas con descripción**, y el informe muestra siempre esa *n*.
  Con menos de 10 se marca como poco fiable: las alertas de LinkedIn no traen descripción.

### Puntuación frente a tu perfil

`scoring.py` da a cada oferta una nota de 0 a 10 con reglas explicables, frente a `config/profile.yaml` (tus skills
verificadas, idiomas, ciudades, horas máximas y salario mínimo; no se sube a git, ver `profile.example.yaml`).
Las skills salen de tu CV con el mismo extractor que las ofertas, así el match compara igual con igual; el CV se lee
en local y no se guarda (en el servidor solo hace falta la lista):

```bash
.venv/bin/python -m job_radar profile --from-cv RUTA/master_resume.md   # + skills_extra / skills_exclude a mano
```


| Regla | Puntos |
|---|---|
| Familia de rol | tu área +5 · cercana +3 · otra +1 |
| Match con tu CV | +1 por skill de la oferta que tienes (máx. +4) · −1 si pide 6+ que no tienes |
| Sin descripción (alertas de correo) | +1, máximo 8 |
| Nivel | junior / prácticas +1 · senior −1 en tu área; máximo 3 en las cercanas |
| Topes | presencial/híbrido fuera de tus ciudades ≤ 2 · remoto para otro país ≤ 2 · idioma que no hablas ≤ 3 · salario bajo tu mínimo ≤ 4 · estafa = 0 |
| Empresas top (`top_companies`, nombre exacto) | mínimo `min_score` si el rol es de tus familias y no es senior; no salva otro país, idioma ni estafa |

El digest y `/pendientes` solo muestran las de nota ≥ `min_score` (5), de mayor a menor y con sus motivos; las de
nota ≥ `alert_score` (8) llegan al momento, al terminar cada ingesta. Como el radar, `job_scores` se recalcula entera
en cada corrida: cambiar el perfil repuntúa todo el histórico. Sin perfil, el digest funciona por familia de rol.

### Digest y bot de Telegram

- **Digest (09:30 y 20:30 Madrid):** ofertas nuevas de las familias del radar desde el último digest, cada una UNA vez
  (tabla `digest_items`). Filtros en `config/digest.yaml`: ubicaciones y títulos excluidos (senior, lead…),
  antigüedad máxima y aviso ⚠️ en jornada completa. Reparto justo: una oferta de cada familia por turno, para
  que QA no ocupe todos los huecos. Al pie, cómo van tus postulaciones (las skills más pedidas, en `/radar`).
- **Seguimiento (`tracker.py`):** cada oferta tiene un número fijo `#N` y un estado: nueva → preparando →
  postulada → entrevista → oferta / rechazada, más descartada y archivada. Notas con fecha y recordatorio de las
  postuladas hace 7+ días sin respuesta en `/seguimiento`.
- **Botones ✅ / ❌** en cada oferta: postulada o descartada (con deshacer).
- **Comandos** (el menú «/» solo enseña /pendientes, /ver, /parecidas, /seguimiento, /postuladas, /formulario,
  /cv, /actualizar, /empresas, /familias y /ayuda; el resto funciona si lo escribes): `/hoy` (digest ahora), `/pendientes` (sin revisar), `/todas` (historial, por páginas), `/ver N`,
  `/postule N [nota]`, `/preparando`, `/entrevista`, `/oferta`, `/rechazada`, `/descartar`, `/archivar`,
  `/nueva` (deshacer), `/nota N texto`, `/postuladas` (a cuáles te postulaste, con sus skills ✅/❌), `/seguimiento`, `/estado`, `/tracker` (CSV), `/actualizar` (antes `/buscar`; ingesta ahora, en
  segundo plano), `/radar [familia]`, `/ayuda`. Un mensaje con un enlace guarda esa oferta (fuente `manual`), o
  la completa si ya existía sin descripción.
- **Long polling**, no webhook: el servidor no abre puertos de entrada. La lógica (`bot.handle_update`) no
  depende del transporte (`telegram.py`), así que se prueba con un cliente falso y podría pasar a webhook.
- **Solo responde a `TELEGRAM_CHAT_ID`.** El token nunca aparece en logs ni errores.
- **DuckDB admite un solo proceso escritor:** la ingesta lee todas las fuentes antes de abrir la base, y el bot
  y el digest esperan hasta que quede libre.

### Formularios de contacto (`/formulario`)

Para empresas sin portal de empleo, solo con un formulario de "contacto" o "trabaja con nosotros":

1. Le mandas al bot tu CV en PDF (se guarda en `data/cv/cv.pdf`; para cambiarlo, mándalo de nuevo; `/cv` lo comprueba).
   Para adaptarlo a ofertas con el agente, mándalo también en `.txt` con el pie «es» o «en» (`data/cv/cv_es.txt`,
   `cv_en.txt`); n8n lo lee con `GET /cv?lang=es`.
2. `/formulario URL`: abre la página con Playwright, reconoce los campos (nombre, apellidos, correo, teléfono,
   CV, mensaje…), redacta con **Gemini** un mensaje personalizado para esa empresa **solo con lo que dice tu CV**,
   rellena el formulario **sin enviarlo** y te manda una captura y un resumen.
3. ✅ Enviar · ✏️ Cambiar mensaje · ❌ Cancelar. Solo con ✅ lo envía; queda como postulada en tu seguimiento.

No resuelve CAPTCHAs ni responde preguntas sensibles (salario, visado, edad…): te las deja a ti. Las casillas de
privacidad se marcan solo al enviar y el resumen te dice cuáles son. Requiere `GEMINI_API_KEY` en `.env` y la
sección `contact` en `config/profile.yaml`; sin Gemini usa un mensaje genérico.

### Decisiones

- **`id_hash` = empresa + título + ciudad normalizados** (sin acentos, sin "(m/f/d)", sin "- Remoto", sin
  rangos salariales ni sufijos legales). Así la misma oferta que llega por LinkedIn y por el ATS de la empresa
  es una sola fila. **Segunda llave: la URL canónica**; si LinkedIn cambia el título de una oferta, su URL sigue
  identificándola.
- **Upsert, no sobrescritura.** Una oferta repetida solo actualiza `last_seen_at` y la lista `sources`. Si la
  versión nueva es completa (con descripción) y la guardada no, se completan descripción, modalidad, jornada y
  salario. Nunca se pierde información.
- **Cada ingesta queda registrada** en `ingest_runs` (leídas, únicas, nuevas, existentes, error). Así una
  fuente caída se ve en los datos y no pasa en silencio.
- **Reglas, no modelos.** Modalidad, jornada y salario salen de expresiones regulares probadas en Pytest:
  son reproducibles, explicables y no necesitan ninguna API en el servidor.
- **Las validaciones bloquean la corrida**, no solo avisan: si una falla, el comando termina con código 1 y el
  timer de systemd lo registra como fallo.
- **DuckDB como base y Parquet como copia de intercambio:** SQL local sin servidor, y archivos que cualquier
  herramienta (pandas, Polars, Athena) puede leer.

### Limitaciones conocidas

- **LinkedIn prohíbe el scraping:** su única vía es el correo de alertas, que solo trae título, empresa y
  ubicación (`complete = false`). Modalidad y jornada quedan `unknown` salvo que el título las diga.
- Dos ofertas distintas con el mismo título, empresa y ciudad se consideran la misma. Es poco frecuente y es
  preferible a duplicar.
- El salario solo se reconoce si aparece con moneda (`€30.000`, `$35/hr`); sin moneda no se adivina.

## Despliegue

Ver [docs/SETUP.md](docs/SETUP.md): servidor Linux con systemd (Oracle, EC2, OrbStack) o Docker
(`Dockerfile` + `docker-compose.yml`, con n8n opcional). Si una validación falla, la ingesta termina con error y
queda marcada en los logs (`systemctl status` o `docker compose logs cron`).

## Agente de n8n (opcional)

Para hablarle al bot en lenguaje normal: el bot reenvía el texto libre a un webhook de n8n, cuyo agente usa la API
de job-radar (puerto 8765, cabecera `X-Job-Radar-Token`). Cómo montarlo, nodo por nodo: [docs/SETUP.md](docs/SETUP.md#agente-de-n8n-opcional).

## Skills de Claude Code (opcional)

En `.claude/skills/` hay tres ayudas para Claude Code: puntuar una oferta, adaptar el CV y redactar respuestas de
formularios, siempre con datos verificados. Cómo prepararlas: [docs/SETUP.md](docs/SETUP.md#skills-de-claude-code-opcional).

## Uso responsable

job-radar es para la búsqueda de empleo de **una persona**, con poco tráfico:

- Solo lee APIs públicas, feeds y sitemaps, y **respeta robots.txt** (si un sitio lo prohíbe, no se lee: por eso
  no está Google Careers). Pausa entre peticiones y reintenta cuando el portal pide esperar (429).
- **No hace scraping de LinkedIn**: sus ofertas llegan por las alertas de correo que tú mismo creas.
- No esquiva CAPTCHAs ni protecciones anti-bot, y **nunca envía una postulación sin tu aprobación** (/formulario
  prepara el mensaje y espera a que pulses Enviar).
- Si añades empresas, mantén el mismo criterio: lo que la empresa publica para que se lea.

## Licencia

MIT: ver [LICENSE](LICENSE).

## Seguridad

- IMAP en modo **solo lectura** (`select(readonly=True)` + `BODY.PEEK`): no marca, mueve ni borra correos.
- Se usa una **contraseña de aplicación** de Gmail, revocable, nunca la contraseña de la cuenta.
- `.env`, `data/` y los archivos DuckDB/Parquet están en `.gitignore`.
- El bot de Telegram solo atiende a tu chat y nunca imprime el token.
