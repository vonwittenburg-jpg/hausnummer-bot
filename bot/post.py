"""Hausnummer-Bot: postet freigegebene Beiträge aus Notion auf Instagram.

Ablauf pro Lauf (MODE=post):
  1. Notion-Datenbank „Hausnummer · Content“ nach Einträgen mit Status
     „Veröffentlichungsbereit“ und fälligem Slot abfragen.
  2. Harte Sperre: gepostet wird nur, wenn „Freigegebene Version“ exakt
     der aktuellen „Version“ entspricht.
  3. Dateien aus dem privaten Repo hausnummer-media holen (Ordner
     „<Content-ID>-v<Version>“), kurz im öffentlichen Repo unter tmp/
     ablegen, weil Instagram Medien von einer öffentlichen Adresse lädt.
  4. Container anlegen, Verarbeitung abwarten, veröffentlichen.
  5. Notion auf „Veröffentlicht“ setzen, Link eintragen, tmp/ aufräumen.

Weitere Modi:
  dry-run        wie post, aber ohne Veröffentlichen (Container verfallen nach 24 h)
  check          prüft alle Zugänge und zeigt die nächsten fälligen Beiträge
  test           baut für TEST_KEY (z. B. GRU-002-K-v1.3) einen Container, ohne zu posten
  refresh-token  verlängert den Instagram-Token und speichert ihn als Secret
  wait           startet Stunden vor einem Slot, wartet bis zur Slot-Zeit und
                 postet dann wie post (GitHub startet geplante Läufe oft verspätet)
"""
import base64
import datetime as dt
import json
import os
import sys
import time
from zoneinfo import ZoneInfo

import requests

NOTION_VERSION = "2022-06-28"
CONTENT_DB = "4301a1cea34681628346d437021df186"
MEDIA_REPO = "vonwittenburg-jpg/hausnummer-media"
IG_ID = os.environ.get("IG_USER_ID") or "17841451460750216"  # @hausnummer.immo
IG_HOSTS = ["https://graph.facebook.com/v25.0", "https://graph.instagram.com/v25.0"]
_ig_host = None
GH_API = "https://api.github.com"
MAX_LATE = dt.timedelta(hours=3)
POSTED_LOG = "log/posted.json"
BERLIN = ZoneInfo("Europe/Berlin")

MODE = os.environ.get("MODE") or "dry-run"
REPO = os.environ.get("GITHUB_REPOSITORY", "vonwittenburg-jpg/hausnummer-bot")


def env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Fehlendes Secret: {name}")
    return value


def log(msg):
    print(msg, flush=True)


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


# ---------------------------------------------------------------- Notion
def notion(method, path, **kw):
    r = requests.request(
        method, f"https://api.notion.com/v1/{path}",
        headers={"Authorization": f"Bearer {env('NOTION_TOKEN')}",
                 "Notion-Version": NOTION_VERSION,
                 "Content-Type": "application/json"},
        timeout=60, **kw)
    if r.status_code >= 300:
        raise RuntimeError(f"Notion {r.status_code}: {r.text[:500]}")
    return r.json()


def text(prop):
    if not prop:
        return ""
    items = prop.get("rich_text") or prop.get("title") or []
    return "".join(i.get("plain_text", "") for i in items).strip()


def due_entries():
    body = {"filter": {"and": [
        {"property": "Status", "status": {"equals": "Veröffentlichungsbereit"}},
        {"property": "Slot", "date": {"on_or_before": now_utc().isoformat()}},
    ]}, "sorts": [{"property": "Slot", "direction": "ascending"}]}
    return notion("POST", f"databases/{CONTENT_DB}/query", json=body)["results"]


def upcoming_entries(limit=6):
    body = {"filter": {"property": "Slot", "date": {"on_or_after": now_utc().isoformat()}},
            "sorts": [{"property": "Slot", "direction": "ascending"}], "page_size": limit}
    return notion("POST", f"databases/{CONTENT_DB}/query", json=body)["results"]


def entry_info(page):
    p = page["properties"]
    slot = (p.get("Slot") or {}).get("date") or {}
    return {
        "page_id": page["id"],
        "cid": text(p.get("Content-ID")),
        "version": text(p.get("Version")),
        "approved": text(p.get("Freigegebene Version")),
        "format": ((p.get("Format") or {}).get("select") or {}).get("name", ""),
        "status": ((p.get("Status") or {}).get("status") or {}).get("name", ""),
        "caption": text(p.get("Caption")),
        "slot": dt.datetime.fromisoformat(slot["start"].replace("Z", "+00:00")) if slot.get("start") else None,
    }


