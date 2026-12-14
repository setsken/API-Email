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
# Microsoft now and then answers 503 or nothing for a mailbox, for a few checks or
# for an hour. Such a mailbox is checked less often, up to MAX_BACKOFF seconds
# apart, or as long as Microsoft's Retry-After asks (up to MAX_RETRY_AFTER), so
# its timeouts don't hold up the rounds of the others. Nothing is lost meanwhile:
# the cursor stays, and the next check that works takes everything since
MAX_BACKOFF = 120
MAX_RETRY_AFTER = 600
# a mailbox shows as failing in the panel once it has failed for this long
# without a check that worked: shorter failures pass by themselves
FAILURE_GRACE = 600

# a reply to these means the owner has to sign in to the mailbox again
RECONNECT_ERRORS = {"invalid_grant", "interaction_required", "consent_required"}

_file_lock = threading.Lock()
_tokens = {}           # mailbox -> (access token, expiry); only in memory
_tokens_lock = threading.Lock()
_last_check = {}       # mailbox -> unix time of the last check that worked
_backoff = {}          # mailbox -> (failed checks in a row, unix time of its next check); only in memory
_local = threading.local()
_started = False

# text: for the panel; detail: for the log, what Microsoft said exactly
class _Problem(Exception):
    def __init__(self, text: str, reconnect: bool = False, retry_after: float = 0, detail: str = ""):
        super().__init__(text)
        self.text = text
        self.reconnect = reconnect
        self.retry_after = retry_after
        self.detail = detail

def enabled() -> bool:
    return bool(config.OUTLOOK_CLIENT_ID and config.OUTLOOK_CLIENT_SECRET)

# One HTTP session per thread: connections to Microsoft are reused between checks
def _http():
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    return _local.session

# ---------- the file of connected mailboxes ----------

# {"accounts": {mailbox: {"refresh_token", "connected", "target", "cursor", "seen", "status", "error", "failing_since"}}}
# target is the panel address the mailbox delivers to. cursor is the unix time of
# the newest email seen; seen holds [hash, time] of the emails of the last minutes,
# so the overlap doesn't bring them twice. status is "ok", "error" (the last check
# failed, it's tried again; failing_since is when the failures began) or "reconnect"
# (Microsoft no longer accepts the access: the mailbox is skipped until the owner
# signs in to it again)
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
    _backoff.pop(mailbox, None)

# Disconnects the mailboxes delivering to this address. Returns how many there were
def disconnect_target(target: str) -> int:
    mailboxes = [m for m, account in _read()["accounts"].items() if _target(m, account) == target]
    for mailbox in mailboxes:
        disconnect(mailbox)
    return len(mailboxes)

# For the panel: the mailbox of each address that has one,
# {address: {"mailbox", "status", "error", "failing_since", "last_check"}}.
# A mailbox failing for less than FAILURE_GRACE shows as working, with the error
def links() -> dict:
    result = {}
    now = time.time()
    for mailbox, account in _read()["accounts"].items():
        status = account.get("status", "ok")
        if status == "error" and now - (account.get("failing_since") or 0) < FAILURE_GRACE:
            status = "ok"
        result.setdefault(_target(mailbox, account), {
            "mailbox": mailbox,
            "status": status,
            "error": account.get("error"),
            "failing_since": account.get("failing_since") if account.get("status") == "error" else None,
            "last_check": _last_check.get(mailbox),
        })
    return result

# ---------- one list from several browsers ----------

# The owner may connect one list from several browsers at once, each with the same
# list pasted. Each browser asks here for its next mailbox and gets one that no
# other browser is signing in to, and that isn't connected yet. Only addresses come
# here, the passwords stay in the browsers. A browser holds its mailboxes for
# CLAIM_SECONDS after it last asked: long enough to sign in, and a browser that
# was closed gives its mailboxes up to the others after that
CLAIM_SECONDS = 15 * 60
_claims = {}           # mailbox -> (browser id, unix time it's held until); only in memory
_claims_lock = threading.Lock()

