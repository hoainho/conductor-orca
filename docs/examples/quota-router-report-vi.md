# Báo cáo worker quota-router (task_cc8fd23c477c)

- Nhánh: `hoainho/quota-router`. PR: https://github.com/hoainho/conductor-orca/pull/5 (repo không có CI; chưa có review).
- Commit: `8d1fe7b` (dữ liệu luật + test đỏ, stub), `27ad137` (code xanh + proposals), cộng commit báo cáo này. Không có trailer AI; author lấy từ git config global.

## File
- Mới: `conductor_orca/quota.py`, `routing.py`, `model_route.py`, `cli_quota.py`; `bin/quota-gate`, `bin/quota-alert`, `bin/model-route`; `config/routing-rules.json`.
- Test mới: `tests/test_quota.py` (37), `test_routing.py` (19), `test_model_route.py` (14), `test_quota_cli.py` (9), `test_omp_proposal.py` (5), `tests/quota_fixtures.py`.
- Proposals: `proposals/omp-config-2026-12.md` + `.yml`, `omp_config_merge.py`, `omp-exhaustion-overlay.yml`, `providers-json.patch`.
- Bằng chứng: `docs/examples/quota-router-red.txt`, `quota-router-green.txt`, `quota-gate-dry-run.txt`, `quota-router-review1-red.txt`, `quota-router-review1-green.txt`. README thêm mục Quota router.

## Test
- Toàn bộ: `python3 -I -m unittest discover -s tests -t .` → `Ran 279 tests in 44.0s, OK (skipped=1)` (trước là 195; thêm 84).
- Lưu ý: lần chạy baseline đầu tiên trên main có 1 test fail rồi lần sau OK (flaky có sẵn, không thuộc phần này).

## Đỏ → xanh theo luật (đỏ = 8d1fe7b, stub; xanh = 27ad137)
| Luật | Test |
|---|---|
| Đọc quota theo pool/tài khoản (5h, 7d, Fable, Codex A/B, Devin, MiniMax) | `ParseUsageTest` (3) |
| Ngưỡng ngày (còn − 15%) ÷ số ngày, used_today, ngày mới, reset tuần | `ThresholdMathTest` (6) |
| Trigger 5h ≥ 85%, ngưỡng ngày, dưới 15% tuần, 429, Fable bucket, về native chỉ ở ranh giới task, không đổi họ model | `TriggerTest` (13) |
| Dùng nốt Devin 36 h / > 30% | `DevinSweepTest` (4) |
| Xoay ngày ảo, chuỗi nhiều lần tới cạn, chế độ cạn quota | `RotationTest` (5) |
| Nội dung tin cho Nho, lệnh gửi | `NotifyTest` (2) |
| State ghi nguyên tử, dry-run không ghi/gửi | `RunGateTest` (4), `QuotaGateCliTest` (4) |
| Bảng route, khác họ khi review/verify, giới hạn context 272K | `test_routing.py` (19) |
| Jev model_route và các điều kiện báo Nho, log | `test_model_route.py` (14), `ModelRouteCliTest` (1) |
| Cảnh báo quota bằng script, chỉ báo khi đổi | `QuotaAlertCliTest` (4) |
Đỏ: 78/79 test mới fail/error (test "không gọi LLM" qua ngay vì là test phủ định). `test_omp_proposal.py` viết cùng lúc với proposal, không có bước đỏ riêng.

## Dry-run thật (chỉ đọc, `docs/examples/quota-gate-dry-run.txt`)
Codex A và B đều 0% → `handoff` sang `devin/gpt-6-2-sol:high`, lý do `weekly_reserve`; Claude Sonnet, Fable, MiniMax → `continue`; Codex với context 400K → `wait` + cờ `context_over_devin_limit`. Không có file state nào được ghi, không gửi tin.

## Chưa làm / chưa kiểm
- Chưa áp dụng gì lên máy (omp config, providers.json, automation): chờ owner.
- `omp config get` với fallbackChains mới (khóa không kèm level) chưa thử trên omp thật; bước apply có lệnh kiểm.
- Chưa gọi Jev thật cho `model_route` (test dùng Jev giả; CLI thử với Jev hỏng → báo Nho, exit 4).
- `bin/conductor-install` chưa bọc 3 lệnh mới.
- Hợp đồng: thêm pool `anthropic-fable` và `detail` (chỉ khi `--verbose`); không đổi khóa nào. Chuỗi chore kết thúc ở `devin/claude-haiku-5-5` (luật owner) là bước đổi họ duy nhất. "Mọi pool" khi xoay ngày = Anthropic, Codex, Devin (MiniMax chỉ làm chore nên không tính).
- Ngày lịch tính theo giờ Việt Nam (UTC+7).

