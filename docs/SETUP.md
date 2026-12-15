# Guía de instalación de job-radar

job-radar busca ofertas de empleo varias veces al día, las puntúa frente a tu perfil y te las manda por un bot de
Telegram. Esta guía lo monta desde cero en una de estas opciones (elige **una**):

| Opción | Coste | Funciona 24 h | Para quién |
|---|---|---|---|
| [A. Oracle Cloud (Always Free)](#a-oracle-cloud-always-free) | Gratis para siempre | Sí | La recomendada si consigues la máquina |
| [B. AWS EC2](#b-aws-ec2) | Gratis 12 meses (capa gratuita), después ~5-10 €/mes | Sí | Si ya usas AWS |
| [C. Mac con OrbStack](#c-mac-con-orbstack) | Gratis | Solo con el Mac encendido | Probar, o si tu Mac está siempre encendido |
| [D. Docker (cualquier sitio)](#d-docker-cualquier-sitio) | Depende de dónde | Depende | Si ya usas Docker (Mac, Linux, Windows, NAS) |

A, B y C acaban igual: un Ubuntu con el [paso común en Linux](#paso-común-en-linux-ubuntu). D usa contenedores.

---

## 0. Antes de empezar (todas las opciones)

### 0.1 Tu copia del código

Necesitas el código en GitHub (o donde sea) para poder clonarlo en el servidor:

- Si el repositorio es público: usa su URL tal cual.
- Si es privado o quieres hacer tus cambios: crea una copia en tu cuenta (*Fork* o *Use this template*) y usa
  la URL de tu copia. En los comandos de abajo aparece como `URL_DE_TU_COPIA`.

### 0.2 Tu bot de Telegram (5 minutos)

1. En Telegram, abre **@BotFather** → `/newbot` → elige nombre y usuario. Te da un **token** (`123456:ABC…`).
   Es una contraseña: no lo pegues en chats ni en el código, solo en el archivo `.env` del servidor.
2. Escribe cualquier cosa a tu bot nuevo (por ejemplo `/start`).
3. Tu **chat id**: abre en el navegador `https://api.telegram.org/bot<TOKEN>/getUpdates` (con tu token en lugar
   de `<TOKEN>`) y busca `"chat":{"id":123456789` → ese número es tu chat id.

El bot solo atiende a ese chat id: nadie más puede usarlo.

### 0.3 Opcionales (puedes añadirlos después)

| Qué | Para qué | Dónde se consigue |
|---|---|---|
| Contraseña de aplicación de Gmail | Leer las alertas de empleo de LinkedIn de tu correo (solo lectura) | myaccount.google.com/apppasswords (necesita verificación en 2 pasos) |
| Clave de Gemini | Redactar mensajes en `/formulario` | aistudio.google.com → *Get API key* (plan gratuito) |
| Agente de n8n | Hablarle al bot en lenguaje normal | Ver [Agente de n8n](#agente-de-n8n-opcional) |

---

## A. Oracle Cloud (Always Free)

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

## B. AWS EC2

1. Consola de AWS → **EC2 → Launch instance** (elige tu región arriba a la derecha, p. ej. *eu-south-2 Spain*):
   - **AMI**: Ubuntu Server 24.04 LTS.
   - **Tipo**: `t3.micro` o `t4g.micro` (capa gratuita, 1 GB: añade swap en el paso común) o `t4g.small` (2 GB, más holgado).
   - **Key pair**: crea uno y descarga el `.pem`.
   - **Network / Security group**: solo **SSH (22)**, idealmente *My IP*. No abras más puertos.
   - **Storage**: 20 GB.
2. Conéctate: `chmod 600 tu-clave.pem && ssh -i tu-clave.pem ubuntu@IP_PUBLICA`.
3. Sigue con el [paso común en Linux](#paso-común-en-linux-ubuntu).
4. Opcional, para gastar menos: *Instance Scheduler* o una regla de EventBridge que la encienda a las 09:00 y la
   apague a las 21:00. Los horarios de job-radar ya caben en esa franja y, si estaba apagada a una hora programada,
   la tarea se ejecuta al arrancar.

## C. Mac con OrbStack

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

¿Prefieres contenedores? OrbStack también trae Docker: usa la [opción D](#d-docker-cualquier-sitio).

---

## Paso común en Linux (Ubuntu)

Todo esto se hace **en el servidor** (o en la máquina de OrbStack), como el usuario normal (`ubuntu` o el tuyo).

### 1. Sistema y swap

```bash
sudo apt update && sudo apt install -y git
sudo timedatectl set-timezone Europe/Madrid             # o tu zona: los horarios del bot van en hora local
curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.local/bin/env    # uv: instala Python y paquetes

# Solo si la máquina tiene 1-2 GB de RAM: 2 GB de swap
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

### 2. Código y dependencias

```bash
git clone URL_DE_TU_COPIA ~/job-radar && cd ~/job-radar
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
sudo .venv/bin/playwright install-deps chromium && .venv/bin/playwright install chromium   # para /formulario
```

Si el repositorio es privado, GitHub pide credenciales: crea una *deploy key* de solo lectura
(`ssh-keygen -t ed25519 -f ~/.ssh/job-radar -N ""`, pega `~/.ssh/job-radar.pub` en *GitHub → tu repo → Settings →
Deploy keys*) y clona con `git clone git@github.com:TU_USUARIO/job-radar.git` tras añadir a `~/.ssh/config`:

```
Host github.com
  IdentityFile ~/.ssh/job-radar
```

### 3. Tus claves (`.env`) y tu perfil

```bash
install -m 600 .env.example .env      # copia con permisos solo para ti
nano .env                             # mínimo: TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID (paso 0.2)
cp config/profile.example.yaml config/profile.yaml
nano config/profile.yaml              # tu nota mínima, ciudades, idiomas, horas… (lo de las familias se cambia luego desde el bot)
```

### 4. Comprobar y dejarlo funcionando solo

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
| Quitarlo todo | `./scripts/install_systemd.sh uninstall` |
| Mover a otra máquina | copia `data/`, `.env` y `config/` (tus empresas, familias y perfil); el resto se reinstala con estos pasos |

---

## D. Docker (cualquier sitio)

Sirve en Mac (OrbStack o Docker Desktop), Linux o Windows (Docker Desktop con WSL). Necesitas `git` y Docker.

```bash
git clone URL_DE_TU_COPIA job-radar && cd job-radar
cp .env.example .env && nano .env                  # mínimo: TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID (paso 0.2)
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
| Otra zona horaria | en `Dockerfile`, `ARG TZ=Europe/Madrid`, y reconstruir |

En un Mac el bot solo funciona mientras el Mac está encendido y sin dormir (ver [opción C](#c-mac-con-orbstack)).

---

## Primeros pasos en el bot

Todo esto se hace hablando con tu bot, sin tocar archivos:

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
   `boards: {enabled: [remotive, jobicy, usal]}`. Es el único ajuste que no se hace desde el bot.
5. `/actualizar` busca ya; `/pendientes` enseña lo encontrado. Cada día a las 09:30 y 20:30 te llega el resumen.

---

## Agente de n8n (opcional)

Sin n8n, el texto libre que mandas al bot se busca por nombre. Con n8n, un agente de IA lo entiende ("¿qué tengo
pendiente de 7 o más?", "adapta mi CV a la 945") y consulta job-radar para responder.

```
Telegram → bot ──POST {"text": "..."}──→ n8n: Webhook → AI Agent → Respond to Webhook {"output": "..."}
                                                         └─ herramientas HTTP ──→ API de job-radar (puerto 8765)
```

**1. Arrancar n8n**

- Con Docker (opción D): `docker compose --profile n8n up -d`. Desde n8n la API es `http://bot:8765`.
- En un servidor Linux (opciones A-C), instala Docker (`curl -fsSL https://get.docker.com | sh`) y:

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

- Docker (opción D): `http://n8n:5678/webhook/job-radar`, y `docker compose up -d`.
- Servidor (A-C): `http://localhost:5678/webhook/job-radar`, y `sudo systemctl restart job-radar-bot`.

Prueba: escribe al bot algo que no sea un comando ("¿qué tengo pendiente?"). Si n8n falla, el bot hace una búsqueda
por nombre y deja el motivo en los logs (`journalctl -u job-radar-bot | grep n8n` o `docker compose logs bot`).

---

## Skills de Claude Code (opcional)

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

---

## Problemas frecuentes

| Síntoma | Causa y solución |
|---|---|
| El bot no responde | Logs del bot. "Falta TELEGRAM_CHAT_ID": revisa `.env`. "Conflict: terminated by other getUpdates": ese token lo usa otro programa; crea un bot nuevo para job-radar. |
| El menú «/» del bot no cambia | Telegram guarda el menú en caché: cierra y abre la app (en escritorio, borra la caché). |
| Oracle: "Out of capacity" | No hay máquinas ARM libres en ese momento: reintenta otro día u otro Availability Domain. |
| `/formulario` falla con Chromium | Falta `playwright install-deps chromium` (paso común 2). En Docker ya viene. |
| Una empresa no añade vacantes | Algunos portales limitan peticiones (429): se reintenta en la siguiente ingesta. Logs de la ingesta. |
| Docker: "is a directory" con `.env` | Se arrancó sin `.env`: `docker compose down`, borra la carpeta `.env`, crea el archivo y vuelve a arrancar. |
