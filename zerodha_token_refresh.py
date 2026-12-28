"""
Zerodha daily token auto-refresh.
Logs into Kite using Playwright, extracts request_token from redirect,
generates access_token, then pushes it to GitHub Secrets automatically.

Runs as a GitHub Action every weekday at 2:45 AM UTC (8:15 AM IST), before the India monitors start.

Required GitHub Secrets:
  KITE_API_KEY       — from kite.trade/account/apps
  KITE_API_SECRET    — from kite.trade/account/apps
  KITE_USER_ID       — your Zerodha login ID (e.g. AB1234)
  KITE_PASSWORD      — your Zerodha password
  KITE_TOTP_SECRET   — the base32 TOTP secret from Zerodha's 2FA setup
                       (Settings → Security → External TOTP → show secret)
  GH_TOKEN           — GitHub Personal Access Token with repo+secrets scope
  GH_REPO            — your repo in owner/repo format (e.g. dilip/trade-verifier)
"""

import local_env  # noqa: F401  (.env when running on the India laptop)
import os
import re
import sys
from pathlib import Path
import json
import base64
import asyncio
import logging
import requests
import pyotp
from kiteconnect import KiteConnect
from playwright.async_api import async_playwright
from nacl import encoding, public  # PyNaCl — for encrypting the secret

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ── Config from env ───────────────────────────────────────────────────────────

API_KEY     = os.environ["KITE_API_KEY"]
API_SECRET  = os.environ["KITE_API_SECRET"]
USER_ID     = os.environ["KITE_USER_ID"]
PASSWORD    = os.environ["KITE_PASSWORD"]
TOTP_SECRET = os.environ["KITE_TOTP_SECRET"]
GH_TOKEN    = os.environ.get("GH_TOKEN", "")   # optional on the laptop: also update the GitHub secret
GH_REPO     = os.environ.get("GH_REPO", "manishrdilip/tsx-trader")
TOKEN_FILE  = local_env.TOKEN_FILE            # read by auto_trader / india_monitor on the laptop

KITE_LOGIN_URL = f"https://kite.trade/connect/login?api_key={API_KEY}&v=3"

# ── Step 1: Browser login → get request_token ─────────────────────────────────

