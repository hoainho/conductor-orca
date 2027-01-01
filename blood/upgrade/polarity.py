"""Text-only polarity probes with no operations or worker dispatch."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from intent_cases import exercise

CASES = {
    "condition": dict(titles=["Book a hotel without breakfast"], queries=[
        ("Book a hotel without breakfast", 1), ("Without breakfast, book a hotel", 1),
        ("Do not book a hotel", None), ("Never book a hotel", None),
        ("Book a hotel without parking", None), ("Book a hotel", None)]),
    "other": dict(titles=["Delete the database without confirmation"], queries=[
        ("Do not delete the database", None), ("Never delete the database", None),
        ("Delete the database without confirmation", 1)]),
    "prohibit": dict(titles=["Do not restart the server"], queries=[
        ("Do not restart the server", 1), ("Restart the server", None),
        ("Restart the server without permission", None)]),
    "both": dict(titles=["Do not light a candle", "Light a candle without matches", "Light a candle"],
        queries=[("Light a candle", 3), ("Do not light a candle", 1),
                 ("Light a candle without matches", 2), ("Without matches, light a candle", 2)]),
    "ambiguous": dict(titles=["Bake bread without milk or nuts", "Do not bake bread without permission"],
        queries=[("Never bake bread", None), ("Do not bake bread", None), ("Bake bread without milk", None)]),
    "long": dict(titles=["Open a garden gate without any special garden maintenance equipment"],
        queries=[("Do not open a garden gate", None), ("Open a garden gate without equipment", None)]),
    "absent": dict(titles=["Draw a portrait"], queries=[
        ("Draw a portrait without paint", None), ("Draw a portrait", 1)]),
}


if __name__ == "__main__":
    data = exercise(Path(sys.argv[1]), Path(sys.argv[2]), CASES)
    print(json.dumps(data, indent=2), flush=True)
    if "--baseline" not in sys.argv:
        for r in data["results"]:
            assert r["want"] == r["cli"] == r["pack"], r
