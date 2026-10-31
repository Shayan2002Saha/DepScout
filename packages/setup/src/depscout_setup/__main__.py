"""``uv run depscout-setup``: create or complete ``deploy/compose/.env``.

Run it from anywhere inside the repository; it is safe to run again at any time. It prints the
names of what it generated, never the values.
"""

import argparse
import sys
from pathlib import Path

from depscout_setup.envfile import (
    GENERATED,
    blank_user_values,
    fill,
    is_private,
    make_private,
    write_private,
)

COMPOSE_DIR = Path("deploy") / "compose"


def find_compose_dir(start: Path) -> Path | None:
    for directory in (start, *start.parents):
        candidate = directory / COMPOSE_DIR
        if (candidate / ".env.example").is_file():
            return candidate
    return None


def run(compose_dir: Path) -> int:
    example_path = compose_dir / ".env.example"
    env_path = compose_dir / ".env"
    example = example_path.read_text(encoding="utf-8")
    existing = env_path.read_text(encoding="utf-8") if env_path.exists() else None

    result = fill(example, existing)
    if result.changed:
        write_private(env_path, result.text)
    elif not is_private(env_path):
        make_private(env_path)
        print(f"Restricted {env_path} to its owner (it was readable by others).")

    action = "Created" if existing is None else ("Updated" if result.changed else "Checked")
    print(f"{action} {env_path} (readable only by you).")
    for name in result.generated:
        print(f"  generated {name}: {GENERATED[name]}")
    for name in result.added:
        print(f"  added the new setting {name} from .env.example")
    if not result.changed:
        print("  nothing to do: every secret is already set, and none was changed.")

    blanks = blank_user_values(result.text)
    if blanks:
        print("\nOptional settings left empty (see the comments in the file):")
        for name in blanks:
            print(f"  {name}")

    print(
        "\nBack up this file. Keycloak and Redis keep these secrets from their first start, so"
        "\nif .env is lost, a new one won't match them: the test accounts, the test client and"
        "\nRedis's data would need to be reset. Never commit it (git already ignores it)."
    )
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="depscout-setup",
        description="Generate the internal secrets of the Compose stack into deploy/compose/.env",
    )
    parser.add_argument(
        "--compose-dir",
        type=Path,
        help="directory holding .env.example (default: deploy/compose in this repository)",
    )
    args = parser.parse_args(argv)
    compose_dir = args.compose_dir or find_compose_dir(Path.cwd())
    if compose_dir is None or not (compose_dir / ".env.example").is_file():
        print(
            "depscout-setup: can't find deploy/compose/.env.example; run it inside the repository",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(run(compose_dir))


if __name__ == "__main__":
    main()
