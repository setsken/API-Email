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
# the owner gave by signing in to the mailbox once.
#
# Each mailbox delivers to a target address in the panel: usually its "twin" on one
# of the site's domains, the address its forwarding rule used to send to, so for
# programs nothing changes. A mailbox connected without a twin is its own target.
# The emails then go the same way as the ones from Resend: code detection, the
# panel, Telegram, the API.

logger = logging.getLogger(__name__)

# where personal Microsoft accounts sign in
AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
GRAPH = "https://graph.microsoft.com/v1.0"
# reading mail; offline_access gives a refresh token, so access lasts without the owner
SCOPES = "offline_access User.Read Mail.Read"
# codes often land in junk
FOLDERS = ("inbox", "junkemail")

POLL_SECONDS = 20
# mailboxes checked at once: a few hundred of them fit in one round this way
WORKERS = 16
# the first check also takes the emails of the last minutes before connecting
FIRST_CHECK_LOOKBACK = 600
# each check looks this far behind the newest email it has seen: Graph can list
# an email a little later than the time it was received
OVERLAP_SECONDS = 120
PAGE_SIZE = 50
MAX_PAGES = 5
TIMEOUT = 20

# a reply to these means the owner has to sign in to the mailbox again
RECONNECT_ERRORS = {"invalid_grant", "interaction_required", "consent_required"}

_file_lock = threading.Lock()
_tokens = {}           # mailbox -> (access token, expiry); only in memory
_tokens_lock = threading.Lock()
_last_check = {}       # mailbox -> unix time of the last check that worked
_local = threading.local()
_started = False

class _Problem(Exception):
    def __init__(self, text: str, reconnect: bool = False):
        super().__init__(text)
        self.text = text
        self.reconnect = reconnect

def enabled() -> bool:
    return bool(config.OUTLOOK_CLIENT_ID and config.OUTLOOK_CLIENT_SECRET)

# One HTTP session per thread: connections to Microsoft are reused between checks
def _http():
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    return _local.session

# ---------- the file of connected mailboxes ----------

# {"accounts": {mailbox: {"refresh_token", "connected", "target", "cursor", "seen", "status", "error"}}}
# target is the panel address the mailbox delivers to. cursor is the unix time of
# the newest email seen; seen holds [hash, time] of the emails of the last minutes,
# so the overlap doesn't bring them twice. status is "ok", "error" (the last check
# failed, it's tried again) or "reconnect" (Microsoft no longer accepts the access:
# the mailbox is skipped until the owner signs in to it again)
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
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp_name, config.OUTLOOK_FILE)

# Changes a mailbox's record. With expect_token it's skipped if the mailbox was
# signed in to again meanwhile, so an old access failing can't mark the new one
def _update(mailbox: str, expect_token: str = None, **fields):
    with _file_lock:
        data = _read()
        account = data["accounts"].get(mailbox)
        if account is None:  # disconnected meanwhile
            return
        if expect_token is not None and account.get("refresh_token") != expect_token:
            return
        account.update(fields)
        _write(data)

def _target(mailbox: str, account: dict) -> str:
    return account.get("target") or mailbox

def disconnect(mailbox: str):
    with _file_lock:
        data = _read()
        if data["accounts"].pop(mailbox, None) is not None:
            _write(data)
    with _tokens_lock:
        _tokens.pop(mailbox, None)
    _last_check.pop(mailbox, None)

# Disconnects the mailboxes delivering to this address. Returns how many there were
def disconnect_target(target: str) -> int:
    mailboxes = [m for m, account in _read()["accounts"].items() if _target(m, account) == target]
    for mailbox in mailboxes:
        disconnect(mailbox)
    return len(mailboxes)

# For the panel: the mailbox of each address that has one,
# {address: {"mailbox", "status", "error", "last_check"}}
def links() -> dict:
    result = {}
    for mailbox, account in _read()["accounts"].items():
        result.setdefault(_target(mailbox, account), {
            "mailbox": mailbox,
            "status": account.get("status", "ok"),
            "error": account.get("error"),
            "last_check": _last_check.get(mailbox),
        })
    return result

