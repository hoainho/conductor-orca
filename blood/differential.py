"""Seeded v9 vs native property tests. No live lookups or process launches."""
from concurrent.futures import ThreadPoolExecutor
import importlib
import importlib.util
from itertools import product
import json
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[1]


def load(name, root):
    pkg = root / "conductor_orca"
    spec = importlib.util.spec_from_file_location(name, pkg / "__init__.py", submodule_search_locations=[str(pkg)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    for sub in ("scope", "quota", "routing", "report", "policy", "ledger", "glue", "observer", "pack", "session_report",
                "disk_gc", "install", "alias", "dispatch", "otel"):
        importlib.import_module(f"{name}.{sub}")
    return module


def scopes(ref, native, rng):
    def generate(alphabet):
        return "".join(rng.choices(alphabet, k=rng.randint(0, 14)))

    paths = ["", "a", "a/b", "a//b", "a/../b", "./x", "...", "a/", "../a", " ", "\n",
             "\0", "\udcfe", "a/🗺/b", "/x", "//x", r"a\.txt", "a/é/b", "a/é/b", "a/b/c", "a/b\nc"]
    paths.extend(generate("aabb.///?[]\n🌐漢é") for _ in range(90))
    pats = ["*", "**", "a/**/b", "a/***/b", "a/**/**/b", "**/b", "**/?", "**/*.*", "a/?/b",
            "a?**/b", "a/**b", "a\\b", "a/**", "", "a//", ".", "..", "  ", "\u200b", "\udcfe"]
    pats += [chr(i) for i in range(0x110000) if chr(i).isspace()]
    groups = [[p] for p in pats] + [[], ["**", "../x"], ["", ""], ["**", "x/"]]
    groups.extend([generate("aaabb.*?***//[]\né漢")] for _ in range(500))
    for entries in groups:
        bad, outside = native.scope.evaluate(entries, paths)
        assert bad == ref.scope.invalid(entries), entries
        expected = [p for p in paths if not ref.scope.matches(p, entries)]
        assert outside == expected, (entries, expected, outside)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(lambda _: native.scope.matches("a/漢/🗺", ["a/**/?"]), range(256)))
    print("scope", len(groups)*len(paths), "pairs plus 256 threaded calls")


def reports(ref, native):
    fixtures = ROOT / "tests/fixtures"
    report = json.loads((fixtures / "worker-report.json").read_text())
    task = ref.report.load_yaml(fixtures / "task-spec.yaml")
    count = 0
    for level, status, red, green, duplicate in product(
            ("unit", "visual"), (None, "met", "not_met", "unverified"), (None, -1, 0, 1), (None, 0, 1), (0, 1)):
        task["criteria"][0]["level"] = level
        row = dict(id="C1", status=status)
        for key, value in (("red", red), ("green", green)):
            if value is not None:
                row[key] = dict(cmd="x", exit=value)
        report["criteria"] = [row]*(1+duplicate) if status else []
        assert native.report.check_report(report, task) == ref.report.check_report(report, task)
        count += 1
    print("report criteria", count)


def decisions(ref, native, rng):
    rules = ref.quota.load_rules(ROOT / "config/routing-rules.json")
    count = 0
    for left, used, reserve, floor, seat in product(
            (0, 1e-9, .01, .05, .149999998, .149999999, .15, .150000001, .2, 1),
            (None, .8, .849999998, .849999999, .85, 1), (False, True), (None, 0, .05, .15, .2), (False, True)):
        row = dict(left=left, window_5h_used=used)
        if seat:
            row["credential_id"] = 1
        args = (row, {"exhaustion_mode": reserve}, rules, floor)
        assert native.quota._row_hard(*args) == ref.quota._row_hard(*args)
        pools = {"anthropic": dict(accounts=[dict(row, id="one", label="A")], left=left)}
        assert native.quota.alert_reading(pools, rules) == ref.quota.alert_reading(pools, rules)
        count += 1
    print("hard limit and alert", count, "each")
    count = 0
    for tier, send, ctx, bits in product(("S", "M", "L"), (0, 2), (0, 272001), range(16)):
        tags = [v for i, v in enumerate(("hard", "ui", "algorithm", "cross_module_refactor")) if bits & (1 << i)]
        task = dict(role="implement", tier=tier, context_tokens=ctx, send_backs=send, tags=tags)
        assert native.routing.default_route(task, rules) == ref.routing.default_route(task, rules)
        count += 1
    print("routing", count)
    for i in range(1000):
        rows = [(rng.choice([0., -.5, -.1, -1., float("nan")]), rng.choice([100., 101., float("inf")]), j, j)
                for j in range(1+i%13)]
        ordered = i % 2
        expected = sorted(rows, key=(lambda r: r[2]) if ordered else (lambda r: r[:3]))[0][3]
        assert native._blood.pick(rows, ordered) == expected
    print("ranking", 1000)


def contracts(ref, native):
    for flags in product((0, 1), repeat=5):
        allowed, known, capable, mini, chore = flags
        profile = dict(status="active", providers_allowed=["a", "minimax-code"] if allowed else [])
        name, role = ("minimax-code" if mini else "a"), ("chore" if chore else "plan")
        table = {name: dict(allowed_roles=[role] if capable else [])} if known else {}
        args = ("test", profile, dict(roles={role: ""}, providers=table), dict(modelRoles={role: name+"/x"}))
        reference, actual = [], []
        ref.policy._role_routes(*args, reference)
        native.policy._role_routes(*args, actual)
        assert reference == actual
    print("policy", 32)

    def check(module, current, row):
        try:
            return module.ledger._check_result(current, row)
        except module.ledger.LedgerError as e:
            return str(e)
    for present, line, same, identical in product((0, 1), (None, 3, 4), (0, 1), (0, 1)):
        current = (3, dict(outcome="accepted", result_evidence="test:a")) if present else None
        row = dict(replaces_line=line, outcome="accepted" if same else "failed",
                   result_evidence="test:a" if identical else "review:b")
        assert check(ref, current, row) == check(native, current, row)
    print("ledger result preconditions", 24)


def streams(ref, native, rng):
    from unittest.mock import patch

    for i in range(1000):
        text = "".join(rng.choices('[]{}"\\\\a漢🗺\udcff', k=i%120))
        limit = i%13 - 1
        assert ref.glue.json_depth_ok(text, limit) == native.glue.json_depth_ok(text, limit)
        times = sorted(rng.random()*100000 for _ in range(i%50))
        actual = native._blood.gaps(times, 900)
        assert actual == sum(b-a for a,b in zip(times,times[1:]) if b-a > 900)
    print("JSON depth and session gaps", 1000, "each")

    for i in range(100):
        cands = [dict(title="漢", text="đ"*rng.randint(1, 60), ref=str(n),
                      kind=rng.choice(ref.pack.SECTIONS)[0]) for n in range(30)]
        scores = [rng.choice([.1, .5, .75, .9]) for _ in cands] if i%2 else None
        args = ("header", cands, scores, rng.randint(100, 2500), "note")
        assert ref.pack.render(*args) == native.pack.render(*args)
    print("pack rendering", 100)

    counts = [0,1,2,511,512,513,1023,1024,1025,8192]
    for harness in ("claude", "omp"):
        keys = ref.observer.COUNTS[harness].values()
        for size in counts:
            rows = []
            for n in range(size):
                values = {k: rng.choice([-1, True, None, 0, 1, 2**53, 2**53-1]) for k in keys}
                rows.append(((str(rng.randint(1, 3)), "fixture", None), values,
                             dict(reason="fixture") if n%2 else None))
            def compute(module):
                with patch.object(module.observer, "_usage_rows", return_value=rows):
                    return module.observer.usage_summary(harness, ["mock"], None)
            assert json.dumps(compute(ref)) == json.dumps(compute(native))
    print("observer aggregate", 2*len(counts))

    for name, args in (("scope", (b"x", b"", 1, 1)), ("scope", (b"\xff"*4,b"",1,1)),
                       ("usage", (b"abc", 1)), ("pick", (b"", False)), ("evidence", (b"a",)),
                       ("alert", (b"bad", 0., 0., 0.)), ("gaps", (b"a", 1.))):
        try:
            getattr(native._native, name)(*args)
        except RuntimeError:
            continue
        raise AssertionError(f"malformed ABI call succeeded: {name}")
    print("malformed ABI refusals", 7)


def local(ref, native, rng):
    from contextlib import ExitStack
    from unittest.mock import patch

    def status(pkg, raw):
        try:
            return pkg.disk_gc.status_paths(raw)
        except pkg.disk_gc.Unverified as exc:
            return str(exc)

    status_flags = (b" A", b" M", b"??", b"R ", b" C", b"UA", b"AA", b"DD", b"RR", b"zz")
    for i in range(3000):
        raw = b"".join(rng.choice(status_flags) + b" " + rng.randbytes(rng.randint(0,20)) + b"\0"
                       for _ in range(i % 9))
        if i % 4 == 1:
            raw = raw[:-1]
        if i % 4 == 2:
            raw += rng.choice((b"\0", b"abc\0", b"x\0", b"a b\0"))
        assert status(ref, raw) == status(native, raw), raw
    print("binary Git status", 3000)

    import re
    for i in range(1000):
        name = "".join(rng.choices("abcde-_01234ABC🌐\n\udcff", k=i%9))
        ok = native._native.profile(name.encode("utf-8", "surrogatepass")) == 1
        assert ok == bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name))
    print("profile names", 1000)

    for flags in product((False, True), repeat=7):
        deps = [dict(fixture=a, overridden=b) for a,b in zip(flags[:3],flags[3:6])]
        assert ref.install.routing_mode(deps, flags[-1]) == native.install.routing_mode(deps, flags[-1])

    def plan(pkg, values):
        mod = pkg.install
        desired, owned, have, ours = [], {}, {}, set()
        for i, (exists, directory, kind, recorded, trusted, link, same) in enumerate(values):
            key = mod.TOOLKIT_LINK if link else 'entry'+str(i)
            desired.append(dict(path=key, kind="dir" if directory else "file"))
            have[key] = dict(kind=kind) if exists else None
            if recorded:
                owned[key] = [dict(kind=kind)]
            if trusted:
                ours.add(key)
        with ExitStack() as stack:
            for name, action in [("_safe_join", lambda t,k: k), ("_state", have.get),
                                 ("_ours", lambda k,h,c: k in ours), ("_same", lambda h,e: same)]:
                stack.enter_context(patch.object(mod, name, action))
            try:
                return mod.plan_actions(None, desired, owned, {})
            except mod.Refused as exc:
                return str(exc)
    cases = list(product((0,1),(0,1),("dir","file","symlink"),(0,1),(0,1),(0,1),(0,1)))
    for case in cases:
        assert plan(ref, [case]) == plan(native, [case])
    print("installer modes", 128, "plan checks", len(cases))


