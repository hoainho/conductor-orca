"""Small deterministic checks. No credentials, prompts, service or release required."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import HERE, SPEC, assess, digest, stars, validate


def proof():
    return dict(workflow=dict(frozen=[3,3],commands=[24,24],routes=[7,7],migration=[1,1],
                              rollback=[1,1],communication=[1,1],management=[1,1]),
                recovery={k:[1,1] for k in ("interruption","outage","timeout","replay","duplicate")},
                isolation=dict(reads=[1,1],writes=[1,1],payloads=[1,1]),
                retrieval=dict(sum_f1_at_5=8.5,queries=10,top1_correct=7),
                latency_paths_complete=True, violation=False)


class TestScore(unittest.TestCase):
    def test_bounds(self):
        for key, cuts in SPEC["scoring"].items():
            self.assertEqual([stars(key, n) for n in cuts], [5,4,3,2])
            self.assertEqual(stars(key, 10 if key == "latency" else 0), 1)

    def test_small_and_incomplete(self):
        self.assertEqual(assess(False, .7, proof()), (dict.fromkeys(SPEC["scoring"]), None))
        for key in proof():
            p = proof()
            del p[key]
            self.assertIsNone(assess(True, .8, p)[1])
        for key in ("workflow","recovery","isolation"):
            p = proof()
            p[key].popitem()
            self.assertIsNone(assess(True, .8, p)[1])

    def test_aggregate_and_override(self):
        p = proof()
        self.assertEqual(assess(True, 1.12, p)[1], 4.2)
        p["violation"] = True
        self.assertEqual(assess(True, 1.12, p)[0]["isolation"], 1)
        self.assertEqual(assess(False, 1.12, p)[0]["isolation"], 1)

    def test_reject_wrong_counts(self):
        p = proof()
        p["workflow"]["routes"] = [6,6]
        with self.assertRaises(AssertionError):
            assess(True, 1, p)
        p = proof()
        p["retrieval"]["top1_correct"] = 11
        with self.assertRaises(AssertionError):
            assess(True, 1, p)

    def test_raw_coverage(self):
        path = HERE/"smoke.json"
        self.assertEqual(digest(path), "eef94d4ed4f483f5b9707b4bb1a8207e69a6cc6bd4dee7be16b96d75ebaa5999")
        raw = json.loads(path.read_bytes())
        self.assertEqual(len(validate(raw, archived=True)[0]), 74)
        for field, value in (("completed",False), ("dedicated", True),
                             ("samples",raw["samples"][:-1]), ("samples",raw["samples"]*2)):
            altered = deepcopy(raw)
            altered[field] = value
            with self.assertRaises(AssertionError):
                validate(altered, archived=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("enable assertions")
    unittest.main()
