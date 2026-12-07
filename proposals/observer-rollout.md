# Đề xuất rollout observer — chủ máy áp dụng

## Nguyên nhân và giới hạn

Kiểm tra chỉ đọc: Phoenix 15.10 trả 194 trace (233 span) trong `conductor-personal`;
span cuối `conductor.jev` bắt đầu `2026-12-05T05:55:57.867867+00:00`. Project
`conductor-quarantine` cũng không nhận trace mới trong cùng khoảng. Collector
khởi động `2026-12-05T03:53:17.260Z` với OTLP HTTP `:4318`, báo `Everything is
ready`; log không có lỗi xuất. `omp config get telemetry.otlpExportEnabled` trả
`true`, nhưng cả endpoint chung và riêng cho trace đều không có trong `launchctl`
và các tiến trình Orca/OMP/Claude quan sát được. Gate bật không tạo endpoint:
OMP không gửi OTLP. Không có bằng chứng Collector chết ngày 05/12; không suy ra
ai đã xóa biến môi trường hay biến đó đã từng tồn tại ở Orca.

`otel.log`: 144 lần `jev span skipped: boom`, lần cuối ngày 03/12, và một HTTP
400 ngày 23/11. Literal `boom` là exception do `tests/test_jev.py` cố ý tạo; bộ
test không cách ly `CONDUCTOR_OTEL_LOG`, nên ghi log thật. Test tái hiện bằng file
giả host rồi xác nhận log chỉ vào thư mục fixture. Log lỗi tạo span chỉ chứa
tên loại exception, không còn nội dung exception. Nó không giải thích khoảng
trống ngày 05/12. Ledger cũ có 67 dòng, không dòng nào có `bot`; không gán lại
chúng cho Nick/PixelForge bằng suy đoán.

## Áp dụng từng bot, không sửa config toàn máy

1. Ghi lại cấu hình/đường dẫn compose hiện tại trước khi đổi:
   `docker inspect --format '{{ index .Config.Labels "com.docker.compose.project.config_files" }}' conductor-observability-otel-collector-1`.
   Lưu checkout cũ tại chỗ. Từ checkout mới chạy
   `python3 ops/observability/render_collector_config.py --check` và
   `python3 ops/observability/collector_probe.py`. Sau khi qua, giữ nguyên danh
   sách profile đang chạy, thêm profile cần thiết bằng dấu `|`, rồi chạy **chỉ**:

   ```sh
   CONDUCTOR_KNOWN_PROFILES='personal' docker compose -f ops/observability/docker-compose.yml \
     up -d --no-deps --force-recreate otel-collector
   ```

   Ví dụ trên phù hợp host chỉ có `personal`; không gán `personal` cho profile
   công ty khác. Không dựng lại Phoenix, không xóa volume. Recreate này cần để
   nhận trường metadata mới, **không** phải để sửa collector mất kết nối.
2. Lưu cấu hình hiện tại của từng bot/automation trước khi đổi command. Ở entry
   point khởi chạy **mỗi attempt mới**, thay command CLI trực tiếp bằng wrapper
   dưới đây. Bot/dispatch truyền metadata qua launcher, không chờ worker tự ghi
   report. Giữ nguyên prompt, selector, môi trường auth và cwd đã chọn, không
   đổi provider hoặc account để lấy telemetry.

   ```sh
   "$TOOLKIT/bin/observer-run" --bot "$BOT" --profile "$PROFILE" --item "$ITEM" \
     --task "$TASK" --dispatch "$DISPATCH" --role "$ROLE" --attempt "$ATTEMPT" \
     --harness omp --model-requested "$SELECTOR" -- omp --model "$SELECTOR" "$@"

   "$TOOLKIT/bin/observer-run" --bot "$BOT" --profile "$PROFILE" --item "$ITEM" \
     --task "$TASK" --dispatch "$DISPATCH" --role "$ROLE" --attempt "$ATTEMPT" \
     --harness claude --model-requested "$SELECTOR" --account "$CLAUDE_SLOT" \
     -- claude --model "$SELECTOR" "$@"
   ```

   Nếu hệ thống chưa có item/task, truyền nhãn `none` thay vì đoán. `CLAUDE_SLOT`
   là bí danh của slot do launcher chọn, không phải email, token hay UUID account.
   OMP lấy ID slot số từ transcript nếu có. Với OMP cấu hình lưu phiên ngoài mặc
   định, đặt `PI_CODING_AGENT_DIR` đúng thư mục agent hoặc truyền `--session-dir`
   cho OMP. Khi tạo attempt thay thế, truyền `--retry-of <dispatch-cu>` và
   `--virtual-day <so-ngay-ao>` nếu quota gate phát sự kiện đó; chuyển model ngay
   trong OMP vẫn được đếm từ thay đổi route thực tế trong transcript. Đọc
   `POLICY_DIR`/`OMP_CONFIG` để đóng dấu provenance như `ledger-append`.

   `worker-start --agent` không có cờ command/env tùy invocation. Với Orca,
   đổi **entry point khởi chạy CLI của từng automation** nếu nó đã quản lý
   command; với cửa `worker-start --agent` hoặc structured chat, cần tích hợp
   tại launcher của Orca. `worker-start --terminal` chỉ dùng khi launcher đã tạo
   terminal thực thi wrapper; không giả định nó bọc được một worker đang chạy.
   Không áp các biến launchctl chung lên mọi bot để lấp chỗ thiếu attribution.
   Codex native có cấu hình trace riêng trong `docs/observability.md`; wrapper này
   chưa hỗ trợ native Codex và không tự bọc các OMP subagent trong một tiến trình.