def transports(ref, native, rng):
    import io
    from contextlib import redirect_stdout

    for i in range(10000):
        prefix = rng.choice(("ssh://", "https://", "", "ssh://user@", "user@", "://"))
        url = prefix+"".join(rng.choices("a//:@.β🗺\n\t\udcfe\xa0 :_", k=i%35))
        assert ref.alias.parse_ssh_host(url) == native.alias.parse_ssh_host(url), repr(url)
    print("SSH host parsing", 10000)

    def decide(pkg, route, status):
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                result = pkg.dispatch._accept_route(route, status, "route text")
            except pkg.dispatch.DispatchError as error:
                result = (str(error), error.code, error.route, error.output, error.gpt_out)
        return result, output.getvalue()

    model = ref.dispatch.model_route
    statuses = (0,1,2,3,4,11,99)
    routes = [None, {}, "bad"]
    for role, reasons, escalation, owner in product(("review","verify","implement"), ([], ["x","y"], [model.CONTEXT_LIMIT]),
                                                   ([], ["cross_family_impossible"], [model.REPAIR_LIMIT]), (False, True)):
        routes.append(dict(role=role, refusal_reasons=reasons, escalation_reasons=escalation,
                           escalate_to="owner" if owner else "none"))
    for status, route in product(statuses, routes):
        assert decide(ref, route, status) == decide(native, route, status)
    print("dispatch route and error streams", len(statuses)*len(routes))

    for i in range(500):
        values = ["漢đ", None, True, False, i, -i, 2**90, 1.5, float("nan"), [], {}, ("x",1), "a"*(i%150)]
        attrs = {"β"*j: rng.choice(values) for j in range(i%20)}
        if i < 8:
            attrs["boundary"] = "a"*(16384-i)
        args = ("fixture", attrs, "test", 1, 2**63, "ok" if i%2 else "error", b"a"*16, b"b"*8)
        assert ref.otel._payload(*args) == native.otel._payload(*args)
    print("OTLP byte payloads", 500)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    reference = load("reference", ROOT)
    candidate = load("candidate", Path(sys.argv[1]).resolve())
    randomizer = random.Random(502)
    scopes(reference, candidate, randomizer)
    reports(reference, candidate)
    decisions(reference, candidate, randomizer)
    contracts(reference, candidate)
    streams(reference, candidate, randomizer)
    local(reference, candidate, randomizer)
    transports(reference, candidate, randomizer)