def mark_published(info, permalink):
    notion("PATCH", f"pages/{info['page_id']}", json={"properties": {
        "Status": {"status": {"name": "Veröffentlicht"}},
        "Instagram-Link": {"url": permalink},
        "Veröffentlicht am": {"date": {"start": now_utc().isoformat()}},
    }})


# ---------------------------------------------------------------- GitHub
def gh(method, path, token=None, **kw):
    token = token or env("GITHUB_TOKEN")
    r = requests.request(method, f"{GH_API}/{path}", timeout=120,
                         headers={"Authorization": f"Bearer {token}",
                                  "Accept": "application/vnd.github+json",
                                  "X-GitHub-Api-Version": "2022-11-28"}, **kw)
    if r.status_code >= 300 and r.status_code != 404:
        raise RuntimeError(f"GitHub {method} {path} {r.status_code}: {r.text[:300]}")
    return r


def media_assets(key):
    """Holt alle Dateien aus queue/<key>/ im privaten Medien-Repo."""
    r = gh("GET", f"repos/{MEDIA_REPO}/contents/queue/{key}", token=env("MEDIA_TOKEN"))
    if r.status_code == 404:
        raise RuntimeError(f"Keine Dateien im Medien-Repo für {key} (Ordner queue/{key} fehlt)")
    files = {}
    for item in r.json():
        if item.get("type") != "file":
            continue
        d = requests.get(f"{GH_API}/repos/{MEDIA_REPO}/contents/{item['path']}", timeout=300, headers={
            "Authorization": f"Bearer {env('MEDIA_TOKEN')}", "Accept": "application/vnd.github.raw+json"})
        d.raise_for_status()
        files[item["name"]] = d.content
    if not files:
        raise RuntimeError(f"queue/{key} enthält keine Dateien")
    return files


def put_file(path, data, message, sha=None):
    body = {"message": message, "content": base64.b64encode(data).decode()}
    if sha:
        body["sha"] = sha
    r = gh("PUT", f"repos/{REPO}/contents/{path}", json=body)
    return r.json()


def get_file(path):
    r = gh("GET", f"repos/{REPO}/contents/{path}")
    if r.status_code == 404:
        return None, None
    j = r.json()
    return base64.b64decode(j["content"]), j["sha"]


def delete_file(path, message):
    _, sha = get_file(path)
    if sha:
        gh("DELETE", f"repos/{REPO}/contents/{path}", json={"message": message, "sha": sha})


def stage_public(key, files):
    """Legt die Dateien kurz öffentlich ab und gibt Adressen mit Commit-Hash zurück."""
    urls, commit = {}, None
    for name in sorted(files):
        res = put_file(f"tmp/{key}/{name}", files[name], f"tmp: {key}/{name}")
        commit = res["commit"]["sha"]
    for name in sorted(files):
        urls[name] = f"https://raw.githubusercontent.com/{REPO}/{commit}/tmp/{key}/{name}"
    for url in urls.values():  # warten, bis die Dateien abrufbar sind
        for _ in range(12):
            if requests.head(url, timeout=30).status_code == 200:
                break
            time.sleep(5)
        else:
            raise RuntimeError(f"Datei nicht öffentlich erreichbar: {url}")
    return urls


def cleanup_public(key, files):
    for name in sorted(files):
        try:
            delete_file(f"tmp/{key}/{name}", f"tmp: {key}/{name} entfernt")
        except Exception as e:  # Aufräumen darf den Lauf nicht scheitern lassen
            log(f"  Hinweis: tmp/{key}/{name} nicht gelöscht ({e})")


def posted_keys():
    data, sha = get_file(POSTED_LOG)
    return (json.loads(data) if data else []), sha


def remember_posted(key, media_id, permalink):
    entries, sha = posted_keys()
    entries.append({"key": key, "media_id": media_id, "permalink": permalink,
                    "at": now_utc().isoformat()})
    put_file(POSTED_LOG, json.dumps(entries, indent=1, ensure_ascii=False).encode(),
             f"gepostet: {key}", sha=sha)


# ---------------------------------------------------------------- Instagram
def ig_host():
    """Findet heraus, ob der Token über Facebook (Systemnutzer) oder Instagram-Login läuft."""
    global _ig_host
    if _ig_host:
        return _ig_host
    errors = []
    for host in IG_HOSTS:
        r = requests.get(f"{host}/{IG_ID}", params={"fields": "username", "access_token": env("IG_TOKEN")}, timeout=60)
        if r.status_code == 200 and "username" in r.json():
            _ig_host = host
            return host
        errors.append(f"{host}: {r.text[:200]}")
    raise RuntimeError("Instagram-Token wird nicht akzeptiert: " + " | ".join(errors))


