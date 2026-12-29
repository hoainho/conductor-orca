#!/bin/sh
export PATH="/opt/homebrew/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}:/usr/local/bin"
umask 077
exec python3 -IB -c '
import fcntl, json, os, shutil, signal, subprocess, sys, tempfile, time
from contextlib import suppress
from pathlib import Path
script = Path(sys.argv[1]).resolve()
(state := Path.home() / ".conductor").mkdir(exist_ok=True)
child_fd = os.environ.pop("DISK_GC_DAILY_FD", None)
fd = int(child_fd) if child_fd else os.open(state / "disk-gc-daily.state", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
run = sys.argv[2:] == ["run"]
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    if not run: print("Disk-gc hằng ngày: lượt trước vẫn chưa xong.")
    sys.exit(int(run))
control = os.fdopen(fd, "r+")
control.seek(0)
try:
    old = json.loads(control.read() or "{}")
except ValueError: old = None
if not isinstance(old, dict): old = {"running": True}
def save(**value):
    control.seek(0)
    json.dump(value, control, ensure_ascii=False)
    control.truncate()
    control.flush()
    os.fsync(fd)
sent = old.get("sent")
if not run:
    issue = [1, "lượt trước bị ngắt trước khi ghi kết quả"] if old.get("running") else old.get("issue")
    alert = bool(issue and issue != sent)
    save(running=True, sent=issue if alert else sent)
    subprocess.Popen(["/bin/sh", script, "run"], env=os.environ | {"DISK_GC_DAILY_FD": str(fd)}, pass_fds=(fd,),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    if alert:
        print("Disk-gc hằng ngày: mã {} — {}.".format(*issue))
    sys.exit(0 if alert else 1)
save(running=True, pid=os.getpid(), sent=sent)
child, interrupted = None, 0
def forward(sig, frame):
    global interrupted
    interrupted = sig
    if child is not None and child.poll() is None:
        with suppress(ProcessLookupError):
            os.killpg(child.pid, sig)
for sig in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, forward)
for path in state.glob(".disk-gc-daily-????????"):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
log, report = state / "disk-gc-daily.log", state / "storage-report.json"
env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}
bundled = "/Applications/Orca.app/Contents/Resources/bin/orca"
env["ORCA"] = os.getenv("ORCA") or os.getenv("ORCA_CLI_COMMAND") or (bundled if os.access(bundled, os.X_OK) else "orca")
with tempfile.TemporaryDirectory(prefix=".disk-gc-daily-", dir=state) as work:
    start = time.time_ns()
    with (out := Path(work) / "run.log").open("wb") as handle:
        child = subprocess.Popen([sys.executable, "-IB", script.parents[1] / "bin/disk-gc", "sweep", "--apply"],
                                 env=env, stdout=handle, stderr=subprocess.STDOUT, start_new_session=True, pass_fds=(fd,))
        if interrupted:
            forward(interrupted, None)
        rc = child.wait()
    warning = "Cảnh báo: ngân sách lưu trữ vừa đổi." in out.read_text(errors="replace").splitlines()
    if log.exists():
        log.replace(log.with_suffix(".log.1"))
    out.replace(log)
    info = {}
    with suppress(OSError, ValueError):
        with report.open() as handle:
            if os.fstat(handle.fileno()).st_mtime_ns >= start:
                info = json.load(handle)
    refused = [entry for entry in info.get("apply_refused", []) if entry != "required observation unavailable"]
    sources = set(refused or [error.partition(":")[0] for error in info.get("errors", [])])
    labels = {"owner approval required": "owner chưa duyệt cấu hình retention", "keep.tsv": "không đọc được keep.tsv",
              "workers": "không đọc được worker", "open items": "không đọc được việc",
              "processes": "không đọc được tiến trình", "ledger": "không đọc được ledger"}
rc = 128 + (interrupted or -rc) if interrupted or rc < 0 else rc
details = "; ".join(label for key, label in labels.items() if key in sources)
reason = ("lượt quét bị ngắt" if interrupted else details or ("còn dữ liệu trong stage" if info.get("stage_leftovers")
          else "quét lỗi hoặc bị từ chối; xem log và báo cáo")) if rc else ""
reason = "; ".join(filter(None, (reason, "ngân sách lưu trữ vừa đổi" if warning else "",
                   "còn đơn vị để lại lượt sau" if info.get("deferred_units") else "",
                   "không đọc được một số kho Git bền" if info.get("durable_unavailable") else "")))
save(running=False, exit=rc, issue=[rc, reason] if reason else None, sent=sent if reason else None)
sys.exit(rc)
' "$0" "$@"
