"""Portable experiment bundles, integrity checks and independent ledger replay."""

import csv
import hashlib
import json
import platform
import re
import shutil
import tempfile
from pathlib import Path

import numpy as np

from . import __version__
from .data import load_csv, write_csv
from .engine import ExecutionConfig
from .evaluation import (
    ResearchConfig,
    baseline_spec,
    choose_candidate,
    evaluate_region,
    metrics,
    paired_block_interval,
    stress_suite,
)
from .spec import StrategySpec, load_specs, strict_json


def dump(path, value):
    Path(path).write_text(
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )


def read(path):
    return strict_json(Path(path).read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def code_fingerprint():
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def file_map(folder):
    root = Path(folder)
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"bundle contains a symbolic link: {path.name}")
        if path.is_file() and path != root / "manifest.json":
            files[path.relative_to(root).as_posix()] = sha(path)
    return files


def seal(folder, *, parent_hash=None):
    dump(
        Path(folder) / "manifest.json",
        {"schema_version": 1, "files": file_map(folder), "parent_plan_sha256": parent_hash},
    )


def _check_manifest(manifest):
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"schema_version", "files", "parent_plan_sha256"}
        or type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != 1
        or not isinstance(manifest["files"], dict)
    ):
        raise ValueError("expected schema 1 file manifest")


def verify_files(folder):
    folder = Path(folder)
    manifest_path = folder / "manifest.json"
    if manifest_path.is_symlink():
        raise ValueError("manifest must not be a symbolic link")
    expected = read(manifest_path)
    _check_manifest(expected)
    if expected["files"] != file_map(folder):
        raise ValueError(f"bundle content changed or files are missing: {folder.name}")
    return expected


class FreshDirectory:
    """Commit a complete directory by rename; retain existing valid outputs."""

    def __init__(self, destination):
        self.destination = Path(destination).absolute()
        self.temporary = None

    def __enter__(self):
        if self.destination.exists() or self.destination.is_symlink():
            raise ValueError(f"destination exists; choose a fresh directory: {self.destination}")
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        self.temporary = Path(tempfile.mkdtemp(prefix=".chronal-", dir=self.destination.parent))
        return self.temporary

    def __exit__(self, kind, value, traceback):
        if kind is None:
            # Refuse a destination created concurrently instead of replacing it.
            if self.destination.exists() or self.destination.is_symlink():
                shutil.rmtree(self.temporary)
                raise ValueError(f"destination appeared during the run: {self.destination}")
            self.temporary.rename(self.destination)
        elif self.temporary and self.temporary.exists():
            shutil.rmtree(self.temporary)


def _registry(data, specs, research):
    start, holdout_start = research.boundaries(len(data.close))
    if any(s.name == "equal" and s != baseline_spec() for s in specs):
        raise ValueError("the reserved equal baseline must match the built-in risk-matched baseline")
    if not any(s.name == "equal" for s in specs):
        specs = [baseline_spec(), *specs]
    if not 2 <= len(specs) <= 16 or len({s.name for s in specs}) != len(specs):
        raise ValueError("need 1–15 uniquely named candidates plus the baseline")
    if any(s.lookback >= research.train_size - research.gap - 3 for s in specs):
        raise ValueError("lookback is too long for the first training window")
    return start, holdout_start, specs


