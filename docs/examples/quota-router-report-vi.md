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

## Vòng sửa 2 (re-review GPT-6.2 Astra, SEND BACK 2/3)
- Commit: `c0fb5f1` (21 test hồi quy, đỏ trên `8c525e8`: 18/21; 3 test còn lại là guard đã đúng sẵn: xoay một lần cho nhiều họ, chore không bị chặn, `bin/policy-check` exit 0 trên fixture), sau đó commit sửa (`docs/examples/quota-router-review2-green.txt`, kèm kết quả chạy lại `r1-probes.py` của reviewer và lần chạy thử script apply).
- Lỗi chặn (xoay ngày ảo): xoay khi MỌI pool có thể phục vụ việc đang chờ đã chạm ngưỡng (GPT: Codex A/B + Devin; Claude: Anthropic, thêm Fable nếu là plan Fable, + Devin; chore: MiniMax + Devin Haiku). Pool không phục vụ việc đó không chặn; thiếu mẫu của một account liên quan hoặc credential vô danh mơ hồ thì không xoay; không xoay để vượt 429/5h/context/dự phòng. `virtual_day` toàn cục, một ID thông báo `rotate:<ngày>:<n>`. Probe 4×2 của reviewer: mọi ô giờ `rotate_day 1`.
- Mục 1: định danh account lấy từ accountId/email/credentialId; một bucket vô danh dùng ID cố định trong provider; nhiều bucket vô danh → `ambiguous` (không suy từ thứ tự dòng). Probe MiniMax: 0.2 (trước 0.0).
- Mục 2: Devin vượt ngưỡng ngày giữa task → `wait` (trừ khi đang sweep); Fable cần MỘT account rảnh ở cả bucket chung lẫn bucket Fable.
- Mục 3: latch sweep đối chiếu đúng account + kỳ reset; account đó sang kỳ mới hoặc không phục vụ được thì xét account khác.
- Mục 4: chế độ cạn quota theo quota gộp của pool (trung bình account), cần telemetry đủ để vào, thoát khi một pool chứng minh được ≥ 15%. `pick` chỉ miễn review khác hãng khi state đang ở chế độ cạn quota VÀ usage mới của lần gọi đó vẫn cho thấy cả ba < 15%; log không còn ghi "openai is independent from openai". Thông báo Nho mang khóa idempotency (dòng cuối body, và truyền cho sender); kết quả gửi chia 3: delivered / rejected (`ok:false`, thử lại) / unknown (mất ACK, timeout: `unconfirmed`, không gửi lại, CLI exit 5).
- Mục 5–6: một bộ dựng candidate dùng chung cho gate, bảng route và Jev (`routing.candidates`, context `min(pool, model)`). Chore 272001 không còn Haiku trong output của model-route; chore 180K khi native không dùng được → exit 4 `context_over_pool_limit`. Chuỗi chore trong gate khôi phục M4 → M3.1 Flash (cùng pool, chỉ khi lỗi riêng M4: `--model-error`) → devin Haiku (pool bị chặn), không bao giờ tới Codex. Chuỗi trong omp vẫn là M4 → Haiku vì chain của omp không theo role và `policy-check` cấm MiniMax làm đích fallback; policy-check không bị nới. `pick --chain-order` bỏ qua provider mà mọi account dưới dự phòng tuần hoặc chạm 5h (cùng hàm của gate).
- Mục 7: quota-alert giữ nhãn account (`openai-codex:A`) dù chỉ một account báo; account vắng mẫu giữ cảnh báo cũ. Probe: `[0, 1, 1]` (trước `[0, 0, 0]`).
- Mục 8: merge chỉ bỏ chain xung đột (cùng model hoặc glob khớp), giữ chain model khác và key role; checker resolve key role qua `modelRoles`, model lạ cùng ID trên Devin không bị báo đổi họ. Mọi kiểm tra (merge, `bin/policy-check`, `omp config get` ×3 trong HOME tạm) nằm trong `proposals/apply-omp-config.sh` TRƯỚC `mv`; test chạy script với omp hỏng (config giữ nguyên) và omp tốt (đổi, mode 0600). Chạy thử trên bản sao config thật với omp thật và policy thật: exit 0, rollback trả về y nguyên từng byte, config thật không đổi.
- Test cũ được sửa theo luật mới (không hạ kiểm tra): test "không xoay khi MiniMax/Fable chưa dùng" đổi thành "Sonnet vẫn xoay"; chuỗi chore có lại Flash; quota-alert CLI dùng từ chối rõ ràng `ok:false` cho đường retry; test thứ tự lệnh trong tài liệu thay bằng chạy script thật; test waiver của vòng 1 cấp usage mới đủ ba pool.
- Toàn bộ suite: `Ran 340 tests, OK (skipped=1)`.
- Chưa làm / giới hạn: ghi ledger khi dispatch thuộc conductor.py (worker handoff); Orca CLI không có khóa idempotency phía nhận, nên trường hợp "unknown" được báo (exit 5, `notify_unconfirmed`) thay vì tự gửi lại; chưa push (AGENTS.md cấm).

