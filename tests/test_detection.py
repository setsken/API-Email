# Checks code and link detection on the shapes of real emails. A miss loses the
# email (see recv_email), so every email that went missing belongs here.
# Run: python tests/test_detection.py   (or pytest)
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from src.backend.code_extractor import extract_code, extract_link

wrap = lambda t: f'<div style="background:#1a1a2e;color:#e0e0e0;padding:16px"><pre>{t}</pre></div>'
a = lambda url, text: f'<a href="{url}" style="color:#fff">{text}</a>'
footer = "<p>" + "You received this email because you signed up for our service. " * 8 + "</p><p>Example Inc, 500 Howard Street, San Francisco, CA 94105</p>"
SG = "https://u123.ct.sendgrid.net/ls/click?upn=abc123"
# real tracked links carry a long token
SG_LONG = "https://u123.ct.sendgrid.net/ls/click?upn=u001.Xy7aB2cD9eF4gH1iJ6kL3mN8oP5"

LOGIN = """Hi edgy_ghost6, We noticed a login to your account @u584384042 from a new device. Was this you?
New login Location Luxembourg OS Windows 10 Browser Chrome 146.0 If this was you You can ignore this message.
Change your password. Review the login sessions. Please consider turning on 2 step verification in your account Security settings."""
LOGIN_HTML = "<div><p>" + LOGIN + "</p>" + a("https://onlyfans.com/my/settings/account/password?auth=abc&token=1", "Change your password") + \
    a("https://onlyfans.com/my/settings/account/login-sessions", "login sessions") + \
    a("https://onlyfans.com/my/settings/security/two-step-verification", "2 step verification") + footer + "</div>"
SUB = "Congratulations! Izzy has just subscribed to your OnlyFans profile. Izzy Subscribed for free"
SUB_HTML = "<div><p>" + SUB + "</p>" + a("https://onlyfans.com/izzy?auth=123&token=abc", "Izzy") + footer + "</div>"

PRICE = """Hi pablo984,<br>Kitty Berg 🏔climber has changed subscription price from $0.00 to $5.00<br>
please confirm you want to keep supporting Kitty Berg 🏔climber at the new price"""
PRICE_END = "<p>Kitty Berg 🏔climber<br>@kitty_berg</p>" + footer
PRICE_HTML = "<div><p>" + PRICE + "</p>" + a(SG, "Confirm") + PRICE_END + "</div>"
PRICE_RU = "Привет! Автор изменил цену подписки с $0.00 на $5.00. Подтвердите, что хотите продолжить поддерживать автора по новой цене."

# Proton's invitation to receive another mailbox's forwarded mail (made-up tokens)
PROTON_ACCEPT = "https://account.proton.me/forwarding/accept?token=Zk81mQ2xR7pL0aN4"
PROTON_DECLINE = "https://account.proton.me/forwarding/decline?token=Zk81mQ2xR7pL0aN4"

# The real OnlyFans confirmation emails, with made-up tokens: the link says nothing
# about confirming, its text is the link itself or "here"
OF_REG = "https://onlyfans.com/action/email/registration/Ab12Cd34Ef56Gh78Ij90KlMn?signature=0f1e2d3c4b5a69788796a5b4c3d2e1f0aa"
OF_CHANGE = "https://onlyfans.com/action/email/change/0a1b2c3d4e5f60718293a4b5c6d7e8f9"
OF_FOOTER = "<p>©2026 OnlyFans</p>" + a("https://onlyfans.com/my/settings/notifications", "Manage your e-mail notification settings") + \
    "<p>9th Floor, 107 Cheapside, London, EC2V 6DN</p>"
OF_REG_HTML = "<p>Welcome to OnlyFans! You are almost ready to start interacting with other users. " \
    "Please confirm your email address by clicking the link below:</p>" + a(OF_REG, OF_REG) + OF_FOOTER
OF_CHANGE_HTML = "<p>Hi pancake_randall__0,</p><p>Please confirm your e-mail " + a(OF_CHANGE, "here") + " or paste this link " + \
    OF_CHANGE + " into your browser's address bar.</p>" + OF_FOOTER
