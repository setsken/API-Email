from flask import Blueprint, render_template, request, jsonify
from .. import inbox_handler, admin_store, auth, telegram_bot
import config
import json
import re
import random
import string
import time
import sys
import os
import base64
import hashlib
import hmac
import requests as http_requests
import logging
import threading

bp = Blueprint('api', __name__)
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.DEBUG, stream=sys.stderr, force=True)
# urllib3 logs the address of every request at DEBUG, and the Telegram Bot API
# addresses hold the bot token
logging.getLogger("urllib3").setLevel(logging.WARNING)

# Store last webhook payload for debugging
_last_webhook_payload = {}

# Debug log file
DEBUG_LOG = "debug_api.log"

# The log starts over past this size, only recent entries matter for debugging
DEBUG_LOG_MAX_SIZE = 5 * 1024 * 1024

# How old a signed webhook may be before it is treated as a replay
WEBHOOK_TOLERANCE_SECONDS = 300

def _log(msg):
    """Write debug message to file + stderr"""
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    logger.info(line)
    try:
        too_big = os.path.exists(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > DEBUG_LOG_MAX_SIZE
        with open(DEBUG_LOG, "w" if too_big else "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except:
        pass

def verify_webhook_signature(raw_body, headers):
    """Check the Svix signature Resend puts on webhooks.
    Skipped (always True) while RESEND_WEBHOOK_SECRET is not set."""
    if not config.RESEND_WEBHOOK_SECRET:
        return True

    msg_id = headers.get('svix-id', '')
    timestamp = headers.get('svix-timestamp', '')
    signatures = headers.get('svix-signature', '')
    if not (msg_id and timestamp and signatures):
        return False

    try:
        if abs(time.time() - int(timestamp)) > WEBHOOK_TOLERANCE_SECONDS:
            return False
        key = base64.b64decode(config.RESEND_WEBHOOK_SECRET.removeprefix('whsec_'))
    except ValueError:
        return False

    signed_content = f"{msg_id}.{timestamp}.".encode() + raw_body
    expected = base64.b64encode(hmac.new(key, signed_content, hashlib.sha256).digest()).decode()

    # The header holds space-separated "v1,<signature>" entries, one per active secret
    for entry in signatures.split():
        version, _, signature = entry.partition(',')
        if version == 'v1' and hmac.compare_digest(signature, expected):
            return True
    return False

def fetch_email_content(email_id, retries=3):
    """Fetch full email content from Resend Receiving API by email_id"""
    _log(f"fetch_email_content called with id={email_id}")
    for attempt in range(retries):
        try:
            url = f"https://api.resend.com/emails/receiving/{email_id}"
            headers = {
                "Authorization": f"Bearer {config.RESEND_API_KEY}",
                "Content-Type": "application/json",
                "User-Agent": "Maildrop/1.0",
            }
            _log(f"Attempt {attempt+1}: GET {url}")
            resp = http_requests.get(url, headers=headers, timeout=15)
            _log(f"Response status: {resp.status_code}")
            
            if resp.status_code == 200:
                data = resp.json()
                _log(f"Resend API success, keys: {list(data.keys())}")
                _log(f"html length: {len(data.get('html') or '')}, text length: {len(data.get('text') or '')}")
                return data
            else:
                _log(f"Resend API error: {resp.status_code} - {resp.text[:300]}")
                if attempt < retries - 1:
                    time.sleep(2)
        except Exception as e:
            _log(f"Resend API exception (attempt {attempt+1}): {type(e).__name__}: {e}")
            if attempt < retries - 1:
                time.sleep(2)
    _log("fetch_email_content returning None after all retries")
    return None

# Make a random email containing 6 characters with a random domain
@bp.route('/get_random_address')
def get_random_address():
    random_string = ''.join(random.choices(string.ascii_lowercase + string.digits, k=6))
    domain = random.choice(config.DOMAINS)
    return jsonify({"address": f"{random_string}@{domain}"}), 200

# Get the primary email domain
@bp.route('/get_domain')
def get_domain():
    return jsonify({"domain": config.DOMAINS[0]}), 200

# Get all available domains
@bp.route('/get_domains')
def get_domains():
    return jsonify({"domains": config.DOMAINS}), 200

# This route returns the contents of an inbox
@bp.route('/get_inbox')
def get_inbox():
    addr = request.args.get("address", "").lower()
    password = request.headers.get("Authorization", None)

    if re.match(config.PROTECTED_ADDRESSES, addr) and password != config.PASSWORD:
        return jsonify({"error": "Unauthorized"}), 401

    # the temporary mail is only on these domains. Mail of other addresses
    # (connected Outlook mailboxes) is never public, even after leaving the panel
    if addr.rpartition("@")[2] not in config.DOMAINS:
        return jsonify([]), 200

    # addresses in the panel are private: for anyone without access to their
    # folder they look like any empty inbox
    entry = admin_store.find_address(addr)
    if entry:
        account = auth.current_user()
        if not account or not auth.can_see_address(account, entry):
            return jsonify([]), 200

    return jsonify(inbox_handler.get_inbox(addr)), 200

# Builds and saves the stored records for one received email.
# Runs in a background thread so the webhook can return 200 immediately —
# fetching the body from Resend can take tens of seconds and would otherwise
# block the whole server.
def process_received_email(data):
    from_addr = data.get('from', 'unknown@unknown.com')
    to_list = data.get('to', [])
    subject = data.get('subject', 'No Subject')
    email_id = data.get('email_id', '')

    # Work out the accepted recipients first, so we never fetch a body we drop
    recipients = []
    for to_addr in to_list:
        to_addr = to_addr.lower().strip()

        # Accept email for any configured domain
        addr_domain = to_addr.split('@')[-1] if '@' in to_addr else ''
        if addr_domain not in config.DOMAINS:
            _log(f"Skipping {to_addr} - domain {addr_domain} not in {config.DOMAINS}")
            continue

        recipients.append(to_addr)

    if not recipients:
        return

    # Fetch full email content from Resend API
    body = ''

    if email_id:
        _log(f"Fetching email content for: {email_id}")
        full_email = fetch_email_content(email_id)
        _log(f"Full email result: {full_email is not None}")
        if full_email:
            html_body = full_email.get('html') or ''
            text_body = full_email.get('text') or ''
            _log(f"HTML len: {len(html_body)}, Text len: {len(text_body)}")
            body = build_body(html_body, text_body)

    # without a body there is no telling if the email has a code, so it's kept
    # and shows up in the panel; every other email without a code is dropped
    body_loaded = bool(body)
    if not body:
        body = '<p style="color:#999;">Could not load email content</p>'

    current_timestamp = int(time.time())

    for to_addr in recipients:
        save_email({
            "From": from_addr,
            "To": to_addr,
            "Subject": subject,
            "Timestamp": current_timestamp,
            "Body": body,
        }, body_loaded)

# The stored body of an email: HTML on a dark background, or plain text with
# its links made clickable. Empty if the email has neither
def build_body(html_body: str, text_body: str) -> str:
    if html_body:
        return (
            '<div style="background:#1a1a2e;color:#e0e0e0;padding:16px;font-family:sans-serif;">'
            + html_body
            + '</div>'
        )

    if text_body:
        linked_text = re.sub(
            r'(https?://[^\s<>"\']+)',
            r'<a href="\1" target="_blank" style="color:#58a6ff;word-break:break-all;">\1</a>',
            text_body
        )
        return (
            '<pre style="font-family:sans-serif;white-space:pre-wrap;word-wrap:break-word;'
            'background:#1a1a2e;color:#e0e0e0;padding:16px;margin:0;">'
            + linked_text
            + '</pre>'
        )

    return ''

# Keeps one received email if it has a code or a link, and sends it to the
# Telegram groups of its folder. Mail from Resend and from Outlook mailboxes both
# come through here. Returns False if the email was dropped
def save_email(email_json: dict, body_loaded: bool = True) -> bool:
    email_json.setdefault("Sent", time.strftime("%b %d at %H:%M:%S", time.gmtime(email_json["Timestamp"])))
    email_json.setdefault("ContentType", "HTML")
    from_addr, to_addr, subject = email_json.get("From"), email_json["To"], email_json.get("Subject")

    if not inbox_handler.recv_email(email_json, keep_without_code=not body_loaded):
        if email_json.get("Code") or email_json.get("Link"):
            _log(f"Email skipped, the same code or link came minutes ago: {from_addr} -> {to_addr}, subject: {subject}")
        else:
            _log(f"Email dropped, no code or link: {from_addr} -> {to_addr}, subject: {subject}")
        return False

    _log(f"Email saved: {from_addr} -> {to_addr}, body length: {len(email_json['Body'])}")

    # a failed Telegram message must not stop the other recipients
    try:
        telegram_bot.notify_email(email_json)
    except Exception as e:
        _log(f"Telegram notify error: {type(e).__name__}: {e}")
    return True

# Wrapper so a failure in the background thread is logged, not swallowed
def _run_processing(data):
    try:
        process_received_email(data)
    except Exception as e:
        _log(f"Background processing error: {type(e).__name__}: {e}")
        import traceback
        _log(traceback.format_exc())

# Resend Inbound Webhook - receives emails from Resend
@bp.route('/webhook/resend', methods=['POST'])
def resend_webhook():
    try:
        if not verify_webhook_signature(request.get_data(), request.headers):
            _log("Webhook rejected: invalid signature")
            return jsonify({"error": "Invalid signature"}), 401

        payload = request.get_json(silent=True)

        if not payload:
            return jsonify({"error": "Empty payload"}), 400

        # Log the full payload for debugging
        global _last_webhook_payload
        _last_webhook_payload = payload
        _log(f"Webhook received: {json.dumps(payload, indent=2, default=str)[:2000]}")

        event_type = payload.get('type', '')

        # Handle email.received event
        if event_type == 'email.received':
            data = payload.get('data', {})
            threading.Thread(target=_run_processing, args=(data,), daemon=True).start()
            return jsonify({"status": "accepted"}), 200

        return jsonify({"status": "ignored"}), 200

    except Exception as e:
        _log(f"Webhook error: {type(e).__name__}: {e}")
        import traceback
        _log(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

# Debug: view raw webhook log (owner only)
@bp.route('/debug/last_webhook')
@auth.owner_required
def debug_last_webhook():
    return jsonify(_last_webhook_payload)

# Debug: test fetching email content by ID (owner only)
@bp.route('/debug/fetch_email/<email_id>')
@auth.owner_required
def debug_fetch_email(email_id):
    result = fetch_email_content(email_id, retries=1)
    if result:
        return jsonify(result)
    return jsonify({"error": "Could not fetch email"}), 500