## Vòng sửa 3 (re-review GPT-6.2 Astra, SEND BACK 3/3, vòng cuối)
- Commit: `4646697` (12 test hồi quy dựng từ probe của reviewer, đỏ 12/12 trên `4aaf1ba`, `docs/examples/quota-router-review3-red.txt`), sau đó commit sửa (`quota-router-review3-green.txt`, kèm kết quả chạy lại `routing-probes.py` và `apply-probe.py` của reviewer).
1. Waiver: `pick` chỉ miễn review khác hãng khi state đang cạn quota VÀ lần đọc mới chứng minh được với các account state đã biết (không thiếu account/pool nào, không có credential mơ hồ, quota gộp cả ba < 15%). Probe "B vắng sau reset" giờ chọn Claude, `ledger_flags=[]`. Khi đã chứng minh, `pick --chain-order` dùng reserve 0 như gate (probe: chọn Codex thay vì `NoChoiceError`).
2. Gate từ chối `--family minimax` hoặc selector MiniMax với role khác `chore` (exit 2) trước khi khóa, quyết định hay ghi state.
3. Ngày ảo chỉ được ghi khi chính task đang chờ chạy được trên state mới (429, model error, boundary, context, sweep). Probe Sol 300K + 429: `wait`, `virtual_day=0`, không thông báo, `used_today` giữ 0.2.
4. Thông báo được ghi `in_flight` ra đĩa trước khi gửi; lần chạy sau gặp `in_flight` thì coi là `unconfirmed` (exit 5), không gửi lại; chỉ gửi lại khi bị từ chối rõ ràng. Probe tiến trình chết sau khi người nhận ghi nhận: người nhận chỉ có 1 bản. quota-alert cũng đánh dấu in_flight trước khi gửi.
5. Nhiều credential vô danh cùng provider chỉ dùng đại lượng gộp (trung bình quota, reset muộn hơn, 5h chỉ chặn khi tất cả bị chặn), account không xác định (`null`). Probe đảo dòng: `used_today=0`; 90/70 → 50/70: vượt ngưỡng ngày, không còn `continue`. Alert khóa theo ID ổn định (nhãn A/B chỉ để hiển thị), theo dõi từng cửa sổ (tuần, 5h); chỉ xóa cảnh báo khi cùng account và cửa sổ có số mới chứng minh đã hồi. Probe Devin: `[0,1,1,0]`, cuối cùng `low=[]`; probe 5h: `[0,1,1]`.
6. Script apply chạy omp trong cwd sạch với cả `HOME` và `PI_CODING_AGENT_DIR` trỏ vào thư mục tạm chỉ chứa candidate; `omp config path` phải đúng thư mục đó, và `modelRoles`, `retry.fallbackChains`, `update.auto` mà omp nạp phải bằng giá trị trong candidate (`omp_config_merge.py --verify-loaded`) trước `mv`. Test âm: omp đọc thư mục khác (decoy) hoặc trả giá trị khác candidate → từ chối, config giữ nguyên. `apply-probe.py` của reviewer (sửa một điều kiện trong shim, xem file green): ca hợp lệ và hai ca `PI_CODING_AGENT_DIR` bên ngoài đều đọc candidate-home, exit 0, rollback y nguyên từng byte, mode 0600; ca policy/OMP từ chối giữ nguyên file.
- Test cũ chỉnh theo thay đổi (không hạ kiểm tra): fake omp ở test apply vòng 2 dùng fake mới có `config path`; test alert vòng 1 kiểm khóa dạng `anthropic:<id>`; test thứ tự trong script tìm `config get update.auto`.
- Toàn bộ suite: `Ran 352 tests, OK (skipped=1)`.
- Giới hạn còn lại: ghi ledger lúc dispatch thuộc conductor.py; Orca không khử trùng phía nhận nên trường hợp không xác định được báo (exit 5) chứ không tự gửi lại; chưa push.

