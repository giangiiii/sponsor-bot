# 🤖 Sponsor Link Bot

Inserisce **da solo** il link dei tuoi video sponsorizzati nella dashboard dello sponsor, entro pochi minuti dalla pubblicazione.

```
 ogni 10 minuti                    video nuovo con                 entra nella dashboard,         ti scrive su
 controlla i tuoi   ───────────►   parola dello sponsor?  ──sì──►  incolla link (+ data/ora)  ──►  Telegram ✅
 canali YouTube                    (es. "nomesponsor.com")         e preme Invia                  con screenshot
```

Gira **gratis** su GitHub (non serve tenere acceso il PC). Se qualcosa va storto riprova da solo e, se proprio non ce la fa, ti avvisa su Telegram con il link da inserire a mano.

---

## Cosa ti serve (15–20 minuti, una volta sola)

| | Cosa | Obbligatorio? |
|---|---|---|
| 1 | Un account **GitHub** (gratis) | Sì |
| 2 | Gli **ID dei tuoi canali** YouTube | Sì |
| 3 | Email e password della **dashboard** | Sì |
| 4 | Un **bot Telegram** per gli avvisi | Fortemente consigliato |
| 5 | Una **chiave API YouTube** | Consigliata (rilevamento più rapido) |

---

## ✅ Già pronto per te

`config.yaml` è già compilato per **ViewPulse** (post-tracker-blond.vercel.app):

- **Canali:** Chatzy (@Chatzyyy) e RizzMax (@RizzMax_1)
- **Riconoscimento:** ogni video con **@wingai** nel titolo
- **Cosa fa nella dashboard:** Sign In → **Track New Post** → incolla `https://www.youtube.com/shorts/…` in *Post URL* → *Campaign*: **WingAI Texting Story** → **Track Post**

Ti restano solo i passi 2, 4, 5 e 7 qui sotto (il 6 è facoltativo).

## Passo 2 — Crea il repository su GitHub

1. Vai su https://github.com/new
2. Nome: `sponsor-bot` → scegli **Public** → **Create repository**.
   *Perché pubblico?* Su GitHub i repository pubblici hanno minuti di esecuzione illimitati; quelli privati solo 2.000 al mese, troppo pochi per un controllo ogni 10 minuti. Le password restano comunque segrete (passo 4). Se preferisci privato, leggi "Repository privato" in fondo.
3. Clicca **uploading an existing file** e trascina dentro: `bot.py`, `config.yaml`, `requirements.txt`, `state.json`, `README.md`, `.gitignore` → **Commit changes**.
4. Il file del workflow va creato a mano (le cartelle che iniziano con il punto spesso non si caricano trascinandole):
   **Add file → Create new file** → come nome scrivi esattamente `.github/workflows/bot.yml` → incolla il contenuto del file `bot.yml` → **Commit changes**.

## Passo 3 — (solo se cambia qualcosa) `config.yaml`

Modificalo solo se aggiungi un canale, una campagna nuova (es. *WingAI Texting Slides*) o se la dashboard cambia aspetto. Ci sono gli esempi già scritti nel file, oppure chiedi a Claude.

## Passo 4 — Salva le password nei Secrets

Nel repository: **Settings → Secrets and variables → Actions → New repository secret**. Crea:

| Nome | Valore |
|---|---|
| `DASHBOARD_EMAIL` | la tua email di ViewPulse |
| `DASHBOARD_PASSWORD` | la tua password di ViewPulse |
| `TELEGRAM_BOT_TOKEN` | vedi Passo 5 |
| `TELEGRAM_CHAT_ID` | vedi Passo 5 |
| `YOUTUBE_API_KEY` | vedi Passo 6 (facoltativo) |

I Secrets non sono visibili a nessuno, nemmeno con il repository pubblico.

## Passo 5 — Avvisi su Telegram

