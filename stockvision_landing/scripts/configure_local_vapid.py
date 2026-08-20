"""Generate a local VAPID key pair without printing private material."""

from __future__ import annotations

import argparse
import base64
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def generate_pair() -> tuple[str, str]:
    """Return browser public and py-vapid raw private Base64URL values."""

    private_key = ec.generate_private_key(ec.SECP256R1())
    private_number = private_key.private_numbers().private_value.to_bytes(32, "big")
    public_numbers = private_key.public_key().public_numbers()
    public_point = (
        b"\x04"
        + public_numbers.x.to_bytes(32, "big")
        + public_numbers.y.to_bytes(32, "big")
    )
    return _encode(public_point), _encode(private_number)


def update_environment(path: Path, subject: str, *, force: bool) -> bool:
    """Fill the three VAPID settings atomically and preserve every other line."""

    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    values: dict[str, str] = {}
    for line in existing.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value.strip()
    if (
        not force
        and values.get("VAPID_PUBLIC_KEY")
        and values.get("VAPID_PRIVATE_KEY")
        and values.get("VAPID_CLAIMS_SUBJECT")
    ):
        return False

    public_key, private_key = generate_pair()
    replacements = {
        "VAPID_PUBLIC_KEY": public_key,
        "VAPID_PRIVATE_KEY": private_key,
        "VAPID_CLAIMS_SUBJECT": subject,
    }
    output: list[str] = []
    replaced: set[str] = set()
    for line in existing.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            name = line.split("=", 1)[0].strip()
            if name in replacements:
                output.append(f"{name}={replacements[name]}")
                replaced.add(name)
                continue
        output.append(line)
    if output and output[-1]:
        output.append("")
    for name in replacements.keys() - replaced:
        output.append(f"{name}={replacements[name]}")

    temporary = path.with_name(f".{path.name}.vapid.tmp")
    temporary.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
    temporary.replace(path)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(__file__).resolve().parents[1] / ".env",
    )
    parser.add_argument("--subject", required=True, help="mailto: or https: contact URI")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    subject = args.subject.strip()
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        parser.error("--subject must start with mailto: or https://")
    changed = update_environment(args.env_file.resolve(), subject, force=args.force)
    print("Local VAPID settings generated." if changed else "Local VAPID settings already exist.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
