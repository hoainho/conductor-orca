"""Render scorecard schema v1 JSON as compact Markdown for a private Orca Item."""
import html
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone


NO_DATA = "chưa có dữ liệu"
PROFILES = (
    ("personal", "Cá nhân"),
    ("playpark", "Playpark"),
    ("smartosc", "SmartOSC"),
)
ROLE_LABELS = {
    "implement": "Lập trình",
    "debug": "Sửa lỗi",
    "mechanical": "Tác vụ cơ học",
    "chore": "Bảo trì",
    "review": "Review",
    "verify": "Xác minh",
    "design": "Thiết kế",
}


def _object(value):
    return value if isinstance(value, dict) else {}


def _display_name(value):
    """A policy-provided bot name rendered as one escaped, plain-text line."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    if not value:
        return None
    value = html.escape(value, quote=False)
    return re.sub(r"([\\`*_\[\]{}()#+.!|>\-])", r"\\\1", value)


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _decimal(value, digits=2):
    value = _number(value)
    if value is None:
        return NO_DATA
    text = ("%%.%df" % digits) % value
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return (text or "0").replace(".", ",")


def _count(value):
    value = _number(value)
    return NO_DATA if value is None else _decimal(value, 0)


def _tokens(value):
    value = _number(value)
    if value is None:
        return NO_DATA
    return ("{:,.0f}".format(value)).replace(",", ".")


def _percent(value):
    value = _number(value)
    return NO_DATA if value is None else _decimal(value * 100, 1) + "%"


def _duration(value):
    value = _number(value)
    if value is None:
        return NO_DATA
    if abs(value) < 3600:
        return _decimal(value / 60, 1) + " phút"
    return _decimal(value / 3600, 1) + " giờ"


def _delta(value, kind="number"):
    value = _number(value)
    if value is None:
        return ""
    sign = "+" if value > 0 else ""
    if kind == "percent":
        text = _decimal(value * 100, 1) + " đ.%"
    elif kind == "duration":
        text = _duration(abs(value))
        if value < 0:
            text = "-" + text
        elif value > 0:
            text = "+" + text
        return " · Δ " + text
    else:
        text = sign + _decimal(value)
    return " · Δ " + text


def _parse_time(value, field):
    if not isinstance(value, str):
        raise ValueError("%s phải là thời gian ISO" % field)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("%s không phải thời gian ISO hợp lệ" % field) from exc
    if parsed.tzinfo is None:
        raise ValueError("%s phải có múi giờ" % field)
    return parsed


def _clock(value):
    offset = value.strftime("%z")
    zone = "UTC" if offset == "+0000" else "UTC%s:%s" % (offset[:3], offset[3:])
    return value.strftime("%d/%m/%Y %H:%M") + " " + zone


def _window_label(seconds):
    if seconds % 86400 == 0:
        return "%s ngày" % _decimal(seconds / 86400, 0)
    if seconds % 3600 == 0:
        return "%s giờ" % _decimal(seconds / 3600, 0)
    return "%s giây" % _decimal(seconds, 0)


def validate(data):
    if not isinstance(data, dict):
        raise ValueError("đầu vào phải là một JSON object")
    if data.get("schema_version") != 1:
        raise ValueError("chỉ hỗ trợ scorecard schema_version 1")
    generated = _parse_time(data.get("generated_at"), "generated_at")
    window_s = _number(data.get("window_s"))
    if window_s is None or window_s <= 0:
        raise ValueError("window_s phải là số dương")
    if not isinstance(data.get("profiles"), dict):
        raise ValueError("profiles phải là một JSON object")
    return generated, window_s


def _token_lines(current):
    groups = []
    for key, values in sorted(_object(current.get("tokens_per_accepted")).items()):
        values = _object(values)
        role = key.split("|", 1)[0] if isinstance(key, str) else ""
        groups.append((ROLE_LABELS.get(role, "Vai trò khác"), values.get("mean"), values.get("n")))
    if not groups:
        return ["- Token/task đã nhận: %s" % NO_DATA]
    seen = {}
    lines = []
    for label, mean, sample in groups:
        seen[label] = seen.get(label, 0) + 1
        suffix = " · nhóm %d" % seen[label] if sum(1 for item in groups if item[0] == label) > 1 else ""
        lines.append("- Token/task đã nhận · %s%s: %s (n=%s)" % (label, suffix, _tokens(mean), _count(sample)))
    return lines


def _profile_lines(data, key, company, source_unavailable):
    profile = _object(_object(data.get("profiles")).get(key))
    bot = _display_name(profile.get("bot"))
    lines = ["## %s" % ((bot + " · " + company) if bot else company)]
    current = _object(profile.get("current"))
    delta = _object(profile.get("delta"))
    if source_unavailable:
        return lines + ["Nguồn scorecard chưa sẵn sàng; không hiển thị số 0 thay cho dữ liệu thiếu."]
    if not profile or not current:
        return lines + ["Hồ sơ này không có trong ảnh chụp scorecard."]

    accepted = _number(current.get("accepted"))
    samples = _number(current.get("lines"))
    lines.append("- Mẫu: %s task đã nhận%s · %s lượt xử lý" % (
        _count(accepted), _delta(delta.get("accepted")), _count(samples)))
    if samples == 0:
        return lines + ["- Chưa có mẫu để tính các chỉ số chất lượng trong kỳ."]

    lines.extend([
        "- Duyệt lần đầu: %s%s · vòng sửa TB: %s%s" % (
            _percent(current.get("first_pass_acceptance")), _delta(delta.get("first_pass_acceptance"), "percent"),
            _decimal(current.get("fix_rounds_avg")), _delta(delta.get("fix_rounds_avg"))),
        "- Test nguyên vẹn: %s%s · cờ test yếu: %s" % (
            _percent(current.get("test_integrity")), _delta(delta.get("test_integrity"), "percent"),
            _count(current.get("test_weakening_flags"))),
        "- CI qua lần đầu: %s%s · chạm owner: %s%s" % (
            _percent(current.get("ci_first_try_pass")), _delta(delta.get("ci_first_try_pass"), "percent"),
            _count(current.get("owner_touches")), _delta(delta.get("owner_touches"))),
        "- Lỗi lọt trong 14 ngày: %s%s · mẫu đã kiểm: %s PR" % (
            _count(current.get("escaped_defects")), _delta(delta.get("escaped_defects")),
            _count(current.get("escaped_checked"))),
        "- Lead time p50 / p90: %s%s / %s%s" % (
            _duration(current.get("lead_time_p50_s")), _delta(delta.get("lead_time_p50_s"), "duration"),
            _duration(current.get("lead_time_p90_s")), _delta(delta.get("lead_time_p90_s"), "duration")),
    ])
    lines.extend(_token_lines(current))
    jev = _object(current.get("jev_agreement"))
    lines.append("- Jev khớp kết quả sau: %s (n=%s cặp)" % (
        _percent(jev.get("agreement")), _count(jev.get("pairs"))))
    nano = _object(current.get("nano_brain"))
    with_pack, without_pack = _object(nano.get("with_pack")), _object(nano.get("without_pack"))
    lines.append("- Nano-brain: có ngữ cảnh %s token/task (n=%s) · không có %s (n=%s) · chênh %s" % (
        _tokens(with_pack.get("mean_tokens")), _count(with_pack.get("n")),
        _tokens(without_pack.get("mean_tokens")), _count(without_pack.get("n")),
        _tokens(nano.get("delta_tokens"))))
    return lines


def render(data, now=None):
    generated, window_s = validate(data)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now phải có múi giờ")
    start = generated - timedelta(seconds=window_s)
    source_unavailable = bool(data.get("note"))
    stale = now > generated + timedelta(seconds=window_s)

    lines = [
        "# Bảng chất lượng O3",
        "",
        "- Kỳ báo cáo: %s → %s (%s)" % (_clock(start), _clock(generated), _window_label(window_s)),
        "- Ảnh chụp: %s" % _clock(generated),
    ]
    if source_unavailable:
        lines.append("- Trạng thái dữ liệu: **không sẵn sàng** — scorecard báo thiếu nguồn đầu vào.")
    elif stale:
        lines.append("- Trạng thái dữ liệu: **cũ** — ảnh chụp đã quá một kỳ báo cáo.")
    else:
        lines.append("- Trạng thái dữ liệu: hiện hành.")
    for key, company in PROFILES:
        lines.extend([""] + _profile_lines(data, key, company, source_unavailable))
    lines.extend(["", "_Chỉ trình bày số liệu do scorecard cung cấp; không suy diễn hay tính lại chỉ số._"])
    return "\n".join(lines)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="scorecard-item", description="Render scorecard schema v1 JSON as Orca Item Markdown.")
    parser.add_argument("input", nargs="?", default="-", help="JSON file; omit or use - for stdin")
    parser.add_argument("--now", help="ISO time used only to assess staleness")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            data = json.load(sys.stdin)
        else:
            with open(args.input, encoding="utf-8") as handle:
                data = json.load(handle)
        now = _parse_time(args.now, "now") if args.now else None
        print(render(data, now=now))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("scorecard-item: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
