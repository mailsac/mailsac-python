import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import pytest

import mailsac as package
from mailsac import Mailsac, MailsacError, Message, NoEmail

EMAIL = {
    "_id": "abc-0", "inbox": "a@mailsac.com", "subject": "Your code", "received": "2027-01-31T09:30:00.123Z",
    "from": [{"address": "shop@example.com", "name": "Shop"}], "links": ["https://example.com/c?t=1"],
    "text": "Your code is 482913", "codes": ["482913"],
}


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            calls.append((self.command, unquote(urlparse(self.path).path), parse_qs(urlparse(self.path).query),
                          dict(self.headers), json.loads(sent) if sent else None))
            status, body = answers.pop(0)
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = answer

        def log_message(self, *args):
            pass

    calls, answers = [], []
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    client = Mailsac("secret-key", base_url=f"http://127.0.0.1:{httpd.server_port}/api")
    client.calls, client.answers = calls, answers
    yield client
    httpd.shutdown()
    httpd.server_close()


NOTHING = (404, {"message": "No matching email reached a@mailsac.com within 1 seconds. Call again to keep waiting."})


def test_wait_returns_the_email(server):
    server.answers.append((200, EMAIL))
    email = server.wait_for_email("a@mailsac.com", subject="code", sender="shop@")
    assert (email.id, email.address, email.subject, email.sender) == ("abc-0", "a@mailsac.com", "Your code", "shop@example.com")
    assert (email.code, email.links, email.text) == ("482913", ["https://example.com/c?t=1"], "Your code is 482913")
    assert email.received == datetime(2027, 1, 31, 9, 30, 0, 123000, tzinfo=timezone.utc)
    method, path, query, headers, _ = server.calls[0]
    assert (method, path) == ("GET", "/api/addresses/a@mailsac.com/messages/wait")
    assert query == {"subject": ["code"], "from": ["shop@"], "timeout": ["50"]}
    assert headers["Mailsac-Key"] == "secret-key"


def test_wait_asks_again_until_the_time_is_over(server):
    server.answers.extend([NOTHING, NOTHING, NOTHING, NOTHING])
    with pytest.raises(NoEmail, match="No email reached a@mailsac.com within 1 seconds, subject 'x'"):
        server.wait_for_email("a@mailsac.com", subject="x", timeout=1)
    assert isinstance(NoEmail("x"), TimeoutError)


def test_other_errors_come_through(server):
    server.answers.append((403, {"message": "Owned by another user"}))
    with pytest.raises(MailsacError, match="403: Owned by another user") as caught:
        server.wait_for_email("a@mailsac.com")
    assert caught.value.status == 403 and not isinstance(caught.value, NoEmail)
    server.answers.append((404, {"message": "The API route did not match a handler."}))
    with pytest.raises(MailsacError, match="did not match"):
        server.wait_for_email("a@mailsac.com")
    server.answers.append((502, b"<html>bad gateway</html>"))
    with pytest.raises(MailsacError, match="502: <html>"):
        server.list("a@mailsac.com")


def test_since(server):
    server.answers.extend([(200, EMAIL), (200, EMAIL)])
    server.wait_for_email("a@mailsac.com", since=datetime(2027, 1, 31, 10, 0, tzinfo=timezone(timedelta(hours=1))))
    server.wait_for_email("a@mailsac.com", since="2027-01-31T09:00:00Z")
    assert [c[2]["since"] for c in server.calls] == [["2027-01-31T09:00:00.000000Z"], ["2027-01-31T09:00:00Z"]]
    with pytest.raises(ValueError, match="time zone"):
        server.wait_for_email("a@mailsac.com", since=datetime(2027, 1, 31))


def test_list_content_and_delete(server):
    server.answers.extend([(200, [EMAIL]), (200, "grün".encode()), (200, b"<p>x</p>"), (200, b"\xff\x00raw"), (200, {})])
    (email,) = server.list("a+b@mailsac.com", limit=5)
    assert (server.text(email), server.html(email), server.raw(email)) == ("grün", "<p>x</p>", b"\xff\x00raw")
    server.delete(email)
    assert [(c[0], c[1]) for c in server.calls] == [
        ("GET", "/api/addresses/a+b@mailsac.com/messages"), ("GET", "/api/text/a@mailsac.com/abc-0"),
        ("GET", "/api/dirty/a@mailsac.com/abc-0"), ("GET", "/api/raw/a@mailsac.com/abc-0"),
        ("DELETE", "/api/addresses/a@mailsac.com/messages/abc-0"),
    ]


