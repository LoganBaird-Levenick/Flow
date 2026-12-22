"""Saved logins and what can be imported."""

import json

import pytest

from flow.server import importer
from flow.server.choices import clean_sites
from flow.server.importer import ImportProblem
from flow.server.vault import Vault, VaultError, host_of, one_time_code


def test_passwords_are_kept_but_never_shown(tmp_path):
    vault = Vault(tmp_path)
    saved = vault.put(
        {"site": "https://www.Shop.example/login", "username": "me", "password": "p4ss"}
    )
    assert saved.site == "shop.example"
    assert "p4ss" not in json.dumps(vault.public()) and "secret" not in vault.public()[0]
    for file in tmp_path.iterdir():
        assert "p4ss" not in file.read_text() and file.stat().st_mode & 0o077 == 0
    again = Vault(tmp_path)
    [entry] = again.find("shop.example")
    assert again.reveal(entry)["password"] == "p4ss"
    assert Vault(tmp_path).public()[0]["used"] > 0


def test_a_changed_login_keeps_the_password_it_is_not_given(tmp_path):
    vault = Vault(tmp_path)
    key = "GEZDGNBVGY3TQOJQ"
    first = vault.put({"site": "a.test", "username": "me", "password": "one", "code": key})
    vault.put({"id": first.id, "site": "a.test", "username": "you"})
    secret = vault.reveal(vault.entries[first.id])
    assert (secret["username"], secret["password"]) == ("you", "one") and len(secret["code"]) == 6
    vault.put({"id": first.id, "site": "a.test", "username": "you", "code": ""})
    assert vault.reveal(vault.entries[first.id])["code"] == ""


def test_bad_logins_are_refused(tmp_path):
    vault = Vault(tmp_path)
    for bad in (
        {"site": "", "password": "x"}, {"site": "a.test"}, {"site": "word", "password": "x"},
        {"site": "a.test", "password": "x", "url": "https://evil.test/login"},
        {"site": "a.test", "password": "x", "code": "not base32!"},
    ):  # fmt: skip
        with pytest.raises(VaultError):
            vault.put(bad)
    assert not vault.entries


def test_a_key_of_ones_own(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_SECRET_KEY", "correct horse")
    vault = Vault(tmp_path)
    entry = vault.put({"site": "a.test", "password": "x"})
    assert not vault.cipher.file.exists()
    monkeypatch.setenv("FLOW_SECRET_KEY", "another")
    with pytest.raises(VaultError, match="FLOW_SECRET_KEY has changed"):
        vault.reveal(entry)


def test_which_login_fits(tmp_path):
    vault = Vault(tmp_path)
    for site in ("example.com", "mail.example.com", "other.test"):
        vault.put({"site": site, "username": site, "password": "x"})

    def found(site):
        return [entry.username for entry in vault.find(site)]

    assert found("https://www.example.com/x") == ["example.com"]
    assert found("shop.example.com") == ["example.com"]
    assert found("mail.example.com") == ["mail.example.com"]
    assert found("notexample.com") == [] and found("com") == [] and found("") == []


def test_codes_match_the_standard():
    # From RFC 6238, appendix B
    seed = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    uri = f"otpauth://totp/x?secret={seed}&digits=8"
    assert one_time_code(uri, 59) == "94287082" and one_time_code(uri, 1111111109) == "07081804"
    assert one_time_code("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", 59) == "287082"


def test_hosts():
    assert host_of("https://www.Example.com:8080/a?b") == "example.com"
    assert host_of("bücher.example") == "xn--bcher-kva.example"
    assert host_of("https://[bad") == "" and host_of("  ") == ""
    assert clean_sites("a.test, https://b.test/x\na.test") == ["a.test", "b.test"]


@pytest.mark.parametrize(
    "text",
    [
        'name,url,username,password,note\nShop,https://shop.test/login,me,"p,""w",\n',
        '"url","username","password","httpRealm"\n"https://shop.test","me","p,""w",""\n',
        'Title,URL,Username,Password,Notes,OTPAuth\nShop,https://shop.test/,me,"p,""w",,\n',
        "folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,"
        'login_password,login_totp\n,,login,Shop,,,0,https://shop.test,me,"p,""w",\n',
        '"Title";"Website";"Username";"Password"\n"Shop";"https://shop.test";"me";"p,""w"\n',
    ],
)
def test_password_lists_of_many_programs(text, tmp_path):
    [row] = importer.passwords("\ufeff" + text)
    assert (host_of(row["url"]), row["username"], row["password"]) == ("shop.test", "me", 'p,"w')
    vault = Vault(tmp_path)
    assert vault.add_many([row]) == {"added": 1, "updated": 0, "skipped": 0}
    assert vault.add_many([row]) == {"added": 0, "updated": 1, "skipped": 0}
    assert vault.reveal(vault.find("shop.test")[0])["password"] == 'p,"w'


def test_android_apps_are_left_out():
    text = "url,username,password\nandroid://abc@com.app/,me,x\nhttps://a.test,me,x\n"
    assert [row["url"] for row in importer.passwords(text)] == ["https://a.test"]
    with pytest.raises(ImportProblem):
        importer.passwords("a,b\n1,2\n")


def test_cookies_of_many_programs():
    extension = [
        {"name": "a", "value": "1", "domain": ".x.test", "hostOnly": False, "path": "/",
         "secure": True, "httpOnly": True, "sameSite": "no_restriction", "session": False,
         "expirationDate": 2e9},
        {"name": "b", "value": "2", "domain": "x.test", "hostOnly": True, "session": True,
         "sameSite": "unspecified"},
    ]  # fmt: skip
    one, two = importer.cookies(extension)
    assert one["domain"] == ".x.test" and one["expires"] == 2e9 and one["sameSite"] == "None"
    assert two["domain"] == "x.test" and two["session"] and "sameSite" not in two
    playwright = {"cookies": [{"name": "c", "value": "3", "domain": ".x.test", "expires": -1}]}
    assert importer.cookies(json.dumps(playwright))[0]["session"]
    text = "# Netscape HTTP Cookie File\n#HttpOnly_.x.test\tTRUE\t/\tTRUE\t2000000000\tn\tv=\n"
    [cookie] = importer.cookies(text)
    assert cookie["httpOnly"] and cookie["value"] == "v=" and cookie["domain"] == ".x.test"
    for bad in ("hello", "{}", "[1", 7):
        with pytest.raises(ImportProblem):
            importer.cookies(bad)


def test_bookmarks_of_other_browsers():
    html = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<TITLE>Bookmarks</TITLE><H1>Bookmarks</H1>
<DL><p>
    <DT><H3 ADD_DATE="1" PERSONAL_TOOLBAR_FOLDER="true">Bookmarks bar</H3>
    <DL><p>
        <DT><A HREF="https://a.test/?a=1&amp;b=2" ICON="data:x">A &amp; B</A>
        <DT><H3>Folder</H3>
        <DL><p>
            <DT><A HREF="https://c.test/">C</A>
        </DL><p>
        <DT><A HREF="https://d.test/">D</A>
    </DL><p>
    <DT><A HREF="https://e.test/">E</A>
</DL><p>"""
    found = importer.bookmarks(html)
    assert found == {
        "bar": [
            {"title": "A & B", "url": "https://a.test/?a=1&b=2"},
            {"title": "Folder", "children": [{"title": "C", "url": "https://c.test/"}]},
            {"title": "D", "url": "https://d.test/"},
        ],
        "other": [{"title": "E", "url": "https://e.test/"}],
    }