def _declaration(folder, data, specs, research, execution, start, holdout_start):
    return {
        "review_packet_version": 2,
        "schema_version": 1,
        "chronal_version": __version__,
        "code_sha256": code_fingerprint(),
        "data_fingerprint": data.fingerprint,
        "input_sha256": sha(folder / "input.csv"),
        "metadata_sha256": sha(folder / "metadata.json"),
        "candidate_sha256": sha(folder / "candidates.json"),
        "research": research.to_dict(),
        "execution": execution.to_dict(),
        "development_start": start,
        "holdout_start": holdout_start,
        "sessions": len(data.close),
        "assets": list(data.assets),
        "selection_rule": "highest development zero-risk-free-rate Sharpe; lexical tie break; undefined ranks last",
        "registered_candidates": len(specs) - 1,
        "environment": {"python": platform.python_version(), "numpy": np.__version__},
        "limitations": [
            "Local hashes detect changes relative to a manifest; they are not signatures or independent timestamps.",
            "The operator can inspect the input CSV or create another run. This is an explicit holdout boundary, not a tamper-proof vault.",
            "Candidate count covers this plan only. External and previous manual trials are not discovered automatically.",
            "Timestamp declarations and data provenance are supplied by the importer, not certified by Chronal.",
        ],
    }


def make_plan(data, specs, research, execution, destination):
    start, holdout_start, specs = _registry(data, specs, research)
    with FreshDirectory(destination) as folder:
        write_csv(data, folder / "input.csv")
        dump(folder / "metadata.json", dict(data.metadata))
        dump(folder / "candidates.json", [s.to_dict() for s in specs])
        plan = _declaration(folder, data, specs, research, execution, start, holdout_start)
        dump(folder / "plan.json", plan)
        seal(folder)
    return plan


def open_plan(folder):
    plan, data, specs, research, execution, _ = _load_plan(folder, reproduce=False)
    return plan, data, specs, research, execution


def _load_plan(folder, *, reproduce):
    root = Path(folder)
    if root.is_symlink() or (root / "manifest.json").is_symlink():
        raise ValueError("plan paths must not be symbolic links")
    # Root manifest intentionally covers only lock files, not later result directories.
    manifest = read(root / "manifest.json")
    expected_names = {"input.csv", "metadata.json", "candidates.json", "plan.json"}
    _check_manifest(manifest)
    if manifest["parent_plan_sha256"] is not None or set(manifest["files"]) != expected_names:
        raise ValueError("invalid plan manifest")
    for name, digest in manifest["files"].items():
        path = root / name
        if path.is_symlink() or sha(path) != digest:
            raise ValueError(f"plan input changed: {name}")
    plan = read(root / "plan.json")
    identity = _source(plan, reproduce=reproduce)
    data = load_csv(root / "input.csv", metadata=read(root / "metadata.json"))
    if data.fingerprint != plan["data_fingerprint"]:
        raise ValueError("semantic data fingerprint mismatch")
    specs = load_specs(root / "candidates.json")
    research = ResearchConfig(**plan["research"])
    execution = ExecutionConfig(**plan["execution"])
    start, boundary, registry = _registry(data, specs, research)
    if specs != registry:
        raise ValueError("candidate file is missing the registered baseline")
    expected = _declaration(root, data, specs, research, execution, start, boundary)
    expected.update(code_sha256=plan["code_sha256"], environment=plan["environment"])
    if reproduce and not identity["source_matches"] and "review_packet_version" not in plan:
        del expected["review_packet_version"]
    _compare(expected, plan, "plan", exact=True)
    return plan, data, specs, research, execution, identity


def validated_selection(root, plan, specs, *, payload=None):
    """Verify the selection's semantics, beyond its content hash."""
    root = Path(root)
    selection = read(root / "development" / "selection.json")
    if payload is None:
        payload = read(root / "development" / "results.json")
    registry = {spec.name: spec for spec in specs}
    if set(payload["results"]) != set(registry):
        raise ValueError("development candidate registry does not match the plan")
    expected = choose_candidate(payload["results"])
    if payload["stage"] != "development" or payload["winner"] != expected:
        raise ValueError("frozen selection does not match the development selection rule")
    _compare(
        _selection(sha(root / "plan.json"), registry[expected], plan),
        selection,
        "frozen selection",
        exact=True,
    )
    return registry[expected]


