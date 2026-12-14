# Checks connecting Outlook mailboxes and fetching their mail, against a fake
# Microsoft (sign-in, tokens and Graph), with the Telegram bot stubbed out.
# Run: python tests/test_outlook.py   (or pytest)
import logging
import os
import sys
import tempfile
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DATA = tempfile.mkdtemp(prefix="maildrop-outlook-test-")
os.environ.update({"DATA_DIR": DATA, "ADMIN_PASSWORD": "owner-pass-123", "DOMAINS": "example.test,other.test"})
for name in ("OUTLOOK_CLIENT_ID", "OUTLOOK_CLIENT_SECRET", "PUBLIC_URL", "RAILWAY_PUBLIC_DOMAIN", "TELEGRAM_BOT_TOKEN"):
    os.environ.pop(name, None)
sys.path.insert(0, ROOT)

import requests
import config
from src.backend.flask_app import app
from src.backend import admin_store, inbox_handler, outlook, telegram_bot
from src.backend.routes import api

ADDRESS = "ivan.test@outlook.com"
NOW = time.time()

def iso(timestamp):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(timestamp))

class Response:
    def __init__(self, status_code, data, headers=None):
        self.status_code = status_code
        self._data = data
        self.headers = headers or {}

    def json(self):
        return self._data

# Microsoft as far as the site sees it
class FakeMicrosoft:
    def __init__(self):
        self.folders = {"inbox": [], "junkemail": []}
        self.calls = []
        self.revoked = False
        self.graph_status = 200
        self.retry_after = None
        self.timeout = False
        self.issued = 0
        self.me = "Ivan.Test@outlook.com"

    def tokens(self):
        self.issued += 1
        return Response(200, {"access_token": f"at-{self.issued}", "refresh_token": f"rt-{self.issued}", "expires_in": 3600})

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, dict(data)))
        assert url == outlook.AUTHORITY + "/token"
        assert data["client_secret"] == "secret-1" and data["client_id"] == "client-1"
        if data["grant_type"] == "authorization_code":
            if data["code"] != "good-code":
                return Response(400, {"error": "invalid_grant", "error_description": "AADSTS70000: The code is bad.\r\nTrace ID: 123"})
            return self.tokens()
        if self.revoked:
            return Response(400, {"error": "invalid_grant", "error_description": "AADSTS700082: The refresh token has expired."})
        return self.tokens()

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        assert headers["Authorization"].startswith("Bearer at-")
        if url == outlook.GRAPH + "/me":
            return Response(200, {"userPrincipalName": self.me, "mail": None})

        folder = url.rsplit("/mailFolders/", 1)[1].split("/")[0]
        if self.timeout:
            raise requests.ReadTimeout("read timed out")
        if self.graph_status != 200:
            headers = {"request-id": "req-42"}
            if self.retry_after is not None:
                headers["Retry-After"] = str(self.retry_after)
            return Response(self.graph_status, {"error": {"code": "ServiceUnavailable", "message": "The service is busy.\r\nmore"}}, headers)
        assert headers["Prefer"] == 'IdType="ImmutableId"'
        since = params["$filter"].split(" ge ")[1]
        found = sorted((m for m in self.folders[folder] if m["receivedDateTime"] >= since), key=lambda m: m["receivedDateTime"])
        return Response(200, {"value": found})

    def graph_calls(self):
        return [c for c in self.calls if c[0] == "GET" and "/mailFolders/" in c[1]]

# What the Outlook part logs meanwhile
class LogCapture(logging.Handler):
    def __enter__(self):
        self.lines = []
        logging.getLogger(outlook.__name__).addHandler(self)
        return self

    def __exit__(self, *exc):
        logging.getLogger(outlook.__name__).removeHandler(self)

    def emit(self, record):
        self.lines.append(record.getMessage())

    @property
    def text(self):
        return "\n".join(self.lines)

def message(mid, subject, html, received, sender="no-reply@site.test", internet_id=None):
    return {"id": mid, "internetMessageId": internet_id or f"<{mid}@site.test>", "subject": subject,
            "from": {"emailAddress": {"name": "Site", "address": sender}},
            "receivedDateTime": iso(received), "body": {"contentType": "html", "content": html}}

