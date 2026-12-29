"""Settings from the environment or a .env file. With none set, emails are written to files, not sent."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from .flows import ROOT


def read_env_file(path: Path) -> dict:
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                value = value.strip()
                quoted = len(value) > 1 and value[0] == value[-1] and value[0] in "\"'"
                values[key.strip()] = value[1:-1] if quoted else value.split(" #")[0].strip()
    return values


@dataclass(frozen=True)
class Settings:
    company: str = "Bookwell"
    about: str = "online booking software for small businesses"
    from_email: str = "hello@bookwell.example"
    postal_address: str = "1 Example Street, Exampletown"
    base_url: str = "http://localhost:8000"
    secret: str = field(default="demo-secret-change-me", repr=False)
    event_token: str = field(default="", repr=False)
    report_password: str = field(default="", repr=False)
    flows_file: str = str(ROOT / "flows.toml")
    db_file: str = ""
    outbox: str = "outbox"
    host: str = "127.0.0.1"
    port: int = 8000
    send_mode: str = "files"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: str = "starttls"
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)
    test_to: str = ""
    daily_limit: int = 50
    send_hours: str = "9-17"
    check_every: int = 60
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_avoid: str = "track, remind, confirm, pay, recover"

    @property
    def hours(self) -> range:
        start, _, end = self.send_hours.partition("-")
        return range(int(start), int(end))

    @property
    def avoid(self) -> tuple:
        return tuple(w.strip() for w in self.llm_avoid.split(",") if w.strip())

    @property
    def database(self) -> str:
        # A trial run must never mark real people as already emailed, so each mode has its own file.
        return self.db_file or f"data/{'live' if self.send_mode == 'smtp' else 'trial'}.db"


def load(env: dict | None = None) -> Settings:
    env = {**read_env_file(Path(".env")), **os.environ} if env is None else env
    given = {}
    for name, spec in Settings.__dataclass_fields__.items():
        value = env.get(name.upper(), "").strip()
        if value:
            try:
                given[name] = spec.type(value) if spec.type in (int, str) else value
            except ValueError:
                raise ValueError(f"{name.upper()} must be a whole number") from None
    settings = Settings(**given)
    settings = Settings(**{**given, "base_url": settings.base_url.rstrip("/")})
    check(settings, given)
    return settings


def check(s: Settings, given: dict) -> None:
    try:
        good_hours = len(s.hours) > 0 and s.hours[0] >= 0 and s.hours[-1] <= 23
    except ValueError:
        good_hours = False
    if not good_hours:
        raise ValueError("SEND_HOURS must look like 9-17")
    if s.send_mode not in ("files", "smtp"):
        raise ValueError("SEND_MODE must be files or smtp")
    if s.smtp_security not in ("starttls", "ssl", "none"):
        raise ValueError("SMTP_SECURITY must be starttls, ssl or none")
    if s.daily_limit < 1 or s.check_every < 1:
        raise ValueError("DAILY_LIMIT and CHECK_EVERY must be 1 or more")
    if bool(s.llm_base_url) != bool(s.llm_model):
        raise ValueError("Set LLM_BASE_URL and LLM_MODEL together")
    if s.send_mode == "smtp":
        needed = ["company", "smtp_host", "from_email", "postal_address", "base_url", "secret", "report_password"]
        missing = [name.upper() for name in needed if name not in given]
        if missing:
            raise ValueError("Before sending real email, set " + ", ".join(missing))
        if len(s.secret) < 16 or s.secret == Settings.secret:
            raise ValueError("SECRET must be your own, at least 16 characters")