# worker: the browser's id. keep: the mailboxes it holds on to (the one it's signing
# in to, the ones it skipped); want: the rest of its list in order, empty when it
# doesn't need a new one. Asking with both empty gives all of them up.
# Returns {"mailbox": its next one or None, "kept": the mailboxes of keep it still
# holds, "connected": those of keep and want already connected, "taken": how many
# of want other browsers hold}
def claim(worker: str, keep: list, want: list) -> dict:
    accounts = _read()["accounts"]
    def connected(mailbox):
        account = accounts.get(mailbox)
        return account is not None and account.get("status") != "reconnect"

    now = time.time()
    with _claims_lock:
        # expired, and this browser's own: what it holds is set again below
        for mailbox, (holder, until) in list(_claims.items()):
            if until <= now or holder == worker:
                del _claims[mailbox]

        kept = []
        for mailbox in keep:
            if not connected(mailbox) and mailbox not in _claims:
                _claims[mailbox] = (worker, now + CLAIM_SECONDS)
                kept.append(mailbox)

        chosen, taken = None, 0
        for mailbox in want:
            if connected(mailbox) or mailbox in kept:
                continue
            if mailbox in _claims:
                taken += 1
            elif chosen is None:
                chosen = mailbox
                _claims[mailbox] = (worker, now + CLAIM_SECONDS)

    return {"mailbox": chosen, "kept": kept, "taken": taken,
            "connected": [mailbox for mailbox in dict.fromkeys(keep + want) if connected(mailbox)]}

def _release(mailbox: str):
    with _claims_lock:
        _claims.pop(mailbox, None)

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
    _backoff.pop(mailbox, None)
    _release(mailbox)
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

# What Graph said about a failed request, for the log: its error code and text,
# and the request id Microsoft support asks for
def _graph_error(response, folder: str) -> str:
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        error = {}
    request_id = response.headers.get("request-id") or (error.get("innerError") or {}).get("request-id") or "?"
    return f"folder {folder}, {error.get('code') or 'no code'}: {_short(error.get('message')) or '-'}, request-id {request_id}"

# How long Microsoft asks to wait before asking again, in seconds (0: not said)
def _retry_after(response) -> float:
    try:
        return min(max(float(response.headers.get("Retry-After") or 0), 0), MAX_RETRY_AFTER)
    except ValueError:
        return 0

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
            raise _Problem(f"Нет связи с Microsoft ({type(e).__name__}), повторю", detail=f"folder {folder}")

        if response.status_code == 401:
            # the access token was refused: get a new one at the next check
            with _tokens_lock:
                _tokens.pop(mailbox, None)
            raise _Problem("Microsoft не принял доступ, повторю", detail=_graph_error(response, folder))
        if response.status_code == 403:
            raise _Problem("Microsoft не даёт читать почту ящика, подключите его заново", reconnect=True,
                           detail=_graph_error(response, folder))
        if response.status_code != 200:
            busy = "временно не отвечает" if response.status_code in (429, 503, 504) else "ответил"
            raise _Problem(f"Microsoft {busy} ({response.status_code}), повторю",
                           retry_after=_retry_after(response), detail=_graph_error(response, folder))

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
        _failed(mailbox, account, problem)
        return
    _backoff.pop(mailbox, None)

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
        _update(mailbox, cursor=cursor, seen=[[h, t] for h, t in seen.items() if t >= keep_from],
                status="ok", error=None, failing_since=None)
    _last_check[mailbox] = time.time()

# Marks a failed check. A failure that passes by itself also puts the mailbox's
# next check off: the first time it's simply the next round, then 20 s, 40 s...
# up to MAX_BACKOFF, or what Microsoft's Retry-After asks
def _failed(mailbox: str, account: dict, problem: _Problem):
    status = "reconnect" if problem.reconnect else "error"
    if account.get("status") != status or account.get("error") != problem.text:
        # failing since the first of the failures in a row
        since = account.get("failing_since") if account.get("status") == "error" else None
        _update(mailbox, expect_token=account["refresh_token"], status=status, error=problem.text,
                failing_since=since or int(time.time()))

    if not problem.reconnect:
        failures = _backoff.get(mailbox, (0, 0))[0] + 1
        delay = 0 if failures == 1 else min(POLL_SECONDS * 2 ** (failures - 2), MAX_BACKOFF)
        _backoff[mailbox] = (failures, time.time() + max(delay, problem.retry_after))
    logger.warning("Outlook %s: %s%s", mailbox, problem.text, f" ({problem.detail})" if problem.detail else "")

def _check_safely(mailbox: str, account: dict, panel: set):
    # a failing mailbox waits for its turn; the panel's own checks don't
    if _backoff.get(mailbox, (0, 0))[1] > time.time():
        return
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
