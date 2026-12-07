# Báo cáo worker quota-router (task_cc8fd23c477c)

- Nhánh: `hoainho/quota-router`. PR: https://github.com/hoainho/conductor-orca/pull/5 (repo không có CI; chưa có review).
- Commit: `8d1fe7b` (dữ liệu luật + test đỏ, stub), `27ad137` (code xanh + proposals), cộng commit báo cáo này. Không có trailer AI; author lấy từ git config global.

## File
- Mới: `conductor_orca/quota.py`, `routing.py`, `model_route.py`, `cli_quota.py`; `bin/quota-gate`, `bin/quota-alert`, `bin/model-route`; `config/routing-rules.json`.
- Test mới: `tests/test_quota.py` (37), `test_routing.py` (19), `test_model_route.py` (14), `test_quota_cli.py` (9), `test_omp_proposal.py` (5), `tests/quota_fixtures.py`.
- Proposals: `proposals/omp-config-2026-12.md` + `.yml`, `omp_config_merge.py`, `omp-exhaustion-overlay.yml`, `providers-json.patch`.
- Bằng chứng: `docs/examples/quota-router-red.txt`, `quota-router-green.txt`, `quota-gate-dry-run.txt`. README thêm mục Quota router.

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
Đầy đủ trong `proposals/omp-config-2026-12.md`. Tóm tắt:
1. `cp -p ~/.omp/agent/config.yml ~/.omp/agent/config.yml.bak-$STAMP`; `python3 proposals/omp_config_merge.py ~/.omp/agent/config.yml > /tmp/omp-config.$STAMP.yml`; xem `diff -u`; `mv` vào chỗ cũ; `omp config get modelRoles`.
2. `git -C ~/.orca/bots/nho/policy apply proposals/providers-json.patch` rồi commit.
3. Automation "Cảnh báo quota dưới 15%": chạy `bin/quota-alert --send` thay cho lượt LLM.
Hoàn tác: `cp -p ~/.omp/agent/config.yml.bak-$STAMP ~/.omp/agent/config.yml`; `git -C ~/.orca/bots/nho/policy revert --no-edit HEAD`; bật lại automation cũ; xoá tuỳ chọn `~/.conductor/quota-pacing.json*` và `quota-alert-state.json`.
