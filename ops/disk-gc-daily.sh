#!/bin/sh
export PATH="/opt/homebrew/bin:$PATH:/usr/local/bin"
umask 077
exec python3 -IB -c '
import json, os, shutil, subprocess, sys, tempfile, time
from contextlib import suppress
from pathlib import Path

state = Path.home() / ".conductor"
state.mkdir(exist_ok=True)
root = Path(sys.argv[1]).resolve().parents[1]
log, report, status = (state / n for n in ("disk-gc-daily.log", "storage-report.json", "disk-gc-daily.state"))
configured = os.getenv("ORCA") or os.getenv("ORCA_CLI_COMMAND")
bundled = "/Applications/Orca.app/Contents/Resources/bin/orca"
orca = configured or (bundled if os.access(bundled, os.X_OK) else shutil.which("orca") or "orca")
env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}
env["ORCA"] = orca

def read_json(path, after=0):
    with suppress(OSError, ValueError):
        with path.open() as handle:
            if os.fstat(handle.fileno()).st_mtime_ns >= after:
                result = json.load(handle)
                return result if isinstance(result, dict) else {}
    return {}

def request(*args):
    with suppress(OSError, ValueError, subprocess.TimeoutExpired):
        p = subprocess.run([orca, "bot", "item", *args, "--environment", "local", "--json"],
                           env=env, capture_output=True, timeout=15, check=False)
        result = json.loads(p.stdout) if p.returncode == 0 else None
        if isinstance(result, dict) and result.get("ok") is True:
            return result
    return {}


with tempfile.TemporaryDirectory(prefix=".disk-gc-daily-", dir=state) as work:
    temp = Path(work)
    out = temp / "run.log"
    start = time.time_ns()
    with out.open("wb") as handle:
        rc = subprocess.run([sys.executable, "-IB", root / "bin/disk-gc", "sweep", "--apply"],
                            cwd=root, env=env, stdout=handle, stderr=subprocess.STDOUT).returncode
    if rc < 0:
        rc = 128 - rc
    warning = "Cảnh báo: ngân sách lưu trữ vừa đổi." in out.read_text(errors="replace").splitlines()
    with suppress(FileNotFoundError):
        log.replace(log.with_suffix(".log.1"))
    out.replace(log)
    info, saved = read_json(report, start), read_json(status)
    refused = next(iter(info.get("apply_refused", [])), "")
    error = next(iter(info.get("errors", [])), "").partition(":")[0]
    labels = {"owner approval required": "owner chưa duyệt cấu hình retention",
              "keep.tsv": "không đọc được keep.tsv", "durable Git": "không xác minh được kho Git bền",
              "open items": "không đọc được việc đang mở", "ledger": "không đọc được ledger",
              "processes": "không đọc được tiến trình", "workers": "không đọc được danh sách worker",
              "approval file": "tệp duyệt không hợp lệ", "invalid approval file": "tệp duyệt không hợp lệ"}
    reason = (labels.get(refused) or labels.get(error) or ("còn dữ liệu trong stage" if info.get("stage_leftovers") else
              "quét lỗi hoặc bị từ chối; xem log")) if rc else "ngân sách lưu trữ vừa đổi"
    if rc and warning:
        reason += "; ngân sách lưu trữ vừa đổi"
    gib = info.get("summary", {}).get("removed_bytes", 0) / 1024**3
    event = [rc, reason, gib] if rc or warning else saved.get("pending")
    last, pending = saved.get("sent") if event else None, None
    if event and event[:2] != last:
        pending = event
        item = request("show", "273").get("result", {}).get("item", {})
        if str(item.get("number")) == "273" and isinstance(st := item.get("status"), str) and st and st != "needs_you":
            msg = temp / "comment"
            msg.write_text("Disk-gc hằng ngày: mã {}; đã xóa {:.3f} GiB — {}. Báo cáo: ~/.conductor/storage-report.json."
                           .format(event[0], event[2], event[1]))
            if request("comment", "273", "--text-file", str(msg)):
                last, pending = event[:2], None
    next_status = {"sent": last, "pending": pending}
    if next_status != saved and (saved or event):
        (temp / "state").write_text(json.dumps(next_status))
        (temp / "state").replace(status)
    sys.exit(rc)
' "$0"
