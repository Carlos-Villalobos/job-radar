# job-radar

Looks for job offers several times a day, scores them from 0 to 10 against your profile and sends you the good ones
through a Telegram bot. From the bot you also choose the companies, the kinds of job and the search language, and keep
track of your applications.

It runs on **any cloud or on your own computer**: a Linux with systemd, or Docker. It comes ready to search **in Spain
and remote from Europe, with English and Spanish words**. Pick the language with `/language en | es | both`. For another
country, change `filters` and `boards` in `config/sources.local.yaml` (the keys are explained in `config/sources.yaml`)
and add companies from there.

**Contents:** [Setup](#setup) · [First steps in the bot](#first-steps-in-the-bot) ·
[Companies, jobs and language](#change-the-companies-jobs-and-language-from-the-bot) ·
[n8n agent](#n8n-agent-optional) · [Claude Code skills](#claude-code-skills-optional) ·
[Troubleshooting](#troubleshooting) · [How it works inside](#how-it-works-inside) ·
[Responsible use](#responsible-use)

## Setup

1. Do [Before you start](#before-you-start).
2. Open **only your option** in [Choose where to run it](#choose-where-to-run-it).
3. Continue with the [first steps in the bot](#first-steps-in-the-bot).

### Before you start

#### Create your Telegram bot (5 minutes)

1. In Telegram, open **@BotFather** → `/newbot` → choose a name and a username. It gives you a **token** (`123456:ABC…`).
   It is a password: do not paste it in chats or in the code, only in the `.env` file of the machine.
2. Write anything to your new bot (for example `/start`).
3. Your **chat id**: open `https://api.telegram.org/bot<TOKEN>/getUpdates` in the browser (with your token instead of
   `<TOKEN>`) and look for `"chat":{"id":123456789` → that number is your chat id.

The bot only answers that chat id: nobody else can use it.

#### Optional (you can add them later)

| What | What for | Where to get it |
|---|---|---|
| Gmail app password | Read the LinkedIn job alerts in your email (read-only) | myaccount.google.com/apppasswords (needs 2-step verification) |
| Gemini key | Write messages in `/form` | aistudio.google.com → *Get API key* (free tier) |
| n8n agent | Talk to the bot in plain language | See [n8n agent](#n8n-agent-optional) |

### Choose where to run it

Click one to open it. A, B, C and E then continue with the [Linux steps](#linux-steps-ubuntu); D does not need them.

<details>
<summary><b>A. Oracle Cloud (Always Free)</b> — free if your region has machines available · runs 24/7</summary>

1. Create the account at **cloud.oracle.com** (it asks for a card to verify you; *Always Free* is not charged).
   **The home region cannot be changed later** and the free machines can only be created there: choose the closest one
   (e.g. *Spain Central (Madrid)*).
2. *Compute → Instances → Create instance*:
   - **Image**: Canonical Ubuntu 24.04.
   - **Shape**: *Ampere* → `VM.Standard.A1.Flex` with **1 OCPU and 6 GB** (within the free tier). `E2.1.Micro` (1 GB) is
     also free but tight: if you use it, add swap (see the [Linux steps](#linux-steps-ubuntu)).
   - **SSH keys**: *Generate a key pair* and download the private key (or upload your `~/.ssh/id_ed25519.pub`).
   - If you get **"Out of capacity"**: there are no free ARM machines in your region right now. Try again later or in
     another *Availability Domain*.
3. Connect: `ssh -i downloaded-key.key ubuntu@PUBLIC_IP` (if it complains about permissions: `chmod 600 downloaded-key.key`).
4. **You do not need to open any port**: the bot only makes outgoing connections to Telegram. Leave the network as it
   is (only SSH, port 22).
5. Continue with the [Linux steps](#linux-steps-ubuntu).

</details>

<details>
<summary><b>B. AWS EC2</b> — check the current free tier and prices · runs 24/7</summary>

1. AWS console → **EC2 → Launch instance** (choose your region at the top right, e.g. *eu-south-2 Spain*):
   - **AMI**: Ubuntu Server 24.04 LTS.
   - **Type**: `t3.micro` or `t4g.micro` (1 GB: add swap in the Linux steps) or `t4g.small` (2 GB, roomier).
   - **Key pair**: create one and download the `.pem`.
   - **Network / Security group**: only **SSH (22)**, ideally *My IP*. Do not open more ports.
   - **Storage**: 20 GB.
2. Connect: `chmod 600 your-key.pem && ssh -i your-key.pem ubuntu@PUBLIC_IP`.
3. Continue with the [Linux steps](#linux-steps-ubuntu).
4. Optional, to spend less: *Instance Scheduler* or an EventBridge rule that turns it on at 09:00 and off at 21:00. The
   job-radar schedule already fits in that window and, if the machine was off at a scheduled time, the task runs on boot.

</details>

<details>
<summary><b>C. Mac with OrbStack</b> — no server to pay for · only while the Mac is awake</summary>

OrbStack creates light Linux machines inside the Mac (with systemd, just like a server).

1. Install OrbStack: **orbstack.dev** (or `brew install orbstack`) and open it once.
2. In the Mac's Terminal:

   ```bash
   orb create ubuntu:24.04 job-radar
   orb -m job-radar          # you enter the Linux machine
   ```

3. Continue with the [Linux steps](#linux-steps-ubuntu) (inside that machine).
4. The Mac must be **on and awake**: *Settings → Battery / Energy → prevent automatic sleeping* (or `caffeinate -s` while
   you use it). If the Mac sleeps at a scheduled time, the task runs when it wakes up.

Prefer containers? OrbStack also includes Docker: use option D.

</details>

<details>
<summary><b>D. Docker (anywhere)</b> — Mac, Windows, Linux or NAS</summary>

Works on Mac (OrbStack or Docker Desktop), Linux or Windows (Docker Desktop with WSL). You need `git` and Docker.

```bash
git clone https://github.com/Carlos-Villalobos/job-radar.git job-radar && cd job-radar
cp .env.example .env && nano .env                  # at least TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
cp config/profile.example.yaml config/profile.yaml && nano config/profile.yaml
mkdir -p data
docker compose up -d --build                       # bot + scheduled tasks
docker compose run --rm bot python -m job_radar ingest     # first search now, without waiting for the schedule
```

Create `.env` **before** `docker compose up`: if it does not exist, Docker creates a folder with that name and the bot
does not start.

What it starts (`docker-compose.yml`):

| Service | What it does |
|---|---|
| `bot` | The Telegram bot and the API for n8n (port 8765, only inside Docker's network) |
| `cron` | Ingest at 09:05, 12:00, 15:00, 18:00 and 20:15; digest at 09:30 and 20:30 (Madrid time) |
| `n8n` | Optional (`--profile n8n`): the agent to talk to the bot in plain language |

Your data stays outside the containers, in the project folder: `data/` (the database), `config/` (profile, companies and
families) and `.env`. Updating does not touch them.

| Task | Command |
|---|---|
| Logs | `docker compose logs -f bot` (or `cron`) |
| Update | `git pull && docker compose up -d --build` |
| Stop | `docker compose down` |
| Apply changes in `.env` | `docker compose up -d --force-recreate` |
| Another time zone | `docker compose build --build-arg TZ=America/Mexico_City && docker compose up -d` |

On a Mac the bot only works while the Mac is on and awake (see option C).

</details>

<details>
<summary><b>E. Another cloud or a Linux computer</b> — Google Cloud, Azure, Hetzner, mini PC, Raspberry Pi…</summary>

Any machine that meets this will do:

- **Ubuntu 24.04** (or another 64-bit Linux with systemd) and 1 GB of RAM; better 2 GB or more for `/form`.
- **Outgoing** internet access. No ports to open, besides SSH (22) if it is remote.

Log in and follow the [Linux steps](#linux-steps-ubuntu). The commands are for Ubuntu: on other distributions replace
`apt` with its package manager, or use option D.

</details>

### Linux steps (Ubuntu)

<details>
<summary><b>Show the steps</b> — only for options A, B, C and E</summary>

All of this is done **on the server** (or in the OrbStack machine), as the regular user (`ubuntu` or yours).

#### 1. System and swap

```bash
sudo apt update && sudo apt install -y git
curl -LsSf https://astral.sh/uv/install.sh | sh && source ~/.local/bin/env    # uv: installs Python and packages

# Only if the machine has 1-2 GB of RAM: 2 GB of swap
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

#### 2. Code and dependencies

```bash
git clone https://github.com/Carlos-Villalobos/job-radar.git ~/job-radar && cd ~/job-radar
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
sudo .venv/bin/playwright install-deps chromium && .venv/bin/playwright install chromium   # for /form
```

#### 3. Your keys (`.env`) and your profile

```bash
install -m 600 .env.example .env      # a copy only you can read
nano .env                             # at least TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID
cp config/profile.example.yaml config/profile.yaml
nano config/profile.yaml              # minimum score, cities, languages, hours… (families are changed later from the bot)
```

#### 4. Check it and leave it running

```bash
.venv/bin/python -m pytest -q                      # all green
.venv/bin/python -m job_radar ingest               # first search (a few minutes)
.venv/bin/python -m job_radar stats                # how many offers it brought
./scripts/install_systemd.sh                       # ingest 09:05-20:15, digest 09:30 and 20:30, and the bot always on
```

Write `/help` to your bot: if it answers, it is ready. Go to [First steps in the bot](#first-steps-in-the-bot).

| Task | Command |
|---|---|
| Is the bot alive? | `systemctl status job-radar-bot` |
| Logs | `journalctl -u job-radar-bot -n 50 --no-pager` (or `job-radar-ingest`, `job-radar-digest`) |
| Next runs | `systemctl list-timers 'job-radar-*'` |
| Update the code | `cd ~/job-radar && git pull && uv pip install --python .venv/bin/python -e ".[dev]" && .venv/bin/playwright install chromium && sudo systemctl restart job-radar-bot` |
| Change the schedule or time zone | edit `OnCalendar` in `deploy/systemd/*.timer` (Madrid time by default) and run `./scripts/install_systemd.sh` again |
| Remove everything | `./scripts/install_systemd.sh uninstall` |
| Move to another machine | copy `data/`, `.env` and `config/` (your companies, families and profile); reinstall the rest with these steps |

</details>

## First steps in the bot

Almost everything is done by talking to your bot:

1. **Your CV**: send it as a **PDF** (used by `/form`) and, if you want the agent to adapt it to offers, as **.txt** with
   the caption `es` or `en` (or named `cv_es.txt` / `cv_en.txt`). `/cv` says which ones it has.
2. **Language of the search**: `/language en`, `/language es` or `/language both` (the default).
3. **Which jobs you want**: `/families` shows the kinds of job (QA, automation, Python/Backend, AI, development…). Mark
   yours: `/family qa_sdet target` (+5 points) or `adjacent` (+3); the rest, `out`. Add or remove words:
   `/family qa_sdet titles + playwright`. More examples in `/families`.
4. **Where to search**: `/companies` lists the companies (🗑 to delete). To add one: `/company Name URL` with the
   company's careers page (Greenhouse, Lever, Ashby, Workday, Eightfold, Oracle, Amazon or any site with a jobs sitemap).
5. General job boards (Remotive, Jobicy, Getonboard, RemoteOK; also USAL and ECYL for Castilla y León, Spain) are in
   `config/sources.yaml`. To change them, create `config/sources.local.yaml` with only what you change, e.g.
   `boards: {enabled: [remotive, jobicy, usal]}`. That, and the personal part of `config/profile.yaml` (cities,
   languages you speak, salary, hours), is what you still change in a file.
6. `/update` searches now; `/pending` shows what was found. The digest arrives every day at 09:30 and 20:30.

## Change the companies, jobs and language from the bot

| In the bot | What it does | Where it is saved (not in git) |
|---|---|---|
| `/companies` | Lists your companies with the saved jobs of each one; 🗑 to delete (asks first) | `config/empresas.yaml` |
| `/company Name URL` | Detects the portal (Greenhouse, Lever, Ashby, Workday, Eightfold, Oracle, Amazon, sitemap…), checks that it answers and adds it | `config/empresas.yaml` |
| `/families` (`/families qa_sdet`) | The job families, their titles and searches, and whether they are ⭐ target, ➕ adjacent or out | — |
| `/family qa_sdet titles + playwright` | Adds (`+`) or removes (`-`) titles, `exclude` or `searches`; `general` = those of no family; a new family is created when you give it titles | `config/roles.local.yaml` |
| `/family qa_sdet target` · `adjacent` · `out` · `delete` | How much the family scores (or deletes it) | `config/profile.yaml` |
| `/language en` · `es` · `both` | Language of the words used to search and to filter titles | `config/roles.local.yaml` |

`config/sources.yaml` and `config/roles.yaml` (in git) are only the starting point: the first time they are copied to
those files and from then on yours win. That way `git pull` never clashes with what you change in the bot.

**How the language works:** `only_in` in `config/roles.yaml` lists the words that belong to one language (`pruebas`,
`desarrollador` / `test engineer`, `developer`). They are skipped when you do not search in it. Words used in both (`qa`,
`rpa`, `python`, `devops`…) always count. The LinkedIn alerts come as you set them up on LinkedIn, in any language.

**The original Spanish commands still work** (`/pendientes`, `/empresas`, `/familia qa_sdet titulos + x`, `945 postulada`…).

## n8n agent (optional)

<details>
<summary><b>Show how to set it up</b> — talk to the bot in plain language</summary>

Without n8n, the free text you send to the bot is searched by name. With n8n, an AI agent understands it ("what do I
have pending with 7 or more?", "adapt my CV to 945") and queries job-radar to answer.

```
Telegram → bot ──POST {"text": "..."}──→ n8n: Webhook → AI Agent → Respond to Webhook {"output": "..."}
                                                         └─ HTTP tools ──→ job-radar API (port 8765)
```

**1. Start n8n**

- With Docker (option D): `docker compose --profile n8n up -d`. From n8n the API is `http://bot:8765`.
- On a Linux machine (options A, B, C and E), install Docker (`curl -fsSL https://get.docker.com | sh`) and:

  ```bash
  sudo docker run -d --name n8n --restart unless-stopped -p 127.0.0.1:5678:5678 \
    --add-host host.docker.internal:host-gateway -v n8n_data:/home/node/.n8n docker.n8n.io/n8nio/n8n
  ```

  From n8n the API is `http://host.docker.internal:8765`.

To open the n8n editor: with local Docker, `http://localhost:5678`. On a server, from your computer:
`ssh -L 5678:localhost:5678 ubuntu@PUBLIC_IP` and then `http://localhost:5678`. n8n is not exposed to the internet.

**2. A shared secret token.** Generate one (`openssl rand -hex 24`) and put it in `.env` as `N8N_CHAT_TOKEN`. With it the
bot opens the API, and the API only answers whoever sends it in the `X-Job-Radar-Token` header.

**3. The n8n workflow** (the API's paths and fields are in Spanish)

**Quick way:** import [`n8n/radar-agent.json`](n8n/radar-agent.json) (*Workflows → Import from file*). It is a read-only
agent for job-radar and, if you use it, [flight-radar](https://github.com/Carlos-Villalobos/flight-radar). Then:

1. Create a *Header Auth* credential with `X-Job-Radar-Token` and select it in **Webhook** and in the five job tools.
2. Create another one with `X-Flight-Radar-Token` (its `FLIGHT_API_TOKEN`) for the four `flight_…` tools, or delete them.
3. Select your Gemini credential in **Gemini**.
4. With Docker (option D), change `host.docker.internal` to `bot` in the job tools.

Its path is `radar`, so in step 4 the URL ends in `/webhook/radar`. The offers and your questions are sent to Gemini; your
CV is not.

**By hand**, if you also want it to read your CV or change statuses:

| Node | Settings |
|---|---|
| **Webhook** | Method POST, path `job-radar`. *Authentication*: Header Auth, name `X-Job-Radar-Token`, value your token. *Respond*: Using 'Respond to Webhook' Node. |
| **AI Agent** | *Prompt*: `{{ $json.body.text }}`. *Chat model*: Google Gemini (AI Studio key) or another one. *System message*: below. |
| **Tools** (*HTTP Request Tool*, connected to the agent) | All with the same Header Auth credential and the base URL of step 1. At least: `search_db` (GET `/buscar`, query `q` and `min`), `show_offer` (GET `/oferta`, query `n`), `pending` (GET `/top`), `applied` (GET `/postuladas`), `my_cv` (GET `/cv`, query `lang`). Optional: `company` (GET `/empresa`, query `nombre` and `q`), `change_status` (POST `/estado`), `new_company` (POST `/empresa_nueva`). The full list is at the top of `src/job_radar/api.py`. |
| **Respond to Webhook** | *Respond with*: JSON → `{"output": {{ JSON.stringify($json.output) }}}` |

A *system message* to start with:

> You are job-radar's job search assistant. Answer briefly, in the user's language. Use the tools to query the database:
> never make up jobs, numbers or data. Each offer carries `texto` (HTML already formatted): show it as is. To adapt the CV
> to an offer, read the offer with `show_offer` and the CV with `my_cv` (in the offer's language); only reorder and
> rephrase facts from the CV and mark what is not there with [MISSING]. Do not change statuses or add companies unless
> asked.

**4. Connect the bot.** Activate the workflow and copy its *Production URL* to `.env` as `N8N_CHAT_URL`:

- Docker (option D): `http://n8n:5678/webhook/job-radar`, and `docker compose up -d --force-recreate bot`.
- Linux (A, B, C and E): `http://localhost:5678/webhook/job-radar`, and `sudo systemctl restart job-radar-bot`.

Try it: write something that is not a command ("what do I have pending?"). If n8n fails, the bot searches by name and
leaves the reason in the logs (`journalctl -u job-radar-bot | grep n8n` or `docker compose logs bot`).

</details>

## Claude Code skills (optional)

<details>
<summary><b>Show how to use them</b> — score offers, adapt the CV and answer forms</summary>

If you open this folder in Claude Code, you get three helpers that work with your CV on your computer. The bot does not
need them.

| Skill | Ask, for example |
|---|---|
| `job-fit-scorer` | "Is this job a good fit?" and paste the description: a 0 to 10 score with evidence |
| `resume-tailor` | "Adapt my CV to this offer": it only reorders and rephrases facts, and lists what you lack |
| `application-answers` | "Answer these form questions": those about visa, salary and the like are left to you |

Prepare your data once and replace each `[FILL IN]` (`-n` avoids overwriting what you already have):

```bash
cp -Rn templates/personal .
```

| File | What goes in it |
|---|---|
| `personal/01_RESUMES/master_resume.md` | Your full CV |
| `personal/00_PROFILE/profile.yaml` | Profile and skills you can prove |
| `personal/00_PROFILE/experience_evidence.md` | Achievements with their proof |
| `personal/00_PROFILE/job_search.yaml` | Which jobs you accept |

`personal/` is not uploaded to git. Claude Code does send Anthropic what it reads in order to answer you. Drafts are
saved in `personal/03_APPLICATIONS/` and nothing is ever sent: you review and apply.

</details>

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| The bot does not answer | Check its logs. "TELEGRAM_CHAT_ID is missing": check `.env`. "Conflict: terminated by other getUpdates": another program uses that token; create a new bot for job-radar. |
| The bot's "/" menu does not change | Telegram caches the menu: close and reopen the app (on desktop, clear the cache). |
| Oracle: "Out of capacity" | No free ARM machines right now: try another day or another Availability Domain. |
| `/form` fails with Chromium | `playwright install-deps chromium` is missing (Linux steps, 2). Docker already includes it. |
| A company adds no jobs | Some portals limit requests (429): it is retried in the next ingest. Check the ingest logs. |
| Docker: "is a directory" with `.env` | It was started without `.env`: `docker compose down`, delete the `.env` folder, create the file and start again. |

## How it works inside

<details>
<summary><b>Show the technical details</b> — sources, scoring, checks, decisions and terminal commands</summary>

### Data

```
source (email, ATS…) ──▶ its own parser ──▶ normalize.build_job() ──▶ Job (validated schema)
                                                                        │
                                       store.save(): dedupe by id_hash and canonical URL, upsert into DuckDB
                                                                        │
                                       data/jobs.duckdb ──▶ data/parquet/{jobs,ingest_runs}.parquet
```

**Schema** (`schema.py`): title, company, location, work mode (`remote/hybrid/onsite/unknown`), schedule
(`part_time/full_time/unknown`), weekly hours, salary (min., max., currency, period), description, source, id in the
source, canonical URL, `complete`, dates. A row is rejected if the title, URL or `id_hash` is missing, or if the work
mode or schedule has a value outside the list.

### Sources

| Source | What it brings | Settings |
|---|---|---|
| `linkedin_email` | LinkedIn alerts over IMAP: title, company, location (no description) | `.env` |
| `greenhouse`, `lever`, `ashby`, `recruitee`, `pinpoint` | Public API of each company's careers portal: full description, structured work mode and schedule | `/company` |
| `workday` | The JSON API its own careers page uses (HP, BBVA, Santander…), filtered by country | `/company` |
| `eightfold` | The JSON API of the careers page (HP, Microsoft), filtered by country | `/company` |
| `oracle` | The JSON API of Oracle Recruiting careers pages (Hexaware). Filter by a country on its page and use that URL: only that country is read, even outside your `countries`. To score well there, add the country to `cities` in `config/profile.yaml` | `/company` |
| `amazon` | The JSON search of amazon.jobs, by country | `/company` |
| `sitemap` | The site's index for search engines (SuccessFactors, WordPress…: Deloitte, KPMG, EY, Indra…). Only new pages that pass the filters are downloaded, respecting robots.txt | `/company` |
| `rss` | The RSS of a site's jobs category (WordPress: `…/category/jobs/feed/`) | `config/empresas.yaml` |
| `manfred` | Tech job portal in Spain: its offers sitemap and the JSON of each page | `config/empresas.yaml` |
| `remotive`, `jobicy`, `getonboard`, `remoteok` | Remote job boards (public API), only offers open to your region | `boards` in `config/sources.local.yaml` |
| `usal`, `ecyl` | Jobs and internships board of the University of Salamanca (RSS) and ECYL offers (open data of Castilla y León) | `boards` in `config/sources.local.yaml` |
| `manual` | Offers you send to the bot: link and, if you want, title and description | Telegram |

From the companies, only offers in Spain/Europe or remote and from the radar's role families are saved, **at every
level**: the radar measures market demand and the digest filters later. Email goes first: if the same offer then arrives
through the ATS, the existing row is completed.

### Checks (Great Expectations)

They run at the end of each ingest and are kept in the `validation_runs` table:

| Suite | Expectation |
|---|---|
| `jobs` | Unique `id_hash` and `url` · required fields not null · work mode, schedule and source within their list · `https://` URL · 16-character `id_hash` |
| `jobs` | Consistent dates: `posted_at ≤ ingested_at ≤ last_seen_at` |
| `jobs` | Ranges: `salary_min ≤ salary_max` · weekly hours between 1 and 60 · every complete offer has a description |
| `volume_24h` | Each source read a minimum of offers in the last 24 h (email ≥ 1, ATS ≥ 10): a dead source or a format change shows even if it raises no error |

### Skills radar

Each ingest ends by rebuilding two derived tables from `jobs` and two YAML dictionaries:

| Table | Content | Rule |
|---|---|---|
| `job_roles` | One family per offer (those in `config/roles.yaml`, or `other`) | By the **title**: the first family in the file whose `include` matches and whose `exclude` does not |
| `job_skills` | One row per skill found in the description | With `config/skills.yaml`: whole word, once per offer, not counting the name of the hiring company |

- **Derived, not stored in `jobs`:** if you change a YAML file, the next run reclassifies everything. No migrations and
  no old data with old rules.
- **Each skill's % is computed over the offers with a description**, and the report always shows that *n*. Below 10 it is
  flagged as not reliable: LinkedIn alerts carry no description.

### Score against your profile

`scoring.py` gives each offer a score from 0 to 10 with explainable rules, against `config/profile.yaml` (your verified
skills, languages, cities, maximum hours and minimum salary; not in git, see `profile.example.yaml`). The skills come
from your CV with the same extractor used on the offers, so like is compared with like; the CV is read locally and not
stored (the server only needs the list):

```bash
.venv/bin/python -m job_radar profile --from-cv PATH/master_resume.md   # + skills_extra / skills_exclude by hand
```

| Rule | Points |
|---|---|
| Role family | your area +5 · adjacent +3 · other +1 |
| Match with your CV | +1 per skill of the offer you have (max. +4) · −1 if it asks for 6+ you lack |
| No description (email alerts) | +1, 8 at most |
| Level | junior / internship +1 · senior −1 in your area; 3 at most in adjacent ones |
| Caps | on-site/hybrid outside your cities ≤ 2 · remote for another country ≤ 2 · a language you don't speak ≤ 3 · salary below your minimum ≤ 4 · scam = 0 |
| Top companies (`top_companies`, exact name) | at least `min_score` if the role is in your families and not senior; it does not rescue another country, language or scam |

The digest and `/pending` only show offers with score ≥ `min_score` (5), best first; those with score ≥ `alert_score` (8)
arrive right after each ingest. `/show N` lists the reasons. Like the radar, `job_scores` is rebuilt on every run:
changing the profile rescores everything. Without a profile, the digest works by role family.

### Digest and Telegram bot

- **Digest (09:30 and 20:30 Madrid):** new offers since the last digest, each one ONCE (`digest_items` table). Filters in
  `config/digest.yaml`: excluded locations and titles (senior, lead…), maximum age and a ⚠️ on full-time ones. At the
  bottom, how your applications are going.
- **Tracker (`tracker.py`):** each offer has a fixed number `#N` and a status: new → preparing → applied → interview →
  offer / rejected, plus discarded and archived. Notes with a date, and `/followup` for applications older than 7 days
  without an answer. The database and the API store the statuses in Spanish (`nueva`, `postulada`…).
- **✅ / ❌ buttons** on each offer: applied or discarded (with undo). `/pending` shows them 5 at a time, with ◀️ ▶️.
- **`🟡 6*` · `📍 Madrid?` · `📅 05/12`**: the offer has no description (LinkedIn alerts), so its score and city come only
  from the email of that day. Open the ad before deciding. At equal score, those with a description go first.
- **Closed offers.** An offer its company portal has not listed for 3 days is archived on its own, and comes back if it is
  listed again. LinkedIn cannot be checked (it forbids automated reading): its alerts leave `/pending` after 30 days, but
  stay in `/search`. The ones you marked, annotated or completed are never touched.
- **Commands.** The "/" menu shows `/pending`, `/show N`, `/similar N`, `/followup`, `/applied` (what you applied to, with
  its skills ✅/❌), `/form URL`, `/cv`, `/update`, `/companies`, `/families`, `/language` and `/help`. These work too:
  `/today` (digest now), `/all` (history, paged), `/search text`, `/apply N [note]`, `/preparing`, `/interview`, `/offer`,
  `/rejected`, `/discard`, `/archive`, `/new` (undo), `/note N text`, `/status`, `/tracker` (CSV) and `/radar [family]`.
  A message with a link saves that offer (source `manual`), or completes it if it had no description. Paste the whole LinkedIn
  ad below its link (company, title, "place · 2 weeks ago" line and text) and its title and city are updated too.
- **Long polling**, no webhook: the server opens no inbound ports. The logic (`bot.handle_update`) does not depend on the
  transport (`telegram.py`), so it is tested with a fake client.
- **It only answers `TELEGRAM_CHAT_ID`.** The token never appears in logs or errors.
- **DuckDB allows a single writer process:** the ingest reads every source before opening the database, and the bot and
  the digest wait until it is free.

### Contact forms (`/form`)

For companies without a careers portal, only a "contact" or "work with us" form:

1. Send the bot your CV as a PDF (saved in `data/cv/cv.pdf`; send it again to change it; `/cv` checks it). To adapt it to
   offers with the agent, also send it as `.txt` with the caption "es" or "en" (`data/cv/cv_es.txt`, `cv_en.txt`).
2. `/form URL`: opens the page with Playwright, recognises the fields (name, surname, email, phone, CV, message…), writes
   with **Gemini** a message for that company **only with what your CV says**, fills in the form **without sending it** and
   sends you a screenshot and a summary.
3. ✅ Send · ✏️ Change message · ❌ Cancel. Only ✅ sends it; it is saved as applied in your tracker.

It does not solve CAPTCHAs or answer sensitive questions (salary, visa, age…): those are left to you. Privacy boxes are
only ticked when sending and the summary says which ones. It needs `GEMINI_API_KEY` in `.env` and the `contact` section in
`config/profile.yaml`; without Gemini it uses a generic message.

### Decisions

- **`id_hash` = normalised company + title + city** (no accents, no "(m/f/d)", no "- Remote", no salary ranges or legal
  suffixes). That way the same offer arriving from LinkedIn and from the company's ATS is one row. **Second key: the
  canonical URL**; if LinkedIn changes an offer's title, its URL still identifies it.
- **Upsert, not overwrite.** A repeated offer only updates `last_seen_at` and the `sources` list. If the new version is
  complete (with description) and the saved one is not, the description, work mode, schedule and salary are completed.
- **Every ingest is recorded** in `ingest_runs` (read, unique, new, existing, error), so a dead source shows in the data.
- **Rules, not models.** Work mode and schedule come from regular expressions tested with Pytest: reproducible,
  explainable and with no API needed on the server.
- **The checks fail the run**, they do not just warn: if one fails, the command exits with code 1 and the systemd timer
  records it as a failure.
- **DuckDB as the database and Parquet as the exchange copy:** local SQL without a server, and files that any tool
  (pandas, Polars, Athena) can read.

### Known limits

- **LinkedIn forbids scraping:** the only way in is the alert email, which only carries title, company and location
  (`complete = false`). Work mode and schedule stay `unknown` unless the title says them.
- Two different offers with the same title, company and city count as the same one. It is rare, and better than duplicates.
- The salary only shows when the source gives it apart (LinkedIn alerts, Manfred) or it is in the title, and with a currency. It is
  not searched in the description: company figures ("$6bn to thousands of businesses") were taken for the salary.

### Terminal commands

To use it without the bot or check something by hand (in Docker: `docker compose run --rm bot python -m job_radar …`):

```bash
.venv/bin/python -m job_radar ingest                 # every source + checks (exit code 1 if something fails)
.venv/bin/python -m job_radar ingest --source ats    # a single source: linkedin_email | ats | boards
.venv/bin/python -m job_radar validate               # only Great Expectations
.venv/bin/python -m job_radar stats                  # counts, duplicates and latest runs
.venv/bin/python -m job_radar clean                  # old low-score offers: lists them (--apply deletes them for good)
.venv/bin/python -m job_radar radar                  # most requested skills per role family (last 30 days)
.venv/bin/python -m job_radar radar --role qa_sdet --top 20 --days 90
.venv/bin/python -m job_radar digest --dry-run        # see the digest without sending it or marking anything
.venv/bin/python -m job_radar digest                  # send it by Telegram
.venv/bin/python -m job_radar bot                     # Telegram bot (Ctrl+C to stop)
.venv/bin/python -m job_radar profile --from-cv cv.md  # skills of your CV -> config/profile.yaml
.venv/bin/python -m pytest -q
```

Query it with SQL:

```bash
.venv/bin/python -c "import duckdb; print(duckdb.sql(\"SELECT company, count(*) FROM 'data/parquet/jobs.parquet' GROUP BY 1 ORDER BY 2 DESC LIMIT 10\"))"
```

</details>

## Responsible use

job-radar is for **one person's** job search, with little traffic:

- It only reads public APIs, feeds and sitemaps, and **respects robots.txt** (if a site forbids it, it is not read: that
  is why Google Careers is not here). It pauses between requests and backs off when the portal asks to wait (429).
- **It does not scrape LinkedIn**: its offers come from the email alerts you create yourself.
- It does not get around CAPTCHAs or anti-bot protections, and **never sends an application without your approval** (`/form`
  prepares the message and waits for you to press Send).
- If you add companies, keep the same standard: what the company publishes to be read.

## Security

- IMAP in **read-only** mode (`select(readonly=True)` + `BODY.PEEK`): it never marks, moves or deletes emails.
- It uses a Gmail **app password**, which can be revoked, never the account's password.
- `.env`, `data/` and the DuckDB/Parquet files are in `.gitignore`.
- The Telegram bot only answers your chat and never prints the token.

## License

MIT: see [LICENSE](LICENSE).