def csv_exports(folder, data, results):
    with (folder / "equity.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["strategy", "close_time", "equity", "cash"])
        for name in sorted(results):
            result = results[name]
            sim = result["simulation"]
            for index, equity, cash in zip(sim["indices"], sim["equity"], sim["cash"]):
                writer.writerow([name, str(data.close_time[index]) + "Z", equity, cash])
    with (folder / "fills.csv").open("w", newline="", encoding="utf-8") as handle:
        fields = [
            "strategy",
            "index",
            "asset",
            "quantity",
            "price",
            "reference_price",
            "commission",
            "signal_index",
            "signal_time",
            "fill_time",
            "cash_after",
        ]
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for name in sorted(results):
            result = results[name]
            for fill in result["simulation"]["fills"]:
                writer.writerow({"strategy": name, **fill})


def write_region(folder, plan, data, results, *, stage, winner, uncertainty, stress):
    from .report import render_report

    payload = {
        "schema_version": 1,
        "stage": stage,
        "dataset": dict(data.metadata),
        "assets": list(data.assets),
        "plan": plan,
        "winner": winner,
        "results": results,
        "uncertainty": uncertainty,
        "stress": stress,
        "dates": [str(value) + "Z" for value in data.close_time],
    }
    dump(folder / "results.json", payload)
    csv_exports(folder, data, results)
    (folder / "report.html").write_text(render_report(payload), encoding="utf-8")
    return payload


def _selection(digest, candidate, plan):
    return {"strategy": candidate.to_dict(), "plan_sha256": digest, "selection_rule": plan["selection_rule"]}


def _review_packet(plan_hash, data, specs, payload):
    """Project only registered development evidence. Metadata may include private notes."""
    start, stop = payload["plan"]["development_start"], len(data.close)
    results, winner = payload["results"], payload["winner"]
    stress, uncertainty = payload["stress"], payload["uncertainty"]
    return {
        "purpose": "Critique development evidence and propose bounded hypotheses for a NEW plan.",
        "instructions": [
            "Do not claim historical predictive skill from this synthetic demonstration.",
            "Consider cash, risk, turnover, selection bias and the equal baseline.",
            "Do not request credentials, call paid APIs or generate executable strategy code.",
            "Return a JSON list of StrategySpec objects. Hypotheses need a fresh chronological test.",
            "Holdout observations and holdout results are excluded from this packet.",
        ],
        "development_range": [str(data.close_time[start]), str(data.close_time[stop - 1])],
        "data_metadata": {},
        "plan_sha256": plan_hash,
        "candidate_metrics": {name: value["metrics"] for name, value in results.items()},
        "candidate_specs": [s.to_dict() for s in specs],
        "selected_candidate": winner,
        "stress": stress,
        "conditional_uncertainty": uncertainty,
        "allowed_kinds": ["equal_weight", "momentum", "trend", "ridge"],
        "fields": StrategySpec("example", "momentum").to_dict(),
        "provenance_note": "Record the model, date, prompt and unedited response alongside a new candidate file.",
    }


def run_development(root):
    root = Path(root)
    plan, data, specs, research, execution = open_plan(root)
    # Strictly truncate the evaluation input before the holdout.
    data = data.subset(plan["holdout_start"])
    start, stop = plan["development_start"], plan["holdout_start"]
    with FreshDirectory(root / "development") as folder:
        results = evaluate_region(data, specs, research, execution, start, stop)
        winner = choose_candidate(results)
        candidate = next(s for s in specs if s.name == winner)
        uncertainty = paired_block_interval(
            results[winner]["simulation"]["equity"],
            results["equal"]["simulation"]["equity"],
            execution.initial_cash,
            seed=research.seed,
        )
        stress = stress_suite(data, candidate, research, execution, start, stop)
        payload = write_region(
            folder,
            plan,
            data,
            results,
            stage="development",
            winner=winner,
            uncertainty=uncertainty,
            stress=stress,
        )
        digest = sha(root / "plan.json")
        dump(folder / "selection.json", _selection(digest, candidate, plan))
        dump(folder / "ai-review-packet.json", _review_packet(digest, data, specs, payload))
        seal(folder, parent_hash=sha(root / "plan.json"))
    return payload


def run_holdout(root):
    root = Path(root)
    plan, data, specs, research, execution = open_plan(root)
    # Recompute development evidence before accepting the frozen selection.
    verify_bundle(root, replay=True)
    manifest = verify_files(root / "development")
    if manifest["parent_plan_sha256"] != sha(root / "plan.json"):
        raise ValueError("development results belong to a different plan")
    candidate = validated_selection(root, plan, specs)
    start, stop = plan["holdout_start"], len(data.close)
    with FreshDirectory(root / "holdout") as folder:
        results = evaluate_region(data, [baseline_spec(), candidate], research, execution, start, stop)
        uncertainty = paired_block_interval(
            results[candidate.name]["simulation"]["equity"],
            results["equal"]["simulation"]["equity"],
            execution.initial_cash,
            seed=research.seed,
        )
        payload = write_region(
            folder,
            plan,
            data,
            results,
            stage="holdout",
            winner=candidate.name,
            uncertainty=uncertainty,
            stress={},
        )
        seal(folder, parent_hash=sha(root / "plan.json"))
    return payload


def check_ledger(data, simulation):
    """Reconstruct cash, quantities and equity from fills, without the simulator."""
    cash = simulation["initial_cash"]
    quantity = np.zeros(len(data.assets))
    by_index = {}
    total_fees = 0.0
    notional = 0.0
    for fill in simulation["fills"]:
        by_index.setdefault(fill["index"], []).append(fill)
    if set(by_index) - set(simulation["indices"]):
        raise ValueError("fill outside reported sessions")
    for index, equity, reported_cash, holdings in zip(
        simulation["indices"], simulation["equity"], simulation["cash"], simulation["positions"], strict=True
    ):
        for fill in by_index.get(index, []):
            a = data.assets.index(fill["asset"])
            cash -= fill["quantity"] * fill["price"] + fill["commission"]
            quantity[a] += fill["quantity"]
            total_fees += fill["commission"]
            notional += abs(fill["quantity"] * fill["price"])
            if not np.isclose(cash, fill["cash_after"], rtol=1e-10, atol=1e-6):
                raise ValueError("fill cash does not reconcile")
            if cash < -1e-6 or np.any(quantity < -1e-8):
                raise ValueError("ledger has negative cash or a short position")
            if fill["signal_index"] is not None and fill["signal_index"] >= index:
                raise ValueError("fill precedes its eligible session")
        expected = cash + float(quantity @ data.close[index])
        if not np.isclose(expected, equity, rtol=1e-10, atol=1e-6):
            raise ValueError("marked equity does not reconcile")
        if not np.isclose(cash, reported_cash, rtol=1e-10, atol=1e-6) or not np.allclose(quantity, holdings):
            raise ValueError("portfolio snapshot does not reconcile")
    if not np.isclose(total_fees, simulation["total_fees"]) or not np.isclose(
        notional, simulation["total_notional"]
    ):
        raise ValueError("aggregate trading costs or notional do not reconcile")


def verify_bundle(root, *, replay=False):
    """Strict verification always requires the recorded source and renderer."""
    return _check_bundle(Path(root), replay=replay, reproduce=False)


def reproduce_bundle(root, *, study_inputs=None):
    """Recompute saved evidence locally. Never open an unobserved holdout."""
    return _check_bundle(Path(root), replay=True, reproduce=True, study_inputs=study_inputs)


def _check_bundle(root, *, replay, reproduce, study_inputs=None):
    if (root / "registration.json").exists():
        if (root / "plan.json").exists():
            raise ValueError("ambiguous bundle contains both a run plan and a study registration")
        from .study import verify_study

        return verify_study(root, replay=replay, reproduce=reproduce, study_inputs=study_inputs)
    if study_inputs is not None:
        raise ValueError("--study-inputs is only valid for a synthetic study")
    plan, data, specs, research, execution, identity = _load_plan(root, reproduce=reproduce)
    details = {}
    plan_hash = sha(root / "plan.json")
    candidate = None
    if reproduce and not (root / "development").is_dir():
        raise ValueError("no recorded development results to reproduce")
    for stage in ("development", "holdout"):
        folder = root / stage
        if not folder.exists() and not folder.is_symlink():
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f"expected {stage} result directory")
        dev = stage == "development"
        manifest = verify_files(folder)
        required = {"results.json", "report.html", "equity.csv", "fills.csv"}
        if dev:
            required |= {"selection.json", "ai-review-packet.json"}
        if required != manifest["files"].keys():
            raise ValueError(f"{stage} file set differs at {min(required ^ manifest['files'].keys())}")
        if manifest["parent_plan_sha256"] != plan_hash:
            raise ValueError(f"{stage} plan link mismatch")
        payload = read(folder / "results.json")
        if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
            raise ValueError(f"{stage} result schema version differs")
        region = data.subset(plan["holdout_start"]) if dev else data
        start = plan["development_start"] if dev else plan["holdout_start"]
        if dev:
            candidate = validated_selection(root, plan, specs, payload=payload)
            expected = _review_packet(plan_hash, region, specs, payload)
            if "review_packet_version" not in plan:
                # Earlier versions copied every author-supplied metadata string.
                expected["data_metadata"] = dict(region.metadata)
            _compare(expected, read(folder / "ai-review-packet.json"), "ai-review-packet", exact=True)
        if candidate is None or payload["stage"] != stage or payload["winner"] != candidate.name:
            raise ValueError("result stage or winner does not match the frozen selection")
        _compare(plan, payload["plan"], f"{stage}.plan", exact=True)
        if (
            payload["dates"] != [str(value) + "Z" for value in region.close_time]
            or payload["assets"] != list(data.assets)
            or payload["dataset"] != dict(data.metadata)
        ):
            raise ValueError("report dates, assets or provenance differ from locked data")
        selected = specs if dev else [baseline_spec(), candidate]
        results = payload["results"]
        if set(results) != {s.name for s in selected}:
            raise ValueError(f"{stage} strategies differ from registration")
        if identity["source_matches"]:
            from .report import render_report

            if (folder / "report.html").read_text(encoding="utf-8") != render_report(payload):
                raise ValueError("report does not match the result record")
        _check_accounts(stage, region, start, selected, execution, results)
        _verify_csv(folder, region, results)
        if replay:
            _replay_region(region, start, selected, research, execution, candidate, payload)
        details[stage] = {
            "sessions": len(region.close) - start,
            "strategies": len(selected),
            "winner_return": results[candidate.name]["metrics"]["total_return"],
            "baseline_return": results["equal"]["metrics"]["total_return"],
            "winner_fills": len(results[candidate.name]["simulation"]["fills"]),
            "results_sha256": manifest["files"]["results.json"],
        }
    if reproduce:
        return {
            "kind": "current_source_reproduction",
            **identity,
            "plan_sha256": plan_hash,
            "data_fingerprint": data.fingerprint,
            "numerical_match": True,
            "selected": candidate.name,
            "reports": "regenerated" if identity["source_matches"] else "manifest hashes only",
            "review_packet": "includes original free-form metadata"
            if "review_packet_version" not in plan
            else "metadata withheld",
            "regions": details,
        }
    return {
        "valid": True,
        "ledger_checked": list(details),
        "replayed": list(details) if replay else [],
        "code_sha256": plan["code_sha256"],
        "data_fingerprint": data.fingerprint,
    }


