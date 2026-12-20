"""The build version: ``yy.mmdd.hhmm`` in Buenos Aires time, stamped on every commit and push."""

from __future__ import annotations

import importlib.util
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from traductor._version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bump_version", ROOT / "scripts" / "bump_version.py")
bump_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bump_version)

STAMP = re.compile(r"^\d{2}\.\d{4}\.\d{4}$")


def test_the_stamp_is_two_digit_year_month_day_and_time() -> None:
    noon_utc = datetime(2026, 12, 20, 16, 45, tzinfo=timezone.utc)
    assert bump_version.build_timestamp_version(noon_utc) == "26.1220.1345"


def test_the_stamp_is_buenos_aires_time_whatever_the_clock_of_the_machine() -> None:
    assert bump_version.build_timestamp_version(datetime(2026, 12, 20, 2, 30, tzinfo=timezone.utc)) == "26.1219.2330"
    tokyo = timezone(timedelta(hours=9))
    assert bump_version.build_timestamp_version(datetime(2027, 1, 1, 11, 5, tzinfo=tokyo)) == "26.1231.2305"
    assert STAMP.match(bump_version.build_timestamp_version())


def test_the_app_and_the_extension_are_stamped_with_the_same_version(tmp_path: Path) -> None:
    (tmp_path / "src" / "traductor").mkdir(parents=True)
    (tmp_path / "youtube_speed_bridge").mkdir()
    manifest = tmp_path / "youtube_speed_bridge" / "manifest.json"
    manifest.write_text(json.dumps({"manifest_version": 3, "version": "1.2.0", "name": "x"}), encoding="utf-8")

    stamped = bump_version.stamp_project_version(tmp_path, "26.0105.0930")

    assert stamped == "26.0105.0930"
    assert 'APP_VERSION = "26.0105.0930"' in (tmp_path / "src" / "traductor" / "_version.py").read_text(encoding="utf-8")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["version_name"] == "26.0105.0930"
    assert data["version"] == "1.2.0"  # what the browser itself requires: no part may start with 0
    assert data["name"] == "x"


def test_this_build_carries_a_stamp_the_extension_shares() -> None:
    assert STAMP.match(APP_VERSION), APP_VERSION
    manifest = json.loads((ROOT / "youtube_speed_bridge" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version_name"] == APP_VERSION


@pytest.mark.parametrize("hook", ["pre-commit", "pre-push"])
def test_both_hooks_stamp_through_the_same_script(hook: str) -> None:
    text = (ROOT / ".githooks" / hook).read_text(encoding="utf-8")
    assert "scripts/bump_version.py" in text
    assert "datetime.now()" not in text  # no stamp of its own, in the machine's time
