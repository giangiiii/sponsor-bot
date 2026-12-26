#!/usr/bin/env python3
"""
Sponsor Link Bot
================
Controlla i tuoi canali YouTube e TikTok e, quando esce un video sponsorizzato,
entra nella dashboard dello sponsor e inserisce il link al posto tuo.

Comandi:
  python bot.py check    cerca video nuovi e mette in coda quelli sponsorizzati
  python bot.py submit   inserisce nella dashboard i video in coda
  python bot.py report   manda su Discord il messaggio di controllo (es. alle 14:25 e 18:25)
  python bot.py run      check + submit + report (comodo se lo provi sul tuo PC)

Variabili per l'avvio manuale (le imposta il pulsante "Run workflow" su GitHub):
  MANUAL_URL       link di un video da inserire subito
  MANUAL_CAMPAIGN  nome della campagna (facoltativo)
  MANUAL_ACCOUNT   account ViewPulse da usare, 1 o 2 (facoltativo)
  DRY_RUN=true     prova a vuoto: compila tutto ma NON preme il pulsante finale
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import requests
import yaml

ROOT = pathlib.Path(__file__).resolve().parent
CONFIG_PATH = pathlib.Path(os.environ.get("BOT_CONFIG_PATH", ROOT / "config.yaml"))
STATE_PATH = pathlib.Path(os.environ.get("BOT_STATE_PATH", ROOT / "state.json"))
SHOTS_DIR = ROOT / "screenshots"

UA = {"User-Agent": "Mozilla/5.0 (compatible; sponsor-link-bot/1.0)"}
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}
DEFAULTS = {
    "max_age_minutes": 120,       # video più vecchi di così non vengono inviati in automatico
    "max_attempts": 4,            # tentativi prima di arrendersi e avvisarti
    "timezone": "Europe/Rome",
    "date_format": "%d/%m/%Y",
    "time_format": "%H:%M",
    "video_url_format": "https://www.youtube.com/watch?v={video_id}",
    "dry_run": False,
    "headless": True,
    "step_timeout_seconds": 20,
}
ENV_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")
PLACEHOLDER_RE = re.compile(
    r"\{(video_url|video_id|title|channel|published_date|published_time|published_iso)\}"
)
TIKTOK_URL_RE = re.compile(r"tiktok\.com/@([\w.]+)/(?:video|photo)/(\d{15,22})")
TIKTOK_SHORT_RE = re.compile(r"https?://(?:vm|vt)\.tiktok\.com/\S+|https?://(?:www\.)?tiktok\.com/t/\S+")
VIDEO_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|live/|embed/)([\w-]{11})")


class BotError(Exception):
    pass


# --------------------------------------------------------------------------- utilità

def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def parse_dt(value: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def minutes_since(value: str) -> float:
    return (utcnow() - parse_dt(value)).total_seconds() / 60


def log(msg: str) -> None:
    print(msg, flush=True)


def set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "si", "sì")


# --------------------------------------------------------------------------- configurazione

def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise BotError(f"Non trovo {CONFIG_PATH.name}. Copia config.example.yaml in config.yaml e compilalo.")
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}

    channels = []
    for ch in cfg.get("channels") or []:
        ch = {"id": ch} if isinstance(ch, str) else dict(ch)
        ch["account"] = int(ch.get("account", 1))
        if ch.get("tiktok"):
            user = str(ch["tiktok"]).strip().lstrip("@").lower()
            if not re.fullmatch(r"[\w.]{2,24}", user):
                raise BotError(f"Nome TikTok non valido: «{ch['tiktok']}». Scrivi solo il nome, senza link.")
            ch.update(tiktok=user, id=f"tiktok:{user}", name=ch.get("name") or f"TikTok @{user}")
            channels.append(ch)
            continue
        cid = str(ch.get("id", "")).strip()
        if not re.fullmatch(r"UC[\w-]{22}", cid):
            raise BotError(
                f"ID canale non valido: «{cid}». Deve iniziare con UC ed essere lungo 24 caratteri "
                "(lo trovi su youtube.com/account_advanced)."
            )
        if "xxxxxxxx" in cid or "yyyyyyyy" in cid:
            raise BotError("In config.yaml c'è ancora l'ID canale d'esempio: sostituiscilo con quello vero.")
        ch["id"] = cid
        channels.append(ch)
    if not channels:
        raise BotError("In config.yaml manca la lista 'channels'.")
    cfg["channels"] = channels

    campaigns = cfg.get("campaigns") or []
    if not campaigns:
        raise BotError("In config.yaml manca almeno una voce in 'campaigns'.")
    for camp in campaigns:
        if not camp.get("name") or not camp.get("steps"):
            raise BotError("Ogni campagna deve avere 'name' e 'steps'.")
    cfg["settings"] = {**DEFAULTS, **(cfg.get("settings") or {})}
    return cfg


def setting(cfg: dict, key: str):
    return cfg["settings"][key]


def render(text, ctx: dict | None = None) -> str:
    """Sostituisce ${SEGRETO} con le variabili d'ambiente e {video_url} ecc. con i dati del video."""

    account = int((ctx or {}).get("account", 1))

    def env_value(m: re.Match) -> str:
        name = m.group(1)
        if account > 1 and name in ("DASHBOARD_EMAIL", "DASHBOARD_PASSWORD"):
            name = f"{name}_{account}"  # secondo account ViewPulse: DASHBOARD_EMAIL_2 ecc.
        value = os.environ.get(name)
        if not value:  # su GitHub un secret che non esiste arriva come testo vuoto
            raise BotError(f"Manca il secret «{name}» su GitHub.")
        return value

    out = ENV_RE.sub(env_value, str(text))
    if ctx:
        out = PLACEHOLDER_RE.sub(lambda m: str(ctx.get(m.group(1), "")), out)
    return out