def _check_accounts(stage, region, start, selected, execution, results):
    for spec in selected:
        value = results[spec.name]
        _compare(spec.to_dict(), value["spec"], f"{stage}.{spec.name}.spec", exact=True)
        sim = value["simulation"]
        _compare(list(range(start, len(region.close))), sim["indices"], f"{stage}.{spec.name}.indices")
        if sim["initial_cash"] != execution.initial_cash:
            raise ValueError("initial cash differs from plan")
        check_ledger(region, sim)
        measured = metrics(
            sim["equity"],
            execution.initial_cash,
            total_fees=sim["total_fees"],
            total_notional=sim["total_notional"],
        )
        _compare(measured, value["metrics"], f"{stage}.{spec.name}.metrics")


def _verify_csv(folder, region, results):
    with tempfile.TemporaryDirectory(prefix="chronal-csv-check-") as temporary:
        regenerated = Path(temporary)
        csv_exports(regenerated, region, results)
        for name in ("equity.csv", "fills.csv"):
            if (regenerated / name).read_text() != (folder / name).read_text():
                raise ValueError(f"CSV export does not match its result ledger: {name}")


def _replay_region(region, start, selected, research, execution, candidate, payload):
    stage = payload["stage"]
    dev = stage == "development"
    results = payload["results"]
    stop = len(region.close)
    actual = evaluate_region(region, selected, research, execution, start, stop)
    _compare(actual, results, f"{stage}.results")
    if dev and choose_candidate(actual) != candidate.name:
        raise ValueError("replayed selection differs")
    interval = paired_block_interval(
        actual[candidate.name]["simulation"]["equity"],
        actual["equal"]["simulation"]["equity"],
        execution.initial_cash,
        seed=research.seed,
    )
    _compare(interval, payload["uncertainty"], f"{stage}.uncertainty")
    stress = stress_suite(region, candidate, research, execution, start, stop) if dev else {}
    _compare(stress, payload["stress"], f"{stage}.stress")