def run() -> int:
    fails = []
    def check(name, condition, extra=""):
        print(("ok   " if condition else "FAIL ") + name + ("" if condition else f"  [{extra}]"))
        if not condition:
            fails.append(name)

    microsoft = FakeMicrosoft()
    outlook._http = lambda: microsoft

    sent = []
    telegram_bot._request = lambda method, **params: (sent.append((method, params)) or ({"message_id": 1}, None))
    config.TELEGRAM_BOT_TOKEN = "123:FAKE"
    api.DEBUG_LOG = os.path.join(DATA, "debug_api.log")

    folder, _ = admin_store.add_folder("Accounts")
    admin_store.link_chat(-100, "group")
    admin_store.set_chat_folders(-100, [folder["id"]])
    admin_store.add_user("Helper", "user-pass-123", [folder["id"]])

    owner = app.test_client()
    owner.post("/admin/login", data={"password": "owner-pass-123"})
    user = app.test_client()
    user.post("/admin/login", data={"password": "user-pass-123"})
    stranger = app.test_client()

    def connect(client, **params):
        return client.get("/admin/outlook/connect?" + urllib.parse.urlencode(params))

    def callback(client, **params):
        return client.get("/admin/outlook/callback?" + urllib.parse.urlencode(params))

    def query(response):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(response.headers["Location"]).query)

    def feed_entry(client):
        return next((a for a in client.get("/admin/api/feed").get_json()["addresses"] if a["address"] == ADDRESS), None)

    # ---------- not set up ----------
    check("panel: the owner sees the Outlook button, not set up yet",
          'id="outlook-connect"' in owner.get("/admin").get_data(as_text=True) and '"configured": false' in owner.get("/admin").get_data(as_text=True))
    check("not set up: connecting explains what's missing", "OUTLOOK_CLIENT_ID" in query(connect(owner)).get("outlook_error", [""])[0])

    config.OUTLOOK_CLIENT_ID, config.OUTLOOK_CLIENT_SECRET = "client-1", "secret-1"
    check("panel: a user gets no Outlook settings", '"outlook": null' in user.get("/admin").get_data(as_text=True))

    # ---------- signing in ----------
    check("a user can't connect a mailbox", connect(user).headers["Location"].endswith("/admin"))
    check("nobody logged in can't either", connect(stranger).headers["Location"].endswith("/admin"))

    response = connect(owner, folder=folder["id"])
    target = urllib.parse.urlsplit(response.headers["Location"])
    params = urllib.parse.parse_qs(target.query)
    check("connect sends the owner to the Microsoft sign-in",
          response.status_code == 302 and f"{target.scheme}://{target.netloc}{target.path}" == outlook.AUTHORITY + "/authorize", response.headers.get("Location"))
    check("...as this app, coming back to the callback, asking to read mail for good",
          params["client_id"] == ["client-1"] and params["redirect_uri"] == ["http://localhost/admin/outlook/callback"]
          and {"offline_access", "Mail.Read"} <= set(params["scope"][0].split()) and params["prompt"] == ["login"], params)
    state = params["state"][0]

    check("callback with someone else's state is refused", "устарел" in query(callback(owner, state="forged", code="good-code"))["outlook_error"][0])
    check("...and one with odd characters too", "устарел" in query(callback(owner, state="состояние", code="good-code"))["outlook_error"][0])

    state = query(connect(owner, folder=folder["id"]))["state"][0]
    check("cancelled sign-in", query(callback(owner, state=state, error="access_denied"))["outlook_error"] == ["Вход в Microsoft отменён"])
    check("...and its state can't be used again", "устарел" in query(callback(owner, state=state, code="good-code"))["outlook_error"][0])

    state = query(connect(owner, folder=folder["id"]))["state"][0]
    error = query(callback(owner, state=state, code="bad-code"))["outlook_error"][0]
    check("a rejected code is explained", "Microsoft" in error, error)

    state = query(connect(owner, folder=folder["id"]))["state"][0]
    response = callback(owner, state=state, code="good-code")
    check("signed in: back to the panel, in the folder, with the address",
          query(response)["outlook"] == [ADDRESS] and response.headers["Location"].endswith(f"#folder={folder['id']}"), response.headers["Location"])
    entry = admin_store.find_address(ADDRESS)
    check("the mailbox is in the panel, in the folder, marked as Outlook",
          entry and entry["folder"] == folder["id"] and entry.get("source") == "outlook", entry)
    account = outlook._read()["accounts"].get(ADDRESS, {})
    check("its access is kept on the server", account.get("refresh_token") == "rt-1" and account.get("status") == "ok", account)
    check("feed: the mailbox shows as working Outlook", (feed_entry(owner) or {}).get("outlook", {}).get("status") == "ok", feed_entry(owner))

    # ---------- fetching mail ----------
    microsoft.folders["inbox"] = [
        message("m-old", "Your code is 111111", "<p>Your code is 111111</p>", NOW - 3600),
        message("m-code", "Your verification code", "<p>Your verification code is 482913</p>", NOW - 30),
        message("m-login", "New login to OnlyFans.com", "<p>We noticed a new login. Was this you?</p>", NOW - 20),
    ]
    microsoft.folders["junkemail"] = [
        message("m-link", "Please confirm your e-mail address",
                '<p>Please confirm:</p><a href="https://site.test/confirm/abc">https://site.test/confirm/abc</a>', NOW - 10),
    ]
    sent.clear()
    outlook.check_mailbox(ADDRESS)
    stored = inbox_handler.get_inbox(ADDRESS)
    check("new emails with a code or a link are stored, from the inbox and from junk",
          len(stored) == 2 and {(e["Code"], e["Link"]) for e in stored} == {("482913", None), (None, "https://site.test/confirm/abc")}, stored)
    check("...with the sender, the subject and the time they arrived",
          any(e["From"] == "no-reply@site.test" and e["Subject"] == "Your verification code" and abs(e["Timestamp"] - (NOW - 30)) <= 1 for e in stored))
    check("an email from before connecting is left alone", not any(e["Code"] == "111111" for e in stored))
    texts = [p["text"] for m, p in sent if m == "sendMessage"]
    check("the code and the link go to the folder's Telegram group",
          len(texts) == 2 and any("482913" in t for t in texts) and any("Ссылка" in t for t in texts) and all(ADDRESS in t for t in texts), texts)

    sent.clear()
    outlook.check_mailbox(ADDRESS)
    check("checking again brings nothing twice", len(inbox_handler.get_inbox(ADDRESS)) == 2 and not sent, sent)

    moved = dict(microsoft.folders["inbox"][1], id="m-code-moved")
    microsoft.folders["junkemail"].append(moved)
    outlook.check_mailbox(ADDRESS)
    check("an email moved to another folder isn't taken again", len(inbox_handler.get_inbox(ADDRESS)) == 2 and not sent, sent)

    microsoft.folders["inbox"].append(message("m-late", "Код подтверждения", "<p>Ваш код подтверждения: 7788</p>", NOW - 5))
    outlook.check_mailbox(ADDRESS)
    check("a later email comes too", any(e["Code"] == "7788" for e in inbox_handler.get_inbox(ADDRESS)) and len(sent) == 1, sent)

    # ---------- access ----------
    outlook._tokens[ADDRESS] = ("at-expired", time.time() - 10)
    outlook.check_mailbox(ADDRESS)
    refreshes = [c for c in microsoft.calls if c[0] == "POST" and c[2]["grant_type"] == "refresh_token"]
    check("an expired access token is renewed with the refresh token", refreshes and refreshes[-1][2]["refresh_token"] == "rt-1", refreshes)
    check("...and the new refresh token is kept", outlook._read()["accounts"][ADDRESS]["refresh_token"] == f"rt-{microsoft.issued}")

    # ---------- Microsoft failing for a while ----------
    pool = ThreadPoolExecutor(4)
    def graph_count():
        return len(microsoft.graph_calls())

    microsoft.graph_status = 503
    with LogCapture() as log:
        outlook.check_all(pool)
    mailbox = feed_entry(owner)["outlook"]
    check("Microsoft busy for a moment: the panel still shows the mailbox working, with the error",
          mailbox["status"] == "ok" and "503" in mailbox["error"] and "временно" in mailbox["error"], mailbox)
    check("...the log has what Microsoft said: folder, code, text, request id",
          "folder inbox, ServiceUnavailable: The service is busy., request-id req-42" in log.text, log.text)

    calls = graph_count()
    outlook.check_all(pool)
    check("the first failure is tried again at the next round", graph_count() > calls)
    calls = graph_count()
    outlook.check_all(pool)
    check("failing again: the next round leaves the mailbox alone", graph_count() == calls)
    outlook._backoff[ADDRESS] = (outlook._backoff[ADDRESS][0], time.time() - 1)
    outlook.check_all(pool)
    check("...and comes back to it later", graph_count() > calls)
    check("...waiting longer each time, at most two minutes",
          0 < outlook._backoff[ADDRESS][1] - time.time() <= outlook.MAX_BACKOFF and outlook._backoff[ADDRESS][0] == 3, outlook._backoff[ADDRESS])

    microsoft.retry_after = 300
    outlook._backoff.pop(ADDRESS)
    outlook.check_all(pool)
    check("Microsoft's Retry-After is kept", 290 < outlook._backoff[ADDRESS][1] - time.time() <= 300, outlook._backoff[ADDRESS])
    microsoft.retry_after = None

    first = outlook._read()["accounts"][ADDRESS]["failing_since"]
    microsoft.graph_status, microsoft.timeout = 200, True
    outlook.check_mailbox(ADDRESS)
    account = outlook._read()["accounts"][ADDRESS]
    check("a timeout after a 503: still failing since the first failure", account["failing_since"] == first and "ReadTimeout" in account["error"], account)

    outlook._update(ADDRESS, failing_since=int(time.time()) - outlook.FAILURE_GRACE - 5)
    mailbox = feed_entry(owner)["outlook"]
    check("failing for over ten minutes: the panel shows the failure, since when",
          mailbox["status"] == "error" and mailbox["failing_since"] == int(time.time()) - outlook.FAILURE_GRACE - 5, mailbox)

    microsoft.timeout = False
    microsoft.folders["inbox"].append(message("m-during", "Your code is 343434", "<p>Your code is 343434</p>", time.time() - 30))
    outlook.check_mailbox(ADDRESS)
    mailbox = feed_entry(owner)["outlook"]
    check("...and recovers at the next check that works", mailbox["status"] == "ok" and not mailbox["error"] and not mailbox["failing_since"], mailbox)
    check("...bringing the email that came during the failure", any(e["Code"] == "343434" for e in inbox_handler.get_inbox(ADDRESS)))
    check("...and checked every round again", ADDRESS not in outlook._backoff)

    microsoft.revoked = True
    outlook._tokens[ADDRESS] = ("at-expired", time.time() - 10)
    outlook.check_mailbox(ADDRESS)
    mailbox = feed_entry(owner)["outlook"]
    check("access withdrawn: the mailbox asks to be connected again", mailbox["status"] == "reconnect" and "заново" in mailbox["error"], mailbox)
    calls = len(microsoft.calls)
    outlook.check_mailbox(ADDRESS)
    check("...and isn't checked until then", len(microsoft.calls) == calls)

    microsoft.revoked = False
    response = connect(owner, folder=folder["id"], address=ADDRESS)
    check("connecting again suggests that mailbox", query(response)["login_hint"] == [ADDRESS])
    callback(owner, state=query(response)["state"][0], code="good-code")
    check("signed in again: working, still once in the panel, in its folder",
          feed_entry(owner)["outlook"]["status"] == "ok"
          and [a["address"] for a in admin_store.read_state()["addresses"]].count(ADDRESS) == 1
          and admin_store.find_address(ADDRESS)["folder"] == folder["id"])
    # a check that started with the old access fails after the mailbox was signed in to again
    stale = dict(outlook._read()["accounts"][ADDRESS], refresh_token="rt-old")
    outlook._update(ADDRESS, expect_token=stale["refresh_token"], status="reconnect", error="old access")
    check("a failure of the old access doesn't mark the new one", feed_entry(owner)["outlook"]["status"] == "ok")

    microsoft.folders["inbox"].append(message("m-after", "Your code is 909090", "<p>Your code is 909090</p>", time.time()))
    outlook.check_mailbox(ADDRESS)
    check("...and its mail comes again", any(e["Code"] == "909090" for e in inbox_handler.get_inbox(ADDRESS)))

    # ---------- who sees and removes it ----------
    check("the public page never shows the mailbox's mail", stranger.get(f"/get_inbox?address={ADDRESS}").get_json() == [])
    check("a user with the folder sees the mailbox and its emails",
          feed_entry(user) is not None and any(e["To"] == ADDRESS for e in user.get("/admin/api/feed").get_json()["emails"]))
    response = user.delete(f"/admin/api/addresses/{ADDRESS}")
    check("...but can't disconnect it", response.status_code == 403 and admin_store.find_address(ADDRESS), response.get_json())

    chat = admin_store.find_chat(-100)
    sent.clear()
    telegram_bot._cmd_remove(chat, ADDRESS)
    check("the Telegram group can't remove it either", admin_store.find_address(ADDRESS) and "владелец" in sent[-1][1]["text"], sent)

    response = owner.delete(f"/admin/api/addresses/{ADDRESS}")
    check("the owner disconnects it: gone from the panel and from the server",
          response.status_code == 200 and not admin_store.find_address(ADDRESS) and ADDRESS not in outlook._read()["accounts"])
    check("...and its stored mail stays private", stranger.get(f"/get_inbox?address={ADDRESS}").get_json() == [])

    # a mailbox taken out of the panel some other way stops being checked
    state = query(connect(owner))["state"][0]
    callback(owner, state=state, code="good-code")
    admin_store.remove_address(ADDRESS)
    outlook.check_mailbox(ADDRESS)
    check("a mailbox no longer in the panel is disconnected at its next check", ADDRESS not in outlook._read()["accounts"])

    response = owner.post("/admin/api/addresses", json={"address": "someone@hotmail.com"})
    check("typing an Outlook address in the form points to the Outlook button",
          response.status_code == 400 and "кнопкой «Outlook»" in response.get_json()["error"], response.get_json())

    # ---------- a mailbox delivering to its twin ----------
    TWIN, BOX = "twin7@example.test", "fansly7@hotmail.com"
    admin_store.add_address(TWIN, "Fansly #7", folder["id"])
    pool = ThreadPoolExecutor(4)

    params = query(connect(owner, address=BOX, target=TWIN, folder=folder["id"]))
    check("connecting to a twin asks to sign in to that mailbox", params["login_hint"] == [BOX] and params["prompt"] == ["login"], params)
    check("a twin that isn't in the panel is refused", "нет в списке" in query(connect(owner, address=BOX, target="nobody@example.test"))["outlook_error"][0])
    check("...and one outside the site's domains", "нет в списке" in query(connect(owner, address=BOX, target="someone@outlook.com"))["outlook_error"][0])

    params = query(connect(owner, address=BOX, target=TWIN, folder=folder["id"]))
    microsoft.me = "Wrong.Box@hotmail.com"
    answer = query(callback(owner, state=params["state"][0], code="good-code"))
    check("signing in to another mailbox is refused, naming both",
          "wrong.box@hotmail.com" in answer["outlook_error"][0] and BOX in answer["outlook_error"][0] and answer["outlook_mailbox"] == [BOX], answer)
    check("...and links nothing", "wrong.box@hotmail.com" not in outlook._read()["accounts"] and TWIN not in outlook.links())

    microsoft.me = "Fansly7@hotmail.com"
    params = query(connect(owner, address=BOX, target=TWIN, folder=folder["id"]))
    answer = query(callback(owner, state=params["state"][0], code="good-code"))
    check("the right mailbox is linked to its twin", answer.get("outlook") == [BOX] and answer.get("outlook_target") == [TWIN], answer)
    check("...without a row of its own", not admin_store.find_address(BOX))
    twin_row = next(a for a in owner.get("/admin/api/feed").get_json()["addresses"] if a["address"] == TWIN)
    check("feed: the twin shows its mailbox", twin_row.get("outlook", {}).get("mailbox") == BOX and twin_row["outlook"]["status"] == "ok", twin_row)

    microsoft.folders = {"inbox": [message("t-1", "Your code is 313131", "<p>Your code is 313131</p>", time.time() - 5)], "junkemail": []}
    sent.clear()
    outlook.check_all(pool)
    check("the mailbox's mail lands under the twin",
          [e["Code"] for e in inbox_handler.get_inbox(TWIN)] == ["313131"] and not inbox_handler.get_inbox(BOX))
    check("...and goes to Telegram as the twin, with its note",
          any("313131" in p["text"] and TWIN in p["text"] and "Fansly #7" in p["text"] for m, p in sent if m == "sendMessage"), sent)

    api.fetch_email_content = lambda email_id, retries=3: {"html": "<p>Your code is 313131</p>", "text": ""}
    sent.clear()
    api.process_received_email({"from": BOX, "to": [TWIN], "subject": "FW: Your code is 313131", "email_id": "fw"})
    check("the same code forwarded by an old rule isn't stored or sent twice", len(inbox_handler.get_inbox(TWIN)) == 1 and not sent, sent)
    check("...and the log says why", "the same code or link came minutes ago" in open(api.DEBUG_LOG, encoding="utf-8").read())
    microsoft.folders = {"inbox": [], "junkemail": []}

    check("a user can't remove a twin with a mailbox", user.delete(f"/admin/api/addresses/{TWIN}").status_code == 403)
    sent.clear()
    telegram_bot._cmd_remove(admin_store.find_chat(-100), TWIN)
    check("nor can the Telegram group", admin_store.find_address(TWIN) and "владелец" in sent[-1][1]["text"], sent)
    check("a user can't unlink the mailbox", user.delete(f"/admin/api/outlook/{TWIN}").status_code == 403)
    response = owner.delete(f"/admin/api/outlook/{TWIN}")
    check("the owner unlinks it: the twin stays, the mailbox is disconnected",
          response.status_code == 200 and admin_store.find_address(TWIN) and BOX not in outlook._read()["accounts"])
    check("unlinking again: nothing to unlink", owner.delete(f"/admin/api/outlook/{TWIN}").status_code == 404)

    params = query(connect(owner, address=BOX, target=TWIN))
    callback(owner, state=params["state"][0], code="good-code")
    owner.delete(f"/admin/api/addresses/{TWIN}")
    check("removing the twin disconnects its mailbox", BOX not in outlook._read()["accounts"] and not admin_store.find_address(TWIN))

    # ---------- one list from several browsers ----------
    def sign_in(state, mailbox):
        microsoft.me = mailbox
        return query(callback(owner, state=state, code="good-code"))

    first = query(connect(owner, folder=folder["id"], address="x1.box@outlook.com"))["state"][0]
    second = query(connect(owner, folder=folder["id"], address="x2.box@outlook.com"))["state"][0]
    answers = sign_in(second, "x2.box@outlook.com"), sign_in(first, "x1.box@outlook.com")
    check("two sign-ins under way in one browser (private windows) both work",
          [a.get("outlook") for a in answers] == [["x2.box@outlook.com"], ["x1.box@outlook.com"]], answers)

    accounts = outlook._read()["accounts"]
    accounts["done.box@outlook.com"] = dict(accounts["x1.box@outlook.com"])
    accounts["again.box@outlook.com"] = dict(accounts["x1.box@outlook.com"], status="reconnect")
    outlook._write({"accounts": accounts})
    LIST = ["a.box@outlook.com", "b.box@outlook.com", "done.box@outlook.com", "again.box@outlook.com", "c.box@outlook.com"]
    def ask(client, worker, keep=(), want=()):
        return client.post("/admin/api/outlook/claim", json={"worker": worker, "keep": list(keep), "want": list(want)})

    one = ask(owner, "browser-one", want=LIST).get_json()
    two = ask(owner, "browser-two", want=LIST).get_json()
    check("two browsers with the same list get different mailboxes",
          one["mailbox"] == "a.box@outlook.com" and two["mailbox"] == "b.box@outlook.com", (one, two))
    check("...told which are connected already; one to connect again isn't",
          one["connected"] == ["done.box@outlook.com"] and two["taken"] == 1, (one, two))
    three = ask(owner, "browser-three", want=LIST).get_json()
    check("a third browser gets the next free one", three["mailbox"] == "again.box@outlook.com" and three["taken"] == 2, three)

    state = query(connect(owner, folder=folder["id"], address="a.box@outlook.com"))["state"][0]
    sign_in(state, "a.box@outlook.com")
    one = ask(owner, "browser-one", want=LIST).get_json()
    check("signed in: that browser's next one is the last free one, and it hears what was connected",
          one["mailbox"] == "c.box@outlook.com" and set(one["connected"]) == {"a.box@outlook.com", "done.box@outlook.com"}, one)

    two = ask(owner, "browser-two", keep=["b.box@outlook.com"], want=[m for m in LIST if m != "b.box@outlook.com"]).get_json()
    check("a skipped mailbox stays with its browser", two["kept"] == ["b.box@outlook.com"] and two["mailbox"] is None and two["taken"] == 2, two)
    check("...no other browser gets it", ask(owner, "browser-four", want=["b.box@outlook.com"]).get_json()["mailbox"] is None)
    ask(owner, "browser-two")
    check("a browser that stops gives its mailboxes up", ask(owner, "browser-four", want=["b.box@outlook.com"]).get_json()["mailbox"] == "b.box@outlook.com")

    outlook._claims["c.box@outlook.com"] = ("browser-one", time.time() - 1)
    five = ask(owner, "browser-five", want=["c.box@outlook.com"]).get_json()
    check("a mailbox held too long (browser closed) goes to another browser", five["mailbox"] == "c.box@outlook.com", five)
    one = ask(owner, "browser-one", keep=["c.box@outlook.com"]).get_json()
    check("...and its first browser hears it lost it", one["kept"] == [] and one["mailbox"] is None, one)

    check("a user can't ask for mailboxes", ask(user, "browser-six", want=LIST).status_code == 403)
    check("nobody logged in can't either", ask(stranger, "browser-six", want=LIST).status_code in (401, 403))
    check("a request without the browser's id is refused", ask(owner, "", want=LIST).status_code == 400)
    for mailbox in ("x1.box@outlook.com", "x2.box@outlook.com", "a.box@outlook.com"):
        owner.delete(f"/admin/api/addresses/{mailbox}")
    outlook._claims.clear()
    microsoft.me = "Ivan.Test@outlook.com"

    # a record from the first version kept whole ids of seen emails
    admin_store.add_address(TWIN, "", folder["id"])
    outlook._write({"accounts": {BOX: {"refresh_token": "rt-x", "connected": 1, "target": TWIN, "cursor": int(time.time()),
                                       "seen": ["<old@site.test>"], "status": "ok", "error": None}}})
    microsoft.folders = {"inbox": [message("old", "Your code is 121212", "<p>Your code is 121212</p>", time.time() - 3, internet_id="<old@site.test>")], "junkemail": []}
    outlook.check_all(pool)
    check("seen emails kept by the first version are still known", not any(e["Code"] == "121212" for e in inbox_handler.get_inbox(TWIN)))

    # ---------- a few hundred mailboxes ----------
    many = 209
    accounts = {}
    for n in range(many):
        admin_store.add_address(f"bulk{n}@other.test", "", folder["id"])
        accounts[f"bulk{n}@hotmail.com"] = {"refresh_token": f"rt-bulk-{n}", "connected": 1, "target": f"bulk{n}@other.test",
                                            "cursor": int(time.time()) - 60, "seen": [], "status": "ok", "error": None}
    outlook._write({"accounts": accounts})
    microsoft.folders = {"inbox": [message("bulk", "Your code is 777001", "<p>Your code is 777001</p>", time.time() - 2)], "junkemail": []}
    sent.clear()
    started = time.time()
    outlook.check_all(ThreadPoolExecutor(outlook.WORKERS))
    took = time.time() - started
    delivered = sum(1 for n in range(many) if [e["Code"] for e in inbox_handler.get_inbox(f"bulk{n}@other.test")] == ["777001"])
    check(f"{many} mailboxes in one round: each gets its email (took {took:.1f}s)", delivered == many and took < 15, delivered)
    size = os.path.getsize(config.OUTLOOK_FILE)
    check(f"...and their record stays small ({size // 1024} KB)", size < 150_000, size)
    outlook.check_all(ThreadPoolExecutor(outlook.WORKERS))
    check("...and nothing comes twice", sum(len(inbox_handler.get_inbox(f"bulk{n}@other.test")) for n in range(many)) == many)
    outlook._write({"accounts": {}})

    # ---------- mail from Resend still goes the same way ----------
    admin_store.add_address("box@example.test", folder=folder["id"])
    api.fetch_email_content = lambda email_id, retries=3: {"html": "<p>Your code is 556677</p>", "text": ""}
    sent.clear()
    api.process_received_email({"from": "x@y.test", "to": ["box@example.test"], "subject": "Code", "email_id": "e1"})
    stored = inbox_handler.get_inbox("box@example.test")
    check("Resend: an email with a code is stored and sent to Telegram",
          [e["Code"] for e in stored] == ["556677"] and any("556677" in p["text"] for m, p in sent if m == "sendMessage"), stored)
    api.fetch_email_content = lambda email_id, retries=3: {"html": "<p>Hello</p>", "text": ""}
    api.process_received_email({"from": "x@y.test", "to": ["box@example.test"], "subject": "Hello", "email_id": "e2"})
    check("Resend: an email without a code is still dropped", len(inbox_handler.get_inbox("box@example.test")) == 1)
    check("the public page still shows addresses on the site's domains", stranger.get("/get_inbox?address=free@example.test").status_code == 200)

    print(f"\n{len(fails)} failed" if fails else "\nALL PASS")
    return len(fails)

def test_outlook():
    assert run() == 0

if __name__ == "__main__":
    sys.exit(1 if run() else 0)
