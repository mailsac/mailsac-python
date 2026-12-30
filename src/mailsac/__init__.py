"""Receive and check emails in Python tests. https://mailsac.com/docs/api"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from http.client import HTTPException
from typing import Any, Dict, List, Optional, Union
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

__version__ = "1.0.0"
__all__ = ["Mailsac", "Message", "HtmlCheck", "MailsacError", "NoEmail"]

# One call waits at most this long on the server. Longer waits are several calls.
_LONGEST_CALL = 50


class MailsacError(Exception):
    """The API refused a request. `status` is the HTTP status."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class NoEmail(MailsacError, TimeoutError):
    """No matching email arrived in time."""


class Message(Dict[str, Any]):
    """An email. The fields of the API as a dict, the ones a test needs as attributes."""

    @property
    def id(self) -> str:
        return str(self["_id"])

    @property
    def address(self) -> str:
        return str(self["inbox"])

    @property
    def subject(self) -> str:
        return self.get("subject") or ""

    @property
    def sender(self) -> str:
        """Address of the sender."""
        return (self.get("from") or [{}])[0].get("address") or ""

    @property
    def text(self) -> str:
        """The email as plain text."""
        return self._read("text") or ""

    @property
    def links(self) -> List[str]:
        return self.get("links") or []

    @property
    def codes(self) -> List[str]:
        """What looks like a one-time code, the most likely first."""
        return self._read("codes") or []

    @property
    def code(self) -> Optional[str]:
        return self.codes[0] if self.codes else None

    def _read(self, field: str) -> Any:
        if field not in self:
            raise MailsacError(f"A listed email comes without its {field}. Use mailsac.text(email) or wait_for_email.")
        return self[field]

    @property
    def received(self) -> datetime:
        return datetime.strptime(self["received"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


class HtmlCheck(Dict[str, Any]):
    """What to fix in the HTML of an email. The fields of the API as a dict, the ones a test needs as attributes."""

    @property
    def fixes(self) -> List[str]:
        """What to fix, a line each. Empty when the email is fine."""
        return self._lines("fix")

    @property
    def notes(self) -> List[str]:
        """Smaller things worth a look."""
        return self._lines("note")

    def _lines(self, level: str) -> List[str]:
        lines = []
        for f in self.get("findings") or []:
            if f.get("level") == level:
                places = [f"line {w['line']}" for w in f.get("where") or [] if w.get("line")]
                about = ", ".join(places + (f.get("apps") or []))
                title = f.get("title", "") + (f" ({about})" if about else "")
                lines.append(". ".join(filter(None, [title, " ".join(filter(None, [f.get("detail"), f.get("fix")]))])))
        return lines


class Mailsac:
    """Client for one account. The key comes from https://mailsac.com/v2/credentials/keys or MAILSAC_API_KEY."""

    def __init__(self, api_key: Optional[str] = None, *, base_url: str = "https://mailsac.com/api"):
        key = api_key or os.environ.get("MAILSAC_API_KEY") or os.environ.get("MAILSAC_KEY")
        if not key:
            raise ValueError("Pass an API key or set MAILSAC_API_KEY. Make one at https://mailsac.com/v2/credentials/keys")
        self._key = key
        self._base = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"Mailsac(base_url={self._base!r})"

    @staticmethod
    def new_address(prefix: str = "test", domain: str = "mailsac.com") -> str:
        """An address nobody used before. Mail to mailsac.com is public; use your own domain for private mail."""
        return f"{prefix}-{uuid.uuid4().hex[:16]}@{domain}".lower()

    def wait_for_email(
        self,
        address: str,
        *,
        subject: Optional[str] = None,
        sender: Optional[str] = None,
        since: Union[datetime, str, None] = None,
        timeout: float = 60,
    ) -> Message:
        """Return the newest email that fits, as soon as there is one.

        `subject` and `sender` match a part of the text, capital letters make no difference. With
        `since`, older emails don't count. Raises `NoEmail` after `timeout` seconds.
        """
        if isinstance(since, datetime):
            if since.tzinfo is None:
                raise ValueError("since needs a time zone, for example datetime.now(timezone.utc)")
            since = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        search = {k: v for k, v in {"subject": subject, "from": sender, "since": since}.items() if v}
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            seconds = min(_LONGEST_CALL, max(1, round(left)))
            try:
                found = self._call("GET", self._messages(address, "wait"), {**search, "timeout": seconds}, seconds + 15)
                return Message(json.loads(found))
            except MailsacError as err:
                # no answer or a server that is restarting: try again while there is time
                short_outage = err.status in (None, 502, 503, 504)
                if not short_outage and (err.status != 404 or "No matching email" not in str(err)):
                    raise
                if short_outage:
                    if end - time.monotonic() < 2:
                        raise
                    time.sleep(1)
            if end - time.monotonic() < 1:
                wanted = "".join(f", {k} {v!r}" for k, v in search.items())
                raise NoEmail(f"No email reached {address} within {timeout:g} seconds{wanted}", 404)

    def list(self, address: str, *, limit: Optional[int] = None) -> List[Message]:
        """The emails of an address, the newest first, without their text."""
        query = {"limit": limit} if limit else {}
        return [Message(m) for m in json.loads(self._call("GET", self._messages(address), query))]

    def text(self, message: Message) -> str:
        """The email as plain text."""
        return self._content("text", message).decode("utf-8", "replace")

    def html(self, message: Message) -> str:
        """The HTML of the email as it was sent, with its scripts and pictures."""
        return self._content("dirty", message).decode("utf-8", "replace")

    def raw(self, message: Message) -> bytes:
        """The whole email as it was received, headers and attachments included."""
        return self._content("raw", message)

    def delete(self, message: Message) -> None:
        self._call("DELETE", self._messages(message.address, message.id))

    def authenticator_code(self, key: str) -> str:
        """The code an authenticator app shows now.

        `key` is the key your app shows beside the QR code, the otpauth:// link inside the QR code, or the ID of an
        authenticator you saved at mailsac.com.
        """
        if re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", key):
            answer = self._call("GET", f"/authenticators/{key}/code")
        else:
            answer = self._call("POST", "/authenticators/code", body={"key": key})
        return str(json.loads(answer)["code"])

    def check_html(self, html: str, *, subject: Optional[str] = None, template: bool = False) -> HtmlCheck:
        """Find what breaks in email apps, broken links and images, and template fields that weren't filled in.

        Set `template` when the HTML still has its fields, such as {{first_name}}.
        """
        body = {"html": html, "template": template, **({"subject": subject} if subject else {})}
        return HtmlCheck(json.loads(self._call("POST", "/email-checks", timeout=60, body=body)))

    def _messages(self, address: str, rest: str = "") -> str:
        return f"/addresses/{quote(address, safe='@')}/messages" + (f"/{quote(rest, safe='')}" if rest else "")

    def _content(self, kind: str, message: Message) -> bytes:
        return self._call("GET", f"/{kind}/{quote(message.address, safe='@')}/{quote(message.id, safe='')}")

    def _call(
        self,
        method: str,
        path: str,
        query: Optional[Dict[str, Any]] = None,
        timeout: float = 30,
        body: Optional[Dict[str, Any]] = None,
    ) -> bytes:
        url = self._base + path + (f"?{urlencode(query)}" if query else "")
        headers = {"Mailsac-Key": self._key, "Accept": "*/*", "User-Agent": f"mailsac-python/{__version__}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        data = None if body is None else json.dumps(body).encode()
        request = Request(url, data=data, method=method, headers=headers)
        try:
            with urlopen(request, timeout=timeout) as answer:
                return bytes(answer.read())
        except HTTPError as err:
            text = err.read().decode("utf-8", "replace")
            try:
                message = json.loads(text)["message"]
            except (ValueError, KeyError, TypeError):
                message = text[:200] or err.reason
            raise MailsacError(f"{err.code}: {message}", err.code) from None
        except (URLError, HTTPException, OSError) as err:
            raise MailsacError(f"No connection to {self._base}: {getattr(err, 'reason', None) or err}") from err