# --------------------------------------------------------------------------- stato

def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            state.setdefault("videos", {})
            return state
        except json.JSONDecodeError:
            log("state.json illeggibile: riparto da zero.")
    return {"videos": {}}


def save_state(state: dict) -> None:
    # Dimentica i video più vecchi di 45 giorni, così il file resta piccolo.
    cutoff = utcnow() - dt.timedelta(days=45)
    videos = {}
    for vid, rec in state["videos"].items():
        try:
            if parse_dt(rec.get("published_at") or rec.get("seen_at")) < cutoff:
                continue
        except Exception:
            pass
        videos[vid] = rec
    state["videos"] = dict(sorted(videos.items(), key=lambda kv: kv[1].get("published_at") or kv[1].get("seen_at") or "", reverse=True))

    # Tiene solo i messaggi di controllo degli ultimi 10 giorni.
    reports = state.get("reports") or {}
    keep = (utcnow() - dt.timedelta(days=10)).strftime("%Y-%m-%d")
    state["reports"] = {k: v for k, v in reports.items() if k[:10] >= keep}

    # GitHub spegne i workflow programmati dopo 60 giorni senza attività: un "battito" ogni 3 settimane lo evita.
    beat = state.get("heartbeat")
    if not beat or (utcnow() - parse_dt(beat)).days >= 21:
        state["heartbeat"] = utcnow().isoformat(timespec="seconds")

    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- notifiche (Discord / Telegram)

def notify(text: str, photo: pathlib.Path | None = None, account: int = 1) -> None:
    log(f"[notifica] {text}")
    notify_discord(text, photo, account)
    notify_telegram(text, photo)


def notify_discord(text: str, photo: pathlib.Path | None = None, account: int = 1) -> None:
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if account > 1:  # canale Discord separato, se c'è; altrimenti usa quello principale
        webhook = os.environ.get(f"DISCORD_WEBHOOK_URL_{account}", "").strip() or webhook
    if not webhook:
        return
    payload = json.dumps({"content": text[:1900], "flags": 4})  # flags 4 = niente anteprime dei link
    try:
        if photo and photo.exists():
            with photo.open("rb") as fh:
                r = requests.post(webhook, data={"payload_json": payload},
                                  files={"files[0]": (photo.name, fh, "image/png")}, timeout=30)
        else:
            r = requests.post(webhook, json={"content": text[:1900], "flags": 4}, timeout=20)
        if r.status_code >= 400:
            log(f"Notifica Discord rifiutata ({r.status_code}): {r.text[:200]}")
    except Exception as exc:  # una notifica fallita non deve fermare il bot
        log(f"Notifica Discord non inviata: {exc}")


def notify_telegram(text: str, photo: pathlib.Path | None = None) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    base = f"https://api.telegram.org/bot{token}"
    try:
        if photo and photo.exists():
            with photo.open("rb") as fh:
                requests.post(f"{base}/sendPhoto", data={"chat_id": chat, "caption": text[:1000]},
                              files={"photo": fh}, timeout=30)
        else:
            requests.post(f"{base}/sendMessage",
                          data={"chat_id": chat, "text": text, "disable_web_page_preview": "true"}, timeout=20)
    except Exception as exc:  # una notifica fallita non deve fermare il bot
        log(f"Notifica Telegram non inviata: {exc}")


# --------------------------------------------------------------------------- YouTube

def fetch_rss(channel_id: str) -> tuple[str, list[dict]]:
    """Unisce il feed del canale e quello dei caricamenti: sui canali nuovi il primo può restare vuoto."""
    name, found, errors = "", {}, []
    for query in (f"channel_id={channel_id}", f"playlist_id=UU{channel_id[2:]}"):
        try:
            title, videos = _read_feed(query)
        except Exception as exc:
            errors.append(exc)
            continue
        name = name or title
        for v in videos:
            found.setdefault(v["id"], v)
    if len(errors) == 2:
        raise errors[0]
    return name, sorted(found.values(), key=lambda v: v["published_at"] or "", reverse=True)