OF_TEXT = "Hi pancake_randall__0,\nPlease confirm your e-mail here or paste this link " + OF_CHANGE + \
    " into your browser's address bar.\n©2026 OnlyFans\nManage your e-mail notification settings https://onlyfans.com/my/settings/notifications"

# (subject, body, expected code, expected link)
CASES = [
    # ---------- codes that must be found ----------
    ("123456 is your Instagram code", "<p>Someone tried to log in.</p>" + footer, "123456", None),
    ("Your Threads code", "<p>Your code is 482913</p>" + footer, "482913", None),
    ("Your verification code", "<p>482913</p>" + footer, "482913", None),
    ("Код подтверждения", "<p>Ваш код подтверждения: 4821</p>", "4821", None),
    ("", wrap("kod test: 324531"), "324531", None),
    ("Sign in", "<td>Code: X7K9QZ</td>" + footer, "X7K9QZ", None),
    ("Account", "Your code:\n  K4M2P9\n", "K4M2P9", None),
    ("Reset", "Enter this code within 24 hours: 77812", "77812", None),
    ("New login from a new device", wrap("Was this you? Your verification code is 918273."), "918273", None),
    # split in parts
    ("Your code", "<p>Your code is 123 456</p>" + footer, "123456", None),
    ("Login", "<td>Your one-time PIN</td><td>903 112</td>", "903112", None),
    ("Security check", "<p>Verification code: 1234-5678</p>" + footer, "12345678", None),
    ("Welcome", "<p>Your code: 12 34 56</p>" + footer, "123456", None),
    # lowercase and "is"
    ("Sign in", "<p>Your code is a1b2c3</p>" + footer, "a1b2c3", None),
    ("Sign in", "<p>Your code is X7K9QZ.</p>" + footer, "X7K9QZ", None),
    ("Access", "<p>Code: ABCDEF</p>" + footer, "ABCDEF", None),
    # other words around it
    ("Almost there", "<p>Enter 482913 to verify your account.</p>" + footer, "482913", None),
    ("Almost there", "<p>Use 482913 to verify your account.</p>" + footer, "482913", None),
    ("Welcome back", "<p>To confirm your login enter 554433 on the site.</p>" + footer, "554433", None),
    ("Вход", "<p>Введите 7788 на сайте</p>" + footer, "7788", None),
    ("Your one-time password", "<p>Your one-time password is 665544</p>" + footer, "665544", None),
    # shown big, no keyword next to it
    ("Your sign-in", "<p>Use this to sign in:</p><div style='font-size:32px'>991177</div>" + footer, "991177", None),
    ("Hello", "<p>Please use <b>445566</b> to continue.</p>" + footer, "445566", None),
    ("Hello", "<h1>K7P2M9</h1>" + footer, "K7P2M9", None),
    ("Welcome", wrap("Use 774120 to sign in"), "774120", None),
    ("Test", "<div>241553</div>", "241553", None),
    ("Login to your account", "<p>Here it is: 3344</p>" + footer.replace("94105", "CA"), "3344", None),
    # a code in an email whose subject asks to confirm: still the code, the footer links don't hide it
    ("Confirm your sign-in", "<p>Please use <b>445566</b> to continue.</p>" + OF_FOOTER, "445566", None),
    # ---------- links that must be found ----------
    ("Verify your email", wrap("Follow the link below.\n" + a("https://fansly.com/emailverify/ODgx", "https://fansly.com/emailverify/ODgx")), None, "https://fansly.com/emailverify/ODgx"),
    ("Confirm your email", a("https://onlyfans.com/confirm-email?x=1&amp;y=2", "confirm") + footer, None, "https://onlyfans.com/confirm-email?x=1&y=2"),
    ("Activate account", a("https://x.com/unsubscribe", "stop") + a("https://x.com/activate/abc", "go"), None, "https://x.com/activate/abc"),
    ("Reset your password", a("https://x.com/account/password/abc", "reset"), None, "https://x.com/account/password/abc"),
    ("Your sign-in link", a("https://x.com/login?token=abc", "sign in"), None, "https://x.com/login?token=abc"),
    ("Verify your new device", wrap("We noticed a new device.") + a("https://x.com/device/confirm/abc", "yes"), None, "https://x.com/device/confirm/abc"),
    # tracked links: only the button says what it is
    ("Please verify your email", a(SG, "<span>Verify email</span>") + footer, None, SG),
    ("Welcome!", a("https://x.com/logo", "<img src='https://x.com/l.png'>") + a(SG, "Подтвердить почту") + footer, None, SG),
    ("Сброс пароля", a(SG, "Сбросить пароль") + footer, None, SG),
    ("Sign in to Example", a(SG, "Sign in") + footer, None, SG),
    # a confirmation email with a zip code in its footer: the link, not "94105"
    ("Verify your email", a("https://x.com/verify/1", "Verify") + footer, None, "https://x.com/verify/1"),
    # the subject asks to confirm, and the link only carries a token
    ("Please confirm your e-mail address", OF_REG_HTML, None, OF_REG),
    ("Email confirmation", OF_CHANGE_HTML, None, OF_CHANGE),
    ("Email confirmation", "<pre>" + OF_TEXT + "</pre>", None, OF_CHANGE),
    ("Подтвердите почту", "<p>Перейдите по ссылке:</p>" + a("https://x.ru/e/k8Jd02nXq7Lm4Pz9", "https://x.ru/e/k8Jd02nXq7Lm4Pz9") + footer, None, "https://x.ru/e/k8Jd02nXq7Lm4Pz9"),
    ("Verify your email", a("https://x.com/", "<img src='https://x.com/logo.png'>") + a(SG_LONG, "Continue") + footer, None, SG_LONG),
    # ---------- must not pass ----------
    ("New login to your OnlyFans account", LOGIN_HTML, None, None),
    ("Security alert", wrap(LOGIN), None, None),
    ("Izzy subscribed to your OnlyFans profile", SUB_HTML, None, None),
    ("Congratulations!", wrap(SUB), None, None),
    ("", wrap(SUB), None, None),
    ("Order #2026 shipped", "Thanks for the order", None, None),
    ("Order 123456 shipped", "<p>Thanks for the order</p>" + footer, None, None),
    ("Receipt", wrap("Total 12,500.00 paid on 15.10.2026 at 12:30"), None, None),
    ("Hi", wrap("Call 123456 or 678901"), None, None),
    ("Newsletter", wrap("Big news! " + "Lorem ipsum dolor sit amet. " * 15 + "Ref 882311"), None, None),
    ("Welcome to 2026!", wrap("Follow " + a("https://example.com/news?t=999999", "this") + " to read."), None, None),
    ("Phone", wrap("Reach us at +1-202-555-0143"), None, None),
    ("Hello", wrap("© 2026 Company. Code of Conduct. Privacy."), None, None),
    ("Footer", wrap("Our verification team. All rights reserved 2025"), None, None),
    ("Zip", wrap("Thanks for joining! Example Street, 90210"), None, None),
    ("Weekly digest", a("https://x.com/login?next=/feed", "open") + footer, None, None),
    ("Weekly digest", a(SG, "Log in to read") + footer, None, None),
    ("Welcome", a("https://x.com/settings/password", "password") + footer, None, None),
    ("Your account", a("https://help.x.com/verify-account", "how to verify"), None, None),
    ("Secure your account", a("https://x.com/settings/two-step-verification", "turn on 2 step verification"), None, None),
    ("Hi", '<img src="https://x.com/verify.png">', None, None),
    ("New message from Izzy", "<p>You have a new message.</p>" + a(SG, "Read") + footer, None, None),
    ("You got a tip", "<p>Izzy tipped you $50000</p>" + footer, None, None),
    ("Payout sent", "<p>Your payout of 12000 was sent</p>" + footer, None, None),
    ("Sale!", "<p>Save <b>50%</b> today</p>" + footer, None, None),
    # a creator changed the subscription price: a Confirm button, but nothing about the account
    ("Kitty Berg has changed subscription price", PRICE_HTML, None, None),
    ("Please confirm the new subscription price", PRICE_HTML, None, None),
    ("Confirm", PRICE_HTML, None, None),
    ("", PRICE_HTML, None, None),
    ("Action needed", "<div><p>" + PRICE + "</p>" + a("https://onlyfans.com/my/subscriptions/confirm-price?id=882311", "Confirm") + PRICE_END + "</div>", None, None),
    ("Confirm new price", wrap(PRICE + "\nhttps://onlyfans.com/confirm/abc"), None, None),
    ("Your subscription price is changing", "<p>The price change takes effect soon.</p>" + a(SG, "Confirm") + footer, None, None),
    ("Confirm", "<p>Kitty changed the price of the subscription.</p>" + a(SG, "Confirm") + footer, None, None),
    ("Подтвердите новую цену", "<p>" + PRICE_RU + "</p>" + a(SG, "Подтвердить") + footer, None, None),
    ("Изменение цены", wrap(PRICE_RU + "\nhttps://x.com/confirm/abc"), None, None),
    ("Sofia 💕 changed subscription price", PRICE_HTML.replace("Kitty Berg 🏔climber", "Sofia 💕"), None, None),
    # an email that asks to confirm, but has only settings, social pages, a logo or a tracking pixel
    ("Confirm your email", OF_FOOTER + a("https://twitter.com/onlyfans/status/1234567890123456789", "Twitter"), None, None),
    ("Confirm your email", a(SG_LONG, "<img src='https://x.com/l.png'>") + "<p>Thanks!</p><img src='https://u1.ct.sendgrid.net/wf/open?upn=a1B2c3D4e5F6g7H8i9'>", None, None),
    # a token link without a subject that asks to confirm
    ("Welcome to OnlyFans", OF_CHANGE_HTML.replace("Please confirm your e-mail", "See your e-mail"), None, None),
    ("New login to OnlyFans.com", "<p>New login. Was this you?</p>" + a(OF_CHANGE, "Review"), None, None),
    # ...while real confirmations next to these words stay
    ("Verify your email", a("https://x.com/verify?t=" + "9f2fa3" * 4, "Verify"), None, "https://x.com/verify?t=" + "9f2fa3" * 4),
    ("Confirm your subscription", a("https://x.com/confirm/abc", "Confirm") + footer, None, "https://x.com/confirm/abc"),
    ("Confirm your email", "<p>Your subscription starts after this step.</p>" + a("https://x.com/verify/1", "Confirm") + footer, None, "https://x.com/verify/1"),
    ("Verify your email", "<p>Plans and prices are on our site.</p>" + a(SG, "Verify email") + footer, None, SG),
    ("Your code", "<p>Your code is 123456. See our new price list.</p>" + footer, "123456", None),
    # a Proton mailbox asks to forward here: the accept button, not the decline one before it
    ("box@proton.me wants to forward emails to you",
     "<p>box@proton.me would like to forward their emails to you.</p>" + a(PROTON_DECLINE, "Decline forwarding") + a(PROTON_ACCEPT, "Accept forwarding") + footer,
     None, PROTON_ACCEPT),
    ("Запрос на пересылку", "<p>box@proton.me хочет пересылать вам письма.</p>" + a(PROTON_ACCEPT, "Принять пересылку") + footer, None, PROTON_ACCEPT),
    # ...while offers and "forward to a friend" stay out
    ("Special offer", "<p>Only today.</p>" + a("https://shop.test/offer/1", "Accept offer") + a("https://shop.test/share", "Forward to a friend") + footer, None, None),
    ("Weekly news", "<p>We accept forwarded mail now.</p>" + footer, None, None),
]


def wrong_cases():
    wrong = []
    for subject, body, want_code, want_link in CASES:
        code, link = extract_code(subject, body), extract_link(subject, body)
        if code != want_code or link != want_link:
            wrong.append(f"{subject!r}: code {code!r} (want {want_code!r}), link {link!r} (want {want_link!r})")
    return wrong


def test_detection():
    assert wrong_cases() == []


if __name__ == "__main__":
    wrong = wrong_cases()
    for line in wrong:
        print("WRONG", line)
    print(f"{len(CASES)} cases, {len(wrong)} wrong")
    sys.exit(1 if wrong else 0)