3. Env theo đúng tiến trình CLI (wrapper đặt sẵn). Nếu chủ máy chỉ muốn thử
   native trace trước khi chuyển launcher, dùng các biến sau **cho tiến trình
   được chọn**, không ghi `~/.omp/agent/config.yml` hay Claude global settings:

   ```sh
   export OTEL_TRACES_EXPORTER=otlp OTEL_LOGS_EXPORTER=none OTEL_METRICS_EXPORTER=none
   export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
   export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
   export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces
   export OTEL_RESOURCE_ATTRIBUTES="conductor.profile=$PROFILE,conductor.bot=$BOT"
   # Claude Code only:
   export CLAUDE_CODE_ENABLE_TELEMETRY=1 CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1
   export OTEL_LOG_USER_PROMPTS=0 OTEL_LOG_TOOL_DETAILS=0
   export OTEL_LOG_TOOL_CONTENT=0 OTEL_LOG_ASSISTANT_RESPONSES=0
   ```

   OMP: dùng thêm `--config "$TOOLKIT/ops/observability/omp-telemetry-on.yml"`.
   Nguồn cờ Claude: [Monitoring usage](https://code.claude.com/docs/en/monitoring-usage).
   Env đơn thuần bật native span, không tạo canonical run/ledger row.
4. Chạy thử một attempt có nhãn, chờ batch Collector tối đa vài giây, rồi chạy
   `bin/observer-check`. Xác nhận bot có `seen=1,traced=1,ledgered=1` tăng tương ứng,
   kiểm tra metadata trong Phoenix trước khi chuyển bot tiếp theo. Kiểm Alice/bot
   thử, rồi Nick, PixelForge và Claude native thật; dừng rollout nếu bot không
   tăng đủ ba số. Không coi `journal_present:false` là không có hoạt động.
   Khi OTLP tạm thời lỗi, replay bằng `bin/ledger-span --ledger "$LEDGER" --results ''`
   (nếu dùng mặc định, `LEDGER=$HOME/.conductor/orca-ledger.jsonl`). Replay giữ
   nguyên thời gian và ID cho các row observer. Không replay legacy nhằm bù số đo.

## Rollback

Khôi phục command/env đã lưu ở từng launcher trước đó; không sửa process đang
chạy. Dùng **cùng** profile allowlist cũ khi chạy:

```sh
CONDUCTOR_KNOWN_PROFILES="$OLD_PROFILES" docker compose -f "$OLD_COMPOSE" \
  up -d --no-deps --force-recreate otel-collector
```

Không xóa ledger, journal, Phoenix volume hoặc dữ liệu bot. Nhật ký ledger dùng
khóa `run_id`; `outcome=pending` sau exit 0 không phải phán quyết nghiệm thu.
Wrapper tạo session mới; lịch sử resume phải đi qua checkpoint theo thiết kế
handoff, không dùng ID cũ. SIGKILL/host mất điện có thể chỉ còn `seen`; không đổi
thành đã ledger hay traced trên báo cáo. Chưa có lịch replay tự động được áp.