def _read_feed(query: str) -> tuple[str, list[dict]]:
    r = requests.get(f"https://www.youtube.com/feeds/videos.xml?{query}", headers=UA, timeout=20)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    name = root.findtext("atom:title", default="", namespaces=NS)
    videos = []
    for e in root.findall("atom:entry", NS):
        videos.append({
            "id": e.findtext("yt:videoId", namespaces=NS),
            "title": e.findtext("atom:title", default="", namespaces=NS),
            "description": e.findtext("media:group/media:description", default="", namespaces=NS),
            "published_at": e.findtext("atom:published", namespaces=NS),
            "live": "none",
        })
    return name, videos


def api_videos(ids: list[str], key: str) -> list[dict]:
    r = requests.get("https://www.googleapis.com/youtube/v3/videos",
                     params={"part": "snippet,status", "id": ",".join(ids), "key": key}, timeout=20)
    r.raise_for_status()
    out = []
    for v in r.json().get("items", []):
        sn, st = v["snippet"], v.get("status", {})
        out.append({
            "id": v["id"],
            "title": sn.get("title", ""),
            "description": sn.get("description", ""),
            "published_at": sn.get("publishedAt"),
            "channel_title": sn.get("channelTitle", ""),
            "live": sn.get("liveBroadcastContent", "none"),
            "public": st.get("privacyStatus") == "public",
        })
    return out


def fetch_api(channel_id: str, key: str) -> tuple[str, list[dict]]:
    uploads = "UU" + channel_id[2:]
    r = requests.get("https://www.googleapis.com/youtube/v3/playlistItems",
                     params={"part": "contentDetails", "playlistId": uploads, "maxResults": 15, "key": key},
                     timeout=20)
    r.raise_for_status()
    ids = [i["contentDetails"]["videoId"] for i in r.json().get("items", [])]
    if not ids:
        return "", []
    videos = [v for v in api_videos(ids, key) if v["public"]]
    return (videos[0]["channel_title"] if videos else ""), videos


def fetch_channel(ch: dict, api_key: str) -> list[dict]:
    name, videos = "", []
    if api_key:
        try:
            name, videos = fetch_api(ch["id"], api_key)
        except Exception as exc:
            log(f"  API YouTube non disponibile ({exc}); uso il feed RSS.")
            name, videos = fetch_rss(ch["id"])
    else:
        name, videos = fetch_rss(ch["id"])
    for v in videos:
        v["channel_id"] = ch["id"]
        v["channel"] = ch.get("name") or name or ch["id"]
    return videos


# --------------------------------------------------------------------------- TikTok

def tiktok_url(user: str, vid: str) -> str:
    return f"https://www.tiktok.com/@{user}/video/{vid}"


def tiktok_created(vid: str) -> dt.datetime:
    """La data di caricamento è scritta dentro il codice del video."""
    return dt.datetime.fromtimestamp(int(vid) >> 32, dt.timezone.utc)


def fetch_tiktok(user: str) -> list[dict]:
    """Legge il riquadro pubblico che TikTok offre per incorporare un profilo nei siti (niente login).

    Contiene solo gli ultimi video pubblici (circa 10)."""
    r = requests.get(f"https://www.tiktok.com/embed/@{user}", headers=UA, timeout=25)
    if r.status_code != 200:
        raise BotError(f"TikTok ha risposto {r.status_code}")
    m = re.search(r'<script[^>]*id="__FRONTITY_CONNECT_STATE__"[^>]*>(.*?)</script>', r.text, re.S)
    if not m:
        raise BotError("TikTok non ha mandato la pagina attesa")
    data = json.loads(m.group(1)).get("source", {}).get("data", {})
    page = next((v for k, v in data.items() if k.lower().rstrip("/") == f"/embed/@{user}"), None)
    info = (page or {}).get("userInfo") or {}
    if not page or page.get("isError") or info.get("code") != 200:
        raise BotError("profilo non trovato o non disponibile")
    if info.get("privateAccount"):
        raise BotError("il profilo è privato")
    if not isinstance(page.get("videoList"), list):
        raise BotError("elenco dei video assente")
    return [{"id": str(v["id"]), "title": " ".join((v.get("desc") or "").split())}
            for v in page["videoList"] if str(v.get("id", "")).isdigit() and not v.get("privateItem")]


