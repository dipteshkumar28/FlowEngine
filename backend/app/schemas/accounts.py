from typing import Annotated, Literal
from uuid import UUID

from email_validator import validate_email
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    StringConstraints,
    model_validator,
)

Theme = Literal["system", "light", "dark"]
Preset = Literal["ember", "ocean", "forest", "violet", "sun"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
RawPassword = Annotated[str, StringConstraints(min_length=1, max_length=72)]
Token = Annotated[str, StringConstraints(min_length=43, max_length=43)]
Captcha = Annotated[str, StringConstraints(max_length=4096)]


def normalize_address(value: str) -> str:
    try:
        return validate_email(
            value.strip(), check_deliverability=False, test_environment=True
        ).normalized.casefold()
    except ValueError as error:
        raise ValueError("Enter a valid email address") from error


AccountEmail = Annotated[str, AfterValidator(normalize_address)]


def bcrypt_length(value: str):
    if len(value.encode()) > 72:
        raise ValueError("Password must be at most 72 UTF-8 bytes")
    return value


def uncommon_password(value: str):
    common = {
        "123456789",
        "1234567890",
        "12345678910",
        "111111111",
        "000000000",
        "0987654321",
        "123123123",
        "123456789a",
        "qwerty123",
        "qwerty12345",
        "qwertyuiop",
        "password1",
        "password12",
        "password123",
        "password1234",
        "password123!",
        "password01",
        "password!",
        "admin1234",
        "admin12345",
        "administrator",
        "administrator1",
        "letmein123",
        "iloveyou1",
        "iloveyou123",
        "welcome123",
        "welcome123!",
        "abc123456",
        "abcd12345",
        "1q2w3e4r5t",
        "qwertyuiop123",
        "changeme123",
        "flowengine",
        "flowengine123",
    }
    if value.strip().casefold() in common or len(set(value)) == 1:
        raise ValueError("Choose a less common password")
    return value


Password = Annotated[
    str,
    StringConstraints(min_length=9, max_length=72),
    AfterValidator(bcrypt_length),
    AfterValidator(uncommon_password),
]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Payload):
    email: AccountEmail
    password: RawPassword
    captcha: Captcha = ""


class PasswordLogin(Login):
    trust_recovery_browser: bool = False


class Signup(Login):
    name: Name
    password: Password
    confirmation: RawPassword | None = None
    invitation_token: Token | None = None

    @model_validator(mode="after")
    def match_passwords(self):
        if self.confirmation is not None and self.password != self.confirmation:
            raise ValueError("Passwords must match")
        return self


class EmailCheckRequest(Payload):
    email: AccountEmail
    captcha: Captcha = ""


class TokenRequest(Payload):
    token: Token


class VerifyRegistration(TokenRequest):
    password: RawPassword | None = None


class ResetPassword(Payload):
    password: Password
    confirmation: RawPassword
    email: AccountEmail | None = None
    recovery_key: Token | None = None

    @model_validator(mode="after")
    def match_passwords(self):
        if self.password != self.confirmation:
            raise ValueError("Passwords must match")
        if (self.email is None) != (self.recovery_key is None):
            raise ValueError("Provide both the email address and recovery key")
        return self


class PasswordChange(Payload):
    current_password: RawPassword | None = None
    password: Password
    confirmation: RawPassword | None = None

    @model_validator(mode="after")
    def match_passwords(self):
        if self.confirmation is not None and self.password != self.confirmation:
            raise ValueError("Passwords must match")
        return self


class EmailChange(Payload):
    email: EmailStr
    password: RawPassword | None = None


class RecoveryKeyRequest(Payload):
    password: RawPassword


class AccountDeletion(Payload):
    confirmation: Literal["DELETE"]
    password: RawPassword | None = None


class ProfileUpdate(Payload):
    name: Name


class Preferences(Payload):
    theme: Theme
    notify_security: bool
    notify_product: bool


class AvatarUpdate(Payload):
    preset: Preset | None


class Account(BaseModel):
    id: UUID
    name: str
    email: AccountEmail
    verified: bool
    is_demo: bool
    email_verification_pending: bool
    can_collaborate: bool
    can_create_company_workspace: bool
    transactional_email_available: bool
    theme: Theme
    avatar_preset: Preset | None
    avatar_version: UUID | None
    notify_security: bool
    notify_product: bool
    has_password: bool
    google_linked: bool
    trusted_google: bool