def ig(method, path, **params):
    params["access_token"] = env("IG_TOKEN")
    r = requests.request(method, f"{ig_host()}/{path}", params=params if method == "GET" else None,
                         data=params if method != "GET" else None, timeout=120)
    j = r.json() if r.content else {}
    if r.status_code >= 300 or "error" in j:
        raise RuntimeError(f"Instagram {path}: {j.get('error', j)}")
    return j


def ig_user_id():
    j = ig("GET", IG_ID, fields="username")
    return {"user_id": IG_ID, "username": j.get("username")}


def wait_ready(container_id, minutes=6):
    for _ in range(minutes * 4):
        s = ig("GET", container_id, fields="status_code,status").get("status_code")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Container {container_id}: {s}")
        time.sleep(15)
    raise RuntimeError(f"Container {container_id} nach {minutes} Minuten nicht fertig")


def build_container(uid, info, urls):
    caption = info["caption"]
    if info["format"] == "Reel":
        video = next((u for n, u in urls.items() if n.endswith(".mp4")), None)
        if not video:
            raise RuntimeError("Reel ohne .mp4-Datei")
        params = dict(media_type="REELS", video_url=video, caption=caption,
                      share_to_feed="false", is_ai_generated="true")
        cover = urls.get("cover.jpg")
        if cover:
            params["cover_url"] = cover
        cid = ig("POST", f"{uid}/media", **params)["id"]
        wait_ready(cid)
        return cid
    if info["format"] == "Karussell":
        images = [u for n, u in sorted(urls.items()) if n.endswith(".jpg")]
        if not 2 <= len(images) <= 10:
            raise RuntimeError(f"Karussell braucht 2 bis 10 Bilder, gefunden: {len(images)}")
        children = []
        for url in images:
            child = ig("POST", f"{uid}/media", image_url=url, is_carousel_item="true")["id"]
            wait_ready(child, minutes=3)
            children.append(child)
        cid = ig("POST", f"{uid}/media", media_type="CAROUSEL", children=",".join(children),
                 caption=caption, is_ai_generated="true")["id"]
        wait_ready(cid)
        return cid
    raise RuntimeError(f"Format {info['format']!r} wird nicht gepostet")


# ---------------------------------------------------------------- Modi
def run_post(dry):
    entries = [entry_info(p) for p in due_entries()]
    if not entries:
        log("Nichts fällig.")
        return 0
    done = {e["key"] for e in posted_keys()[0]}
    uid = ig_user_id()["user_id"]
    errors = 0
    for info in entries:
        key = f"{info['cid']}-v{info['version']}"
        log(f"- {key} ({info['format']}, Slot {info['slot'].astimezone(BERLIN):%d.%m. %H:%M})")
        try:
            if not info["version"] or info["approved"] != info["version"]:
                log(f"  Übersprungen: Freigabe ungültig (freigegeben {info['approved'] or '–'}, aktuell {info['version']})")
                continue
            if info["slot"] and now_utc() - info["slot"] > MAX_LATE:
                raise RuntimeError("Slot liegt mehr als 3 Stunden zurück, bitte von Hand posten oder neuen Slot setzen")
            if key in done:
                log("  Bereits gepostet, setze nur Notion nach.")
                link = next(e["permalink"] for e in posted_keys()[0] if e["key"] == key)
                mark_published(info, link)
                continue
            files = media_assets(key)
            urls = stage_public(key, files)
            try:
                container = build_container(uid, info, urls)
                if dry:
                    log(f"  Probelauf ok, Container {container} bereit (nicht veröffentlicht).")
                    continue
                media_id = ig("POST", f"{uid}/media_publish", creation_id=container)["id"]
                link = ig("GET", media_id, fields="permalink").get("permalink", "")
                remember_posted(key, media_id, link)
                mark_published(info, link)
                log(f"  Veröffentlicht: {link}")
            finally:
                cleanup_public(key, files)
        except Exception as e:
            errors += 1
            log(f"  FEHLER: {e}")
    return 1 if errors else 0


WAIT_MAX = dt.timedelta(minutes=280)   # Job-Limit im Workflow: 300 Minuten


