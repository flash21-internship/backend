from dataclasses import dataclass
from hashlib import sha256

from pydantic import BaseModel, Field, SecretStr

IDLE_SECONDS = 30 * 60
MAX_SESSIONS = 5
SESSION_SECONDS = 8 * 60 * 60


class Account(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    password_hash: SecretStr


@dataclass(frozen=True)
class Session:
    user_id: str
    display_name: str
    csrf_token: str


def token_digest(token: str) -> bytes:
    return sha256(token.encode()).digest()