def check_tiktok(cfg: dict, state: dict, ch: dict) -> None:
    user, acc = ch["tiktok"], ch["account"]
    mem = state.setdefault("tiktok", {}).setdefault(user, {})
    now = utcnow().isoformat(timespec="seconds")
    try:
        videos = fetch_tiktok(user)
    except Exception as exc:
        log(f"  {ch['name']}: lettura non riuscita ({exc})")
        mem.setdefault("fail_since", now)
        # Un errore isolato è normale: avviso dopo 20 minuti di fila (subito, se non ha mai funzionato).
        if not mem.get("alerted") and (not mem.get("since") or minutes_since(mem["fail_since"]) >= 20):
            mem["alerted"] = True
            notify(f"🚨 Non riesco a leggere {ch['name']} (@{user}): {exc}.\n"
                   "Finché non ti scrivo che è tornato a posto, inserisci a mano i suoi video.", account=acc)
        return
    if mem.pop("alerted", None):
        notify(f"👍 {ch['name']} (@{user}) si legge di nuovo.", account=acc)
    mem.pop("fail_since", None)
    log(f"  {ch['name']}: {len(videos)} video letti")

    base = {"channel": ch["name"], "channel_id": ch["id"], "account": acc,
            "platform": "tiktok", "user": user, "published_at": now, "seen_at": now}
    if not mem.get("since"):  # primo collegamento: quello che c'è già non va toccato
        mem["since"] = now
        for v in videos:
            state["videos"].setdefault(v["id"], {**base, "title": v["title"][:150], "status": "old"})
        notify(f"🔗 {ch['name']} (@{user}) collegato. Video già presenti, che non tocco: {len(videos)}.\n"
               "Da ora inserisco quelli nuovi.", account=acc)
        return

    # Video caricati prima del collegamento ma comparsi solo ora: se al collegamento il profilo era vuoto sono
    # programmati, quindi nuovi. Se però ne spuntano più di 3 insieme, la prima lettura era sbagliata: chiedo.
    since = parse_dt(mem["since"])
    was_empty = not any(r.get("channel_id") == ch["id"] and r.get("status") == "old" for r in state["videos"].values())
    early = [v for v in videos if v["id"] not in state["videos"] and tiktok_created(v["id"]) < since]
    trust_early = was_empty and len(early) <= 3

    for v in videos:
        if v["id"] in state["videos"]:
            continue
        rec = {**base, "title": v["title"][:150]}
        url, created = tiktok_url(user, v["id"]), tiktok_created(v["id"])
        if created < utcnow() - dt.timedelta(days=30):
            state["videos"][v["id"]] = {**rec, "status": "old"}
            continue
        if created < since and not trust_early:
            # Caricato prima del collegamento: potrebbe essere già stato inserito a mano.
            state["videos"][v["id"]] = {**rec, "status": "handed_to_user"}
            notify(f"❓ {ch['name']}: «{rec['title']}» è stato caricato prima che mi collegassi, quindi non so se "
                   f"l'hai già inserito. Controlla in ViewPulse; se manca: {url}", account=acc)
            continue
        camp = match_campaign(cfg, {**rec, "title": v["title"]})
        if not camp:
            state["videos"][v["id"]] = {**rec, "status": "not_sponsored"}
            notify(f"➖ {ch['name']}: nuovo video «{rec['title'] or 'senza descrizione'}» senza il nome dello sponsor, "
                   f"quindi non lo inserisco. Se andava inserito: {url}", account=acc)
            continue
        state["videos"][v["id"]] = {**rec, "status": "pending", "campaign": camp["name"], "attempts": 0}
        notify(f"🎬 Nuovo TikTok sponsorizzato: «{rec['title']}» ({ch['name']}).\n"
               f"Lo inserisco ora nella dashboard «{camp['name']}».", account=acc)


# --------------------------------------------------------------------------- campagne

def keywords_of(camp: dict) -> list[str] | str:
    kws = camp.get("match")
    if kws in ("*", ["*"]):
        return "*"
    if isinstance(kws, str):
        kws = [kws]
    return [str(k).lower() for k in (kws or []) if str(k).strip()]


def match_campaign(cfg: dict, video: dict) -> dict | None:
    hay = f"{video.get('title', '')}\n{video.get('description', '')}".lower()
    tiktok = video.get("platform") == "tiktok"
    if tiktok:  # TikTok mostra il nome visibile dei tag ("@Wing Ai"), quindi ignoro spazi, punti e simboli
        hay = re.sub(r"[\W_]+", "", hay)
    for camp in cfg["campaigns"]:
        only = camp.get("channels")
        if only and video.get("channel_id") not in only and video.get("channel") not in only:
            continue
        kws = keywords_of(camp)
        if tiktok and kws != "*":
            kws = [k for k in (re.sub(r"[\W_]+", "", k) for k in kws) if k]
        if kws == "*" or any(k in hay for k in kws):
            return camp
    return None


def find_campaign(cfg: dict, name: str) -> dict:
    for camp in cfg["campaigns"]:
        if camp["name"].strip().lower() == name.strip().lower():
            return camp
    names = ", ".join(c["name"] for c in cfg["campaigns"])
    raise BotError(f"Campagna «{name}» non trovata. Quelle in config.yaml sono: {names}")


# --------------------------------------------------------------------------- CHECK

def eligible(cfg: dict, state: dict) -> list[str]:
    return [vid for vid, rec in state["videos"].items()
            if rec.get("status") in ("pending", "failed")
            and rec.get("attempts", 0) < setting(cfg, "max_attempts")]


