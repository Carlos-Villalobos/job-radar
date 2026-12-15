# job-radar

Busca ofertas de empleo varias veces al día, las puntúa de 0 a 10 frente a tu perfil y te manda las buenas por un bot
de Telegram. Desde el bot también eliges las empresas, los tipos de vacante y llevas el seguimiento de tus postulaciones.

Funciona en **cualquier nube o en tu propio ordenador**: un Linux con systemd, o Docker. Viene preparado para buscar
**en España y en remoto desde Europa**; para otro país cambia `filters` y `boards` en `config/sources.local.yaml`
(las claves están explicadas en `config/sources.yaml`) y añade empresas de allí.

**Contenido:** [Instalación](#instalación) · [Primeros pasos en el bot](#primeros-pasos-en-el-bot) ·
[Empresas y vacantes](#cambiar-el-enfoque-y-las-empresas-desde-el-bot-sin-tocar-yaml) ·
[Agente de n8n](#agente-de-n8n-opcional) · [Skills de Claude Code](#skills-de-claude-code-opcional) ·
[Problemas frecuentes](#problemas-frecuentes) · [Cómo funciona por dentro](#cómo-funciona-por-dentro) ·
[Uso responsable](#uso-responsable)

## Instalación

1. Haz lo de [antes de empezar](#antes-de-empezar).
2. Abre **solo tu opción** en [elige dónde instalarlo](#elige-dónde-instalarlo).
3. Sigue con los [primeros pasos en el bot](#primeros-pasos-en-el-bot).

### Antes de empezar

#### Tu bot de Telegram (5 minutos)

1. En Telegram, abre **@BotFather** → `/newbot` → elige nombre y usuario. Te da un **token** (`123456:ABC…`).
   Es una contraseña: no lo pegues en chats ni en el código, solo en el archivo `.env` del servidor.
2. Escribe cualquier cosa a tu bot nuevo (por ejemplo `/start`).
3. Tu **chat id**: abre en el navegador `https://api.telegram.org/bot<TOKEN>/getUpdates` (con tu token en lugar
   de `<TOKEN>`) y busca `"chat":{"id":123456789` → ese número es tu chat id.

El bot solo atiende a ese chat id: nadie más puede usarlo.

#### Opcionales (puedes añadirlos después)

| Qué | Para qué | Dónde se consigue |
|---|---|---|
| Contraseña de aplicación de Gmail | Leer las alertas de empleo de LinkedIn de tu correo (solo lectura) | myaccount.google.com/apppasswords (necesita verificación en 2 pasos) |
| Clave de Gemini | Redactar mensajes en `/formulario` | aistudio.google.com → *Get API key* (plan gratuito) |
| Agente de n8n | Hablarle al bot en lenguaje normal | Ver [Agente de n8n](#agente-de-n8n-opcional) |

### Elige dónde instalarlo

Pulsa en una para abrirla. A, B, C y E siguen después con el [paso común en Linux](#paso-común-en-linux-ubuntu); D no lo necesita.

<details>
<summary><b>A. Oracle Cloud (Always Free)</b> — gratis si hay máquinas libres en tu región · funciona 24 h</summary>

1. Crea la cuenta en **cloud.oracle.com** (pide tarjeta para verificar; no cobra en *Always Free*).
   **La región de inicio (home region) no se puede cambiar después** y las máquinas gratis solo se crean en ella:
   elige la más cercana (p. ej. *Spain Central (Madrid)*).
2. *Compute → Instances → Create instance*:
   - **Image**: Canonical Ubuntu 24.04.
   - **Shape**: *Ampere* → `VM.Standard.A1.Flex` con **1 OCPU y 6 GB** (dentro de lo gratis). La `E2.1.Micro`
     (1 GB) también es gratis pero va justa: si la usas, añade swap (ver [paso común](#paso-común-en-linux-ubuntu)).
   - **SSH keys**: *Generate a key pair* y descarga la clave privada (o sube tu `~/.ssh/id_ed25519.pub`).
   - Si sale **"Out of capacity"**: no hay ARM libres ahora en tu región. Reintenta más tarde (a otras horas suele
     haber) o prueba otro *Availability Domain*.
3. Conéctate: `ssh -i clave-descargada.key ubuntu@IP_PUBLICA` (si se queja de permisos: `chmod 600 clave-descargada.key`).
4. **No hace falta abrir ningún puerto**: el bot solo hace conexiones de salida a Telegram. Deja la red como viene
   (solo SSH, puerto 22).
5. Sigue con el [paso común en Linux](#paso-común-en-linux-ubuntu).

</details>

<details>
<summary><b>B. AWS EC2</b> — mira la capa gratuita y los precios actuales · funciona 24 h</summary>

1. Consola de AWS → **EC2 → Launch instance** (elige tu región arriba a la derecha, p. ej. *eu-south-2 Spain*):
   - **AMI**: Ubuntu Server 24.04 LTS.
   - **Tipo**: `t3.micro` o `t4g.micro` (1 GB: añade swap en el paso común) o `t4g.small` (2 GB, más holgado).
   - **Key pair**: crea uno y descarga el `.pem`.
   - **Network / Security group**: solo **SSH (22)**, idealmente *My IP*. No abras más puertos.
   - **Storage**: 20 GB.
2. Conéctate: `chmod 600 tu-clave.pem && ssh -i tu-clave.pem ubuntu@IP_PUBLICA`.
3. Sigue con el [paso común en Linux](#paso-común-en-linux-ubuntu).
4. Opcional, para gastar menos: *Instance Scheduler* o una regla de EventBridge que la encienda a las 09:00 y la
   apague a las 21:00. Los horarios de job-radar ya caben en esa franja y, si estaba apagada a una hora programada,
   la tarea se ejecuta al arrancar.

</details>

<details>
<summary><b>C. Mac con OrbStack</b> — sin servidor que pagar · solo con el Mac encendido y sin dormir</summary>

OrbStack crea máquinas Linux ligeras dentro del Mac (con systemd, igual que un servidor).

1. Instala OrbStack: **orbstack.dev** (o `brew install orbstack`) y ábrelo una vez.
2. En la Terminal del Mac:

   ```bash
   orb create ubuntu:24.04 job-radar
   orb -m job-radar          # entras en la máquina Linux
   ```

3. Sigue con el [paso común en Linux](#paso-común-en-linux-ubuntu) (dentro de esa máquina).
4. Para que funcione, el Mac debe estar **encendido y sin dormir**: *Ajustes → Batería / Energía → evitar
   reposo automático* (o `caffeinate -s` mientras lo uses). Si el Mac duerme a una hora programada, la tarea se
   ejecuta al despertar.

¿Prefieres contenedores? OrbStack también trae Docker: usa la opción D.

</details>

<details>
<summary><b>D. Docker (cualquier sitio)</b> — Mac, Windows, Linux o NAS</summary>

Sirve en Mac (OrbStack o Docker Desktop), Linux o Windows (Docker Desktop con WSL). Necesitas `git` y Docker.

```bash
git clone https://github.com/Carlos-Villalobos/job-radar.git job-radar && cd job-radar
cp .env.example .env && nano .env                  # mínimo: TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID («Tu bot de Telegram»)
cp config/profile.example.yaml config/profile.yaml && nano config/profile.yaml
mkdir -p data
docker compose up -d --build                       # bot + tareas programadas
docker compose run --rm bot python -m job_radar ingest     # primera búsqueda ahora, sin esperar al horario
```

Crea `.env` **antes** del `docker compose up`: si no existe, Docker crea una carpeta con ese nombre y el bot no arranca.

Qué se levanta (`docker-compose.yml`):

| Servicio | Qué hace |
|---|---|
| `bot` | El bot de Telegram y la API para n8n (puerto 8765, solo dentro de la red de Docker) |
| `cron` | Ingesta a las 09:05, 12:00, 15:00, 18:00 y 20:15; digest a las 09:30 y 20:30 (hora de Madrid) |
| `n8n` | Opcional (`--profile n8n`): el agente para hablarle en lenguaje normal |

Tus datos quedan fuera de los contenedores, en la carpeta del proyecto: `data/` (la base), `config/` (perfil,
empresas y familias) y `.env`. Actualizar no los toca.

| Tarea | Comando |
|---|---|
| Logs | `docker compose logs -f bot` (o `cron`) |
| Actualizar | `git pull && docker compose up -d --build` |
| Parar | `docker compose down` |
| Aplicar cambios del `.env` | `docker compose up -d --force-recreate` |
| Otra zona horaria | `docker compose build --build-arg TZ=America/Mexico_City && docker compose up -d` |

En un Mac el bot solo funciona mientras el Mac está encendido y sin dormir (ver opción C).

</details>

<details>
<summary><b>E. Otra nube o un ordenador con Linux</b> — Google Cloud, Azure, Hetzner, mini PC, Raspberry Pi…</summary>

Google Cloud, Azure, Hetzner, un mini PC, una Raspberry Pi… Sirve cualquier máquina que cumpla esto:

- **Ubuntu 24.04** (u otro Linux de 64 bits con systemd) y 1 GB de RAM; mejor 2 GB o más para `/formulario`.
- Conexión **de salida** a internet. No hay que abrir puertos, salvo SSH (22) si es remota.

Entra en ella y sigue el [paso común en Linux](#paso-común-en-linux-ubuntu). Los comandos son para Ubuntu: en otras
distribuciones cambia `apt` por su gestor de paquetes, o usa la opción D.

</details>

### Paso común en Linux (Ubuntu)

<details>
<summary><b>Ver los pasos</b> — solo para las opciones A, B, C y E</summary>

Todo esto se hace **en el servidor** (o en la máquina de OrbStack), como el usuario normal (`ubuntu` o el tuyo).

#### 1. Sistema y swap

```bash
sudo apt update && sudo apt install -y git
curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.local/bin/env    # uv: instala Python y paquetes

# Solo si la máquina tiene 1-2 GB de RAM: 2 GB de swap
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

#### 2. Código y dependencias

```bash
git clone https://github.com/Carlos-Villalobos/job-radar.git ~/job-radar && cd ~/job-radar
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
sudo .venv/bin/playwright install-deps chromium && .venv/bin/playwright install chromium   # para /formulario
```

#### 3. Tus claves (`.env`) y tu perfil

```bash
install -m 600 .env.example .env      # copia con permisos solo para ti
nano .env                             # mínimo: TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID («Tu bot de Telegram»)
cp config/profile.example.yaml config/profile.yaml
nano config/profile.yaml              # tu nota mínima, ciudades, idiomas, horas… (lo de las familias se cambia luego desde el bot)
```

#### 4. Comprobar y dejarlo funcionando solo

```bash
.venv/bin/python -m pytest -q                      # todo en verde
.venv/bin/python -m job_radar ingest               # primera búsqueda (unos minutos)
.venv/bin/python -m job_radar stats                # cuántas ofertas trajo
./scripts/install_systemd.sh                       # ingesta 09:05-20:15, digest 09:30 y 20:30, y el bot siempre activo
```

Escribe `/ayuda` a tu bot: si responde, está listo. Sigue en [Primeros pasos en el bot](#primeros-pasos-en-el-bot).

| Tarea | Comando |
|---|---|
| Ver si el bot está vivo | `systemctl status job-radar-bot` |
| Logs | `journalctl -u job-radar-bot -n 50 --no-pager` (o `job-radar-ingest`, `job-radar-digest`) |
| Próximas ejecuciones | `systemctl list-timers 'job-radar-*'` |
| Actualizar el código | `cd ~/job-radar && git pull && uv pip install --python .venv/bin/python -e ".[dev]" && sudo systemctl restart job-radar-bot` |
| Cambiar horarios o zona horaria | edita `OnCalendar` en `deploy/systemd/*.timer` (vienen en hora de Madrid) y repite `./scripts/install_systemd.sh` |
| Quitarlo todo | `./scripts/install_systemd.sh uninstall` |
| Mover a otra máquina | copia `data/`, `.env` y `config/` (tus empresas, familias y perfil); el resto se reinstala con estos pasos |

</details>

## Primeros pasos en el bot

Casi todo se hace hablando con tu bot:

1. **Tu CV**: mándalo en **PDF** (lo usa `/formulario`) y, si quieres que el agente lo adapte a ofertas, en
   **.txt** con el pie de foto `es` o `en` (o llamado `cv_es.txt` / `cv_en.txt`). `/cv` dice cuáles tiene.
2. **Qué vacantes buscas**: `/familias` muestra los tipos de vacante (QA, automatización, Python/Backend, IA,
   desarrollo…). Marca los tuyos: `/familia qa_sdet objetivo` (+5 puntos) o `adyacente` (+3); el resto, `fuera`.
   Añade o quita palabras: `/familia qa_sdet titulos + playwright`. Más ejemplos con `/familias`.
3. **Dónde buscar**: `/empresas` lista las empresas (🗑 para borrar). Para añadir una: `/empresa Nombre URL` con
   la página de empleo de la empresa (Greenhouse, Lever, Ashby, Workday, Eightfold, Amazon o cualquier web con
   sitemap de vacantes).
4. Portales de empleo generales (Remotive, Jobicy, Getonboard, RemoteOK; también USAL y ECYL para Castilla y León):
   vienen en `config/sources.yaml`. Para cambiarlos, crea `config/sources.local.yaml` con solo lo que cambies, p. ej.
   `boards: {enabled: [remotive, jobicy, usal]}`. Eso, y lo personal de `config/profile.yaml`
   (ciudades, idiomas, salario, horas), es lo que todavía se cambia en un archivo.
5. `/actualizar` busca ya; `/pendientes` enseña lo encontrado. Cada día a las 09:30 y 20:30 te llega el resumen.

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

## Agente de n8n (opcional)

<details>
<summary><b>Ver cómo montarlo</b> — para hablarle al bot en lenguaje normal</summary>

Sin n8n, el texto libre que mandas al bot se busca por nombre. Con n8n, un agente de IA lo entiende ("¿qué tengo
pendiente de 7 o más?", "adapta mi CV a la 945") y consulta job-radar para responder.

```
Telegram → bot ──POST {"text": "..."}──→ n8n: Webhook → AI Agent → Respond to Webhook {"output": "..."}
                                                         └─ herramientas HTTP ──→ API de job-radar (puerto 8765)
```

**1. Arrancar n8n**

- Con Docker (opción D): `docker compose --profile n8n up -d`. Desde n8n la API es `http://bot:8765`.
- En un servidor Linux (opciones A, B, C y E), instala Docker (`curl -fsSL https://get.docker.com | sh`) y:

  ```bash
  sudo docker run -d --name n8n --restart unless-stopped -p 127.0.0.1:5678:5678 \
    --add-host host.docker.internal:host-gateway -v n8n_data:/home/node/.n8n docker.n8n.io/n8nio/n8n
  ```

  Desde n8n la API es `http://host.docker.internal:8765`.

Abrir el editor de n8n: en Docker local, `http://localhost:5678`. En un servidor, desde tu ordenador:
`ssh -L 5678:localhost:5678 ubuntu@IP_PUBLICA` y luego `http://localhost:5678`. n8n no queda expuesto a internet.

**2. Un token secreto compartido.** Genera uno (`openssl rand -hex 24`) y ponlo en `.env` como `N8N_CHAT_TOKEN`.
Con él, el bot abre la API y la API solo responde a quien lo envía en la cabecera `X-Job-Radar-Token`.

**3. El workflow en n8n**

| Nodo | Configuración |
|---|---|
| **Webhook** | Método POST, ruta `job-radar`. *Authentication*: Header Auth, nombre `X-Job-Radar-Token`, valor tu token. *Respond*: Using 'Respond to Webhook' Node. |
| **AI Agent** | *Prompt*: `{{ $json.body.text }}`. *Chat model*: Google Gemini (clave de AI Studio) u otro. *System message*: abajo. |
| **Herramientas** (*HTTP Request Tool*, conectadas al agente) | Todas con la misma credencial Header Auth y la URL base del paso 1. Mínimo: `buscar_db` (GET `/buscar`, query `q` y `min`), `ver_oferta` (GET `/oferta`, query `n`), `pendientes` (GET `/top`), `postuladas` (GET `/postuladas`), `mi_cv` (GET `/cv`, query `lang`). Opcionales: `empresa` (GET `/empresa`, query `nombre` y `q`), `cambiar_estado` (POST `/estado`), `empresa_nueva` (POST `/empresa_nueva`). La lista completa está al principio de `src/job_radar/api.py`. |
| **Respond to Webhook** | *Respond with*: JSON → `{"output": {{ JSON.stringify($json.output) }}}` |

*System message* de partida:

> Eres el asistente de búsqueda de empleo de job-radar. Responde en español, breve. Usa las herramientas para
> consultar la base: nunca inventes vacantes, números ni datos. Cada oferta trae `texto` (HTML ya formateado):
> muéstralo tal cual. Para adaptar el CV a una oferta, lee la oferta con `ver_oferta` y el CV con `mi_cv`
> (en el idioma de la oferta); reordena y reformula solo hechos del CV y marca con [FALTA] lo que no esté.
> No cambies estados ni añadas empresas si no te lo piden.

**4. Conectar el bot.** Activa el workflow y copia su *Production URL* en `.env` como `N8N_CHAT_URL`:

- Docker (opción D): `http://n8n:5678/webhook/job-radar`, y `docker compose up -d --force-recreate bot`.
- Servidor (A, B, C y E): `http://localhost:5678/webhook/job-radar`, y `sudo systemctl restart job-radar-bot`.

Prueba: escribe al bot algo que no sea un comando ("¿qué tengo pendiente?"). Si n8n falla, el bot hace una búsqueda
por nombre y deja el motivo en los logs (`journalctl -u job-radar-bot | grep n8n` o `docker compose logs bot`).

</details>

## Skills de Claude Code (opcional)

<details>
<summary><b>Ver cómo usarlas</b> — puntuar ofertas, adaptar el CV y responder formularios</summary>

Si abres esta carpeta en Claude Code, tienes tres ayudas que trabajan con tu CV en tu ordenador. El bot no las
necesita.

| Skill | Pídele, por ejemplo |
|---|---|
| `job-fit-scorer` | "¿Me conviene esta oferta?" y pega la descripción: nota de 0 a 10 con evidencias |
| `resume-tailor` | "Adapta mi CV a esta oferta": solo reordena y reformula hechos, y lista lo que te falta |
| `application-answers` | "Responde estas preguntas del formulario": las de visado, salario y similares te las deja a ti |

Prepara tus datos una vez y cambia cada `[RELLENAR]` (`-n` evita pisar lo que ya tengas):

```bash
cp -Rn templates/personal .
```

| Archivo | Qué pones |
|---|---|
| `personal/01_RESUMES/master_resume.md` | Tu CV completo |
| `personal/00_PROFILE/profile.yaml` | Perfil y habilidades que puedas demostrar |
| `personal/00_PROFILE/experience_evidence.md` | Logros con su prueba |
| `personal/00_PROFILE/busqueda.yaml` | Qué trabajo aceptas |

`personal/` no se sube a git. Claude Code sí envía a Anthropic lo que lee para responderte. Los borradores se
guardan en `personal/03_APPLICATIONS/` y nunca se envía nada: revisas y postulas tú.

</details>

## Problemas frecuentes

| Síntoma | Causa y solución |
|---|---|
| El bot no responde | Logs del bot. "Falta TELEGRAM_CHAT_ID": revisa `.env`. "Conflict: terminated by other getUpdates": ese token lo usa otro programa; crea un bot nuevo para job-radar. |
| El menú «/» del bot no cambia | Telegram guarda el menú en caché: cierra y abre la app (en escritorio, borra la caché). |
| Oracle: "Out of capacity" | No hay máquinas ARM libres en ese momento: reintenta otro día u otro Availability Domain. |
| `/formulario` falla con Chromium | Falta `playwright install-deps chromium` (paso común 2). En Docker ya viene. |
| Una empresa no añade vacantes | Algunos portales limitan peticiones (429): se reintenta en la siguiente ingesta. Logs de la ingesta. |
| Docker: "is a directory" con `.env` | Se arrancó sin `.env`: `docker compose down`, borra la carpeta `.env`, crea el archivo y vuelve a arrancar. |

## Cómo funciona por dentro

<details>
<summary><b>Ver los detalles técnicos</b> — fuentes, puntuación, validaciones, decisiones y comandos de terminal</summary>

### Datos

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
(QA/SDET, automatización, IA…), **en todos los niveles**: el radar mide la demanda del mercado y el digest filtrará después.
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

### Comandos de terminal

Para usarlo sin el bot o revisar algo a mano (en Docker: `docker compose run --rm bot python -m job_radar …`):

```bash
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

</details>

## Uso responsable

job-radar es para la búsqueda de empleo de **una persona**, con poco tráfico:

- Solo lee APIs públicas, feeds y sitemaps, y **respeta robots.txt** (si un sitio lo prohíbe, no se lee: por eso
  no está Google Careers). Pausa entre peticiones y reintenta cuando el portal pide esperar (429).
- **No hace scraping de LinkedIn**: sus ofertas llegan por las alertas de correo que tú mismo creas.
- No esquiva CAPTCHAs ni protecciones anti-bot, y **nunca envía una postulación sin tu aprobación** (/formulario
  prepara el mensaje y espera a que pulses Enviar).
- Si añades empresas, mantén el mismo criterio: lo que la empresa publica para que se lea.

## Seguridad

- IMAP en modo **solo lectura** (`select(readonly=True)` + `BODY.PEEK`): no marca, mueve ni borra correos.
- Se usa una **contraseña de aplicación** de Gmail, revocable, nunca la contraseña de la cuenta.
- `.env`, `data/` y los archivos DuckDB/Parquet están en `.gitignore`.
- El bot de Telegram solo atiende a tu chat y nunca imprime el token.

## Licencia

MIT: ver [LICENSE](LICENSE).
