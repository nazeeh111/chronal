import csv
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from chronal.artifacts import dump, read, seal, verify_bundle
from chronal.study import run_study


class StudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name) / "study"
        run_study(cls.root, replications=2, first_seed=100)

    def test_study_uses_the_same_integrity_and_replay_entrypoint(self):
        result = verify_bundle(self.root, replay=True)
        self.assertTrue(result["valid"])
        self.assertTrue(result["replayed"])
        self.assertEqual(result["replications"], 2)
        self.assertEqual(result["kind"], "synthetic_selection_study")

    def test_when_csv_agrees_with_json_the_observation_contract_still_applies(self):
        with patch("chronal.study._evaluate") as evaluate:
            self.assertTrue(verify_bundle(self.root)["valid"])
            for key, value in [
                ("development_return", None),
                ("delayed_development_return", False),
                ("data_fingerprint", False),
                ("data_fingerprint", "G" * 64),
                ("unknown_field", 1.5),
            ]:
                with self.subTest(field=key, value=value), tempfile.TemporaryDirectory() as folder:
                    copy = shutil.copytree(self.root, Path(folder) / "study")
                    study = read(copy / "results.json")
                    rows = study["observations"]
                    for row in rows:
                        if value is None:
                            del row[key]
                        else:
                            row[key] = value
                    dump(copy / "results.json", study)
                    with (copy / "observations.csv").open("w", newline="") as out:
                        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
                        writer.writeheader()
                        writer.writerows(rows)
                    seal(copy)
                    with self.assertRaisesRegex(ValueError, key):
                        verify_bundle(copy)
            evaluate.assert_not_called()

    def test_resealed_study_cannot_silently_omit_a_registered_seed(self):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "copy"
            shutil.copytree(self.root, copy)
            results = read(copy / "results.json")
            results["observations"].pop()
            dump(copy / "results.json", results)
            seal(copy)
            with self.assertRaisesRegex(ValueError, "registered seeds"):
                verify_bundle(copy, replay=True)


if __name__ == "__main__":
    unittest.main()