def _compare(expected, recorded, path="result", *, exact=False):
    """Only recomputed floating point quantities have a tolerance."""
    if isinstance(expected, dict) and isinstance(recorded, dict):
        different = expected.keys() ^ recorded.keys()
        if different:
            raise ValueError(f"{path} fields differ at {min(different)}")
        for key in expected:
            _compare(expected[key], recorded[key], f"{path}.{key}", exact=exact)
    elif isinstance(expected, list) and isinstance(recorded, list):
        if len(expected) != len(recorded):
            raise ValueError(f"{path} lengths differ")
        for i, (x, y) in enumerate(zip(expected, recorded, strict=True)):
            _compare(x, y, f"{path}[{i}]", exact=exact)
    elif isinstance(expected, (float, np.floating)) and type(recorded) is float:
        tolerance = 0 if exact else 1e-8 + 1e-10 * abs(recorded)
        if not abs(expected - recorded) <= tolerance:
            raise ValueError(f"{path} values differ")
    elif type(expected) is not type(recorded) or expected != recorded:
        raise ValueError(f"{path} values or types differ")


def _source(record, *, reproduce):
    code = record["code_sha256"]
    if not isinstance(code, str) or re.fullmatch("[0-9a-f]{64}", code) is None:
        raise ValueError("invalid recorded source fingerprint")
    environment = record["environment"]
    if (
        not isinstance(environment, dict)
        or set(environment) != {"python", "numpy"}
        or not all(isinstance(value, str) and value.strip() for value in environment.values())
    ):
        raise ValueError("invalid recorded environment")
    current = code_fingerprint()
    if code != current and not reproduce:
        raise ValueError(
            "package source differs from the recorded source. Retain the original package for strict "
            "verification or use chronal reproduce RUN to compare the numbers under this source"
        )
    return {
        "recorded_code_sha256": code,
        "current_code_sha256": current,
        "source_matches": code == current,
        "recorded_environment": environment,
        "current_environment": {"python": platform.python_version(), "numpy": np.__version__},
    }