def run_wait():
    """Wartet bis zum nächsten Slot und postet dann. Die Freigabe wird erst zur Slot-Zeit geprüft."""
    slots = [entry_info(p) for p in upcoming_entries(limit=10)]
    slots = [e for e in slots if e["slot"] and e["status"] != "Veröffentlicht"]
    if not slots:
        log("Kein kommender Slot. Prüfe trotzdem fällige Beiträge.")
        return run_post(dry=False)
    target = min(e["slot"] for e in slots)
    wait = target - now_utc()
    if wait > WAIT_MAX:
        log(f"Nächster Slot {target.astimezone(BERLIN):%d.%m. %H:%M} ist zu weit weg. Prüfe nur fällige Beiträge.")
        return run_post(dry=False)
    log(f"Warte bis Slot {target.astimezone(BERLIN):%d.%m. %H:%M} ({int(wait.total_seconds() // 60)} Minuten).")
    while now_utc() < target + dt.timedelta(seconds=15):
        time.sleep(min(300, max(1, (target - now_utc()).total_seconds() + 15)))
    return run_post(dry=False)


def run_test(key):
    """Baut Container für einen Ordner der Warteschlange, ohne zu veröffentlichen (für die Einrichtung)."""
    fmt = "Reel" if key.split("-v")[0].endswith("-R") else "Karussell"
    info = {"format": fmt, "caption": f"Test {key} (wird nicht veröffentlicht)"}
    uid = ig_user_id()["user_id"]
    files = media_assets(key)
    urls = stage_public(key, files)
    try:
        container = build_container(uid, info, urls)
        log(f"Test ok: {fmt}-Container {container} ist bereit und wird NICHT veröffentlicht.")
        return 0
    finally:
        cleanup_public(key, files)


def run_check():
    ok = True
    try:
        me = ig_user_id()
        log(f"Instagram ok: @{me.get('username')} (ID {me.get('user_id')})")
        lim = ig("GET", f"{me['user_id']}/content_publishing_limit", fields="quota_usage,config")
        log(f"  Posting-Kontingent: {lim}")
    except Exception as e:
        ok = False
        log(f"Instagram FEHLER: {e}")
    try:
        log("Notion ok, nächste Slots:")
        for p in upcoming_entries():
            i = entry_info(p)
            gate = "frei" if i["approved"] and i["approved"] == i["version"] else "nicht frei"
            log(f"  {i['slot'].astimezone(BERLIN):%d.%m. %H:%M}  {i['cid']} v{i['version']}  {i['status']}  ({gate})")
    except Exception as e:
        ok = False
        log(f"Notion FEHLER: {e}")
    try:
        r = gh("GET", f"repos/{MEDIA_REPO}/contents/queue", token=env("MEDIA_TOKEN"))
        log(f"Medien-Repo ok, {len(r.json()) if r.status_code == 200 else 0} Beiträge in der Warteschlange")
    except Exception as e:
        ok = False
        log(f"Medien-Repo FEHLER: {e}")
    return 0 if ok else 1


def run_refresh():
    from nacl import encoding, public
    if "graph.facebook.com" in ig_host():
        log("Systemnutzer-Token von Meta, läuft nicht ab. Nichts zu verlängern.")
        return 0
    r = requests.get("https://graph.instagram.com/refresh_access_token", timeout=60,
                     params={"grant_type": "ig_refresh_token", "access_token": env("IG_TOKEN")})
    j = r.json()
    if "access_token" not in j:
        log(f"Token-Verlängerung fehlgeschlagen: {j}")
        return 1
    key = gh("GET", f"repos/{REPO}/actions/secrets/public-key", token=env("MEDIA_TOKEN")).json()
    box = public.SealedBox(public.PublicKey(key["key"].encode(), encoding.Base64Encoder()))
    enc = base64.b64encode(box.encrypt(j["access_token"].encode())).decode()
    gh("PUT", f"repos/{REPO}/actions/secrets/IG_TOKEN", token=env("MEDIA_TOKEN"),
       json={"encrypted_value": enc, "key_id": key["key_id"]})
    log(f"Instagram-Token verlängert, gültig für {int(j.get('expires_in', 0)) // 86400} Tage.")
    return 0


def main():
    log(f"Modus: {MODE}")
    if MODE == "check":
        return run_check()
    if MODE == "refresh-token":
        return run_refresh()
    if MODE == "test":
        return run_test(env("TEST_KEY"))
    if MODE == "wait":
        return run_wait()
    if MODE in ("post", "dry-run"):
        return run_post(dry=MODE == "dry-run")
    raise RuntimeError(f"Unbekannter Modus: {MODE}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:
        log(f"FEHLER: {e}")
        sys.exit(1)
