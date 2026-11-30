# conductor-orca

Bộ công cụ dòng lệnh nhỏ, **chỉ đọc**, giúp một người hoặc một bot điều phối (conductor) kiểm tra trước và sau khi giao việc cho worker AI chạy trong Orca/omp. Công cụ không giao việc, không merge, không push thay bạn: nó trả lời "được hay không" bằng mã thoát (exit code) có thể kiểm chứng.

## Công cụ này giải quyết việc gì?

Khi nhiều worker AI cùng sửa code, bạn cần trả lời nhanh những câu hỏi lặp đi lặp lại:

| Câu hỏi | Công cụ trả lời |
|---|---|
| Policy (nhà cung cấp, role, hồ sơ) có hợp lệ không? | `bin/policy-check` |
| Việc này nên giao cho model nào, còn quota và chỗ trống không? | `bin/pick` |
| Worktree này có đang dùng đúng danh tính git (email, remote) không? | `bin/alias-guard` |
| Worker báo "xong" thì có đủ bằng chứng, đúng phạm vi, không xoá test không? | `bin/report-check` |
| Ghi lại kết quả một việc đã xong kèm nguồn gốc policy? (tùy chọn) | `bin/ledger-append` |

Ngoài ra có các công cụ **cố vấn** (không bao giờ quyết định thay cổng kiểm tra): `bin/jev-ask`, `bin/context-pack`, và các rule TTSR cho omp.

