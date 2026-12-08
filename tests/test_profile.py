from pathlib import Path
import tempfile
import unittest

from leafprofile.catalog import Store
from leafprofile.desk import Desk, DeskError
from leafprofile.features import describe
from leafprofile.geometry import DrawingError, parse_sketch
from leafprofile.matcher import OfflineMatcher, Reference
from leafprofile.samples import references, trials


def drawing(key):
    return next(item["sketch"] for item in trials() if item["id"] == key)


class GeometryTests(unittest.TestCase):
    def test_rotated_translated_scaled_has_same_descriptors(self):
        sketch = drawing("frost")

        def transform(points):
            return [[381 - 2 * y, 115 + 2 * x] for x, y in points]

        moved = {**sketch, "outline": transform(sketch["outline"]),
                 "veins": [{**stroke, "points": transform(stroke["points"])} for stroke in sketch["veins"]]}
        a, b = (describe(parse_sketch(obj)) for obj in (sketch, moved))
        for channel in a.groups:
            for left, right in zip(a.groups[channel], b.groups[channel], strict=True):
                self.assertAlmostEqual(left, right, places=10)
        for left, right in zip(a.evidence["proportion"]["sections"], b.evidence["proportion"]["sections"]):
            for p, q in zip(transform(left), right, strict=True):
                for wanted, actual in zip(p, q, strict=True):
                    self.assertAlmostEqual(wanted, actual)

    def test_non_simple_outline_rejected(self):
        sketch = {"outline": [[0, 0], [2, 2], [0, 2], [2, 0], [3, 0], [3, -1], [2, -2], [0, -1]],
                  "base": 0, "tip": 4}
        with self.assertRaises(DrawingError):
            parse_sketch(sketch)

    def test_optional_veins_and_nonfinite_coordinates(self):
        raw = drawing("no-veins")
        self.assertIsNone(describe(parse_sketch(raw)).groups["veins"])
        raw["outline"][0][0] = float("inf")
        with self.assertRaises(DrawingError):
            parse_sketch(raw)


class MatcherTests(unittest.TestCase):
    def test_distinct_rejection_reasons(self):
        model = OfflineMatcher()
        refs = [Reference(**ref) for ref in references()]
        subject = describe(parse_sketch(drawing("needle")))
        hits = model.rank(subject, refs)
        self.assertEqual("suggested", hits["state"])
        self.assertEqual("reed", hits["suggested"])
        self.assertEqual("outside", model.rank(describe(parse_sketch(drawing("outside"))), refs)["state"])
        clone = Reference("clone", "fan", "对照试片", refs[0].sketch)
        candidates = model.rank(describe(parse_sketch(refs[0].sketch)), [refs[0], clone])
        self.assertEqual("ambiguous", candidates["state"])
        self.assertIsNone(candidates["suggested"])
        self.assertEqual(0, candidates["gap"])
        self.assertEqual("empty", model.rank(subject, [])["state"])

    def test_evidence_marks_only_shared_channels(self):
        query = describe(parse_sketch(drawing("no-veins")))
        result = OfflineMatcher().rank(query, [Reference(**ref) for ref in references()])
        for candidate in result["candidates"]:
            parts = candidate["parts"]
            self.assertFalse(parts["veins"]["used"])
            self.assertIsNone(parts["veins"]["distance"])
            self.assertTrue(parts["proportion"]["used"])
            self.assertEqual(7, len(parts["proportion"]["query"]["sections"]))
            self.assertEqual(2, len(parts["margin"]["reference"]["sections"]))
            expected = (parts["proportion"]["distance"] * .50 + parts["margin"]["distance"] * .25) / .75
            self.assertAlmostEqual(candidate["distance"], expected)


class DeskTests(unittest.TestCase):
    def test_enrollment_rerun_and_reopen_keep_initial_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.sqlite3"
            desk = Desk(Store(path))
            case = desk.submit(drawing("outside"), "巡展试片")
            case_id = case["id"]
            initial = case["verdicts"][0]
            added = desk.enroll(case_id, "fan", "馆员已确认")
            self.assertTrue(added["added"])
            self.assertFalse(desk.enroll(case_id, "fan", None)["added"])
            with self.assertRaises(DeskError) as conflict:
                desk.enroll(case_id, "heart", None)
            self.assertEqual(409, conflict.exception.status)
            reopened = Desk(Store(path)).rerun(case_id)
            current = next(row for row in reopened["verdicts"] if row["id"] == reopened["active_verdict"])
            self.assertEqual("fan", current["result"]["suggested"])
            self.assertEqual(0, current["result"]["candidates"][0]["distance"])
            self.assertIn(added["reference"]["id"], current["reference_ids"])
            self.assertNotIn(added["reference"]["id"], initial["reference_ids"])
            self.assertIn(initial, reopened["verdicts"])

    def test_replaceable_adapter_receives_extracted_profile_and_reference_snapshot(self):
        class TestAdapter:
            def rank(self, profile, refs):
                return {"area": profile.groups["proportion"][0], "ids": [r.id for r in refs]}

        with tempfile.TemporaryDirectory() as temp:
            desk = Desk(Store(Path(temp) / "test.sqlite3"), TestAdapter())
            result = desk.submit(drawing("needle"), None)["verdicts"][0]["result"]
            self.assertGreater(result["area"], 0)
            self.assertEqual(len(result["ids"]), 8)


class CabinetScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.desk = Desk(Store(Path(self.temp.name) / "test.sqlite3"))
        cabinets = self.desk.bootstrap()["cabinets"]
        self.cabinet_a, self.cabinet_b = (cabinet["id"] for cabinet in cabinets)
        self.refs_a = {ref["id"] for ref in cabinets[0]["refs"]}
        self.refs_b = {ref["id"] for ref in cabinets[1]["refs"]}

    def test_scope_uses_only_each_cabinet_own_references_under_shared_taxon(self):
        case = self.desk.submit(drawing("needle"), "巡展试片", scope=[self.cabinet_a])
        verdict_a = case["verdicts"][0]
        self.assertEqual(set(verdict_a["reference_ids"]), self.refs_a)
        verdict_b = self.desk.rerun(case["id"], [self.cabinet_b])["verdicts"][0]
        self.assertEqual(set(verdict_b["reference_ids"]), self.refs_b)
        # The shared taxon name resolves to a different original drawing per cabinet.
        self.assertNotEqual(verdict_a["result"]["candidates"][0]["reference_id"],
                            verdict_b["result"]["candidates"][0]["reference_id"])
        self.assertEqual(verdict_a["result"]["candidates"][0]["taxon"],
                         verdict_b["result"]["candidates"][0]["taxon"])
        self.assertEqual(verdict_a["scope"]["cabinets"][0]["id"], self.cabinet_a)

    def test_cabinet_without_close_enough_reference_still_rejects(self):
        outside = self.desk.submit(drawing("outside"), "库外宽形", scope=[self.cabinet_b])
        verdict = outside["verdicts"][0]
        self.assertEqual("outside", verdict["result"]["state"])
        self.assertIsNone(verdict["result"]["suggested"])
        self.assertEqual(set(verdict["reference_ids"]), self.refs_b)

    def test_empty_cabinet_is_rejected_as_empty_scope(self):
        new_id = self.desk.create_cabinet("临时空柜")["cabinet"]["id"]
        verdict = self.desk.submit(drawing("needle"), "空柜试片", scope=[new_id])["verdicts"][0]
        self.assertEqual("empty", verdict["result"]["state"])
        self.assertEqual([], verdict["reference_ids"])
        self.assertEqual("临时空柜", verdict["scope"]["cabinets"][0]["title"])

    def test_missing_or_malformed_scope_is_rejected(self):
        case = self.desk.submit(drawing("needle"), "试片")
        with self.assertRaises(DeskError) as missing:
            self.desk.rerun(case["id"], ["cabinet-gone"])
        self.assertEqual(404, missing.exception.status)
        with self.assertRaises(DeskError):
            self.desk.rerun(case["id"], "cabinet-a")
        with self.assertRaises(DeskError):
            self.desk.rerun(case["id"], [123])

    def test_no_scope_defaults_to_whole_library(self):
        verdict = self.desk.submit(drawing("needle"), "全馆试片")["verdicts"][0]
        self.assertEqual({"mode": "all", "cabinets": []}, verdict["scope"])
        self.assertEqual(8, len(verdict["reference_ids"]))

    def test_roster_changes_never_alter_saved_judgement_scope(self):
        case = self.desk.submit(drawing("needle"), "巡展试片", scope=[self.cabinet_a])
        original = case["verdicts"][0]
        original_title = original["scope"]["cabinets"][0]["title"]
        original_ids = list(original["reference_ids"])
        # Rename, move a reference out, and finally remove the cabinet.
        self.desk.rename_cabinet(self.cabinet_a, "改名后的主题柜")
        self.desk.set_membership(self.cabinet_a, "reed-1", False)
        self.desk.remove_cabinet(self.cabinet_a)
        reloaded = Desk(Store(Path(self.temp.name) / "test.sqlite3")).load(case["id"])
        saved = reloaded["verdicts"][-1]
        self.assertEqual(original_title, saved["scope"]["cabinets"][0]["title"])
        self.assertEqual(original_ids, saved["reference_ids"])
        self.assertEqual(8, len(self.desk.bootstrap()["references"]))

    def test_membership_and_multi_cabinet_scope(self):
        self.desk.set_membership(self.cabinet_b, "reed-1", True)
        cards = {card["id"]: card for card in self.desk.bootstrap()["cabinets"]}
        self.assertIn("reed-1", {ref["id"] for ref in cards[self.cabinet_b]["refs"]})
        verdict = self.desk.submit(
            drawing("needle"), "两柜合判",
            scope=[self.cabinet_a, self.cabinet_b])["verdicts"][0]
        # Union of both rosters, deduplicated.
        expected = self.refs_a | self.refs_b | {"reed-1"}
        self.assertEqual(expected, set(verdict["reference_ids"]))
        self.assertEqual(2, len(verdict["scope"]["cabinets"]))
        self.desk.set_membership(self.cabinet_b, "reed-1", False)

    def test_legacy_verdict_without_scope_column_reports_library_scope(self):
        # Simulate rows written by the pre-cabinet schema, then migrate on reopen.
        case_id = self.desk.submit(drawing("needle"), "旧库试片")["id"]
        with self.desk.store.connection() as db:
            db.execute("UPDATE verdicts SET scope = NULL")
        reloaded = Desk(Store(Path(self.temp.name) / "test.sqlite3"))
        for verdict in reloaded.load(case_id)["verdicts"]:
            self.assertEqual("all", verdict["scope"]["mode"])
