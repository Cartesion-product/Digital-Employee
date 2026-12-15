"""Authentication request and response models."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, Field, SecretStr, field_validator

Token = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]
Password = Annotated[SecretStr, Field(min_length=1, max_length=256)]


class RecoveryRequest(BaseModel):
    email: Annotated[str, Field(max_length=320)]

    @field_validator("email")
    @classmethod
    def normalize_address(cls, value: str) -> str:
        try:
            email = validate_email(value.strip(), check_deliverability=False).normalized
        except EmailNotValidError:
            raise ValueError("Enter a valid email address.") from None
        return email.lower()


class Credentials(RecoveryRequest):
    password: Password


class Registration(Credentials):
    password: Annotated[SecretStr, Field(min_length=12, max_length=256)]


class Account(BaseModel):
    id: UUID
    email: str
    personal_workspace_id: UUID


class RefreshRequest(BaseModel):
    refresh_token: Token


class SessionTokens(BaseModel):
    token_type: Literal["bearer"] = "bearer"
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    session_expires_at: datetime


class ResetRequest(BaseModel):
    token: Token
    password: Annotated[SecretStr, Field(min_length=12, max_length=256)]
