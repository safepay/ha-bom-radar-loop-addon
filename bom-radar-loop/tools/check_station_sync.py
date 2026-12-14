#!/usr/bin/env python3
"""Guard: keep the radar-station picker in sync across the repo.

The station dropdown is defined in four places that must agree exactly, or a
user's selection silently maps to the wrong radar (or falls back to Melbourne):

  1. RADAR_STATIONS in radar_metadata.py   (source of truth: prefix/state/name)
  2. station_label(s)                       (how a choice is rendered + stored)
  3. config.json `options` defaults         (radar_station / second / third)
  4. config.json `schema` list(...) options (the actual dropdown contents)

It also checks that every station x every range composes to a product ID that
exists in RADAR_METADATA, so no dropdown choice can request a non-existent feed.

Run locally:  python bom-radar-loop/tools/check_station_sync.py
Exit code 0 = in sync, 1 = drift found (prints every mismatch).
"""

import json
import sys
from pathlib import Path

# Import the add-on's metadata module regardless of the current working dir.
ADDON_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ADDON_DIR))

from radar_metadata import (  # noqa: E402
    RADAR_METADATA,
    RADAR_STATIONS,
    RANGE_LABEL_TO_DIGIT,
    STATION_LABEL_TO_PREFIX,
    station_label,
)

STATION_KEYS = ("radar_station", "second_radar_station", "third_radar_station")


def main() -> int:
    errors = []

    config = json.loads((ADDON_DIR / "config.json").read_text(encoding="utf-8"))
    expected = [station_label(s) for s in RADAR_STATIONS]

    # 1) Each schema list(...) must equal station_label() for every station.
    for key in STATION_KEYS:
        raw = config["schema"].get(key, "")
        if not (raw.startswith("list(") and raw.endswith(")")):
            errors.append(f"schema.{key} is not a list(...): {raw!r}")
            continue
        options = raw[len("list("):-1].split("|")
        if options != expected:
            errors.append(
                f"schema.{key} options do not match station_label(RADAR_STATIONS) "
                f"({len(options)} vs {len(expected)} entries)."
            )
            for i, (got, want) in enumerate(zip(options, expected)):
                if got != want:
                    errors.append(f"    first diff at index {i}: {got!r} != {want!r}")
                    break
            if len(options) != len(expected):
                errors.append(
                    f"    length differs: {len(options)} vs {len(expected)}"
                )

    # 2) Each default in options must be a valid station label.
    for key in STATION_KEYS:
        default = config["options"].get(key)
        if default not in STATION_LABEL_TO_PREFIX:
            errors.append(
                f"options.{key} default {default!r} is not a known station label."
            )

    # 3) radar_range default + schema must match RANGE_LABEL_TO_DIGIT.
    range_schema = config["schema"].get("radar_range", "")
    if range_schema.startswith("list(") and range_schema.endswith(")"):
        range_options = range_schema[len("list("):-1].split("|")
        if range_options != list(RANGE_LABEL_TO_DIGIT):
            errors.append(
                f"schema.radar_range {range_options} != RANGE_LABEL_TO_DIGIT keys "
                f"{list(RANGE_LABEL_TO_DIGIT)}"
            )
    else:
        errors.append(f"schema.radar_range is not a list(...): {range_schema!r}")
    if config["options"].get("radar_range") not in RANGE_LABEL_TO_DIGIT:
        errors.append(
            f"options.radar_range default "
            f"{config['options'].get('radar_range')!r} is not a known range label."
        )

    # 4) Every station x every range must exist in RADAR_METADATA.
    for station in RADAR_STATIONS:
        for label, digit in RANGE_LABEL_TO_DIGIT.items():
            product_id = station["prefix"] + digit
            if product_id not in RADAR_METADATA:
                errors.append(
                    f"{station_label(station)} @ {label} -> {product_id} "
                    f"is missing from RADAR_METADATA."
                )

    if errors:
        print("Station picker is OUT OF SYNC:\n")
        for err in errors:
            print(f"  - {err}")
        print(
            "\nFix radar_metadata.py / config.json so all four sources agree "
            "(see bom-radar-loop/tools/check_station_sync.py)."
        )
        return 1

    print(
        f"Station picker in sync: {len(RADAR_STATIONS)} stations x "
        f"{len(RANGE_LABEL_TO_DIGIT)} ranges, all present in RADAR_METADATA."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
