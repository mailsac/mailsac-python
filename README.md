# Mailsac for Python

Receive and check emails in your tests: sign-up links, one-time codes, password resets.

```sh
pip install git+https://github.com/mailsac/mailsac-python@v1.0.0
```

```python
from mailsac import Mailsac

mailsac = Mailsac()  # reads the key from MAILSAC_API_KEY
address = mailsac.new_address("signup")

sign_up_in_your_app(address)

email = mailsac.wait_for_email(address, subject="Confirm")
email.code   # '482913'
email.links  # ['https://example.com/confirm?token=…']
email.text
```

The free plan includes an API key: [mailsac.com/v2/credentials/keys](https://mailsac.com/v2/credentials/keys).

## With pytest

```python
import pytest
from mailsac import Mailsac

@pytest.fixture(scope="session")
def mailsac():
    return Mailsac()

def test_password_reset(mailsac, page):  # page comes from pytest-playwright
    address = mailsac.new_address("reset")
    create_user(address)
    page.goto("https://example.com/forgot")
    page.fill("#email", address)
    page.click("text=Send link")

    email = mailsac.wait_for_email(address, sender="no-reply@example.com", timeout=90)
    page.goto(next(link for link in email.links if "reset" in link))
```

With Selenium, use your `driver` in place of `page`.

No email in time raises `NoEmail`, so the test fails with the address and what it waited for.

## The same address more than once

A new address for each test is the simplest: no old email can get in the way. When you need the same
one again, leave out what came before:

```python
from datetime import datetime, timezone

before = datetime.now(timezone.utc)
request_a_new_code(address)
email = mailsac.wait_for_email(address, since=before)
```

## Private addresses

Everyone can read mail to mailsac.com. For private mail, use your own domain or a name
like `yourteam.msdc.co`: `mailsac.new_address("signup", domain="yourteam.msdc.co")`. Paid plans include both.

## Two-step login

```python
code = mailsac.authenticator_code("JBSWY3DPEHPK3PXP")
```

This is the code an authenticator app shows now. Pass the key your app shows beside the QR code, the
`otpauth://` link inside the QR code, or the ID of an authenticator you saved at mailsac.com.

## Check the HTML of an email

```python
check = mailsac.check_html(mailsac.html(email), subject=email.subject)
assert check.fixes == []
```

`fixes` has a line for each thing that breaks in an email app, each broken link or image and each template field
that wasn't filled in. `notes` has the smaller ones.

## Everything else

| | |
|---|---|
| `mailsac.list(address)` | the emails of an address, newest first, without their text |
| `mailsac.text(email)`, `.html(email)`, `.raw(email)` | the content of an email |
| `mailsac.delete(email)` | delete it |

Python 3.9 or newer, no other packages needed. All calls of the API: [mailsac.com/docs/api](https://mailsac.com/docs/api).
