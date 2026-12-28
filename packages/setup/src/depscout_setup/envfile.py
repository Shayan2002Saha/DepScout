"""Fill in a ``.env`` file from its committed example, generating the internal secrets.

The rules (EXPLANATION §5.5, "Generating the `.env` secrets"):
- only missing or empty values are filled in; an existing value is never changed, because the
  services stored it on first start (Keycloak keeps the imported client secret, Redis's data needs
  the same password), so a new one would lock DepScout out of its own parts;
- the file is written with owner-only permissions, and secrets are never printed or logged;
- values only the installer knows are left as they are in the example, for them to fill in.
"""

import os
import re
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# Every secret the setup generates, and what it protects (shown to the user; never the value).
GENERATED: dict[str, str] = {
    "REDIS_PASSWORD": "Redis",
    "POSTGRES_PASSWORD": "Postgres (used on the first start only)",
    "DEPSCOUT_WEB_CLIENT_SECRET": "the depscout-web Keycloak client (the web app's backend)",
    "DEPSCOUT_APP_SECRET_KEY": "the key sealing the web app's sessions",
    "DEPSCOUT_AGENT_CLIENT_SECRET": "the depscout-agent Keycloak client (runs' token exchange)",
    "DEPSCOUT_RUN_KEY": "the key sealing runs' agent credentials",
    "DEPSCOUT_SECRETS_MASTER_KEY": "the master key sealing users' provider API keys",
    "DEPSCOUT_DB_API_PASSWORD": "the depscout_api database role (the App API)",
    "DEPSCOUT_DB_AGENT_PASSWORD": "the depscout_agent database role (the agent workers)",
    "KEYCLOAK_ADMIN_PASSWORD": "Keycloak's first admin account (used on the first start only)",
    "DEPSCOUT_TEST_CLIENT_SECRET": "the depscout-dev-test Keycloak client",
    "DEPSCOUT_DEV_USER_PASSWORD": "the dev-user test account",
    "DEPSCOUT_DEV_ADMIN_PASSWORD": "the dev-admin test account",
    "DEPSCOUT_DEV_OUTSIDER_PASSWORD": "the dev-outsider test account",
}

SECRET_BYTES = 32  # 256 bits; token_urlsafe gives 43 characters from [A-Za-z0-9_-]

_ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def new_secret() -> str:
    # URL-safe characters need no quoting in .env, YAML, JSON or a Redis config line.
    return secrets.token_urlsafe(SECRET_BYTES)


def _key(line: str) -> str | None:
    match = _ASSIGNMENT.match(line.strip())
    return match.group(1) if match else None


def _value(line: str) -> str:
    match = _ASSIGNMENT.match(line.strip())
    return match.group(2).strip() if match else ""


@dataclass
class Result:
    text: str
    generated: list[str] = field(default_factory=list)  # names filled in by this run
    added: list[str] = field(default_factory=list)  # settings copied over from the example

    @property
    def changed(self) -> bool:
        return bool(self.generated or self.added)


def fill(example: str, existing: str | None) -> Result:
    """The new ``.env`` text: ``existing`` (or the example) with missing secrets generated."""
    base = example if existing is None else existing
    result = Result(text="")
    lines = base.splitlines()
    present: set[str] = set()

    for index, line in enumerate(lines):
        key = _key(line)
        if key is None:
            continue
        present.add(key)
        if key in GENERATED and not _value(line):
            lines[index] = f"{key}={new_secret()}"
            result.generated.append(key)

    # Settings the example has gained since this .env was made (a newer DepScout).
    appended: list[str] = []
    for line in example.splitlines():
        key = _key(line)
        if key is None or key in present:
            continue
        present.add(key)
        if key in GENERATED and not _value(line):
            appended.append(f"{key}={new_secret()}")
            result.generated.append(key)
        else:
            appended.append(line.strip())
            result.added.append(key)
    if appended:
        lines += ["", "# Added by depscout-setup from a newer .env.example", *appended]

    result.text = "\n".join(lines) + "\n"
    return result


def write_private(path: Path, text: str) -> None:
    """Replace ``path`` atomically with a file only its owner can read or write."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def is_private(path: Path) -> bool:
    return path.stat().st_mode & 0o077 == 0


def make_private(path: Path) -> None:
    path.chmod(0o600)


def blank_user_values(text: str) -> list[str]:
    """Settings left empty that are not generated: the installer's to fill in, if needed."""
    return [
        key
        for line in text.splitlines()
        if (key := _key(line)) is not None and key not in GENERATED and not _value(line)
    ]