# ---------- signing in ----------

# The Microsoft sign-in page; it comes back to redirect_uri with a code. It always
# asks to sign in, for login_hint's mailbox if given: the browser being signed in
# to another Microsoft account (the owner's own, the previous mailbox) mustn't be
# taken for the mailbox being connected
def authorize_url(state: str, redirect_uri: str, login_hint: str = None) -> str:
    params = {
        "client_id": config.OUTLOOK_CLIENT_ID,
        "response_type": "code",
        "response_mode": "query",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "state": state,
        "prompt": "login",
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
        response = _http().post(f"{AUTHORITY}/token", timeout=TIMEOUT, data={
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

def _remember_token(mailbox: str, tokens: dict):
    with _tokens_lock:
        _tokens[mailbox] = (tokens["access_token"], time.time() + int(tokens.get("expires_in", 3600)))

# Finishes the sign-in with the code from the redirect and keeps the access to the
# mailbox. expected is the mailbox that was meant to sign in: another one is refused,
# so a wrong account can't end up delivering to a twin. target is the address it
# delivers to; without one a mailbox keeps its earlier target, or is its own.
# Returns (mailbox, target, None) or (None, None, error text)
def finish_sign_in(code: str, redirect_uri: str, expected: str = None, target: str = None):
    tokens, problem = _token_request(grant_type="authorization_code", code=code, redirect_uri=redirect_uri)
    if problem:
        return None, None, problem.text
    if not tokens.get("refresh_token"):
        return None, None, "Microsoft не выдал постоянный доступ (offline_access)"

    try:
        response = _http().get(f"{GRAPH}/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=TIMEOUT)
        me = response.json() if response.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        me = {}
    mailbox = (me.get("mail") or me.get("userPrincipalName") or "").strip().lower()
    if not admin_store.ADDRESS_RE.match(mailbox):
        return None, None, "Microsoft не сообщил адрес ящика, попробуйте ещё раз"
    if expected and mailbox != expected.strip().lower():
        return None, None, f"Вы вошли в ящик {mailbox}, а подключали {expected}. Войдите в нужный ящик."

    with _file_lock:
        data = _read()
        previous = data["accounts"].get(mailbox) or {}
        target = target or previous.get("target") or mailbox
        data["accounts"][mailbox] = {
            "refresh_token": tokens["refresh_token"],
            "connected": int(time.time()),
            "target": target,
            "cursor": previous.get("cursor", int(time.time()) - FIRST_CHECK_LOOKBACK),
            "seen": previous.get("seen", []),
            "status": "ok",
            "error": None,
        }
        _write(data)

    _remember_token(mailbox, tokens)
    return mailbox, target, None

# ---------- fetching new emails ----------

def _access_token(mailbox: str, account: dict) -> str:
    with _tokens_lock:
        token, expires = _tokens.get(mailbox, (None, 0))
    if token and expires - 60 > time.time():
        return token

    tokens, problem = _token_request(grant_type="refresh_token", refresh_token=account["refresh_token"])
    if problem:
        raise problem
    _remember_token(mailbox, tokens)

    # Microsoft hands out a new refresh token now and then; the old one runs out
    if tokens.get("refresh_token") and tokens["refresh_token"] != account["refresh_token"]:
        account["refresh_token"] = tokens["refresh_token"]
        _update(mailbox, refresh_token=tokens["refresh_token"])
    return tokens["access_token"]

def _iso(timestamp: float) -> str:
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _timestamp(iso: str) -> int:
    return int(datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())

# Emails of one folder received at `since` or later, oldest first
def _list_folder(mailbox: str, token: str, folder: str, since: float) -> list:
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
            response = _http().get(url, headers=headers, params=params, timeout=TIMEOUT)
        except requests.RequestException as e:
            raise _Problem(f"Нет связи с Microsoft ({type(e).__name__}), повторю")

        if response.status_code == 401:
            # the access token was refused: get a new one at the next check
            with _tokens_lock:
                _tokens.pop(mailbox, None)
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

# Passes one email on as if it had come to the site for the target address
def _deliver(target: str, message: dict, key: str, received: int):
    body = message.get("body") or {}
    content = body.get("content") or ""
    is_html = (body.get("contentType") or "html").lower() == "html"
    sender = (message.get("from") or {}).get("emailAddress") or {}

    api.save_email({
        # the same email always gets the same id, so it can't be stored twice
        "Id": hashlib.sha256(f"{target}|{key}".encode()).hexdigest()[:32],
        "From": sender.get("address") or sender.get("name") or "unknown",
        "To": target,
        "Subject": message.get("subject") or "",
        "Timestamp": received,
        "Body": api.build_body(content if is_html else "", "" if is_html else content),
    })

def _short_hash(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:16]

# The seen emails as {hash: time}. Records from the first version kept whole ids
def _seen(account: dict) -> dict:
    seen = {}
    for item in account.get("seen", []):
        if isinstance(item, str):
            seen[_short_hash(item)] = account["cursor"]
        else:
            seen[item[0]] = item[1]
    return seen

# Fetches the new emails of one mailbox. The loop passes the mailbox's record and
# the addresses in the panel, read once for all mailboxes
def check_mailbox(mailbox: str, account: dict = None, panel: set = None):
    if account is None:
        account = _read()["accounts"].get(mailbox)
    if not account or account.get("status") == "reconnect":
        return

    # its address left the panel (removed by the owner, or by a folder's Telegram
    # group): stop watching the mailbox, or its mail would land outside the panel
    target = _target(mailbox, account)
    in_panel = target in panel if panel is not None else admin_store.find_address(target) is not None
    if not in_panel:
        disconnect(mailbox)
        logger.info("Outlook %s: %s is no longer in the panel, disconnected", mailbox, target)
        return

    try:
        token = _access_token(mailbox, account)
        since = account["cursor"] - OVERLAP_SECONDS
        messages = [m for folder in FOLDERS for m in _list_folder(mailbox, token, folder, since)]
    except _Problem as problem:
        if account.get("status") != ("reconnect" if problem.reconnect else "error") or account.get("error") != problem.text:
            _update(mailbox, expect_token=account["refresh_token"],
                    status="reconnect" if problem.reconnect else "error", error=problem.text)
        logger.warning("Outlook %s: %s", mailbox, problem.text)
        return

    seen = _seen(account)
    cursor = account["cursor"]
    new = 0
    for message in sorted(messages, key=lambda m: m["receivedDateTime"]):
        key = message.get("internetMessageId") or message["id"]
        if _short_hash(key) in seen:
            continue
        received = _timestamp(message["receivedDateTime"])
        seen[_short_hash(key)] = received
        new += 1
        _deliver(target, message, key, received)
        cursor = max(cursor, received)

    if new or account.get("status") != "ok":
        # only what the next checks can still list needs remembering
        keep_from = cursor - OVERLAP_SECONDS - 60
        _update(mailbox, cursor=cursor, seen=[[h, t] for h, t in seen.items() if t >= keep_from], status="ok", error=None)
    _last_check[mailbox] = time.time()

def _check_safely(mailbox: str, account: dict, panel: set):
    try:
        check_mailbox(mailbox, account, panel)
    except Exception:
        logger.exception("Outlook %s: check failed", mailbox)

def check_all(pool: ThreadPoolExecutor):
    accounts = _read()["accounts"]
    panel = {entry["address"] for entry in admin_store.read_state()["addresses"]}
    list(pool.map(lambda item: _check_safely(item[0], item[1], panel), accounts.items()))

def _loop():
    with ThreadPoolExecutor(WORKERS, thread_name_prefix="outlook") as pool:
        while True:
            started = time.time()
            try:
                check_all(pool)
            except Exception:
                logger.exception("Outlook: round failed")
            time.sleep(max(1.0, POLL_SECONDS - (time.time() - started)))

# Starts checking the connected mailboxes in the background. The site runs one
# gunicorn worker, so there is one such loop
def start():
    global _started
    if _started or not enabled():
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="outlook-poller").start()