def cmd_check(cfg: dict, state: dict) -> None:
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    max_age = setting(cfg, "max_age_minutes")
    log(f"Controllo {len(cfg['channels'])} canali ({'API YouTube' if api_key else 'feed RSS'})...")

    for ch in cfg["channels"]:
        if ch.get("tiktok"):
            check_tiktok(cfg, state, ch)
            continue
        try:
            videos = fetch_channel(ch, api_key)
        except Exception as exc:
            log(f"  {ch.get('name') or ch['id']}: errore nel leggere il canale ({exc}). Riprovo al prossimo giro.")
            continue
        log(f"  {videos[0]['channel'] if videos else ch['id']}: {len(videos)} video letti")

        for v in videos:
            if not v.get("id") or not v.get("published_at") or v["id"] in state["videos"]:
                continue
            if v.get("live") == "upcoming":
                continue  # première non ancora iniziata: lo riprendo quando è uscito
            base = {"title": v["title"], "channel": v["channel"], "channel_id": v["channel_id"],
                    "published_at": v["published_at"], "seen_at": utcnow().isoformat(timespec="seconds"),
                    "account": ch["account"]}
            age = minutes_since(v["published_at"])
            if age > max_age:
                state["videos"][v["id"]] = {**base, "status": "old"}
                continue
            camp = match_campaign(cfg, v)
            if not camp:
                state["videos"][v["id"]] = {**base, "status": "not_sponsored"}
                log(f"    - «{v['title']}»: nessuno sponsor riconosciuto, lo ignoro")
                continue
            state["videos"][v["id"]] = {**base, "status": "pending", "campaign": camp["name"], "attempts": 0}
            log(f"    + «{v['title']}» → campagna «{camp['name']}» (uscito {age:.0f} min fa)")
            notify(f"🎬 Nuovo video sponsorizzato: «{v['title']}» ({v['channel']}).\n"
                   f"Uscito {age:.0f} min fa. Lo inserisco ora nella dashboard «{camp['name']}».", account=ch["account"])

    todo = eligible(cfg, state)
    manual = bool(os.environ.get("MANUAL_URL", "").strip())
    log(f"Video da inviare: {len(todo)}{' + 1 manuale' if manual else ''}")
    set_output("pending", "true" if (todo or manual) else "false")


# --------------------------------------------------------------------------- SUBMIT (browser)

def run_steps(page, steps: list, ctx: dict, dry_run: bool, timeout_ms: int, where: str,
              progress: dict | None = None) -> None:
    for n, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise BotError(f"Passo {n} non valido: {step!r}")
        opts = {k: step[k] for k in ("final", "timeout") if k in step}
        actions = {k: v for k, v in step.items() if k not in opts}
        if len(actions) != 1:
            raise BotError(f"Il passo {n} deve contenere una sola azione, trovato: {list(actions)}")
        action, arg = next(iter(actions.items()))
        t = int(opts.get("timeout", timeout_ms / 1000) * 1000)

        if dry_run and opts.get("final"):
            log(f"    passo {n}: {action} → mi fermo qui (prova a vuoto: non premo il pulsante finale)")
            return
        log(f"    passo {n}: {action}")
        if opts.get("final") and progress is not None:
            progress["final_clicked"] = True  # da qui in poi l'invio potrebbe essere già avvenuto
        try:
            _do_step(page, action, arg, ctx, t, n)
        except BotError:
            raise
        except Exception as exc:
            what = arg.get("selector") if isinstance(arg, dict) else arg
            msg = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
            raise BotError(f"{where}, passo {n} ({action} «{what}»): {msg}") from None


def _do_step(page, action: str, arg, ctx: dict, t: int, n: int) -> None:
    def loc(selector):
        return page.locator(render(selector, ctx)).first

    if action == "goto":
        page.goto(render(arg, ctx), wait_until="domcontentloaded", timeout=t)
    elif action == "fill":
        loc(arg["selector"]).fill(render(arg["value"], ctx), timeout=t)
    elif action == "type":  # digita lettera per lettera (per campi "difficili")
        target = loc(arg["selector"])
        target.click(timeout=t)
        target.press_sequentially(render(arg["value"], ctx), delay=40, timeout=t)
    elif action == "click":
        loc(arg).click(timeout=t)
    elif action == "select":
        loc(arg["selector"]).select_option(render(arg["value"], ctx), timeout=t)
    elif action == "check":
        loc(arg).check(timeout=t)
    elif action == "press":
        page.keyboard.press(str(arg))
    elif action == "wait_for":
        loc(arg).wait_for(state="visible", timeout=t)
    elif action == "wait_gone":  # aspetta che un elemento sparisca (es. la finestra che si chiude)
        loc(arg).wait_for(state="hidden", timeout=t)
    elif action == "wait":
        page.wait_for_timeout(int(float(arg) * 1000))
    elif action == "expect_text":
        page.get_by_text(render(arg, ctx)).first.wait_for(state="visible", timeout=t)
    elif action == "wait_url":
        page.wait_for_url(render(arg, ctx), timeout=t)
    else:
        raise BotError(f"Azione sconosciuta al passo {n}: «{action}»")


