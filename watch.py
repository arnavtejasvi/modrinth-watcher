#!/usr/bin/env python3
"""
Modrinth Download Watcher
Polls the Modrinth API and sends an email to your Gmail when any tracked mod
gains downloads. Uses Resend (resend.com) to deliver — no Gmail login needed.

Usage:
  python3 watch.py          # daemon mode — runs forever, polls on interval
  python3 watch.py --once   # single check and exit (good for cron)
  python3 watch.py --test   # send a test email and exit
"""

import json
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

# ── Paths ─────────────────────────────────────────────────────────────────────

BASE        = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"
STATE_FILE  = BASE / "state.json"
LOG_FILE    = BASE / "watcher.log"

MODRINTH_API = "https://api.modrinth.com/v2"
RESEND_API   = "https://api.resend.com/emails"

# ── Logging ───────────────────────────────────────────────────────────────────

def log(msg: str):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {msg}"
    print(line, flush=True)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")

# ── Config / State ────────────────────────────────────────────────────────────

def load_config() -> dict:
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"config.json not found at {CONFIG_FILE}")
    with open(CONFIG_FILE) as f:
        cfg = json.load(f)
    if cfg.get("resend_api_key", "").startswith("YOUR_"):
        raise ValueError(
            "Add your Resend API key to config.json before running.\n"
            "  1. Sign up free at https://resend.com\n"
            "  2. Go to API Keys → Create API Key\n"
            "  3. Paste it into config.json as resend_api_key"
        )
    return cfg

def load_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    with open(STATE_FILE) as f:
        return json.load(f)

def save_state(state: dict):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

# ── Modrinth API ──────────────────────────────────────────────────────────────

def fetch_project(slug: str) -> dict:
    r = requests.get(
        f"{MODRINTH_API}/project/{slug}",
        headers={"User-Agent": "modrinth-watcher/1.0 (tejasvia@gmail.com)"},
        timeout=10
    )
    r.raise_for_status()
    return r.json()

# ── Email via Resend ──────────────────────────────────────────────────────────

def send_email(api_key: str, to: str, subject: str, html: str):
    r = requests.post(
        RESEND_API,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "from":    "Modrinth Watcher <onboarding@resend.dev>",
            "to":      [to],
            "subject": subject,
            "html":    html,
        },
        timeout=15,
    )
    r.raise_for_status()

def build_notification(name: str, slug: str, prev: int, curr: int, delta: int) -> tuple[str, str]:
    subject = f"📥 +{delta} download{'s' if delta != 1 else ''} on Modrinth — {name}"
    url     = f"https://modrinth.com/mod/{slug}"
    now     = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    html = f"""<!DOCTYPE html>
<html>
<body style="font-family:Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;color:#1a1a1a;">

  <h2 style="color:#1bd96a;margin-bottom:4px;">{name}</h2>
  <p style="color:#555;margin-top:0;">got new downloads on Modrinth</p>

  <table style="border-collapse:collapse;width:100%;margin:20px 0;">
    <tr>
      <td style="padding:10px 0;border-bottom:1px solid #eee;color:#555;">New downloads</td>
      <td style="padding:10px 0;border-bottom:1px solid #eee;font-weight:bold;text-align:right;
                 color:#1bd96a;font-size:1.2em;">+{delta:,}</td>
    </tr>
    <tr>
      <td style="padding:10px 0;border-bottom:1px solid #eee;color:#555;">Total downloads</td>
      <td style="padding:10px 0;border-bottom:1px solid #eee;font-weight:bold;text-align:right;">
        {curr:,}</td>
    </tr>
    <tr>
      <td style="padding:10px 0;color:#555;">Previous count</td>
      <td style="padding:10px 0;text-align:right;color:#999;">{prev:,}</td>
    </tr>
  </table>

  <a href="{url}"
     style="display:inline-block;background:#1bd96a;color:#fff;text-decoration:none;
            padding:10px 20px;border-radius:6px;font-weight:bold;">
    View on Modrinth →
  </a>

  <p style="color:#bbb;font-size:11px;margin-top:32px;">Checked at {now}</p>
</body>
</html>"""

    return subject, html

# ── Core check loop ───────────────────────────────────────────────────────────

def check_all(cfg: dict, state: dict) -> bool:
    api_key  = cfg["resend_api_key"]
    to_email = cfg["to_email"]
    changed  = False

    for mod in cfg["mods"]:
        slug = mod["slug"]
        name = mod["name"]
        try:
            project  = fetch_project(slug)
            current  = project["downloads"]
            previous = state.get(slug)

            if previous is None:
                # First run for this mod — record baseline, no email
                log(f"{name}: seeding at {current:,} downloads (no email on first run)")
                state[slug] = current
                changed = True
                continue

            if current > previous:
                delta = current - previous
                log(f"{name}: {previous:,} → {current:,} (+{delta:,}) — sending email")
                subject, html = build_notification(name, slug, previous, current, delta)
                send_email(api_key, to_email, subject, html)
                state[slug] = current
                changed = True
            else:
                log(f"{name}: {current:,} downloads (no change)")

        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                log(f"{name}: not found on Modrinth — slug '{slug}' may be wrong or still under review")
            else:
                log(f"{name}: Modrinth API error — {e}")
        except Exception as e:
            log(f"{name}: unexpected error — {e}")

    return changed

# ── Entry points ──────────────────────────────────────────────────────────────

def run_test(cfg: dict):
    log("Sending test email via Resend...")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html = f"""<!DOCTYPE html>
<html>
<body style="font-family:Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;">
  <h2 style="color:#1bd96a;">Modrinth Watcher is working ✅</h2>
  <p>Your watcher is configured and can deliver emails to <b>{cfg['to_email']}</b>.</p>
  <p>It's currently tracking:</p>
  <ul>
    {"".join(f"<li>{m['name']} (<code>{m['slug']}</code>)</li>" for m in cfg['mods'])}
  </ul>
  <p style="color:#888;font-size:12px;">Sent at {now}</p>
</body>
</html>"""
    send_email(cfg["resend_api_key"], cfg["to_email"], "✅ Modrinth Watcher is working", html)
    log(f"Test email sent to {cfg['to_email']}")

def run_once(cfg: dict):
    state   = load_state()
    changed = check_all(cfg, state)
    if changed:
        save_state(state)

def run_daemon(cfg: dict):
    interval = cfg.get("poll_interval_seconds", 300)
    log(f"Daemon started — polling every {interval}s. Ctrl+C to stop.")
    while True:
        state   = load_state()
        changed = check_all(cfg, state)
        if changed:
            save_state(state)
        log(f"Next check in {interval}s...")
        time.sleep(interval)

# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    try:
        cfg = load_config()
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}")
        sys.exit(1)

    if "--test" in sys.argv:
        run_test(cfg)
    elif "--once" in sys.argv:
        run_once(cfg)
    else:
        run_daemon(cfg)
