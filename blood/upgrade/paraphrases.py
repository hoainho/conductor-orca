"""Synthetic semantic regression. Exercise the actual release on both orders and after restart."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from intent_cases import exercise

# No shared content words between the intended English pairs. Keep separate
# negative controls, action-only overlap and opposing clauses.
FAMILIES = {
    "care": dict(titles=["Schedule a dental appointment", "Reserve a hotel room", "Feed the puppy"],
        queries=[("book a visit to the dentist", 1), ("arrange overnight lodging", 2),
                 ("give the young dog food", 3), ("schedule a board meeting", None),
                 ("book a flight to the coast", None), ("opinion about global warming", None)]),
    "outdoors": dict(titles=["Navigate a mountain trail", "Repair a leaking roof", "Prepare a seafood dinner"],
        queries=[("hike up the hill", 1), ("fix rain dripping through the ceiling", 2),
                 ("cook fish for supper", 3), ("repair a torn backpack", None),
                 ("prepare a wedding toast", None), ("satellite weather forecasts", None)]),
    "study": dict(titles=["Write a newspaper article", "Study for a mathematics exam", "Train for a marathon"],
        queries=[("compose a story for the press", 1), ("revise before the algebra test", 2),
                 ("practice long distance running", 3), ("cost of electricity", None),
                 ("write a birthday card", None), ("study the history of dance", None)]),
    "tools": dict(titles=["Replace a flat tire", "Photograph the sunrise", "Purchase a used automobile"],
        queries=[("swap the punctured wheel", 1), ("take pictures at dawn", 2),
                 ("buy a second hand car", 3), ("fix a flat screen television", None),
                 ("replace the wallpaper", None), ("visit the city museum", None)]),
    "small": dict(titles=["Build a wooden fence"],
        queries=[("construct a timber barrier", 1), ("build a mobile app", None),
                 ("read a detective novel", None), ("open a savings account", None)]),
    "scope": dict(titles=["Polish a silver ring", "Arrange flowers in a vase"],
        queries=[("polish a silver ring, not flowers", 1), ("not the ring, but arrange flowers", 2),
                 ("do not polish a silver ring", None), ("arrange flowers without a vase", None)]),
    "tie": dict(titles=["Restore an ancient sculpture", "Restore an ancient sculpture"],
        queries=[("repair an old statue", None), ("restore an ancient sculpture", None)]),
    "cross": dict(titles=["Translate a foreign novel", "Water the lawn"],
        queries=[("dịch sách văn học nước ngoài", 1), ("tưới nước cho bãi cỏ", 2),
                 ("tưới cây trên lawn", 2), ("tìm đường đến bưu điện", None)]),
}


def document(topic, fact):
    return dict(kind="document", topic=topic, fact=fact, approved=True)


DOCUMENTS = {
    "single": dict(documents=True, titles=[document("storage", "requirements")], queries=[
        ("How should storage work", 1), ("Storage requirements", 1),
        ("Storage", 1), ("Document storage requirements", 1),
        ("Storage policy", None), ("Storage limitations", None),
        ("storage of fresh vegetables", None), ("diplomatic relations", None)]),
    "several": dict(documents=True, titles=[document("scheduling", "procedure"),
                                               document("permissions", "policy"),
                                               document("quota", "requirements")], queries=[
        ("Scheduling procedure", 1), ("How should permissions work", 2),
        ("Document permissions policy", 2), ("Quota requirements", 3),
        ("How does scheduling work", 1), ("Quota policy", None),
        ("Requirements", None), ("Scheduling a music festival", None)])
}


def run():
    report = exercise(Path(sys.argv[1]), Path(sys.argv[2]), DOCUMENTS if "--documents" in sys.argv else FAMILIES)
    print(json.dumps(report, indent=2), flush=True)
    seen = {}
    for row in report["results"]:
        key = row["group"], row["index"]
        assert row["cli"] == seen.setdefault(key, row["cli"])
        assert row["cli"] == row["pack"]
        if "--baseline" not in sys.argv:
            assert row["cli"] in (None, row["want"]), key
            if "--documents" in sys.argv:
                assert row["cli"] == row["want"], key
    if "--baseline" not in sys.argv and "--documents" not in sys.argv:
        # Require measurable gain above the frozen 12/18 and zero false accepts.
        assert sum(v is not None for v in seen.values()) > 12


if __name__ == "__main__":
    run()
