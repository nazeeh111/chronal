"""An engineering study of selection fragility, not a market-performance benchmark."""

import csv
import platform
import re
from dataclasses import replace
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


FIELDS = ("open", "high", "low", "close", "volume")


def _read_inputs(path, registration):
    """Check the NPY 1.0 layout before reading the fixed-size numerical payload."""
    layout = (len(registration["seeds"]), len(FIELDS), registration["sessions"], 4)
    try:
        with Path(path).open("rb") as f:
            if np.lib.format.read_magic(f) != (1, 0):
                raise ValueError("expected NPY 1.0")
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(f)
            if shape != layout or fortran or dtype != np.dtype("<f8"):
                raise ValueError(f"expected C-order little-endian float64 {layout}")
            size = int(np.prod(layout)) * 8
            raw = f.read(size + 1)
            if len(raw) != size:
                raise ValueError(f"expected exactly {size} payload bytes")
    except (EOFError, ValueError, SyntaxError) as exc:
        raise ValueError(f"invalid study inputs: {exc}") from exc
    return np.frombuffer(raw, dtype="<f8").reshape(layout)


def _evaluate(registration, *, observations=None, inputs=None):
    research = ResearchConfig(**registration["research"])
    execution = ExecutionConfig(**registration["execution"])
    specs = default_specs()
    rows = []
    for i, seed in enumerate(registration["seeds"]):
        data = make_demo(seed=seed, sessions=registration["sessions"])
        if inputs is not None:
            data = replace(data, **dict(zip(FIELDS, inputs[i], strict=True)))
        if observations is not None and data.fingerprint != observations[i]["data_fingerprint"]:
            hint = (
                "check the supplied array and seed order"
                if inputs is not None
                else (
                    "regenerated values may differ across builds. For reproduction, use "
                    "--study-inputs with the matching preserved array"
                )
            )
            raise ValueError(f"study.observations[{i}].data_fingerprint differs for seed {seed}. {hint}")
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


MEASURES = (
    "development_excess_total_return",
    "holdout_excess_total_return",
    "development_return",
    "holdout_return",
    "holdout_baseline_return",
    "holdout_max_drawdown",
    "double_cost_development_return",
    "delayed_development_return",
)


def _check_rows(root, registration, results):
    if set(results) != {"registration", "observations", "summary"}:
        raise ValueError("expected just registration, observations and summary in study results")
    rows = results["observations"]
    seeds = registration["seeds"]
    if not isinstance(rows, list) or len(rows) != len(seeds):
        raise ValueError("expected observations for registered seeds")
    allowed = {s.name for s in default_specs()} - {"equal"}
    fields = {"seed", "data_fingerprint", "selected", *MEASURES}
    for seed, row in zip(seeds, rows, strict=True):
        if not isinstance(row, dict):
            raise ValueError(f"expected observation object for seed {seed}")
        if different := fields ^ row.keys():
            raise ValueError(f"study fields differ for seed {seed} at {min(different)}")
        _compare(seed, row["seed"], f"registered seeds, expected {seed}")
        fingerprint = row["data_fingerprint"]
        if not isinstance(fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", fingerprint):
            raise ValueError(f"invalid data_fingerprint for seed {seed}")
        for name in MEASURES:
            if type(row[name]) is not float:
                raise ValueError(f"expected a floating point value for {name} at seed {seed}")
        if not isinstance(row["selected"], str) or row["selected"] not in allowed:
            raise ValueError(f"study selection outside candidate registry for seed {seed}")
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


def verify_study(root, *, replay=False, reproduce=False, study_inputs=None):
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
    if study_inputs is not None and not reproduce:
        raise ValueError("preserved arrays are for reproduction only")
    if replay or reproduce:
        inputs = None if study_inputs is None else _read_inputs(study_inputs, recipe)
        rows = _evaluate(recipe, observations=results["observations"], inputs=inputs)
        _compare({"registration": recipe, "observations": rows, "summary": _summary(rows)}, results, "study")
    if reproduce:
        return {
            "kind": "current_source_study_reproduction",
            **identity,
            "numerical_match": True,
            "study_inputs": "regenerated" if study_inputs is None else "preserved array",
            "input_fingerprints_matched": len(seeds),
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
