# Checks adding many addresses at once, as from a dropped text file.
# Run: python tests/test_addresses.py   (or pytest)
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="maildrop-addresses-test-"))
os.environ.setdefault("ADMIN_PASSWORD", "owner-pass-123")
os.environ.setdefault("DOMAINS", "example.test,other.test")
sys.path.insert(0, ROOT)

from src.backend.flask_app import app
from src.backend import admin_store
from src.backend.routes import admin as admin_routes

def run() -> int:
    fails = []
    def check(name, condition, extra=""):
        print(("ok   " if condition else "FAIL ") + name + ("" if condition else f"  [{extra}]"))
        if not condition:
            fails.append(name)

    fansly, _ = admin_store.add_folder("Bulk Fansly")
    other, _ = admin_store.add_folder("Bulk Other")
    admin_store.add_user("Bulk Helper", "bulk-user-pass", [fansly["id"]])
    admin_store.add_address("moved1@example.test", "keep me", other["id"])
    admin_store.add_address("present1@example.test", "", fansly["id"])

    owner = app.test_client()
    owner.post("/admin/login", data={"password": os.environ["ADMIN_PASSWORD"]})
    user = app.test_client()
    user.post("/admin/login", data={"password": "bulk-user-pass"})

    def bulk(client, addresses, folder):
        response = client.post("/admin/api/addresses/bulk", json={"addresses": addresses, "folder": folder})
        return response.status_code, response.get_json()

    status, result = bulk(owner, [
        "New1@Example.test", "new2@other.test", "new1@example.test",   # one new address twice, in two cases
        "present1@example.test", "moved1@example.test",
        "someone@outlook.com", "broken@", "",
    ], fansly["id"])
    check("added, present, moved and skipped are counted",
          status == 200 and result == {"added": 2, "moved": 1, "present": 1, "skipped": {"domain": 1, "invalid": 2}}, result)
    folder_of = lambda address: (admin_store.find_address(address) or {}).get("folder")
    check("new addresses are in the folder, lowercase", folder_of("new1@example.test") == fansly["id"] and folder_of("new2@other.test") == fansly["id"])
    check("an address from another folder moved here, keeping its note",
          folder_of("moved1@example.test") == fansly["id"] and admin_store.find_address("moved1@example.test")["note"] == "keep me")
    check("nothing from another domain was added", not admin_store.find_address("someone@outlook.com"))

    status, result = bulk(owner, ["new1@example.test", "new2@other.test"], fansly["id"])
    check("the same file again adds nothing", status == 200 and result["added"] == 0 and result["present"] == 2, result)

    status, result = bulk(owner, ["new1@example.test", "loose1@example.test"], None)
    check("without a folder: new ones have none, listed ones stay where they are",
          result["added"] == 1 and result["present"] == 1 and folder_of("loose1@example.test") is None
          and folder_of("new1@example.test") == fansly["id"], result)

    admin_store.add_address("theirs@example.test", "", other["id"])
    status, result = bulk(user, ["theirs@example.test", "mine1@example.test"], fansly["id"])
    check("a user adds into their folder, but can't take addresses from other folders",
          status == 200 and result["added"] == 1 and result["skipped"] == {"elsewhere": 1} and folder_of("theirs@example.test") == other["id"], result)
    status, result = bulk(user, ["mine2@example.test"], other["id"])
    check("a user can't add into someone else's folder", status == 400 and not admin_store.find_address("mine2@example.test"), result)
    status, result = bulk(user, ["mine3@example.test"], None)
    check("a user with one folder adds into it without choosing", status == 200 and folder_of("mine3@example.test") == fansly["id"], result)

    status, result = bulk(owner, [], fansly["id"])
    check("an empty list is refused", status == 400, result)
    status, result = bulk(owner, ["x@example.test"], "no-such-folder")
    check("an unknown folder is refused", status == 400 and not admin_store.find_address("x@example.test"), result)
    status, result = bulk(owner, [f"many{n}@example.test" for n in range(admin_routes.BULK_MAX + 1)], fansly["id"])
    check("too many at once is refused", status == 400 and not admin_store.find_address("many0@example.test"), result)
    check("nobody logged in can't add", app.test_client().post("/admin/api/addresses/bulk", json={"addresses": ["a@example.test"]}).status_code == 401)

    status, result = bulk(owner, [f"file{n}@example.test" for n in range(209)], fansly["id"])
    check("209 addresses from a file in one go", status == 200 and result["added"] == 209, result)

    print(f"\n{len(fails)} failed" if fails else "\nALL PASS")
    return len(fails)

def test_addresses():
    assert run() == 0

if __name__ == "__main__":
    sys.exit(1 if run() else 0)
