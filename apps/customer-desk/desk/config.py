"""The settings, from one YAML file; every limit has its default here.

Change the file and restart to change a limit; nothing is rebuilt.

An unknown name or a wrong value stops the app at the start instead of being
ignored. Secrets are never settings: they are files named here and read when needed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

MICRO = 1_000_000


class SecretMissingError(RuntimeError):
    """A secret file is missing, empty or not in the expected shape. Never says what it held."""

    code = "secret.missing"


class Settings(BaseModel):
    """Every setting of the app. The defaults are the design's own limits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Where it is served. ``site`` is the exact address in the browser: other origins are refused.
    site: str = "http://localhost:8770"
    behind_tunnel: bool = False  # only then is CF-Connecting-IP believed
    port: int = Field(default=8770, ge=1, le=65535)
    database: Path = Path("customer-desk.sqlite3")
    web_folder: Path = Path(__file__).resolve().parent.parent / "web-dist"

    # Secret files: the Claude key alone in one; in the other the name and the password on two lines,
    # and on two more, if wanted, the organisers' own.
    key_file: Path = Path("/run/secrets/desk_claude_key")
    login_file: Path = Path("/run/secrets/desk_login")

    # The model: Claude, or the owner's own server with an OpenAI-compatible API (llama.cpp, vLLM, Ollama).
    # The own server costs no API money, so only a private address is accepted (see ``host``).
    model: Literal["claude", "private"] = "claude"
    private_url: str | None = None  # scheme, host and port only, such as http://ollama:11434
    private_model: str = "local"  # the model's name on that server
    private_label: str | None = None  # what the page calls it
    private_key_file: Path | None = None  # when that server wants a key
    private_timeout_seconds: float = Field(default=300.0, gt=0)
    private_at_once: int = Field(default=1, ge=1, le=10)  # one small server does one thing at a time

    # Money, in USD. The worst case of a call is reserved before it is made.
    desk_usd: float = Field(default=3.0, gt=0)
    day_usd: float = Field(default=40.0, gt=0)  # days and months are counted in UTC
    month_usd: float = Field(default=150.0, gt=0)
    desk_calls: int = Field(default=200, ge=1)
    visitor_usd: float = Field(default=4.0, gt=0)  # one address a day; an office may share one
    # Kept for the organisers' own login, inside the caps above. Only when the login file holds a second one.
    organiser_day_usd: float = Field(default=30.0, ge=0)
    organiser_month_usd: float = Field(default=110.0, ge=0)
    sort_max_tokens: int = Field(default=1_500, ge=256, le=8_000)
    answer_max_tokens: int = Field(default=3_000, ge=256, le=8_000)
    board_max_tokens: int = Field(default=1_200, ge=256, le=8_000)
    sort_effort: str = "low"
    answer_effort: str = "medium"
    call_timeout_seconds: float = Field(default=90.0, gt=0)
    # The pauses before a call that did not get through is made again. Each try counts against the limits.
    ask_again_seconds: tuple[float, ...] = Field(default=(1.0, 5.0), max_length=3)

    # Work at once.
    emails_at_once: int = Field(default=3, ge=1, le=10)
    calls_at_once: int = Field(default=20, ge=1, le=50)
    organiser_calls: int = Field(default=8, ge=0)  # of these, kept for the organisers; they may use all
    visitor_calls: int = Field(default=3, ge=1)  # of these, the most for one address

    # Desks and typed text.
    desks_open: int = Field(default=200, ge=1)
    organiser_desks: int = Field(default=100, ge=1)  # apart from desks_open
    organiser_visits: int = Field(default=60, ge=1)  # new ones a day for one address, so none takes them all
    desk_hours: float = Field(default=24.0, gt=0)
    idle_minutes: float = Field(default=30.0, gt=0)  # a desk used since then is never ended for another
    free_runs: int = Field(
        default=100, ge=1
    )  # website checks and reports, which go on when the money is gone
    typed_emails: int = Field(default=30, ge=0)
    typed_chars: int = Field(default=2_000, ge=1)

    # Whether a visitor may bring a public GitHub repository (read only, api.github.com only).
    public_repositories: bool = True

    # Per visitor's address.
    visitor_desks: int = Field(default=8, ge=1)  # new ones a day
    visitor_files: int = Field(default=20, ge=1)  # uploads an hour
    visitor_streams: int = Field(default=12, ge=1)  # open pages that listen for changes
    login_tries: int = Field(default=10, ge=1)  # per address and user name
    login_minutes: float = Field(default=10.0, gt=0)
    requests_per_minute: int = Field(default=900, ge=1)  # several judges may share one address

    def at_once(self, most: int) -> int:
        """How many things may run side by side, given the model's host."""
        return most if self.model == "claude" else min(most, self.private_at_once)

    @model_validator(mode="after")
    def _a_private_model_has_an_address(self) -> Self:
        if self.model == "private" and not self.private_url:
            raise ValueError("model: private also needs private_url")
        return self

    @field_validator("site")
    @classmethod
    def _an_origin(cls, value: str) -> str:
        parts = urlsplit(value)
        plain = value == f"{parts.scheme}://{parts.netloc}"
        if parts.scheme not in {"http", "https"} or not parts.hostname or not plain:
            raise ValueError("site is an address such as https://desk.example.com, with nothing after it")
        if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1"}:
            raise ValueError("only this computer's own address may be plain http")
        return value


def load_settings(path: Path | None) -> Settings:
    """The settings in the YAML file at ``path``; the defaults when there is none."""
    if path is None:
        return Settings()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Settings.model_validate(data or {})


def _read(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise SecretMissingError(SecretMissingError.code) from None
    if not text:
        raise SecretMissingError(SecretMissingError.code)
    return text


def read_key(settings: Settings) -> SecretStr:
    """The Claude key, read from its file for one call and kept nowhere."""
    return SecretStr(_read(settings.key_file))


def read_host_key(settings: Settings) -> SecretStr:
    """The own server's key, read the same way."""
    if settings.private_key_file is None:
        raise SecretMissingError(SecretMissingError.code)
    return SecretStr(_read(settings.private_key_file))


def read_logins(settings: Settings) -> list[tuple[SecretStr, SecretStr]]:
    """The names and passwords, on a line each: the visitors' own, then perhaps the organisers'."""
    lines = [line.strip() for line in _read(settings.login_file).splitlines() if line.strip()]
    if len(lines) not in {2, 4} or len(set(lines[::2])) * 2 != len(lines):  # two logins have two names
        raise SecretMissingError(SecretMissingError.code)
    held = [SecretStr(line) for line in lines]
    return list(zip(held[::2], held[1::2], strict=True))
