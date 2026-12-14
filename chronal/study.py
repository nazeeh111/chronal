"""An engineering study of selection fragility, not a market-performance benchmark."""

import csv
import platform
from pathlib import Path

import numpy as np

from .artifacts import FreshDirectory, _compare, _source, code_fingerprint, dump, read, seal, verify_files
from .data import make_demo
from .engine import ExecutionConfig
from .evaluation import ResearchConfig, baseline_spec, choose_candidate, evaluate_region, stress_suite
from .spec import default_specs, integer


def _recipe(replications, first_seed):
    integer(replications, "replications", 2, 64)
    integer(first_seed, "first_seed", 0, 2**32 - 65)
    research, execution = ResearchConfig(), ExecutionConfig()
    specs = default_specs()
    return {
        "question": "How does the development-selected candidate compare with a fixed baseline on unseen synthetic sessions?",
        "hypothesis_status": "prospective engineering demonstration; not an alpha or novelty claim",
        "seeds": list(range(first_seed, first_seed + replications)),
        "sessions": 756,
        "research": research.to_dict(),
        "execution": execution.to_dict(),
        "candidates": [spec.to_dict() for spec in specs],
        "code_sha256": code_fingerprint(),
        "environment": {"python": platform.python_version(), "numpy": np.__version__},
        "primary_observation": "selected minus baseline total return on holdout; descriptive across fixed synthetic generator seeds",
        "limitations": "Not real markets. Replications share one hand-designed generator. No external timestamp or search-history enforcement.",
    }


def _evaluate(registration):
    research = ResearchConfig(**registration["research"])
    execution = ExecutionConfig(**registration["execution"])
    specs = default_specs()
    rows = []
    for seed in registration["seeds"]:
        data = make_demo(seed=seed, sessions=registration["sessions"])
        start, boundary = research.boundaries(len(data.close))
        dev_data = data.subset(boundary)
        development = evaluate_region(dev_data, specs, research, execution, start, boundary)
        name = choose_candidate(development)
        winner = next(spec for spec in specs if spec.name == name)
        holdout = evaluate_region(
            data, [baseline_spec(), winner], research, execution, boundary, len(data.close)
        )
        stress = stress_suite(dev_data, winner, research, execution, start, boundary)
        rows.append(
            {
                "seed": seed,
                "data_fingerprint": data.fingerprint,
                "selected": name,
                "development_excess_total_return": development[name]["metrics"]["total_return"]
                - development["equal"]["metrics"]["total_return"],
                "holdout_excess_total_return": holdout[name]["metrics"]["total_return"]
                - holdout["equal"]["metrics"]["total_return"],
                "development_return": development[name]["metrics"]["total_return"],
                "holdout_return": holdout[name]["metrics"]["total_return"],
                "holdout_baseline_return": holdout["equal"]["metrics"]["total_return"],
                "holdout_max_drawdown": holdout[name]["metrics"]["max_drawdown"],
                "double_cost_development_return": stress["double_cost"]["metrics"]["total_return"],
                "delayed_development_return": stress["one_session_delay"]["metrics"]["total_return"],
            }
        )
    return rows


def run_study(destination, *, replications=12, first_seed=100):
    registration = _recipe(replications, first_seed)
    with FreshDirectory(destination) as folder:
        # Save the recipe before observing any results. No adaptive seed selection.
        dump(folder / "registration.json", registration)
        rows = _evaluate(registration)
        result = {"registration": registration, "observations": rows, "summary": _summary(rows)}
        dump(folder / "results.json", result)
        with (folder / "observations.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        seal(folder)
    return result["summary"]


def _summary(rows):
    excess = np.array([row["holdout_excess_total_return"] for row in rows])
    return {
        "replications": len(rows),
        "positive_holdout_excess_count": int(np.sum(excess > 0)),
        "mean_holdout_excess_total_return": float(excess.mean()),
        "sd_holdout_excess_total_return": float(excess.std(ddof=1)),
        "minimum_holdout_excess_total_return": float(excess.min()),
        "maximum_holdout_excess_total_return": float(excess.max()),
        "interpretation": "Descriptive simulation outcomes, not statistical proof of an investable edge.",
    }


def _check_rows(root, registration, results):
    rows = results["observations"]
    seeds = registration["seeds"]
    _compare(seeds, [row["seed"] for row in rows], "observations for registered seeds")
    allowed = {s.name for s in default_specs()} - {"equal"}
    for row in rows:
        for name, value in row.items():
            if name.endswith(("_return", "_drawdown")) and type(value) is not float:
                raise ValueError(f"expected a number for {name}")
        if row["selected"] not in allowed:
            raise ValueError("study selection outside candidate registry")
        excess = row["holdout_return"] - row["holdout_baseline_return"]
        _compare(excess, row["holdout_excess_total_return"], "holdout excess", exact=True)
    _compare(_summary(rows), results["summary"], "study summary")
    # Compare against the archived JSON, so a different local floating point
    # environment cannot make a corrupt CSV look like numerical drift.
    with (root / "observations.csv").open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        fields = next(reader, [])
        if not fields or len(set(fields)) != len(fields):
            raise ValueError("study CSV needs distinct column names")
        for row in rows:
            cells = next(reader, [])
            if row.keys() != set(fields) or cells != [str(row[k]) for k in fields]:
                raise ValueError(f"study CSV differs for seed {row['seed']}")
        if next(reader, None) is not None:
            raise ValueError("study CSV has extra observations")


def verify_study(root, *, replay=False, reproduce=False):
    """A numerical reproduction compares every registered seed under the loaded source."""
    root = Path(root)
    manifest = verify_files(root)
    if manifest["parent_plan_sha256"] is not None or set(manifest["files"]) != {
        "observations.csv",
        "results.json",
        "registration.json",
    }:
        raise ValueError("expected one complete synthetic selection study")
    registration = read(root / "registration.json")
    identity = _source(registration, reproduce=reproduce)
    results = read(root / "results.json")
    _compare(registration, results["registration"], "study registration", exact=True)
    seeds = registration["seeds"]
    if not isinstance(seeds, list) or not seeds:
        raise ValueError("expected registered seeds")
    recipe = _recipe(len(seeds), seeds[0])
    for key in ("environment", "code_sha256"):
        recipe[key] = registration[key]
    _compare(recipe, registration, "study recipe", exact=True)
    _check_rows(root, registration, results)
    if replay or reproduce:
        rows = _evaluate(recipe)
        _compare({"registration": recipe, "observations": rows, "summary": _summary(rows)}, results, "study")
    if reproduce:
        return {
            "kind": "current_source_study_reproduction",
            **identity,
            "numerical_match": True,
            "results_sha256": manifest["files"]["results.json"],
            "seeds": seeds,
            "summary": results["summary"],
        }
    return {
        "valid": True,
        "kind": "synthetic_selection_study",
        "replications": len(seeds),
        "replayed": replay,
        "code_sha256": registration["code_sha256"],
    }
