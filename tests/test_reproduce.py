"""Source comparison, pre-holdout handoff and typed historical claims."""

import contextlib
from dataclasses import replace
import io
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from chronal.artifacts import (
    _compare,
    code_fingerprint,
    dump,
    file_map,
    make_plan,
    read,
    reproduce_bundle,
    run_development,
    run_holdout,
    seal,
    sha,
    verify_bundle,
)
from chronal.cli import main
from chronal.data import make_demo
from chronal.engine import ExecutionConfig
from chronal.evaluation import ResearchConfig, evaluate_region
from chronal.spec import StrategySpec

REPO = Path(__file__).resolve().parents[1]


class ReproductionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        cls.development = cls.folder / "source"
        data = replace(make_demo(seed=31, sessions=303), metadata={"notes": "Private holdout annotation"})
        make_plan(
            data,
            [StrategySpec("ridge20", "ridge")],
            ResearchConfig(train_size=100, test_size=30, holdout_size=60),
            ExecutionConfig(),
            cls.development,
        )
        run_development(cls.development)

    def copy(self, source):
        root = Path(tempfile.mkdtemp(dir=self.folder)) / "run"
        return shutil.copytree(source, root)

    def test_only_existing_development_is_recomputed(self):
        root = self.development
        before = file_map(root)
        packet = read(root / "development/ai-review-packet.json")
        self.assertEqual(packet["data_metadata"], {})
        self.assertNotIn("Private holdout", str(packet))
        with patch("chronal.artifacts.evaluate_region", wraps=evaluate_region) as evaluate:
            result = reproduce_bundle(root)
        self.assertEqual(list(result["regions"]), ["development"])
        self.assertTrue(result["source_matches"])
        self.assertEqual(result["reports"], "regenerated")
        self.assertEqual(evaluate.call_count, 1)
        self.assertEqual(len(evaluate.call_args.args[0].close), 243)
        self.assertFalse((root / "holdout").exists())
        self.assertEqual(file_map(root), before)

    def test_changed_packet_never_advances_to_the_holdout(self):
        changes = {
            "selected_candidate": "equal",
            "unexpected_holdout": True,
            "candidate_metrics": {},
            "development_range": ["a", "b"],
            "missing": None,
        }
        for key, value in changes.items():
            with self.subTest(key=key):
                root = self.copy(self.development)
                path = root / "development/ai-review-packet.json"
                if key == "missing":
                    path.unlink()
                else:
                    packet = read(path)
                    packet[key] = value
                    dump(path, packet)
                seal(path.parent, parent_hash=sha(root / "plan.json"))
                with patch("chronal.artifacts.evaluate_region") as evaluate:
                    for check in (verify_bundle, reproduce_bundle, run_holdout):
                        with self.assertRaisesRegex(ValueError, "ai-review-packet"):
                            check(root)
                    evaluate.assert_not_called()
                self.assertFalse((root / "holdout").exists())

    def test_historical_source_and_current_results_stay_distinct(self):
        root = REPO / "docs/presentation/worked-run"
        original = file_map(root)
        with self.assertRaisesRegex(ValueError, "source differs"):
            verify_bundle(root, replay=True)
        result = reproduce_bundle(root)
        self.assertFalse(result["source_matches"])
        self.assertEqual(result["recorded_code_sha256"], read(root / "plan.json")["code_sha256"])
        self.assertEqual(result["current_code_sha256"], code_fingerprint())
        self.assertEqual(result["reports"], "manifest hashes only")
        self.assertEqual(result["selected"], "trend60")
        holdout = result["regions"]["holdout"]
        self.assertEqual((holdout["sessions"], holdout["winner_fills"]), (126, 27))
        self.assertAlmostEqual(holdout["winner_return"], -0.014609501613753961)
        self.assertEqual(file_map(root), original)

    def test_old_source_still_requires_the_whole_recipe_and_ledger(self):
        for file, field, bad in [
            ("plan.json", "holdout_start", 631),
            ("plan.json", "registered_candidates", 3),
            ("development/results.json", "uncertainty", {}),
        ]:
            with self.subTest(field=field):
                root = self.copy(REPO / "examples/demo")
                p = root / file
                obj = read(p)
                obj[field] = bad
                dump(p, obj)
                if p.parent == root:
                    manifest = read(root / "manifest.json")
                    manifest["files"][p.name] = sha(p)
                    dump(root / "manifest.json", manifest)
                else:
                    seal(p.parent, parent_hash=sha(root / "plan.json"))
                with self.assertRaisesRegex(ValueError, field):
                    reproduce_bundle(root)

    def test_study_summary_and_csv_are_checked_before_a_replay(self):
        for control in ("count", "bool", "csv", "missing_seed", "bad_settings"):
            with self.subTest(control=control):
                root = self.copy(REPO / "examples/selection-study")
                p = root / "results.json"
                v = read(p)
                if control == "csv":
                    csv = root / "observations.csv"
                    csv.write_text(csv.read_text().replace("ridge20", "equal", 1))
                elif control == "missing_seed":
                    v["observations"].pop()
                elif control == "bad_settings":
                    v["registration"]["sessions"] = 800
                    dump(root / "registration.json", v["registration"])
                else:
                    v["summary"]["positive_holdout_excess_count"] = 99 if control == "count" else True
                dump(p, v)
                seal(root)
                with patch("chronal.study._evaluate") as fn, self.assertRaises(ValueError):
                    reproduce_bundle(root)
                fn.assert_not_called()

    def test_preserved_inputs_are_exact_and_limited_to_studies(self):
        root = REPO / "examples/selection-study"
        original = REPO / "examples/selection-inputs.npy"
        with self.assertRaisesRegex(ValueError, "only valid for a synthetic study"):
            reproduce_bundle(self.development, study_inputs=original)
        changed = self.folder / "changed.npy"
        array = np.load(original, allow_pickle=False)
        self.assertEqual(array.shape, (12, 5, 756, 4))
        # A one-ULP change in volume still changes the recorded input identity.
        array[0, 4, 0, 0] = np.nextafter(array[0, 4, 0, 0], np.inf)
        with patch("chronal.study.evaluate_region") as evaluate:
            for bad in [array, array[::-1], array[1:], array.astype("float32")]:
                np.save(changed, bad, allow_pickle=False)
                with self.assertRaisesRegex(ValueError, "seed 100|invalid study inputs"):
                    reproduce_bundle(root, study_inputs=changed)
            raw = original.read_bytes()
            for bad in (raw[:-1], raw + b"x", b""):
                changed.write_bytes(bad)
                with self.assertRaisesRegex(ValueError, "invalid study inputs"):
                    reproduce_bundle(root, study_inputs=changed)
            evaluate.assert_not_called()

    def test_incompatible_schema_refuses_cleanly(self):
        root = self.copy(self.development)
        doc = read(root / "manifest.json")
        doc["schema_version"] = True
        dump(root / "manifest.json", doc)
        with (
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(["reproduce", str(root)]), 2)
        self.assertFalse(out.getvalue())
        self.assertNotIn("Traceback", error.getvalue())
        self.assertIn("manifest", error.getvalue())

    def test_integral_and_boolean_fields_never_use_float_tolerance(self):
        for bad in (1.0, True):
            with self.assertRaisesRegex(ValueError, "nested"):
                _compare({"nested": [1]}, {"nested": [bad]})
        _compare(1.0, 1.0 + 1e-9)
        with self.assertRaises(ValueError):
            _compare(1.0, 1.0 + 1e-9, exact=True)