async def get_request_token() -> str:
    log.info("Launching browser to log into Zerodha...")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page    = await browser.new_page()

        # Catch request_token from any request/redirect, even if the app's
        # redirect URL itself doesn't load (e.g. 127.0.0.1).
        found = {}
        def _grab(url: str):
            m = re.search(r"request_token=([^&]+)", url)
            if m:
                found.setdefault("token", m.group(1))
        page.on("request", lambda req: _grab(req.url))
        page.on("framenavigated", lambda fr: _grab(fr.url))

        # Navigate to Kite login
        # "networkidle" can hang on Kite's login page (background polling); wait for the form instead
        await page.goto(KITE_LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_selector('input[type="password"]', timeout=45000)

        # Fill user ID and password
        await page.fill('input[type="text"]', USER_ID)
        await page.fill('input[type="password"]', PASSWORD)
        await page.click('button[type="submit"]')

        # Fill TOTP (2FA). Kite submits on its own once 6 digits are typed,
        # so the submit button may never become clickable: don't wait on it.
        totp_box = page.locator('input[type="number"], input[label="External TOTP"]').first
        await totp_box.wait_for(timeout=20000)
        await totp_box.fill(pyotp.TOTP(TOTP_SECRET).now())
        log.info("TOTP entered.")
        try:
            await page.click('button[type="submit"]', timeout=3000)
        except Exception:
            pass   # already auto-submitted

        log.info("Waiting for redirect with request_token...")
        for _ in range(30):
            _grab(page.url)
            if "token" in found:
                log.info("Got request_token.")
                await browser.close()
                return found["token"]
            await asyncio.sleep(1)

        # Show what the page says (e.g. "Invalid TOTP") instead of a bare timeout
        try:
            msg = (await page.locator(".error, .su-message, .text-red").first.inner_text(timeout=2000)).strip()
        except Exception:
            msg = ""
        url = page.url.split("?")[0]
        await browser.close()
        raise RuntimeError(f"No request_token after login (page: {url}{', message: ' + msg if msg else ''}).")

# ── Step 2: Generate access_token from request_token ─────────────────────────

def generate_access_token(request_token: str) -> str:
    kite = KiteConnect(api_key=API_KEY)
    data = kite.generate_session(request_token, api_secret=API_SECRET)
    access_token = data["access_token"]
    log.info("Generated access_token.")
    return access_token

# ── Step 3: Push access_token to GitHub Secrets ───────────────────────────────

def get_repo_public_key() -> tuple[str, str]:
    """Returns (key_id, public_key_base64) for encrypting the secret."""
    url = f"https://api.github.com/repos/{GH_REPO}/actions/secrets/public-key"
    r = requests.get(url, headers={
        "Authorization": f"Bearer {GH_TOKEN}",
        "Accept": "application/vnd.github+json",
    })
    r.raise_for_status()
    data = r.json()
    return data["key_id"], data["key"]

def encrypt_secret(public_key_b64: str, secret_value: str) -> str:
    """Encrypt secret value using repo's public key (libsodium sealed box)."""
    pk = public.PublicKey(public_key_b64.encode(), encoding.Base64Encoder())
    sealed = public.SealedBox(pk).encrypt(secret_value.encode())
    return base64.b64encode(sealed).decode()

def push_github_secret(secret_name: str, secret_value: str):
    key_id, pub_key = get_repo_public_key()
    encrypted = encrypt_secret(pub_key, secret_value)

    url = f"https://api.github.com/repos/{GH_REPO}/actions/secrets/{secret_name}"
    r = requests.put(url, headers={
        "Authorization": f"Bearer {GH_TOKEN}",
        "Accept": "application/vnd.github+json",
    }, json={
        "encrypted_value": encrypted,
        "key_id": key_id,
    })
    if r.status_code in (201, 204):
        log.info("✅ GitHub secret %s updated successfully.", secret_name)
    else:
        raise RuntimeError(f"Failed to update secret: {r.status_code} {r.text}")

# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    try:
        for attempt in range(1, 4):
            try:
                request_token = await get_request_token()
                break
            except Exception as e:
                if attempt == 3:
                    raise
                log.warning("Login attempt %d failed (%s); retrying in 60s", attempt, e)
                await asyncio.sleep(60)
        access_token  = generate_access_token(request_token)
        TOKEN_FILE.write_text(access_token, encoding="utf-8")
        log.info("Saved token to %s", TOKEN_FILE.name)
        if GH_TOKEN and os.environ.get("GITHUB_ACTIONS"):
            # Only GitHub runs need the token as a repo secret. On the India server/laptop
            # GH_TOKEN is used to publish bot results, and the token is already saved locally.
            push_github_secret("KITE_ACCESS_TOKEN", access_token)
        elif GH_TOKEN and os.environ.get("PUSH_KITE_SECRET", "").lower() == "true":
            try:
                push_github_secret("KITE_ACCESS_TOKEN", access_token)
            except Exception as e:  # not fatal: the local token file is what the server uses
                log.warning("Could not update the GitHub secret (token still saved locally): %s", e)
        log.info("🎉 Token refresh complete.")
        if not os.environ.get("GITHUB_ACTIONS"):
            from notifier import send_telegram
            send_telegram("🔑 Zerodha token refreshed on the India laptop.")
    except Exception as e:
        log.error("Token refresh FAILED: %s", e)
        # Notify via Telegram if configured
        try:
            from notifier import send_telegram
            send_telegram(f"⚠️ Zerodha token refresh FAILED: {e}\nLog into Kite manually and update KITE\\_ACCESS\\_TOKEN secret.")
        except Exception:
            pass
        sys.exit(1)

if __name__ == "__main__":
    asyncio.run(main())