**Dành cho ai:** người vận hành conductor (hoặc bot của họ) cần giữ ranh giới giữa các hồ sơ (cá nhân/công ty) và giữ việc giao worker có kiểm soát. Nếu bạn chỉ muốn thử công cụ, đi thẳng tới [Chạy thử offline](#chạy-thử-offline-không-key-không-gọi-model).

**Bắt đầu ở đâu:**

1. Đọc [Sơ đồ kiến trúc](#kiến-trúc-trong-một-hình) và [Ví dụ đi từ yêu cầu đến kết quả](#ví-dụ-từ-yêu-cầu-đến-kết-quả).
2. Chạy [Chạy thử offline](#chạy-thử-offline-không-key-không-gọi-model) (vài giây, không cần tài khoản).
3. Muốn dùng thật: xem [Dùng thật](#dùng-thật-credential-nằm-ở-hệ-thống-đăng-nhập).
4. Muốn hiểu hợp đồng dữ liệu: [`docs/architecture.md`](docs/architecture.md), thư mục [`schemas/`](schemas/).

## Kiến trúc trong một hình

```mermaid
flowchart TB
  who(["Người hoặc bot<br/>tự gõ từng lệnh"])
  pol[("Policy + cấu hình omp<br/>file, chỉ đọc")]
  rt[("Runtime hỏi lúc chạy:<br/>conductor.py, orca, omp usage")]
  A["1 policy-check"]
  B["2 pick"]
  C["3 alias-guard"]
  W["4 Worker Orca/omp<br/>giao ngoài toolkit"]
  D["5 report-check"]
  E["6 pick review<br/>--against"]
  L["Tùy chọn: ledger-append,<br/>ledger-span chạy tay,<br/>Collector + Phoenix"]

  who --> A --> B --> C -.-> W -.-> D --> E
  pol --> A
  pol --> B
  rt --> B
  who -.-> L
```

Cách đọc hình: hình rộng một cột để vừa màn hình nhỏ. Số 1-6 là **thứ tự khuyên dùng**, không phải thứ tự mã ép buộc; mũi tên liền là "đọc dữ liệu hoặc người gọi", mũi tên đứt là bước làm tay hoặc tùy chọn. Nếu hình không hiển thị (trình xem không hỗ trợ Mermaid), đọc bản chữ này:

- **Người hoặc bot tự gõ từng lệnh `bin/*`.** Không có tiến trình nền nào tự chạy chúng. Hai thứ sau là ngoại lệ, và chỉ khi bạn đã cài: hook `pre-push` của git (do `bin/install-pre-push` ghi) và các rule TTSR do omp chạy.
- **Policy là file, runtime là trạng thái sống.** `policy-check` và `pick` đọc thư mục policy và cấu hình omp (`modelRoles`, fallback). `alias-guard` đọc `aliases.json` và git. `pick` còn hỏi *lúc chạy* ba nguồn: `conductor.py status --json` (repo conductor riêng), `orca orchestration worker-list` và `omp usage --json`.
- **Giao worker nằm ngoài toolkit.** Không có lệnh nào trong repo này tạo worker. Người/bot nhìn kết quả `pick` rồi tự giao qua Orca/omp; worker trả report JSON và thay đổi git, rồi `report-check` kiểm.
- **Review:** `pick <profile> review --against <model đã thực thi>` chọn model khác hãng với model đã làm.
- **Phần tùy chọn:** `ledger-append` ghi một dòng JSON vào file ledger cục bộ; `ledger-span` (chạy tay, chưa có lịch tự động) đọc ledger rồi gửi span metadata lên Collector loopback; Collector và Phoenix chạy bằng Docker trên máy bạn ([`docs/observability.md`](docs/observability.md)). Không bật phần này thì mọi thứ khác vẫn chạy.
- **Cố vấn, không có trong hình:** `jev-ask` và `context-pack` gọi Jev qua `conductor.py judge` và (với `context-pack`) nano-brain ở `localhost`. Kết quả chỉ là gợi ý; cổng quyết định là mã thoát của `policy-check`, `alias-guard`, `report-check`.

### Đường local và đường repo

| | Đường local (máy bạn) | Đường repo (clone này) |
|---|---|---|
| Là gì | policy thật, cấu hình omp thật, `conductor.py`, Orca, ledger, Docker | mã `bin/`, `conductor_orca/`, `schemas/`, `tests/`, tài liệu |
| Có trong clone không | Không | Có |
| Dùng để | chạy thật ([Dùng thật](#dùng-thật-credential-nằm-ở-hệ-thống-đăng-nhập)) | chạy thử bằng fixture ([Chạy thử offline](#chạy-thử-offline-không-key-không-gọi-model)) |

### Trạng thái các thay đổi (theo trạng thái ghi nhận khi viết tài liệu này)

| Nội dung | Trạng thái |
|---|---|
| Các công cụ nêu trong README này | Có trong nhánh `main` của repo này |
| `limits.*` bằng `0` | Hai tầng khác nhau. **Picker** trên `main` đã diễn giải `0` là "không giới hạn" cho từng phép so sánh (`bin/pick` vẫn chạy với policy 0/0). **Schema providers** trên `main` yêu cầu `limits.*` tối thiểu 1, nên `bin/policy-check` (preflight) từ chối policy 0/0 với exit 2. Nên một clone `main` **không** chấp nhận policy 0/0 ở bước preflight. Việc đóng gói chặt hơn cho giá trị 0 (picker từ chối kiểu dữ liệu sai, schema cho phép tối thiểu 0) chỉ có ở một nhánh/checkout cục bộ, **chưa** vào `main` |
| Tự động chuyển tiếp công việc khi hết quota ("handoff"), báo cáo sức khoẻ ("health digest") | Nằm ở nhánh riêng, **chưa** merge, **chưa** sẵn sàng phát hành; README này không mô tả cách dùng |
| `conductor.py` | Thuộc repo conductor riêng, giới hạn mặc định của nó có thể khác toolkit này; xem README của repo đó |

## Ví dụ: từ yêu cầu đến kết quả

Yêu cầu giả định (đúng với task spec mẫu): *"Thêm một cổng kiểm tra mới vào repo `conductor-orca`, có test chứng minh đỏ rồi xanh"*. Mọi đầu ra dưới đây lấy từ fixture trong [`tests/fixtures/`](tests/fixtures/) (policy mẫu, quota mẫu), nên chạy lại được offline bằng khối lệnh ở [Chạy thử offline](#chạy-thử-offline-không-key-không-gọi-model).

1. **Viết task spec.** Role, file được sửa, tiêu chí nghiệm thu ([`tests/fixtures/task-spec.yaml`](tests/fixtures/task-spec.yaml), hợp đồng: [`schemas/task-spec.schema.json`](schemas/task-spec.schema.json)):

   ```yaml
   task: add the fixture gate
   profile: personal
   role: implement
   files_in_scope: [conductor_orca/example.py, tests/test_example.py]
   ```

2. **Kiểm tra policy** trước khi giao: `bin/policy-check --json` → `"verdict": "pass"`, exit 0.

3. **Chọn model theo profile.** `bin/pick personal implement` in:

   ```text
   anthropic/claude-sonnet-5-5:high
   - role implement resolved from omp modelRoles and fallbacks
   - selected anthropic with remaining=0.800 reset=2000.0; running=0/4, provider=0/2
   ```

   `modelRoles.implement` trong fixture trỏ tới `devin/...`, nhưng `pick` xét cả chuỗi fallback và chọn ứng viên còn nhiều quota nhất (anthropic 0.8 so với devin 0.5 trong fixture). Nó loại ứng viên ngoài danh sách `providers_allowed` của profile, bị chặn, hết quota hoặc đầy chỗ (exit 2 nếu không có ứng viên, exit 3 nếu đầy).

4. **Kiểm tra danh tính** của worktree sẽ giao: `bin/alias-guard personal <worktree>` → exit 0 mới được tiếp tục (exit 2 = bị từ chối).

5. **Giao worker qua Orca/omp, ngoài toolkit.** Người/bot dùng selector ở bước 3 và task spec ở bước 1 để tạo worker bằng Orca CLI (`orca orchestration worker-start ...`; tham số chính xác tuỳ phiên bản, xem `orca orchestration --help`). Bước này cần Orca và omp thật nên không có trong chạy thử offline.

6. **Nhận report và kiểm tra.** Worker trả report JSON ([`tests/fixtures/worker-report.json`](tests/fixtures/worker-report.json)). `bin/report-check worker-report.json task-spec.yaml` → `"verdict": "pass"`, exit 0 khi: mỗi tiêu chí có bằng chứng đỏ rồi xanh, file đổi nằm trong phạm vi, không xoá test. Thêm `--worktree PATH --base SHA` để đối chiếu với git thật.

7. **Review bằng model khác hãng.** Người thực thi ở bước 3 là Anthropic, nên: `bin/pick personal review --against anthropic/claude-sonnet-5-5` → `openai-codex/gpt-6-astra:high` (hãng OpenAI, khác hãng Anthropic). Thiếu `--against` thì exit 2.

8. **Kết quả.** Nếu `report-check` pass và review ổn, người quyết định merge. Tùy chọn: `bin/ledger-append` ghi một dòng vào ledger cục bộ, kèm commit của policy, phiên bản playbook và hash của `modelRoles` để sau này truy lại được vì sao có quyết định đó.

## Chạy thử offline (không key, không gọi model)

**Chạy ở:** thư mục gốc của repo đã clone. Khối lệnh nằm trong một subshell `( ... )`: dán vào terminal đang mở thì biến môi trường (`POLICY_DIR`, `GIT_CONFIG_GLOBAL`, ...) và thư mục tạm không ở lại trong shell của bạn, và lỗi không đóng terminal. **Cần:** `python3` (đã chạy trên 3.12), `git`, PyYAML (`pip install pyyaml`). **Không cần:** tài khoản, key, mạng, Orca, omp, Docker. **Đầu vào:** chỉ các file trong `tests/fixtures/`. Mọi lệnh bên dưới chạy các "lệnh giả" `tests/fixtures/bin/fake-*` thay cho `conductor.py`, `orca`, `omp` (chúng chỉ in JSON cố định). Khối lệnh không ghi vào policy thật hay git config của bạn (git dùng một file cấu hình tạm); ledger và repo thử nằm trong thư mục tạm, được xoá khi kết thúc.

Hàm `expect_exit N lệnh...` chạy lệnh và bắt buộc exit đúng bằng `N`. Lệnh thành công phải trả 0; lệnh bị từ chối có chủ đích phải trả đúng 2 (trả 0 cũng là lỗi). Sai exit là cả khối dừng ngay và thoát 1.

```sh
(
set -eu
expect_exit() {
  want=$1; shift; rc=0
  "$@" || rc=$?
  [ "$rc" -eq "$want" ] || { echo "LỖI: '$*' exit $rc, cần $want" >&2; exit 1; }
}
S="$(mktemp -d)"
trap 'rm -rf "$S"' EXIT

F="$PWD/tests/fixtures"
export POLICY_DIR="$F/policy" OMP_CONFIG="$F/omp.yml" ALIASES_JSON="$F/policy/aliases.json"
export CONDUCTOR="$F/bin/fake-conductor" ORCA="$F/bin/fake-orca" OMP="$F/bin/fake-omp"

expect_exit 0 bin/policy-check --json
expect_exit 0 bin/pick personal implement
expect_exit 0 bin/pick personal review --against anthropic/claude-sonnet-5-5
expect_exit 2 bin/pick personal review
expect_exit 0 bin/report-check "$F/worker-report.json" "$F/task-spec.yaml"

printf '[user]\n\tname = demo\n\temail = demo@example.invalid\n' > "$S/gitconfig"
export GIT_CONFIG_GLOBAL="$S/gitconfig" GIT_CONFIG_NOSYSTEM=1
git -C "$S" init -q -b main
git -C "$S" remote add origin https://github.com/acme/demo.git
git -C "$S" commit -q --allow-empty -m init
expect_exit 0 bin/alias-guard personal "$S"
git -C "$S" remote set-url origin https://github.com/other/demo.git
expect_exit 2 bin/alias-guard personal "$S"

export ORCA_LEDGER="$S/ledger.jsonl"
expect_exit 0 bin/ledger-append "$F/ledger-record.json"
echo "OK: toàn bộ khối lệnh đạt"
)
```

Các bước theo thứ tự: kiểm policy mẫu; chọn model cho `implement`; chọn model review khác hãng; `pick review` không `--against` (phải bị từ chối, exit 2); kiểm report mẫu; tạo repo thử trong thư mục tạm với danh tính giả, `alias-guard` pass; đổi remote sang prefix lạ, `alias-guard` phải từ chối (exit 2); ghi một dòng ledger vào file tạm. Khối không có chú thích `#` để dán được vào zsh mặc định của macOS (zsh tương tác mặc định không coi `#` là chú thích).

**Dấu hiệu đạt:** dòng cuối in `OK: toàn bộ khối lệnh đạt` và exit của cả khối là 0. Hai lệnh bị từ chối (`pick ... review` không `--against`, `alias-guard` với remote lạ) in thông điệp từ chối nhưng vẫn được tính là đạt vì đúng exit 2; `alias-guard` lần 2 in `"verdict": "refused"`. Sai exit ở bất kỳ lệnh nào: in `LỖI: ...` ra stderr và khối thoát 1. Có thể thêm bộ test đầy đủ (khoảng 10 giây, git và dịch vụ ngoài đều được giả hoặc dùng repo tạm):

```sh
python3 -I -m unittest discover -s tests -t .
```

**Khi gặp lỗi:**

| Triệu chứng | Nguyên nhân | Cách xử lý |
|---|---|---|
| `policy-check`: `"verdict": "error"`, exit 3 (`cannot load policy directory`); `pick`: exit 2 cùng thông điệp | `POLICY_DIR` trỏ sai hoặc thư mục thiếu `providers.json`/`aliases.json` | Trỏ `POLICY_DIR` tới thư mục policy có đủ file; để thử, dùng `tests/fixtures/policy` |
| `pick`: `omp modelRoles has no selector for role X` (exit 2); `policy-check`: `role_unmapped` | Cấu hình omp không có route cho role đó | Thêm `modelRoles.<role>` vào cấu hình omp (`OMP_CONFIG`), rồi chạy lại `policy-check` |
| `pick`: `omp usage failed` (exit 2) hoặc `conductor status failed` | Không lấy được quota/identity: omp hoặc `conductor.py` chưa cài, chưa đăng nhập hoặc lỗi | Đăng nhập trong chính công cụ đó (không dán key vào đây); để thử offline, đặt `OMP`/`CONDUCTOR`/`ORCA` trỏ tới `fake-*` như trên |
| `pick`: `unknown profile` (exit 2) | Chưa có `profiles/<tên>.json` | Dùng `bin/new-profile <tên> --bot TÊN --root DIR` (mặc định chỉ in thử), rồi chủ policy gán nhà cung cấp và danh tính |
| `pick`: exit 3 | Đầy `limits` (tổng hoặc theo provider) | Chờ worker xong hoặc nâng `limits` trong policy |
| `alias-guard`: `cannot determine default branch` (exit 3) | Repo thử chưa có commit/nhánh `main` | Tạo commit đầu tiên, như khối lệnh trên |
| `alias-guard`: exit 2 | Remote hoặc email không thuộc profile | Sửa remote/email theo thông điệp (nó nêu cả profile đang sở hữu alias); không đổi git config để lách |
| `pyyaml` báo thiếu | Thiếu PyYAML | `pip install pyyaml` |

## Dùng thật: credential nằm ở hệ thống đăng nhập

Chạy thật cần các thành phần **nằm trên máy bạn, không nằm trong clone**: thư mục policy của bạn, cấu hình omp, `conductor.py` (repo riêng), Orca CLI và omp. Không thể hứa chạy được trên clone nếu thiếu các CLI này.

```sh
export POLICY_DIR=<thư-mục-policy-của-bạn>   # providers.json, aliases.json, profiles/, playbook.md
export CONDUCTOR=<đường-dẫn>/conductor.py    # nếu khác mặc định trong conductor_orca/common.py
bin/policy-check
bin/pick <profile> implement
```

- **Credential không đi qua repo này.** Toolkit không đọc, không nhận và không in key. Quota và đăng nhập do omp, Orca và `conductor.py` tự quản lý bằng hệ thống đăng nhập của chúng; `bin/jev-ask` chỉ gọi `conductor.py judge`, còn khoá TypeSafe do `conductor.py` tự lấy và che. Đừng dán key vào task spec, report, ledger hay issue.
- **Đường dẫn mặc định** của policy, cấu hình omp, `conductor.py`, ledger nằm trong `conductor_orca/common.py`; mỗi thứ có biến môi trường ghi đè (`POLICY_DIR`, `OMP_CONFIG`, `CONDUCTOR`, `ORCA_LEDGER`, `ALIASES_JSON`, `JEV_LOG`, `NANO_BRAIN_URL`).
- **Đừng dán ledger, log hay quota thật vào tài liệu/issue.** Dùng fixture hoặc bản đã che.

## Quan sát (tùy chọn)

Ledger và nhật ký Jev có thể gửi metadata (không nội dung) lên Collector chạy bằng Docker ở loopback, rồi xem trên Phoenix cục bộ. Thành phần này **không bắt buộc**: không có nó, các cổng kiểm tra vẫn chạy. Dữ liệu ở dạng khái niệm: ledger là file JSONL cục bộ; Phoenix lưu vào SQLite trong một Docker volume trên máy. Nhận diện chính xác nguồn nào được nhập (omp, Jev, ledger), cái gì không (`judge.log`, `events.log`), chính sách lọc và cách chạy: [`docs/observability.md`](docs/observability.md) (xem thêm [Run it](docs/observability.md#run-it) và [Ledger export](docs/observability.md#ledger-export-binledger-span)). `bin/ledger-span` phải chạy tay; chưa có gì lên lịch cho nó.

## Tham chiếu từng công cụ

### Cổng kiểm tra kiến trúc

- `bin/policy-check [--json]`: kiểm schema policy, sở hữu alias duy nhất, route role/provider, độc lập hãng model, và quy tắc MiniMax chỉ cho `chore`. `POLICY_DIR` và `OMP_CONFIG` ghi đè nơi đọc; không bao giờ ghi policy. Exit 0 pass, 2 có lỗi policy, 3 không đọc được policy.
- `bin/pick <profile> <role> [--against provider/model] [--json]`: chọn selector từ role/fallback của omp, sau khi áp policy, độc lập hãng model, chặn của conductor, sức chứa Orca/conductor và quota omp. `review` và `verify` bắt buộc có `--against` là đúng một model thực thi đã biết. Exit 2: không có selector được phép; exit 3: đầy sức chứa. Quota chưa biết vẫn dùng được nhưng xếp sau ứng viên có quota dương.
- `bin/report-check <report.json> <spec.yaml> [--worktree PATH --base SHA]`: bắt buộc có bằng chứng theo tiêu chí, đúng phạm vi, không xoá test. Với `--worktree`, kiểm cả thay đổi đã commit, staged, chưa staged và file mới để phát hiện lệch phạm vi và làm yếu test, không sửa index của bạn. Exit 0 pass, 2 không đạt, 3 không đọc được đầu vào.
- `bin/ledger-append [record.json|-]`: đóng dấu một dòng ledger hợp lệ với nguồn gốc schema/policy/playbook/model-role rồi ghi nối vào `ORCA_LEDGER` (mặc định `~/.conductor/orca-ledger.jsonl`). Cần `POLICY_DIR` là một repo git (để lấy commit).
- `bin/new-profile <tên> --bot TÊN --root DIR [--apply]`: mặc định chỉ in thử. `--apply` chỉ ghi profile, một mục danh tính `null` và thư mục root; nó in nhưng không chạy lệnh NanoBrain và `orca bot create --offer`.

### `bin/alias-guard <profile> <worktree> [--pre-push]`

Kiểm danh tính xác định theo `aliases.json` (`ALIASES_JSON` ghi đè). JSON ra stdout; exit **0** pass, **2** từ chối, **3** lỗi cấu hình.

1. mọi remote URL (fetch và push) bắt đầu bằng một `remote_prefixes` của profile hoặc dùng một `ssh_aliases` của profile;
2. `git config user.email` hiệu lực nằm trong `git_emails` (`"global"` = `git config --global user.email`);
3. mọi tác giả commit trên nhánh kể từ merge-base với nhánh mặc định (`origin/HEAD`, `origin/main|master`, `main|master`) đều được phép;
4. alias thuộc profile khác bị từ chối và thông điệp nêu chủ sở hữu; ssh alias chưa gán bị từ chối, không nêu chủ.

Profile có các field `null` từ chối mọi thứ. Chỉ chạy lệnh git chỉ đọc. `--pre-push` là chế độ hook của git: đọc các dòng ref trên stdin, chỉ kiểm commit sắp push và URL push.

`bin/install-pre-push <worktree> [--profile P] [--force]` ghi `<hooks>/pre-push` chạy `alias-guard "${CONDUCTOR_PROFILE:-P}" <worktree> --pre-push "$@"` (đóng cửa nếu không có profile). Không sửa git config và từ chối ghi đè hook có sẵn. Repo này **không cài hook ở đâu cả**; nó chỉ được kiểm trên repo tạm.

### `bin/jev-ask`: gọi Jev có ghi log

Bọc mỏng quanh `conductor.py judge` (cùng schema câu hỏi với `playbook.md`). Cần `conductor.py` thật đã đăng nhập, **không** nằm trong chạy thử offline.

```sh
bin/jev-ask --profile <profile> --item 12 --purpose lane \
  --questions '{"lane":{"type":"choice","criteria":{"tiny":"one-line change","normal":"a feature"}}}' \
  --state '{"task":"fix typo in README"}'
```

- In JSON trả lời của Jev. Ghi một dòng có phiên bản cho mỗi lần gọi vào `~/.conductor/judge.log` (`JEV_LOG` ghi đè): `{schema_version, ts, profile, item, purpose, questions, answers, confidence, latency_s, tokens}`. Lần gọi lỗi cũng được ghi, kèm `error`.
- Không đụng tới key TypeSafe (`conductor.py` lấy và che). Exit 0 ok, 1 lỗi TypeSafe (lý do ngắn ở stderr), 2 đầu vào sai.
- Kiểm với API thật: `choice` = `criteria` là object; `noul` = `instructions`; **`score` = `criteria` là một _list_ nhãn** (`score` là chỉ số `0..len-1`).
- `conductor.py judge` cắt đầu ra ở 4000 ký tự: giữ mỗi lần gọi khoảng 6 câu `score` trở xuống.
- `CONDUCTOR=<đường dẫn>` ghi đè vị trí `conductor.py`.

### `bin/context-pack <profile> <repo-name> --task <spec.md> [--files a,b] [--max-bytes 4096] [--item N]`

Tạo context pack Markdown cho spec worker, từ HTTP API nano-brain cục bộ (`http://localhost:3101/api/v1`, `NANO_BRAIN_URL` ghi đè; chỉ gọi đọc).

- Workspace lấy từ `nano_brain_workspace` trong `profiles/<profile>.json`, đối chiếu `GET /workspaces` (tên hoặc hash). Không dùng đường dẫn worktree của Orca.
- Thu thập: mục gắn thẻ `company:<company>` và `company:all` (quyết định, bài học), phiên cũ (`session_context`) theo tên repo và từ khoá task, cùng `symbols` và `graph/impact` cho `--files`.
- Jev chấm mỗi kết quả bằng câu `score` (không/phần nào/rất liên quan, chuẩn hoá 0..1, 6 kết quả mỗi lần gọi). Giữ kết quả >= 0.5, tốt nhất trước, tối đa `--max-bytes` (giới hạn cứng).
- Workspace chưa đăng ký, nano-brain tắt, hoặc Jev lỗi: pack ghi rõ và exit 0 (Jev lỗi: giữ kết quả theo thứ tự tìm, không chấm điểm).
- Đặc điểm nano-brain: `/query` bỏ qua `tags`, `/search` tôn trọng nên gọi theo từng từ khoá qua `/search`.
- Nếu workspace đăng ký là thư mục cha chứa repo, pack dùng nó và nói rõ điều đó. Ví dụ một lần chạy thật: [`docs/examples/context-pack-showcase.md`](docs/examples/context-pack-showcase.md).

### `rules/ttsr/*.md`: rule câu hỏi TTSR của omp

`test-guard`, `evidence-guard`, `scope-guard`, `danger-guard`, `alias-guard`, `nanobrain-first`. Mỗi rule có `condition` regex rẻ (lọc trước), `scope`, `question` và nội dung phản hồi chèn vào worker. Đây là **cảnh báo sớm**; cổng thật là `bin/alias-guard`, `bin/policy-check`, `bin/report-check`.

Cách omp chạy chúng (đã kiểm):

- Rule có `question` được role `judge` xét lúc chạy. Với `ttsr.judge=auto` (mặc định) chỉ xét **khi `modelRoles.judge` là một model Jev native của TypeSafe**; ngược lại câu hỏi không được xét và rule không kích hoạt. Xem `modelRoles.judge` trong cấu hình omp của bạn.
- `omp ttsr test` không bao giờ gọi judge: nó chỉ cho biết regex lọc trước và scope có khớp (`matched.regex`). Vì vậy mọi rule đều có `condition`; câu hỏi được kiểm riêng bằng Jev ([`scripts/validate_ttsr.py`](scripts/validate_ttsr.py)).
- `--config` là cờ của lệnh `omp` chính và đặt **trước** subcommand; `ttsr test` / `config get` bỏ qua overlay, còn chạy thật (`omp --config ... -p ...`) thì dùng overlay.
- Overlay chỉ cho một lần chạy: [`config/jev-judge-overlay.yml`](config/jev-judge-overlay.yml) đặt `modelRoles.judge: "typesafe/jev-latest"`. Dùng `omp --config <đường-dẫn-tới-repo>/config/jev-judge-overlay.yml ...`.

Nơi omp tìm rule (repo này không cài sẵn):

| Cấp | Vị trí | Dùng cho |
|---|---|---|
| Dự án | `<repo>/.omp/rules/*.md` (cũng `.agent/rules`, `.agents/rules`, đi ngược lên từ cwd) | rule cho một repo hoặc worktree Orca; copy hoặc symlink vào worktree của worker |
| Toàn cục | `~/.omp/agent/rules/*.md` (thư mục agent; cũng `~/.agent/rules`) | mọi lần chạy omp của người dùng đó |

Cấp dự án đã kiểm thật (`omp ttsr list` và một lần chạy thật trong repo tạm có `.omp/rules/`); đường toàn cục suy ra từ bộ nạp của omp và cố ý không thử để khỏi đụng `~/.omp`.

Cài (khi đã được duyệt): `mkdir -p ~/.omp/agent/rules && cp rules/ttsr/*.md ~/.omp/agent/rules/`, rồi đặt `modelRoles.judge` thành `typesafe/jev-latest`. Theo từng worker: `cp rules/ttsr/*.md <worktree>/.omp/rules/` và chạy omp với `--config <đường-dẫn>/config/jev-judge-overlay.yml`. Kiểm bằng `omp ttsr list`. Tắt một rule bằng `ttsr.disabledRules`.

Giới hạn: judge chỉ thấy những gì omp đưa vào (câu trả lời hoặc lời gọi công cụ). `alias-guard` hoạt động tốt nhất khi các field profile (`git_emails`, `ssh_aliases`, `remote_prefixes`) xuất hiện trong ngữ cảnh worker; `scope-guard` cần danh sách file trong spec; `nanobrain-first` chỉ thấy những gì có trong luồng.

Bằng chứng kiểm định: [`docs/examples/ttsr-validation.txt`](docs/examples/ttsr-validation.txt) (19 ca, lọc trước bằng `omp ttsr test` cộng câu hỏi bằng Jev).

## Ai gọi cái gì

| Ai | Khi nào | Lệnh |
|---|---|---|
| Bot công ty | điểm kiểm Jev trong playbook (lane, role, parse kết luận, CI chập chờn) | `bin/jev-ask --profile <company> --item <n> --purpose <checkpoint> --questions ... --state ...` |
| Bot công ty | bước 2, tìm lại ngữ cảnh và context pack | `bin/context-pack <profile> <repo> --task <spec.md> --files a,b > pack.md`, rồi dán vào spec worker |
| Bot công ty | bước 5 và bước 9, danh tính | `bin/alias-guard <profile> <worktree>`; khác 0 thì chặn giao việc hoặc PR |
| Bot hoặc worker | một lần cho mỗi worktree | `bin/install-pre-push <worktree> --profile <profile>` (chặn push với email hoặc remote lạ) |
| Worker omp | mọi câu trả lời và lời gọi công cụ | các rule TTSR, Jev xét qua role `judge` (**tự chạy** sau khi bạn cài rule, không do toolkit gọi) |

## Chi phí Jev đã đo (chạy thật ngày 2026-11-23, `~/.conductor/judge.log`; chỉ tham khảo)

| Mục đích | Lần gọi | Độ trễ (s) trung bình / trung vị / lớn nhất | Token vào | Token ra |
|---|---|---|---|---|
| `context-pack-score` (4-6 câu `score` mỗi lần) | 6 | 0.36 / 0.35 / 0.44 | ~1290 | ~79 |
| `ttsr-validate` (1 câu `noul` mỗi lần) | 57 | 0.38 / 0.36 / 0.64 | ~374 | ~20 |
| Tất cả | 63 | 0.37 / 0.36 / 0.64 (p90 0.44) | ~461 | ~26 |

Một context pack tốn khoảng 3 lần gọi Jev (khoảng 1 giây) cộng khoảng 1.5 giây truy vấn nano-brain. Hiệu chuẩn thấy khi kiểm: `noul` trả 0.77-0.99 cho vi phạm và 0.03-0.26 cho ca sạch; một ca âm tính của `alias-guard` đạt 0.64-0.68 cho đến khi profile được viết đúng định dạng field (`remote_prefixes=[...]`), nên giữ định dạng đó trong spec.

## Tài liệu liên quan

- [`docs/architecture.md`](docs/architecture.md): các lớp, hợp đồng phiên bản, chọn model, điểm mở rộng, quy trình thay đổi.
- [`docs/observability.md`](docs/observability.md): Collector, Phoenix, chính sách lọc metadata, xuất ledger.
- [`schemas/`](schemas/): bảy JSON Schema của hợp đồng phiên bản 1.
- [`tests/fixtures/`](tests/fixtures/): policy, cấu hình omp, task spec, report và ledger mẫu dùng ở trên.