## Vòng 4 (owner duyệt, phạm vi hẹp: ba điều kiện còn chặn rollout của re-review @c31c6a5)
- Commit: `df6a596` (9 test dựng từ `boundaries.py` và `cli-controls.py` của reviewer, đỏ 7/9 trên `c31c6a5`; 2 test còn lại là guard giữ hành vi đúng: reserve 0 cho route của writer, đường xoay hợp lệ khi có ngân sách), sau đó commit sửa (`docs/examples/quota-router-review4-green.txt`, kèm output hai probe chạy nguyên bản).
1. Không bao giờ tự miễn review khác hãng: `pick` bỏ hẳn waiver, kể cả khi cạn quota đã chứng minh; không còn reviewer/verifier khác hãng đủ điều kiện thì `pick` dừng với exit 4, `verdict: escalate_to_nho`, kèm từng ứng viên, lý do và quota còn lại. Gate cũng không còn ghi `independence_waived_quota` trong `detail`, nội dung thông báo cạn quota nói rõ "không tự miễn, Nho quyết". Reserve 0 trong chế độ cạn quota giữ nguyên cho route của writer (`pick --chain-order`); account vắng lâu được coi là chưa biết, không phải đã rời pool. Probe: cả ba mốc 1 s / 172800 s / 172801 s đều chọn Claude, không cờ.
2. Không xoay ngày ảo rỗng: ngày mới chỉ được ghi khi chính task chạy được bằng ngân sách mới (route trả `funded`); đường "ở lại native vì context quá lớn cho Devin" không có ngân sách nên không bao giờ mở ngày mới. Probe 300K ở 15% ba lần: `continue 0`, không thông báo; đường xoay hợp lệ vẫn `rotate_day 1`.
3. Credential không có ID ổn định: pool chỉ dùng được khi MỘT dòng qua cả hạn mức tuần lẫn 5h; tập dòng vô danh đổi (số dòng khác) thì `used_today` là không xác định (`null`) tới hết ngày, không lấy hiệu hai giá trị trung bình. quota-alert chỉ dùng số của cửa sổ tuần để kết luận cạn quota tuần. Probe: hai MiniMax vô danh `(2%,10%)`, `(90%,95%)` → `handoff` sang Devin; `98/40/40 → 40/40` → `used_today=None`, `continue`; alert sau khi Codex hồi và Anthropic thiếu số 5h → `all_low=False`, không còn câu "đều dưới ngưỡng".
- Test cũ chỉnh theo quyết định owner (pick không bao giờ tự miễn): `test_quota_review1` (đổi tên `test_pick_never_waives_independence_and_tests_stay_required`), `test_quota_review2.test_pick_rechecks_the_waiver_against_current_usage` (ca thấp giờ không miễn), `test_quota.test_exhaustion_mode_drops_reserve_and_waives_independence` (`ledger_flags` rỗng).
- Toàn bộ suite: `Ran 361 tests, OK (skipped=1)`. Chưa push.