## Owner áp dụng / hoàn tác
Chỉ dùng đúng các lệnh trong `proposals/omp-config-2026-12.md` (đường dẫn tuyệt đối, `set -eu`, `umask 077`, file ứng viên tạo bằng `mktemp` cạnh config thật, chạy `bin/policy-check` với `OMP_CONFIG=<ứng viên>` TRƯỚC khi `mv`, lưu đường dẫn backup và SHA commit policy vào `~/.conductor/quota-router-apply-<STAMP>.env`). Hoàn tác: chép lại backup đã lưu, `git revert` đúng SHA đã lưu, tắt automation mới và bật lại automation cũ; không xoá file lock.

## Vòng sửa 1 (review GPT-6.2 Astra, SEND BACK 1/3)
- Commit: `79213a9` (39 test hồi quy, đỏ trên `339457d`: 38/39 fail, `docs/examples/quota-router-review1-red.txt`), sau đó commit sửa (xanh: `docs/examples/quota-router-review1-green.txt`, kèm kết quả chạy lại probe của reviewer).
- Mục 1: mức dùng theo từng tài khoản (định danh băm), mất một lượt đọc không xoá mốc, reset của một tài khoản chỉ mở kỳ mới cho tài khoản đó (probe: 0.125 thay vì 0; 0.15 thay vì 0).
- Mục 2: weekly là `< 15%` (đúng 15% → ngưỡng ngày = 0); không bao giờ về native giữa task (Devin lỗi → `wait`); Codex A rồi B theo định danh, 5h tính theo tài khoản; 429 luôn được tôn trọng; Fable xét cả hạn mức chung Anthropic.
- Mục 3: sweep chỉ khi `0 < reset − now ≤ 36h` và > 30% trên CÙNG tài khoản; chốt tới đúng lần reset.
- Mục 4: xoay ngày ảo là bước toàn cục, chỉ khi cả 5 pool (Anthropic, Fable, Codex, MiniMax, Devin) có dữ liệu và đã chạm ngưỡng, kể cả khi đang sweep; budget tính theo số ngày tới reset của từng tài khoản (pool vừa reset: .85/7). Chế độ cạn quota: vào khi cả ba `< 15%`, thoát ngay khi một pool `≥ 15%`; một họ model bị chặn là `wait`, `exhausted` chỉ khi cả ba về 0, thông báo theo ID ổn định từng kỳ. Thông báo Nho nằm trong hàng đợi của state, chỉ đánh dấu đã gửi khi gửi thành công, gửi trong khoá; CLI exit 5 khi chưa gửi được. `bin/pick` đọc chế độ cạn quota: chỉ khi đó mới cho reviewer cùng hãng, trả `ledger_flags: [independence_waived_quota]`, `tests_required: true`.
- Mục 5: kiểm context cho cả current và target (`min(pool, model)`, Haiku 100K); chore 180K + 429 → `wait`; task trên Devin vượt 272K → `wait` + `needs_split`; selector ngoài bảng → exit 2; `pick --chain-order` xếp như gate.
- Mục 6: Jev fail-closed: policy chưa cho phép thì không gọi Jev; thiếu trường, xác suất ngoài [0,1], output không phải object → `invalid_jev_response`/`jev_unavailable`, exit 4, có log; `jev.ask` từ chối output không phải object.
- Mục 7: quota-alert khoá cả đọc/so sánh/gửi/ghi; lần đầu khỏe là baseline im lặng; gửi lỗi → exit 5 và gửi lại lần sau; mất dữ liệu pool → giữ cảnh báo cũ.
- Mục 8: chuỗi chore `MiniMax-M4 → devin/claude-haiku-5-5` (bỏ M3.1 Flash); merge giữ chain của provider khác, liệt kê chain bị xoá; bản merge của config thật qua `bin/policy-check` (pass, exit 0, chỉ đọc).
- Test cũ được sửa (không hạ kiểm tra): `test_mid_task_devin_trouble_*` và ca thứ hai của `test_fable_uses_its_own_weekly_bucket` từng khẳng định hành vi trái luật; các test xoay ngày/ngưỡng dùng chuyển trạng thái thật thay vì sửa state nội bộ và dùng đủ 5 pool; chuỗi chore và baseline đầu tiên của quota-alert đổi theo yêu cầu vòng này.
- Toàn bộ suite: `Ran 319 tests, OK (skipped=1)`.
- Chưa làm: ghi ledger lúc dispatch thuộc conductor.py (worker handoff), ở đây chỉ có `pick`/`quota-gate` trả cờ; chưa push (AGENTS.md cấm push).