1. Su Telegram apri **@BotFather** → scrivi `/newbot` → scegli un nome → ti dà un **token** (`123456:ABC...`) → è il `TELEGRAM_BOT_TOKEN`.
2. Apri il tuo nuovo bot e scrivigli `ciao`.
3. Nel browser apri `https://api.telegram.org/bot<IL_TUO_TOKEN>/getUpdates` e cerca `"chat":{"id":123456789` → quel numero è il `TELEGRAM_CHAT_ID`.

Riceverai: 🎬 video rilevato · ✅ link inserito (con screenshot) · ⚠️ tentativo fallito · 🚨 "inseriscilo a mano".

## Passo 6 — Chiave API YouTube (consigliata)

Senza chiave il bot usa il feed RSS di YouTube, che a volte si aggiorna con 10–15 minuti di ritardo. Con la chiave vede i video quasi subito.

1. https://console.cloud.google.com → crea un progetto.
2. **API e servizi → Libreria** → cerca **YouTube Data API v3** → **Abilita**.
3. **Credenziali → Crea credenziali → Chiave API** → copiala nel secret `YOUTUBE_API_KEY`.

È gratis: il bot usa circa 300 delle 10.000 unità giornaliere per ogni canale.

## Passo 7 — Prova (senza inviare niente)

1. Nel repository vai su **Actions** → se te lo chiede, abilita i workflow.
2. A sinistra **Sponsor link bot** → **Run workflow**.
3. In *video_url* incolla il link di uno Short @wingai già uscito; lascia spuntato **dry_run** → **Run workflow**.
4. Dopo 1–2 minuti ti arriva su Telegram lo screenshot della finestra *Add New Post* compilata, **senza** che il bot abbia premuto *Track Post*.

Se è tutto giusto, hai finito: da ora controlla i canali ogni 10 minuti da solo.

## Inserire un video a mano

Se un video non aveva @wingai nel titolo, o vuoi forzare l'invio: **Actions → Sponsor link bot → Run workflow**, incolla il link, scrivi il nome della campagna se ne hai più di una, **togli la spunta a dry_run** → Run. Si può fare anche dall'app GitHub sul telefono.

---

## Da sapere

- **Tempi.** Normalmente il link viene inserito 5–25 minuti dopo l'uscita. GitHub a volte ritarda i giri programmati nelle ore di punta: per questo gli avvisi Telegram sono importanti. Se a 30 minuti dall'uscita non ti è arrivato il ✅, controlla.
- **Video vecchi.** Il bot non invia mai video usciti da più di 2 ore (`max_age_minutes`), così al primo avvio non reinvia tutto lo storico.
- **Captcha e codici 2FA.** Se la dashboard chiede un captcha o un codice via SMS/email a ogni accesso, il bot non può entrare. Se succede, scrivilo a Claude: spesso si può risolvere (es. salvando la sessione).
- **Se la dashboard cambia aspetto**, i selettori possono smettere di funzionare: riceverai un ⚠️ con il passo esatto che si è bloccato e uno screenshot.
- **Log pubblici.** Con il repository pubblico chiunque può vedere i log (titoli dei video e nomi dei passi), ma **mai** le password né gli screenshot, che vanno solo a te su Telegram.
- **Repository privato.** Se lo vuoi privato, in `.github/workflows/bot.yml` cambia la riga del cron in `- cron: "4,34 * * * *"` (ogni 30 minuti) per restare nei 2.000 minuti gratuiti. Il link arriverà comunque quasi sempre entro l'ora, ma con meno margine.
- **Disattivarlo:** Actions → Sponsor link bot → `···` → **Disable workflow**.

## File

| File | A cosa serve |
|---|---|
| `config.yaml` | **l'unico da modificare**: canali, sponsor, passi nella dashboard |
| `bot.py` | il bot |
| `.github/workflows/bot.yml` | dice a GitHub di farlo girare ogni 10 minuti |
| `state.json` | memoria dei video già visti/inviati (lo aggiorna il bot) |
