"""Check transactional ordering and inject a host exception at each I/O boundary."""
from pathlib import Path
import sys
from unittest.mock import patch
from subprocess import CompletedProcess

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
from conductor_orca import _native, report


def exercise(mode, expected, outcomes, status=0):
    trace = expected.split()
    for fail_at in range(len(trace) + 1):
        seen = []
        failure = OSError("fixture interrupted")

        def operation(op, text, i, j):
            label = op + (":" + text if text else "")
            if op == "claim":
                label += str(i)
            seen.append(label)
            if len(seen) == fail_at + 1:
                raise failure
            return outcomes.get(label, 0)
        try:
            actual = _native.workflow(mode, operation)
        except OSError as exc:
            assert exc is failure and fail_at < len(trace)
        else:
            assert fail_at == len(trace) and actual == status, (mode,actual)
        assert seen == trace[:fail_at+1], (mode,fail_at,seen)
    return len(trace)


def batch():
    argv = ["git", "-C", "repo", "cat-file", "--batch", "-Z"]
    for data in [b"", b"abc blob 3\0x", b"abc blob -1\0", b"abc blob 2\0xx\0extra", b"unframed\0"]:
        with patch("subprocess.run",return_value=CompletedProcess(argv, 0, data)) as process:
            try:
                report._originals("repo","HEAD",["name"])
            except ValueError:
                pass
            else:
                raise AssertionError(data)
            process.assert_called_once_with(argv,input=b"HEAD:name\0",capture_output=True)
    with patch("subprocess.run", return_value=CompletedProcess(argv,0,b"abc blob 3\0a\0c\0HEAD:b missing\0")):
        assert report._originals("repo","HEAD",["a\n","b"]) == [b"a\0c",None]
    with patch("subprocess.run",return_value=CompletedProcess(argv,1,b"",b"fixture")):
        try:
            report._originals("repo","HEAD",["name"])
        except ValueError as exc:
            assert str(exc) == "git cat-file failed: fixture"
        else:
            raise AssertionError("unexpected Git success")
    print("Git batch codec cases",7)


if __name__ == "__main__":
    cases = [
        (8, "reading print_only lock read_state interrupted recover history carry:low carry:window_5h_high "
            "names incomplete previous_exhaustion signature first unchanged message sending idempotency "
            "save:in_flight deliver save:current uncertain",
         dict(reading=1, interrupted=1, history=1, incomplete=1, sending=1, deliver=3), 5),
        (8, "reading print_only lock read_state interrupted history signature first unchanged message "
            "sending idempotency save:in_flight deliver save:previous", dict(reading=1,sending=1,deliver=2),5),
        (9, "resolve credentials pools grants dry lock clock reading state measure valid_grants decide "
            "persist notify deliver", dict(notify=1)),
        (9, "resolve credentials pools grants dry clock reading state measure valid_grants decide", dict(dry=1)),
        (18, "journal environment launch duration summary stopped seat_stop quota row:quota exit append span "
             "replay_notice", dict(journal=1,stopped=1,quota=1,append=1)),
        (18, "journal environment launch duration summary stopped quota aborted failed row:succeeded exit append",
         dict(journal=1),2),
        (21, "handoff_mode invalid_credential invalid_running handoff", dict(handoff_mode=1)),
        (21, "handoff_mode recovery_mode invalid_item recover", dict(recovery_mode=1)),
        (22, "claims claim0 claim1 receipt index", dict(claims=2)),
        (28, "validate plan apply commit", dict(apply=1)),
        (27, "resolve conflict prepare write permissions print", dict(resolve=1)),
        (29, "record write", {}),
    ]
    total = sum(exercise(*case) for case in cases)
    print("complete paths",len(cases),"injected failures",total)
    batch()
