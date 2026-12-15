"""Stamp current local timestamp as `yyyy.mmdd.hhss` across Python app and browser extension."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path


def build_timestamp_version(now: datetime | None = None) -> str:
    dt = now or datetime.now()
    return dt.strftime("%Y.%m%d.%H%M")


def stamp_project_version(root: Path, version: str | None = None) -> str:
    ver = version or build_timestamp_version()

    version_py = root / "src" / "traductor" / "_version.py"
    version_py.write_text(
        '"""Auto-stamped build version in yyyy.mmdd.hhss format (updated on commit and push)."""\n\n'
        f'APP_VERSION = "{ver}"\n',
        encoding="utf-8",
    )

    manifest_path = root / "youtube_speed_bridge" / "manifest.json"
    if manifest_path.exists():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        data["version"] = "1.2.0"
        data["version_name"] = ver
        manifest_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return ver


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    ver = stamp_project_version(root)
    print(f"Stamped version: {ver}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