class Session:
    """Un browser con l'accesso alla dashboard già fatto, riusato per più video."""

    def __init__(self, browser, cfg: dict):
        self.browser, self.cfg = browser, cfg
        self.context = self.page = None
        self.logged_in = False

    def ensure_login(self, ctx: dict) -> None:
        if self.page is None:
            self.context = self.browser.new_context(
                locale="it-IT", timezone_id=setting(self.cfg, "timezone"),
                viewport={"width": 1366, "height": 900})
            self.page = self.context.new_page()
        if not self.logged_in:
            steps = (self.cfg.get("dashboard") or {}).get("login_steps") or []
            if steps:
                log("  Accesso alla dashboard...")
                run_steps(self.page, steps, ctx, False, setting(self.cfg, "step_timeout_seconds") * 1000, "Login")
            self.logged_in = True

    def reset(self) -> None:
        try:
            if self.context:
                self.context.close()
        except Exception:
            pass
        self.context = self.page = None
        self.logged_in = False

    def screenshot(self, name: str) -> pathlib.Path | None:
        if not self.page:
            return None
        SHOTS_DIR.mkdir(exist_ok=True)
        path = SHOTS_DIR / f"{name}.png"
        try:
            self.page.screenshot(path=str(path))
            return path
        except Exception:
            return None


def video_link(cfg: dict, vid: str, rec: dict) -> str:
    if rec.get("platform") == "tiktok":
        return tiktok_url(rec["user"], vid)
    return setting(cfg, "video_url_format").replace("{video_id}", vid)


def build_ctx(cfg: dict, job: dict) -> dict:
    tz = ZoneInfo(setting(cfg, "timezone"))
    pub = parse_dt(job["published_at"]) if job.get("published_at") else utcnow()
    pub = pub.astimezone(tz)
    return {
        "video_id": job["id"],
        "account": int(job.get("account", 1)),
        "video_url": video_link(cfg, job["id"], job),
        "title": job.get("title", ""),
        "channel": job.get("channel", ""),
        "published_date": pub.strftime(setting(cfg, "date_format")),
        "published_time": pub.strftime(setting(cfg, "time_format")),
        "published_iso": pub.isoformat(timespec="minutes"),
    }


def manual_job(cfg: dict, state: dict, url: str, campaign_name: str) -> dict:
    job = _manual_job(cfg, state, url, campaign_name)
    chosen = os.environ.get("MANUAL_ACCOUNT", "").strip()
    known = next((c["account"] for c in cfg["channels"]
                  if c["id"] == job.get("channel_id") or c.get("name") == job.get("channel")), None)
    if chosen:
        if not chosen.isdigit() or int(chosen) < 1:
            raise BotError(f"Account «{chosen}» non valido: scrivi 1 oppure 2.")
        job["account"] = int(chosen)
    elif known:
        job["account"] = known
    elif len({c["account"] for c in cfg["channels"]}) > 1:
        raise BotError("Non capisco di quale canale è questo video: scrivi 1 o 2 nel campo 'account'.")
    else:
        job["account"] = 1
    return job


def _manual_job(cfg: dict, state: dict, url: str, campaign_name: str) -> dict:
    if TIKTOK_SHORT_RE.search(url):  # link corti dell'app: li apro per avere quello completo
        url = requests.get(TIKTOK_SHORT_RE.search(url).group(0), headers=UA, timeout=20).url
    tk = TIKTOK_URL_RE.search(url)
    if tk:
        user, vid = tk.group(1).lower(), tk.group(2)
        old = state["videos"].get(vid, {})
        camp = find_campaign(cfg, campaign_name) if campaign_name else cfg["campaigns"][0]
        ch = next((c for c in cfg["channels"] if c.get("tiktok") == user), {})
        return {"id": vid, "platform": "tiktok", "user": user, "channel_id": f"tiktok:{user}",
                "channel": ch.get("name") or f"TikTok @{user}", "title": old.get("title") or f"TikTok di @{user}",
                "campaign": camp["name"], "manual": True}
    if "tiktok.com" in url:
        raise BotError(f"Non riconosco questo link TikTok: {url}")
    m = VIDEO_ID_RE.search(url) or re.fullmatch(r"\s*([\w-]{11})\s*", url)
    if not m:
        raise BotError(f"Non riconosco questo link YouTube: {url}")
    vid = m.group(1)
    job = {"id": vid, **{k: v for k, v in state["videos"].get(vid, {}).items()
                         if k in ("title", "channel", "channel_id", "published_at")}}
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if api_key and not job.get("published_at"):
        try:
            info = api_videos([vid], api_key)
            if info:
                job.update(title=info[0]["title"], description=info[0]["description"],
                           published_at=info[0]["published_at"], channel=info[0]["channel_title"])
        except Exception as exc:
            log(f"  Dati del video dall'API non disponibili: {exc}")
    if not job.get("title"):
        try:
            r = requests.get("https://www.youtube.com/oembed",
                             params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
                             headers=UA, timeout=15)
            if r.ok:
                job.update(title=r.json().get("title", ""), channel=r.json().get("author_name", ""))
        except Exception:
            pass

    if campaign_name:
        camp = find_campaign(cfg, campaign_name)
    elif len(cfg["campaigns"]) == 1:
        camp = cfg["campaigns"][0]
    else:
        camp = match_campaign(cfg, job)
        if not camp:
            names = ", ".join(c["name"] for c in cfg["campaigns"])
            raise BotError(f"Non capisco a quale campagna appartiene il video: scrivila nel campo 'campaign' ({names}).")
    job["campaign"] = camp["name"]
    job["manual"] = True
    return job


