"""Stamp the build version, `yy.mmdd.hhmm` in Buenos Aires time, on the app and the browser extension.

Run by `.githooks/pre-commit` on every commit. `.githooks/pre-push` tags the pushed commit with
the stamp of the moment of the push (`--print` gives it without writing anything), which is later
than the stamp the commit itself carries and shows.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Argentina keeps UTC-3 all year round: the stamp is the same whatever the machine's own clock.
BUENOS_AIRES = timezone(timedelta(hours=-3), "ART")


def build_timestamp_version(now: datetime | None = None) -> str:
    moment = now if now is not None else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.astimezone()  # a naive time is the machine's own
    return moment.astimezone(BUENOS_AIRES).strftime("%y.%m%d.%H%M")


def stamp_project_version(root: Path, version: str | None = None) -> str:
    ver = version or build_timestamp_version()

    version_py = root / "src" / "traductor" / "_version.py"
    version_py.write_text(
        '"""Auto-stamped build version: yy.mmdd.hhmm, Buenos Aires time (updated on every commit)."""\n\n'
        f'APP_VERSION = "{ver}"\n',
        encoding="utf-8",
    )

    manifest_path = root / "youtube_speed_bridge" / "manifest.json"
    if manifest_path.exists():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        # The browser's own "version" allows no part starting with 0 (as in 0105): the stamp
        # goes in "version_name", which is what the browser shows.
        data["version"] = "1.2.0"
        data["version_name"] = ver
        manifest_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return ver


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--print" in args:
        print(build_timestamp_version())
        return 0
    root = Path(__file__).resolve().parents[1]
    ver = stamp_project_version(root)
    print(f"Stamped version: {ver}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
