"""depscout-setup: secrets are generated once, never overwritten, never printed."""

import stat
from pathlib import Path

import pytest

from depscout_setup.__main__ import find_compose_dir, run
from depscout_setup.envfile import GENERATED, _key, _value, fill

REPO_EXAMPLE = Path(__file__).parents[3] / "deploy" / "compose" / ".env.example"

EXAMPLE = """\
# a comment
DEPSCOUT_PUBLIC_HOST=localhost
GITHUB_TOKEN=
REDIS_PASSWORD=
KEYCLOAK_ADMIN_PASSWORD=
"""


def values(text: str) -> dict[str, str]:
    return {key: _value(line) for line in text.splitlines() if (key := _key(line))}


@pytest.fixture
def compose_dir(tmp_path: Path) -> Path:
    (tmp_path / ".env.example").write_text(EXAMPLE)
    return tmp_path


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# --- Filling in -----------------------------------------------------------------------------


def test_a_first_run_generates_every_secret_and_keeps_the_rest() -> None:
    result = fill(EXAMPLE, None)
    filled = values(result.text)
    assert result.generated == ["REDIS_PASSWORD", "KEYCLOAK_ADMIN_PASSWORD"]
    assert len(filled["REDIS_PASSWORD"]) >= 43
    assert filled["REDIS_PASSWORD"] != filled["KEYCLOAK_ADMIN_PASSWORD"]
    assert filled["DEPSCOUT_PUBLIC_HOST"] == "localhost"
    assert filled["GITHUB_TOKEN"] == ""  # the installer's to fill in, not generated
    assert "# a comment" in result.text


def test_a_second_run_changes_nothing() -> None:
    first = fill(EXAMPLE, None)
    second = fill(EXAMPLE, first.text)
    assert second.text == first.text
    assert not second.changed


def test_existing_values_are_never_overwritten() -> None:
    existing = "REDIS_PASSWORD=chosen-by-me\nKEYCLOAK_ADMIN_PASSWORD=\nGITHUB_TOKEN=ghp_mine\n"
    result = fill(EXAMPLE, existing)
    filled = values(result.text)
    assert filled["REDIS_PASSWORD"] == "chosen-by-me"
    assert filled["GITHUB_TOKEN"] == "ghp_mine"
    assert filled["KEYCLOAK_ADMIN_PASSWORD"]  # empty, so generated in place
    assert result.generated == ["KEYCLOAK_ADMIN_PASSWORD"]


def test_settings_new_in_the_example_are_added() -> None:
    result = fill(EXAMPLE, "REDIS_PASSWORD=kept\n")
    filled = values(result.text)
    assert filled["REDIS_PASSWORD"] == "kept"
    assert filled["KEYCLOAK_ADMIN_PASSWORD"]
    assert filled["DEPSCOUT_PUBLIC_HOST"] == "localhost"
    assert result.added == ["DEPSCOUT_PUBLIC_HOST", "GITHUB_TOKEN"]


# --- The command ----------------------------------------------------------------------------


def test_the_file_is_readable_only_by_its_owner(compose_dir: Path) -> None:
    run(compose_dir)
    assert mode(compose_dir / ".env") == 0o600


def test_running_twice_leaves_the_file_unchanged(compose_dir: Path) -> None:
    run(compose_dir)
    first = (compose_dir / ".env").read_bytes()
    run(compose_dir)
    assert (compose_dir / ".env").read_bytes() == first


def test_a_file_readable_by_others_is_restricted(compose_dir: Path) -> None:
    run(compose_dir)
    env = compose_dir / ".env"
    env.chmod(0o644)
    run(compose_dir)
    assert mode(env) == 0o600


def test_secrets_are_never_printed(compose_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(compose_dir)
    run(compose_dir)
    printed = capsys.readouterr()
    secrets = [
        value
        for key, value in values((compose_dir / ".env").read_text()).items()
        if key in GENERATED
    ]
    assert secrets
    for secret in secrets:
        assert secret not in printed.out
        assert secret not in printed.err
    assert "generated REDIS_PASSWORD" in printed.out  # the name, never the value


def test_no_temporary_files_are_left_behind(compose_dir: Path) -> None:
    run(compose_dir)
    assert sorted(path.name for path in compose_dir.iterdir()) == [".env", ".env.example"]


def test_the_compose_directory_is_found_from_inside_the_repository(tmp_path: Path) -> None:
    compose = tmp_path / "deploy" / "compose"
    compose.mkdir(parents=True)
    (compose / ".env.example").write_text(EXAMPLE)
    nested = tmp_path / "packages" / "core"
    nested.mkdir(parents=True)
    assert find_compose_dir(nested) == compose
    assert find_compose_dir(tmp_path.parent) is None


# --- The committed example ------------------------------------------------------------------


def test_the_example_lists_every_generated_secret_empty() -> None:
    example = values(REPO_EXAMPLE.read_text())
    for name in GENERATED:
        assert name in example, f"{name} is generated but missing from .env.example"
        assert example[name] == "", f".env.example must not hold a value for {name}"