def cmd_submit(cfg: dict, state: dict) -> int:
    dry = env_flag("DRY_RUN") or bool(setting(cfg, "dry_run"))
    jobs: list[dict] = []
    manual_url = os.environ.get("MANUAL_URL", "").strip()
    if manual_url:
        jobs.append(manual_job(cfg, state, manual_url, os.environ.get("MANUAL_CAMPAIGN", "").strip()))
    for vid in eligible(cfg, state):
        if not any(j["id"] == vid for j in jobs):
            jobs.append({"id": vid, **state["videos"][vid]})
    if not jobs:
        log("Niente da inviare.")
        return 0

    from playwright.sync_api import sync_playwright

    failures = 0
    max_attempts = setting(cfg, "max_attempts")
    timeout_ms = setting(cfg, "step_timeout_seconds") * 1000
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=setting(cfg, "headless"))
        sessions: dict[int, Session] = {}  # un accesso separato per ogni account ViewPulse
        for job in jobs:
            camp = find_campaign(cfg, job["campaign"])
            ctx = build_ctx(cfg, job)
            acc = ctx["account"]
            session = sessions.setdefault(acc, Session(browser, cfg))
            label = f"«{ctx['title'] or job['id']}» → «{camp['name']}»" + (f" (account {acc})" if acc > 1 else "")
            log(f"\nInvio {label}{' [PROVA A VUOTO]' if dry else ''}")

            error, shot = None, None
            progress: dict = {}
            for attempt in (1, 2):  # un secondo tentativo immediato, ripartendo da zero
                try:
                    session.ensure_login(ctx)
                    run_steps(session.page, camp["steps"], ctx, dry, timeout_ms, f"Campagna «{camp['name']}»", progress)
                    shot = session.screenshot(f"{job['id']}-ok")
                    error = None
                    break
                except Exception as exc:
                    error = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:300]
                    log(f"  Tentativo {attempt} fallito: {error}")
                    shot = session.screenshot(f"{job['id']}-errore")
                    session.reset()
                    if progress.get("final_clicked"):
                        break  # Track Post è già stato premuto: riprovare rischierebbe un doppione

            # Una prova a vuoto non deve lasciare tracce, altrimenti poi il video non verrebbe inserito davvero.
            memory = dict(state["videos"]) if dry else state["videos"]
            rec = memory.setdefault(job["id"], {
                "title": ctx["title"], "channel": ctx["channel"], "campaign": camp["name"],
                "published_at": job.get("published_at"), "seen_at": utcnow().isoformat(timespec="seconds"),
                "channel_id": job.get("channel_id"), "attempts": 0, "status": "manual"})
            rec["account"] = acc
            if job.get("platform"):
                rec.update(platform=job["platform"], user=job["user"])
            age_txt = f"{minutes_since(job['published_at']):.0f} min dopo {'averlo visto' if job.get('platform') == 'tiktok' else 'l’uscita'}" if job.get("published_at") else ""

            if error is None and dry:
                notify(f"🧪 Prova riuscita per {label}. Ho compilato tutto ma NON ho premuto il pulsante finale. "
                       "Controlla lo screenshot.", shot, acc)
            elif error is None:
                rec.update(status="submitted", submitted_at=utcnow().isoformat(timespec="seconds"), last_error=None)
                notify(f"✅ Link inserito: {label}\n{ctx['video_url']}\n{age_txt}", shot, acc)
            elif progress.get("final_clicked"):
                failures += 1
                rec.update(status="check_manually", last_error=error)
                notify(f"⚠️ Ho premuto il pulsante finale per {label}, ma non ho visto la conferma.\n"
                       f"Controlla in ViewPulse se il post c'è. Se NON c'è, inseriscilo a mano: {ctx['video_url']}\n"
                       f"(Non riprovo da solo per non creare doppioni.)\nErrore: {error}", shot, acc)
            else:
                failures += 1
                if dry or job.get("manual"):
                    notify(f"❌ {'Prova a vuoto fallita' if dry else 'Invio manuale fallito'} per {label}.\nErrore: {error}", shot, acc)
                    continue
                rec["attempts"] = rec.get("attempts", 0) + 1
                rec["last_error"] = error
                if rec["attempts"] >= max_attempts:
                    rec["status"] = "gave_up"
                    notify(f"🚨 NON sono riuscito a inserire {label} dopo {rec['attempts']} tentativi.\n"
                           f"INSERISCILO A MANO: {ctx['video_url']}\nErrore: {error}", shot, acc)
                else:
                    rec["status"] = "failed"
                    left = 60 - minutes_since(job["published_at"]) if job.get("published_at") else None
                    warn = f"\n⏰ Mancano circa {left:.0f} min alla scadenza dell'ora." if left is not None and left < 30 else ""
                    notify(f"⚠️ Tentativo {rec['attempts']}/{max_attempts} fallito per {label}. "
                           f"Riprovo al prossimo controllo (entro ~15 min).\nErrore: {error}{warn}", shot, acc)
        browser.close()
    return failures


