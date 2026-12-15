# Vishnu · Inside my computer — full portfolio project

Standalone portfolio (Developer Universe kooda connect illa). Python **Flask** backend + the "Inside my computer" site.

| Feature | Enna pannum |
|---|---|
| Website | Start page → desk → monitor click → desktop OS (Projects, Code, Terminal, NEXUS chat, Journey, Resume, Mail, Theme) |
| Contact form | Message **SQLite DB la save** aagum + unga **Gmail ku email** varum |
| Resume PDF | Admin la upload pannina, site la "Download PDF" work aagum |
| NEXUS chatbot | OpenAI / Claude API key irundha **real AI**; illana keyword answers. AI portfolio content la irukkuradhu mattum dhaan sollum |
| Admin page | `/admin` — profile, projects, journey, photos, resume, messages, theme, password, raw JSON |

---

## 1. Windows + VS Code la run panna (first time)

Python 3.10+ venum (`python --version` check pannunga).

```powershell
cd vishnu-portfolio
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

`.env` file ah VS Code la open panni **SECRET_KEY** maathunga. Random value generate panna:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Appuram:

```powershell
python app.py
```

Browser la open pannunga: **http://127.0.0.1:5000** → site, **http://127.0.0.1:5000/admin** → admin.

> Shortcut: `run.bat` double-click pannina venv, install, .env ellam auto ah setup aagum.

### Admin login
- `.env` la `ADMIN_PASSWORD` kudutha adhu dhaan password (first start la mattum use aagum).
- `ADMIN_PASSWORD` kandippa set pannanum (illana /admin la setup error page varum; random password ippo generate aagaadhu).
- Login pannadhum **Settings → Change admin password** la maathidunga.
- Password marandhutta: `python app.py set-password`

---

## 2. Contact form → Gmail

1. Google account la **2-Step Verification** ON pannunga.
2. https://myaccount.google.com/apppasswords → app password create pannunga (16 letters).
3. `.env` la:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=vishnu2001pnr@gmail.com
   SMTP_PASSWORD=<16-letter app password>
   ```
4. Restart. Admin Home la "Contact form emails: Ready" nu varum.

SMTP set pannalaina kooda messages **/admin/messages** la save aagum. Reply-To visitor oda email, so Gmail la direct ah Reply pannalaam.

## 3. Real AI chat (NEXUS)

`.env` la:
```
AI_PROVIDER=openai          # or anthropic
AI_API_KEY=<your key>
AI_MODEL=                   # empty = gpt-4o-mini / claude-3-5-haiku-latest
```
- Key illana / API fail aana → chat automatic ah keyword mode ku pogum (site udaiyaadhu).
- AI ku portfolio content mattum dhaan kudukkurom; adhula illaadha vishayam kettaa "theriyala, Mail app la kelunga" nu sollum.
- Admin → Settings la "Use real AI" checkbox off pannina AI stop aagum.
- Rate limit: oru visitor ku 20 messages/minute (API bill safe).

## 4. Content edit panna (code thodaama)

| Maathanum | Admin page |
|---|---|
| Name, role, status badge, start page summary, widgets, chatbot answers | **Profile** |
| Projects add / edit / order / delete | **Projects** |
| Timeline, journey heading, daily work, skills | **Journey & skills** |
| Hero / desk / avatar / wallpaper photo, resume PDF, timeline photos | **Photos & resume** |
| Site name (e.g. "Behind the Screen"), default theme & mode, AI on/off | **Settings** |
| Ellame oru JSON ah | **Settings → Open JSON editor** |

- Content ellam `data/content.json` la irukku. Save pannum bodhu `data/backups/` la auto backup (last 15).
- Original content venumna JSON editor la **Restore**.
- **Desk photo maathina**, Settings la "Monitor click area" (left, top, right, bottom pixels) set pannunga — Paint la photo open panni monitor corners mela mouse vechaa bottom la pixel numbers theriyum.

## 5. Folder structure

```
app.py                 Flask backend: API + admin
serve.py               production server (waitress, Windows-um work aagum)
site/index.html        the website (HTML/CSS/JS, content /api/content la irundhu load aagum)
templates/admin/       admin pages
static/img/            default photos
static/uploads/        admin la upload panna files (resume.pdf, photos)
data/content.default.json   original content (restore ku)
data/content.json      live content        ┐
data/admin.json        admin login (hashed) ├ auto create aagum, Git la podaadheenga
data/messages.db       contact messages     ┘
```

API endpoints: `GET /api/content`, `POST /api/contact`, `POST /api/chat`, `GET /resume`.

## 6. Vercel la host panna (Neon + Blob)

Vercel la file system read-only, so ellaa data-vum **Neon Postgres** la, uploads **Vercel Blob** la save aagum. Local la `DATABASE_URL` irukkanum (free Neon branch use pannalaam).

**Steps**
1. Repo ah GitHub la push pannunga (`.env`, `data/*.db`, `.venv` ellam ignore aagum).
2. Vercel → **Add New → Project** → repo select. Framework: *Other*. `vercel.json` + `api/index.py` already irukku, ellaa request-um Flask ku pogum (`/static/*` files public/static la irundhu direct ah varum).
3. Vercel → **Storage → Create → Blob** → project ku connect pannunga (`BLOB_READ_WRITE_TOKEN` auto add aagum).
4. **Settings → Environment Variables** la add pannunga (Production):

| Name | Value |
|---|---|
| `DATABASE_URL` | Neon connection string, end la `?sslmode=require` (pooled one) |
| `BLOB_READ_WRITE_TOKEN` | Blob store token (step 3 la auto) |
| `SECRET_KEY` | `python -c "import secrets; print(secrets.token_hex(32))"` output |
| `ADMIN_USERNAME` | `admin` (or vera name) |
| `ADMIN_PASSWORD` | Strong password (min 10 chars). **Illana admin create aagaadhu**, error page varum |
| `COOKIE_SECURE` | `1` |
| `TRUST_PROXY` | `1` |
| `SMTP_HOST` `SMTP_PORT` `SMTP_USER` `SMTP_PASSWORD` `CONTACT_TO` | Gmail details (optional) |
| `AI_PROVIDER` `AI_API_KEY` `AI_MODEL` | NEXUS AI (optional) |

5. **Deployments → Redeploy** (env var maathina pinnadi redeploy must). Tables first request la auto create aagum.
6. `https://<your-site>/admin` → login → Photos & resume la resume upload pannunga.

**Pazhaya local data (content.json, messages.db) Neon ku mathanum na:** `python migrate_to_neon.py` (one time, `.env` la `DATABASE_URL` irukkanum).

Limits: Vercel request body max **4.5 MB**, so photos/resume 4 MB ku kela irukkanum. Login attempts (5 / 5 min) Postgres la count aagum, so serverless instances ku across work aagum.

## 6b. Vera hosts (Render / Railway)
`gunicorn app:app --workers 1 --threads 4` (Procfile). Same env vars; `BLOB_READ_WRITE_TOKEN` illana uploads Postgres la save aagum.

## 7. Security notes
- `.env` file ah **yaarukum share pannaadheenga / Git la podaadheenga**.
- Admin password hashed ah save aagum; ella admin forms la CSRF protection; login 5 tries / 5 min limit.
- Upload panra files type check (real PDF/JPG/PNG/WebP mattum), max 4 MB.
- Contact form la honeypot + timing check + 3 messages/hour/IP limit.
- Photos: neenga kudutha photos dhaan. Vera photo use panna license check pannunga.
