"""Pack one batch per call, preserving Python Unicode and numeric semantics."""
from array import array
from . import _native
from ._native import implement, policy, result


def _words(values):
    words = array("I")
    for value in values:
        words.append(len(value))
        words.extend(map(ord, value))
    return words.tobytes()


def scope(entries, paths):
    return _native.scope(_words(entries), _words(paths), len(entries), len(entries)+len(paths))


def _exit(run):
    value = (run or {}).get("exit")
    return 0 if value is None else 1 if value == 0 else 2


def evidence(criteria, reports):
    rows = array("B")
    for criterion in criteria:
        item = reports.get(criterion["id"], {})
        status = 0 if not item else 2 if item.get("status") == "met" else 1
        rows.extend((criterion.get("level") == "unit", status, _exit(item.get("red")), _exit(item.get("green"))))
    return _native.evidence(rows.tobytes())


def alert(accounts, reserve, trigger, epsilon):
    rows = array("d")
    for row in accounts:
        short = row.get("window_5h_used")
        rows.extend((row["left"], float("nan") if short is None else short))
    return iter(_native.alert(rows.tobytes(), reserve, trigger, epsilon))


def pick(eligible, ordered):
    # NaNs are not totally ordered. Preserve v9 stable-sort behavior for malformed usage.
    if any(v != v for row in eligible for v in row[:2]):
        return (eligible[0] if ordered else sorted(eligible, key=lambda row: row[:3])[0])[3]
    rows = array("d", (v for row in eligible for v in row[:2]))
    return eligible[_native.pick(rows.tobytes(), ordered)][3]


def hard_limit(row, trigger, reserve, floor, epsilon):
    short = row["window_5h_used"]
    code = _native.hard_limit(row["left"], float("nan") if short is None else short, trigger, reserve,
                        reserve if floor is None else floor, "credential_id" in row, epsilon)
    return (None, "window_5h", "weekly_reserve")[code - 1]


def depth(text, limit):
    limit = min(len(text)+1, max(-len(text)-1, limit))
    return _native.depth(text.encode("utf-8", "surrogatepass"), limit) == 1


def budget(costs, remaining):
    sizes = array("Q", costs)
    return _native.budget(sizes.tobytes(), min(sum(sizes), max(0, remaining)))


def gaps(times, idle):
    return sum(array("d", _native.gaps(array("d", times).tobytes(), idle)))


def summarize(rows, fields):
    # Chunk-local route numbers keep the last identity across chunk boundaries.
    totals = {}
    last, signal, switches = ("", "", None), None, 0
    routes, prior, values = {}, 0, array("Q")

    def flush():
        stats = array("Q", _native.usage(values.tobytes(), prior))
        for i, name in enumerate(fields, 1):
            if name in totals:
                totals[name] += stats[i]
        return stats[0]

    for route, usage, signal in rows:
        last = route
        values.append(routes.setdefault(route, len(routes)+1))
        for public, key in fields.items():
            value = usage.get(key)
            if type(value) is int and 0 <= value < (1 << 53):
                totals.setdefault(public, 0)
                values.append(value)
            else:
                values.append(1 << 53)
        if len(values) == 2560:
            switches += flush()
            values = array("Q")
            routes, prior = {last: 1}, 1
    if values:
        switches += flush()
    return dict(model_actual=last[0], provider=last[1], account=last[2],
                tokens=totals or None, route_switches=switches, **(signal or {}))
