import datetime
import hashlib
import json
import logging
import os
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import requests
import config
from . import admin_store
from .routes import api

# Outlook and Hotmail mailboxes connected to the panel. Microsoft keeps turning off
# the forwarding rules of personal mailboxes, so instead of waiting for forwarded
# mail the site fetches new emails itself through Microsoft Graph, with the access
# the owner gave by signing in to the mailbox once. The emails then go the same
# way as the ones from Resend: code detection, the panel, Telegram, the API.

logger = logging.getLogger(__name__)

# where personal Microsoft accounts sign in
AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
GRAPH = "https://graph.microsoft.com/v1.0"
# reading mail; offline_access gives a refresh token, so access lasts without the owner
SCOPES = "offline_access User.Read Mail.Read"
# codes often land in junk
FOLDERS = ("inbox", "junkemail")

POLL_SECONDS = 20
WORKERS = 4
# the first check also takes the emails of the last minutes before connecting
FIRST_CHECK_LOOKBACK = 600
# each check looks this far behind the newest email it has seen: Graph can list
# an email a little later than the time it was received
OVERLAP_SECONDS = 120
# ids of seen emails, so the overlap doesn't bring them twice
SEEN_KEEP = 300
PAGE_SIZE = 50
MAX_PAGES = 5
TIMEOUT = 20

# a reply to these means the owner has to sign in to the mailbox again
RECONNECT_ERRORS = {"invalid_grant", "interaction_required", "consent_required"}

_file_lock = threading.Lock()
_tokens = {}           # address -> (access token, expiry); only in memory
_tokens_lock = threading.Lock()
_last_check = {}       # address -> unix time of the last check that worked
_started = False

class _Problem(Exception):
    def __init__(self, text: str, reconnect: bool = False):
        super().__init__(text)
        self.text = text
        self.reconnect = reconnect

def enabled() -> bool:
    return bool(config.OUTLOOK_CLIENT_ID and config.OUTLOOK_CLIENT_SECRET)

# ---------- the file of connected mailboxes ----------