def test_an_address_cannot_leave_its_path(server):
    server.answers.append((200, []))
    server.list("../../me?x=1#@mailsac.com")
    assert server.calls[0][2] == {} and server.calls[0][1].endswith("/messages")


def test_key(monkeypatch):
    monkeypatch.delenv("MAILSAC_KEY", raising=False)
    monkeypatch.delenv("MAILSAC_API_KEY", raising=False)
    with pytest.raises(ValueError, match="MAILSAC_API_KEY"):
        Mailsac()
    monkeypatch.setenv("MAILSAC_API_KEY", "from-env")
    assert "from-env" not in repr(Mailsac())


def test_new_address_and_empty_message():
    a, b = Mailsac.new_address("Signup"), Mailsac.new_address(domain="team.msdc.co")
    assert a.startswith("signup-") and a.endswith("@mailsac.com") and b.endswith("@team.msdc.co")
    assert Mailsac.new_address() != Mailsac.new_address()
    empty = Message(text="", codes=[])
    assert (empty.subject, empty.sender, empty.text, empty.links, empty.codes, empty.code) == ("", "", "", [], [], None)


def test_version():
    import re, pathlib
    text = (pathlib.Path(__file__).parents[1] / "pyproject.toml").read_text()
    assert re.search(r'^version = "(.+)"', text, re.M).group(1) == package.__version__


def test_wait_goes_on_after_a_short_outage(server, monkeypatch):
    monkeypatch.setattr(package.time, "sleep", lambda s: None)
    server.answers.extend([(502, b"Bad gateway"), (200, EMAIL)])
    assert server.wait_for_email("a@mailsac.com", timeout=5).code == "482913"
    assert len(server.calls) == 2


def test_no_connection_is_our_error(monkeypatch):
    monkeypatch.setattr(package.time, "sleep", lambda s: None)
    client = Mailsac("k", base_url="http://127.0.0.1:9/api")
    with pytest.raises(MailsacError, match="No connection"):
        client.list("a@mailsac.com")
    with pytest.raises(MailsacError, match="No connection"):
        client.wait_for_email("a@mailsac.com", timeout=2)


def test_a_listed_email_says_that_its_text_is_missing(server):
    server.answers.append((200, [{k: v for k, v in EMAIL.items() if k not in ("text", "codes")}]))
    [email] = server.list("a@mailsac.com")
    with pytest.raises(MailsacError, match="mailsac.text"):
        email.text
    with pytest.raises(MailsacError, match="mailsac.text"):
        email.code


def test_authenticator_code(server):
    server.answers.extend([(200, {"code": "012345", "secondsLeft": 21}), (200, {"code": "678901", "secondsLeft": 3}),
                           (400, {"message": "A key has only the letters A to Z and the digits 2 to 7."})])
    saved = "0d1f7a52-3f0e-4c1b-8f57-1a2b5f2f7a11"
    assert (server.authenticator_code("JBSW Y3DP"), server.authenticator_code(saved)) == ("012345", "678901")
    assert [(c[0], c[1], c[4]) for c in server.calls] == [
        ("POST", "/api/authenticators/code", {"key": "JBSW Y3DP"}), ("GET", f"/api/authenticators/{saved}/code", None)]
    assert server.calls[0][3]["Content-Type"] == "application/json"
    with pytest.raises(MailsacError, match="400: A key has only"):
        server.authenticator_code("1")


def test_check_html(server):
    flex = {"level": "fix", "title": "Columns made with display: flex", "detail": "They stand below each other.",
            "fix": "Use a table.", "apps": ["Some app"], "where": [{"line": 17, "code": "display:flex"}]}
    server.answers.extend([(200, {"summary": {"fix": 1, "notes": 1}, "findings": [flex, {"level": "note", "title": "No language set"}]}),
                           (200, {"summary": {"fix": 0}, "findings": []})])
    check = server.check_html("<p>grün</p>", subject="Hi")
    assert check.fixes == ["Columns made with display: flex (line 17, Some app). They stand below each other. Use a table."]
    assert check.notes == ["No language set"] and check["summary"]["fix"] == 1
    assert server.check_html("<p>{{name}}</p>", template=True).fixes == []
    assert [c[4] for c in server.calls] == [{"html": "<p>grün</p>", "subject": "Hi", "template": False},
                                            {"html": "<p>{{name}}</p>", "template": True}]