# --------------------------------------------------------------------------- REPORT (messaggio di controllo)

def cmd_report(cfg: dict, state: dict) -> None:
    """Dopo ogni orario di pubblicazione dice su Discord se è tutto inserito o se manca qualcosa."""
    rep = cfg.get("report") or {}
    times = rep.get("times") or []
    after = int(rep.get("after_minutes", 25))
    if not times:
        return
    tz = ZoneInfo(setting(cfg, "timezone"))
    now_l = utcnow().astimezone(tz)
    sent = state.setdefault("reports", {})

    for t in times:
        h, m = (int(x) for x in str(t).split(":"))
        slot = now_l.replace(hour=h, minute=m, second=0, microsecond=0)
        mins = (now_l - slot).total_seconds() / 60
        key = slot.strftime("%Y-%m-%d %H:%M")
        if not (after <= mins <= 180) or key in sent:
            continue

        ok, lines = True, []
        for ch in cfg["channels"]:
            if ch.get("report") is False:
                continue  # canali senza orari fissi
            name = ch.get("name") or ch["id"]
            vids = []
            for vid, r in state["videos"].items():
                if r.get("channel_id") != ch["id"] or not r.get("published_at"):
                    continue
                delta = (parse_dt(r["published_at"]).astimezone(tz) - slot).total_seconds() / 60
                if -30 <= delta <= mins:
                    vids.append((vid, r))
            if not vids:
                ok = False
                lines.append(f"❓ {name}: nessuno Short trovato dopo le {t}. Se l'hai pubblicato, "
                             "controlla che il titolo contenga la parola dello sponsor e inseriscilo a mano.")
                continue
            for vid, r in vids:
                url = video_link(cfg, vid, r)
                title = r.get("title", vid)
                st = r.get("status")
                if st == "submitted":
                    when = f" alle {parse_dt(r['submitted_at']).astimezone(tz):%H:%M}" if r.get("submitted_at") else ""
                    lines.append(f"✅ {name}: «{title}» inserito{when}")
                elif st == "not_sponsored":
                    ok = False
                    lines.append(f"➖ {name}: «{title}» non ha la parola dello sponsor, l'ho ignorato. "
                                 f"Se andava inserito, fallo a mano: {url}")
                elif st in ("pending", "failed"):
                    ok = False
                    r["status"] = "handed_to_user"  # da qui ci pensi tu: il bot non riprova più (niente doppioni)
                    lines.append(f"🚨 {name}: «{title}» NON inserito ({r.get('attempts', 0)} tentativi). "
                                 f"INSERISCILO A MANO: {url} (io non riprovo più, così non si creano doppioni)")
                elif st == "check_manually":
                    ok = False
                    lines.append(f"⚠️ {name}: «{title}» — ho premuto il pulsante ma non ho visto la conferma. "
                                 f"Controlla in ViewPulse; se manca: {url}")
                else:
                    ok = False
                    lines.append(f"🚨 {name}: «{title}» NON inserito. Inseriscilo a mano: {url}")

        head = (f"✅ Controllo delle {t}: tutto inserito." if ok
                else f"⚠️ Controllo delle {t}: SERVE LA TUA ATTENZIONE")
        notify(head + "\n" + "\n".join(lines))
        sent[key] = utcnow().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- main

def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd not in ("check", "submit", "report", "run"):
        log(__doc__)
        return 2
    try:
        cfg = load_config()
    except BotError as exc:
        log(f"ERRORE DI CONFIGURAZIONE: {exc}")
        notify(f"⚙️ Il bot non parte: {exc}")
        return 1
    state = load_state()
    failures = 0
    try:
        if cmd in ("check", "run"):
            cmd_check(cfg, state)
        if cmd in ("submit", "run"):
            failures = cmd_submit(cfg, state)
        if cmd in ("report", "run"):
            cmd_report(cfg, state)
    except BotError as exc:
        log(f"ERRORE: {exc}")
        notify(f"⚙️ {exc}")
        failures = 1
    finally:
        save_state(state)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
