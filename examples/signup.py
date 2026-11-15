"""errpath end to end: validate input, run domain steps, handle every error, see the paths.

Run it:          uv run python examples/signup.py
See every path:  uv run errpath diagram examples/signup.py register
"""

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from errpath import Err, Ok, Result, safe_with

# 1. Validate input. Pydantic's ValidationError becomes an Err, with its field errors.


class SignupForm(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(min_length=8)


@safe_with(ValidationError)
def parse_form(data: Mapping[str, object]) -> SignupForm:
    return SignupForm.model_validate(data)


# 2. Domain steps return Results: how each one can fail is in its signature.


class EmailTaken(Exception):
    pass


class MailerDown(Exception):
    pass


@dataclass
class Account:
    id: int
    email: str


registered = {"taken@example.com"}


def reserve_email(email: str) -> Result[str, EmailTaken]:
    if email in registered:
        return Err(EmailTaken(email))
    registered.add(email)
    return Ok(email)


def send_welcome(account: Account) -> Result[None, MailerDown]:
    if account.email.endswith("@offline.example"):
        return Err(MailerDown("mail server unreachable"))
    return Ok(None)


# 3. Compose: the happy path reads top to bottom; the first Err stops it.


@safe_with(ValidationError, EmailTaken, MailerDown)
def register(data: Mapping[str, object]) -> Account:
    form = parse_form(data).unwrap()
    email = reserve_email(form.email).unwrap()
    account = Account(id=len(registered), email=email)
    send_welcome(account).unwrap()
    return account


# 4. Handle every error at the boundary, e.g. as an HTTP response.


def handle(data: Mapping[str, object]) -> tuple[int, object]:
    match register(data):
        case Ok(account):
            return 201, {"id": account.id}
        case Err(ValidationError() as error):
            return 422, [e["msg"] for e in error.errors()]
        case Err(EmailTaken()):
            return 409, "email already registered"
        case Err(MailerDown()):
            return 503, "try again later"
        case Err(error):
            raise AssertionError(f"unhandled error: {error!r}")


if __name__ == "__main__":
    for data in [
        {"email": "ada@example.com", "password": "correct horse"},
        {"email": "not-an-email", "password": "short"},
        {"email": "taken@example.com", "password": "correct horse"},
        {"email": "bob@offline.example", "password": "correct horse"},
    ]:
        print(data["email"], "->", *handle(data))