# {"accounts": {address: {"refresh_token", "connected", "cursor", "seen", "status", "error"}}}
# cursor is the unix time of the newest email seen. status is "ok", "error" (the
# last check failed, it's tried again) or "reconnect" (Microsoft no longer accepts
# the access: the mailbox is skipped until the owner signs in to it again)
def _read() -> dict:
    try:
        with open(config.OUTLOOK_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    data.setdefault("accounts", {})
    return data

def _write(data: dict):
    tmp_name = config.OUTLOOK_FILE + ".tmp"
    with open(tmp_name, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_name, config.OUTLOOK_FILE)

# Changes a mailbox's record. With expect_token it's skipped if the mailbox was
# signed in to again meanwhile, so an old access failing can't mark the new one
def _update(address: str, expect_token: str = None, **fields):
    with _file_lock:
        data = _read()
        account = data["accounts"].get(address)
        if account is None:  # disconnected meanwhile
            return
        if expect_token is not None and account.get("refresh_token") != expect_token:
            return
        account.update(fields)
        _write(data)

def disconnect(address: str):
    with _file_lock:
        data = _read()
        if data["accounts"].pop(address, None) is not None:
            _write(data)
    with _tokens_lock:
        _tokens.pop(address, None)
    _last_check.pop(address, None)

# For the panel: {address: {"status", "error", "last_check"}}
def statuses() -> dict:
    return {
        address: {"status": account.get("status", "ok"), "error": account.get("error"), "last_check": _last_check.get(address)}
        for address, account in _read()["accounts"].items()
    }

# ---------- signing in ----------

# The Microsoft sign-in page; it comes back to redirect_uri with a code
def authorize_url(state: str, redirect_uri: str, login_hint: str = None) -> str:
    params = {
        "client_id": config.OUTLOOK_CLIENT_ID,
        "response_type": "code",
        "response_mode": "query",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "state": state,
        # lets the owner pick another account than the one the browser is signed in to
        "prompt": "select_account",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTHORITY}/authorize?{urllib.parse.urlencode(params)}"

# Microsoft's error text without the trace ids and timestamps it appends
def _short(description: str) -> str:
    return (description or "").split("\r\n")[0].split(" Trace ID:")[0].strip()[:300]

# What to tell the owner when the sign-in page comes back with an error
def describe_sign_in_error(error: str, description: str) -> str:
    if error == "access_denied":
        return "Вход в Microsoft отменён"
    return f"Microsoft: {_short(description) or error}"

def _token_request(**params):
    """POST to Microsoft's token endpoint. Returns (tokens, None) or (None, _Problem)"""
    try:
        response = requests.post(f"{AUTHORITY}/token", timeout=TIMEOUT, data={
            "client_id": config.OUTLOOK_CLIENT_ID,
            "client_secret": config.OUTLOOK_CLIENT_SECRET,
            "scope": SCOPES,
            **params,
        })
        data = response.json()
    except (requests.RequestException, ValueError) as e:
        return None, _Problem(f"Нет связи с Microsoft ({type(e).__name__}), повторю")

    if response.status_code == 200 and data.get("access_token"):
        return data, None

    code = data.get("error", "")
    if code == "invalid_client":
        return None, _Problem("Microsoft не принял OUTLOOK_CLIENT_SECRET: секрет неверный или просрочен")
    if code in RECONNECT_ERRORS:
        return None, _Problem("Microsoft больше не даёт доступ к ящику, подключите его заново", reconnect=True)
    return None, _Problem(f"Microsoft: {_short(data.get('error_description')) or code or response.status_code}")

def _remember_token(address: str, tokens: dict):
    with _tokens_lock:
        _tokens[address] = (tokens["access_token"], time.time() + int(tokens.get("expires_in", 3600)))

# Finishes the sign-in with the code from the redirect: keeps the access to the
# mailbox and returns (address, None), or (None, error text). Signing in to a
# mailbox that is already connected renews its access and keeps its place
def finish_sign_in(code: str, redirect_uri: str):
    tokens, problem = _token_request(grant_type="authorization_code", code=code, redirect_uri=redirect_uri)
    if problem:
        return None, problem.text
    if not tokens.get("refresh_token"):
        return None, "Microsoft не выдал постоянный доступ (offline_access)"

    try:
        response = requests.get(f"{GRAPH}/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=TIMEOUT)
        me = response.json() if response.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        me = {}
    address = (me.get("mail") or me.get("userPrincipalName") or "").strip().lower()
    if not admin_store.ADDRESS_RE.match(address):
        return None, "Microsoft не сообщил адрес ящика, попробуйте ещё раз"

    with _file_lock:
        data = _read()
        previous = data["accounts"].get(address) or {}
        data["accounts"][address] = {
            "refresh_token": tokens["refresh_token"],
            "connected": int(time.time()),
            "cursor": previous.get("cursor", int(time.time()) - FIRST_CHECK_LOOKBACK),
            "seen": previous.get("seen", []),
            "status": "ok",
            "error": None,
        }
        _write(data)

    _remember_token(address, tokens)
    return address, None

# ---------- fetching new emails ----------

def _access_token(address: str, account: dict) -> str:
    with _tokens_lock:
        token, expires = _tokens.get(address, (None, 0))
    if token and expires - 60 > time.time():
        return token

    tokens, problem = _token_request(grant_type="refresh_token", refresh_token=account["refresh_token"])
    if problem:
        raise problem
    _remember_token(address, tokens)

    # Microsoft hands out a new refresh token now and then; the old one runs out
    if tokens.get("refresh_token") and tokens["refresh_token"] != account["refresh_token"]:
        account["refresh_token"] = tokens["refresh_token"]
        _update(address, refresh_token=tokens["refresh_token"])
    return tokens["access_token"]

def _iso(timestamp: float) -> str:
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _timestamp(iso: str) -> int:
    return int(datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())

# Emails of one folder received at `since` or later, oldest first
def _list_folder(address: str, token: str, folder: str, since: float) -> list:
    url = f"{GRAPH}/me/mailFolders/{folder}/messages"
    params = {
        "$filter": f"receivedDateTime ge {_iso(since)}",
        "$orderby": "receivedDateTime asc",
        "$top": PAGE_SIZE,
        "$select": "id,internetMessageId,subject,from,receivedDateTime,body",
    }
    # ImmutableId keeps an email's id when Outlook moves it to another folder
    headers = {"Authorization": f"Bearer {token}", "Prefer": 'IdType="ImmutableId"'}

    messages = []
    for _ in range(MAX_PAGES):
        try:
            response = requests.get(url, headers=headers, params=params, timeout=TIMEOUT)
        except requests.RequestException as e:
            raise _Problem(f"Нет связи с Microsoft ({type(e).__name__}), повторю")

        if response.status_code == 401:
            # the access token was refused: get a new one at the next check
            with _tokens_lock:
                _tokens.pop(address, None)
            raise _Problem("Microsoft не принял доступ, повторю")
        if response.status_code == 403:
            raise _Problem("Microsoft не даёт читать почту ящика, подключите его заново", reconnect=True)
        if response.status_code != 200:
            raise _Problem(f"Microsoft ответил {response.status_code}, повторю")

        data = response.json()
        messages += data.get("value", [])
        url, params = data.get("@odata.nextLink"), None
        if not url:
            break
    return messages

# Passes one email on as if it had come to the site, under the mailbox's address
def _deliver(address: str, message: dict, key: str):
    body = message.get("body") or {}
    content = body.get("content") or ""
    is_html = (body.get("contentType") or "html").lower() == "html"
    sender = (message.get("from") or {}).get("emailAddress") or {}

    api.save_email({
        # the same email always gets the same id, so it can't be stored twice
        "Id": hashlib.sha256(f"{address}|{key}".encode()).hexdigest()[:32],
        "From": sender.get("address") or sender.get("name") or "unknown",
        "To": address,
        "Subject": message.get("subject") or "",
        "Timestamp": _timestamp(message["receivedDateTime"]),
        "Body": api.build_body(content if is_html else "", "" if is_html else content),
    })

# Fetches the new emails of one mailbox
def check_mailbox(address: str):
    account = _read()["accounts"].get(address)
    if not account or account.get("status") == "reconnect":
        return

    # taken out of the panel (by the owner, or a folder's Telegram group): stop watching it
    if not admin_store.find_address(address):
        disconnect(address)
        logger.info("Outlook %s is no longer in the panel, disconnected", address)
        return

    try:
        token = _access_token(address, account)
        since = account["cursor"] - OVERLAP_SECONDS
        messages = [m for folder in FOLDERS for m in _list_folder(address, token, folder, since)]
    except _Problem as problem:
        if account.get("status") != ("reconnect" if problem.reconnect else "error") or account.get("error") != problem.text:
            _update(address, expect_token=account["refresh_token"],
                    status="reconnect" if problem.reconnect else "error", error=problem.text)
        logger.warning("Outlook %s: %s", address, problem.text)
        return

    seen = account.get("seen", [])
    seen_keys = set(seen)
    cursor = account["cursor"]
    new = 0
    for message in sorted(messages, key=lambda m: m["receivedDateTime"]):
        key = message.get("internetMessageId") or message["id"]
        if key in seen_keys:
            continue
        seen_keys.add(key)
        seen.append(key)
        new += 1
        _deliver(address, message, key)
        cursor = max(cursor, _timestamp(message["receivedDateTime"]))

    if new or account.get("status") != "ok":
        _update(address, cursor=cursor, seen=seen[-SEEN_KEEP:], status="ok", error=None)
    _last_check[address] = time.time()

def _check_safely(address: str):
    try:
        check_mailbox(address)
    except Exception:
        logger.exception("Outlook %s: check failed", address)

def _loop():
    with ThreadPoolExecutor(WORKERS, thread_name_prefix="outlook") as pool:
        while True:
            started = time.time()
            list(pool.map(_check_safely, list(_read()["accounts"])))
            time.sleep(max(1.0, POLL_SECONDS - (time.time() - started)))

# Starts checking the connected mailboxes in the background. The site runs one
# gunicorn worker, so there is one such loop
def start():
    global _started
    if _started or not enabled():
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="outlook-poller").start()
