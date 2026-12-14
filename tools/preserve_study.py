"""Capture exact synthetic OHLCV panels on a build that reproduces their registered fingerprints."""

import argparse
from pathlib import Path

import numpy as np

from chronal.artifacts import read, verify_files
from chronal.data import make_demo
from chronal.study import FIELDS, _recipe


def preserve(root, destination):
    if destination.resolve().is_relative_to(root.resolve()):
        raise ValueError("choose a new output path outside the study directory")
    manifest = verify_files(root)
    if set(manifest["files"]) != {"results.json", "registration.json", "observations.csv"}:
        raise ValueError("expected a complete synthetic study")
    registration = read(root / "registration.json")
    seeds = registration["seeds"]
    recipe = _recipe(len(seeds), seeds[0])
    if seeds != recipe["seeds"] or registration["sessions"] != recipe["sessions"]:
        raise ValueError("unexpected seeds or session count")
    panels = []
    rows = read(root / "results.json")["observations"]
    for seed, row in zip(seeds, rows, strict=True):
        data = make_demo(seed=seed, sessions=recipe["sessions"])
        if seed != row["seed"] or data.fingerprint != row["data_fingerprint"]:
            raise ValueError(f"seed {seed} did not reproduce here. Use the original numerical build")
        panels.append([getattr(data, key) for key in FIELDS])
    with destination.open("xb") as out:
        np.lib.format.write_array(out, np.array(panels, dtype="<f8"), version=(1, 0), allow_pickle=False)
    print(f"Matched and saved {len(panels)} synthetic panels to {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("destination", type=Path, help="new .npy file outside the original study")
    args = parser.parse_args()
    try:
        preserve(args.study, args.destination)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        parser.error(str(exc))
