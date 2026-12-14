# Kế hoạch toàn dự án – Orchestrate December-26 "Are the Campaigns Working?"

> File làm việc của người thi, ở gốc repo, **không** đưa vào `code.zip`.
> Bản 3, rút gọn lúc 14:45 ngày 13/12/2026 (giờ VN), vì lịch bản 2 trễ ~6 giờ (chưa có code). **Mục 4–5 bên dưới thay bằng mục "Bản 3" ngay sau đây; phần còn lại giữ làm tham khảo.**
>
> ### Tiến độ (cập nhật 18:30, 13/12)
> | Hạng mục | Trạng thái |
> |---|---|
> | P1 lõi deterministic (`data`, `metrics`, `candidates`, `verify`) | **Xong.** 37 mẫu: số liệu 100%, allocation 37/37, verifier 0 lỗi |
> | P2 bundle + prompt + runner + ghép plan + dòng dự phòng | **Xong.** `tools.py`, `runner.py` (OpenCode và Claude CLI), `assemble.py`, `router.py`, `main.py` |
> | Model runtime | DeepSeek free và Gemini free **hết hạn mức** → **Claude Haiku 5.5 qua `claude -p`** (gói Pro, `--safe-mode`, tắt tool, đã kiểm tra cô lập) |
> | Media | Video 23/28 (Gemini), ảnh **52/52 creative = 60 file** (Haiku). Còn 5 video (15 ad), không có ffmpeg |
> | **Nhóm 1 (266)** | **200/266 xong.** Đợt 51–100 (396 s) và 101–200 (800 s, 4 luồng): 0 lỗi, 0 dòng dự phòng. Tổng 200 case: 191 model viết thẳng, 9 qua một vòng sửa |
> | Nhóm 2 (22), 3 (154), 4 (58) | Chưa chạy |
> | `output.csv` | 500 dòng = **200 model + 300 deterministic**, **0 lỗi verifier** |
> | Token (200 case đang dùng) | Planning 212 lần gọi Haiku, ~3,17M vào, ~1,36M ra, ~$1,22 quy đổi giá API. Toàn bộ đầu ra (kể cả media) 287 lần gọi, ~4,8M token, ~$1,27 |
> | Evaluator, README, `usage_report.md`, đóng gói | **Đã làm lại cho 200 case.** Evaluator: PASS 264, WARN 236, FAIL 0 (judge giữ 10 verdict cũ, thuộc 50 case đầu, không đổi). `code.zip` 1,6 MB, giải nén thử ra `output.csv` giống từng byte. `chat_transcript.zip` **chưa làm lại** (đóng phiên rồi chạy `package_submission.py --transcript`) |
>
> **Sửa trong lúc chạy:** scope đủ điều kiện có cap NULL (73 case) trước bị coi là $0; mô tả video chứa ID segment sau cutoff → lọc trong `inspect_creative`; nguồn trích của creative phải ≤ `as_of`; verifier báo lỗi khi text nhắc "bundle/candidate plan/pipeline" để model tự sửa.
>
> **Gói dự phòng đã sẵn ở gốc repo:** `output.csv`, `code.zip`, `chat_transcript.zip` — nộp được ngay nếu không kịp chạy thêm.
> **Sau mỗi đợt chạy thêm, làm lại gói (khoảng 1 phút, không gọi model trừ judge):**
> 1. `python code/main.py --offline` (dựng lại `output.csv` + trace từ cache)
> 2. `python code/evaluation/main.py --keep-judge` (hoặc `--judge 10` để chấm mẫu mới, tốn ~$0,15 quy đổi)
> 3. `python code/evaluation/usage_report.py`
> 4. Đóng phiên Claude Code rồi `python code/package_submission.py --transcript` (tạo lại `code.zip`, tự kiểm tra giải nén, tạo lại `chat_transcript.zip`)
>
> **Lịch còn lại (giờ VN):** 15:50–16:40 nhóm 1 còn 216 case (~10 phút/50 case với 4 luồng) — mỗi đợt chờ duyệt; 16:40–17:00 nhóm 2–3 nếu hạn mức Pro còn; song song viết evaluator (deterministic cho 500 case + Claude chấm mẫu); 17:15–18:00 README, `usage_report.md`, đóng gói; 18:00–18:30 nộp.
>
> **Quyết định đã chốt:** scope đủ điều kiện có cap NULL = không có cap ở cấp scope (giả định, mẫu không có); A/B phân tích chỉ những test chạy trong scope của case; trích báo cáo của mọi cặp đủ điều kiện; gặp lỗi hạn mức thì dừng, không ghi dòng dự phòng vào cache; case chưa chạy model giữ dòng deterministic.
>
> ### Bản 3 – kiến trúc và lịch rút gọn
> - **Bỏ MCP server và vòng lặp agent nhiều lượt.** Tool là hàm Python (`tools.py`), pipeline gọi chúng cho từng case, ghi mỗi lần gọi vào trace, gom thành *case bundle*.
> - **Lõi deterministic** (`data.py`, `metrics.py`, `candidates.py`, `verify.py`): tính mọi cặp ad × scope, trạng thái, `meets_limit`, cap hiệu lực, plan ứng viên.
> - **Một lần gọi DeepSeek / case** (`opencode run`, đọc bundle): chọn phần cần đọc hiểu (measurement_definition, phiên bản limit, A/B cô lập được không), viết creative, comparison, rationale. Verifier sai → sửa 1 vòng. Hỏng → **dòng dự phòng** từ plan ứng viên.
> - Media: chỉ mô tả ảnh/video được câu hỏi hoặc ad cần dùng nhắc tới; cache.
> - Evaluator: deterministic cho 500 case; Claude judge theo lô cho WARN/FAIL + mẫu ngẫu nhiên.
>
> | Giờ | Pha | Cổng |
> |---|---|---|
> | 14:45–16:15 | P1 lõi deterministic | Số liệu 37 mẫu khớp ≥ 95%; verifier 0 lỗi trên đáp án mẫu |
> | 16:15–17:00 | P2 bundle + prompt + runner, media nền | 1 → 5 → 37 mẫu |
> | 17:00–17:30 | P3 chạy 500 (nền) + evaluator | 500 dòng, verifier sạch |
> | 17:30–18:15 | P4 README, đóng gói, kiểm tra | Giải nén thử |
> | 18:15–18:30 | Nộp | |
> Hạn nộp ước tính ~19:30 hôm nay (đồng hồ trên trang; trang không ghi múi giờ – kiểm tra lại). **Mục tiêu nộp trước 18:30.**

---

## 0. Nguyên tắc làm việc

1. **Claude làm mọi việc làm được mà không cần API**: đọc đề, phân tích dữ liệu, viết toàn bộ code (tool, verifier, MCP server, pipeline, evaluator), tính toán số liệu, chấm bài trên mẫu, viết README và báo cáo, đóng gói.
2. **Chỉ gọi model qua API khi đề bắt buộc phải có model**:
   - DeepSeek V4.1 Flash Free (qua `opencode run`): ra quyết định cho từng case (đề phạt code thuần deterministic) và đọc 60 ảnh.
   - Gemini: đọc 28 video (DeepSeek không nhận video).
3. **Kiểm tra trước khi gọi API**: mỗi bước gọi API đều có cổng kiểm tra – dry-run không gọi API trước, rồi chạy 1 → 5 → 37 mẫu, đạt mới chạy 500. Mọi phản hồi được cache, chạy lại không gọi lại.
4. **Claude là giám khảo**: chấm kết quả trên 37 mẫu trong lúc phát triển, và là model judge trong evaluator (mục 7).
5. Không hardcode case/nhãn; `output.csv` chỉ do pipeline ghi; mọi con số do code tính, model không tự nhẩm.
6. Mỗi lượt làm việc ghi vào `log.txt` theo format `AGENTS.md`.

---

## 1. Đề chấm gì (đọc kỹ README, problem_statement, SUBMISSION)

**Điểm output** (README – Evaluation): kế hoạch dùng **ad và placement hợp lệ**, **khớp ngân sách**, phục vụ **mục tiêu chính** và **giới hạn chỉ số phụ**; metric, khuyến nghị creative, phát hiện từ A/B hoặc test đề xuất, trích dẫn và rationale phải **suy ra từ bằng chứng có trước `as_of`**.

**Yêu cầu cứng:**
- Đọc CSV và file media cục bộ; `output.csv` đúng schema; có quy trình evaluation; không hardcode; không chỉ dùng deterministic/regex.
- Agent: tool lấy brief, truy vấn hiệu quả, xem creative; dùng A/B có sẵn hoặc đề xuất test.
- Evaluator: chấm **Evidence / Reasoning / Decision**; `evaluation/evaluation.md` một verdict mỗi case chấm; `evaluation/usage_report.md` (provider, model, số lần gọi, token vào/ra, tổng, trung bình/request, chi phí ước tính, tách theo model).
- `code.zip`: agent, evaluator, tool, prompt, dependency, cấu hình mẫu, README (setup + **một lệnh** tái tạo `output.csv`, cách dùng comparison, cách evaluator chấm, chi phí và tính không tất định), **trace agent của các case chấm**, hai báo cáo.
- `chat_transcript.zip` = `log.txt` + `agent-trace.zip`.

**Quy tắc nghiệp vụ trong đề (checklist cho prompt + verifier):**
- Chỉ dùng record có `reported_on ≤ as_of`; `settles_on > as_of` → `pending`; không có số liệu/mẫu số 0 → `unavailable`; phủ một phần cửa sổ → `partial_window`; dự báo → `projected`.
- Ad từ `ads.ad_source`: `campaign` (của client) hay `peer`. Peer chỉ làm benchmark khi mục tiêu, khán giả, cửa sổ đo tương đương.
- A/B: chỉ ghi công cho một yếu tố khi các yếu tố khác giữ cố định; khác nhiều yếu tố → so sánh cả ad. Test ngôn ngữ: xét cả ngôn ngữ copy lẫn ngôn ngữ khán giả. Arm nhiều delivery → nêu delivery và gộp khi hợp lý.
- Test đề xuất: arms, `varied`, `held_fixed`, `decision_rule` (kết quả primary + secondary nào thì đổi). Có giá → `estimated_cost_usd` (2 arm + phí một lần), `available_for_test_usd` (ngân sách còn **sau rollout**), `fits_budget`; có hạn dùng kết quả → `fits_deadline` (tính cả thời gian chạy + báo cáo).
- `unallocated_budget_usd` = ngân sách − tổng rollout (không trừ chi phí test).
- Creative: trích đúng timestamp (ms từ đầu video gốc, nêu biên đoạn khi câu hỏi phụ thuộc đoạn đã chạy), chi tiết ảnh, câu copy. Yêu cầu creative mới → brief: cảnh ảnh/video, headline/copy, CTA, kèm bằng chứng.

---

## 2. Phát hiện từ dữ liệu

**Quy mô:** 500 case chấm (`case_36`–`case_643`), 37 mẫu có đáp án; 30 brief; 221 ad (207 client, 14 peer); 1.239 scope; 2.155 delivery; 4.571 outcome report (166 `measurement_definition`); 2.193 secondary report; 792 ad limit; 98 A/B test; 594 video segment; 28 video + 60 ảnh.

**Dạng câu hỏi (phân loại thô theo từ khoá trên 500 câu):** ~229 câu thuần phân bổ; ~270 câu kèm yêu cầu khác: dòng copy (109), A/B đã xong (94), đề xuất test (91), video/timestamp (81), chi tiết ảnh (66), hạn/settle (63), dự báo/khoảng (40), peer (19), giá test (14), stress test "thêm 1 lỗi" (8), brief creative mới (5), ngôn ngữ (4). Câu chấm ngắn hơn và mở hơn câu mẫu (TB 383 ký tự); có ràng buộc ẩn trong câu, VD "cần ít nhất 10 outcome xác nhận trước khi chi cho phương án chưa chứng minh". Số scope/case chấm: 1 (44), 2 (355), 3 (92), 4 (9).

**Quy ước trong đáp án mẫu:**
- `decision_metrics_json` liệt kê **mọi cặp ad × scope** liên quan (kể cả scope không đủ điều kiện), có thêm `spend_usd`, `qualifying_outcomes`; secondary có `numerator/denominator` khi cần. Tên primary = objective (`cost_per_outcome` USD, `net_value` USD, `max_confirmed_outcomes` count); secondary đơn vị percent, làm tròn 2 chữ số.
- `net_value` = outcome × giá trị/đơn vị − spend (VD 19 × $26 − $58 = $436); `incentive_cost_usd` (nếu có) trừ thêm theo outcome – xác minh trên mẫu.
- Primary trong mẫu luôn `confirmed`; secondary `pending` khi báo cáo về sau `as_of` → `meets_limit: null`, không được chọn ad đó.
- `evidence_refs_json` 8–27 nguồn; loại: `case_*`, `scope_*`, `delivery_*`, `outcome-report_*`, `secondary-report_*`, `ad_*`, `ad-limit_*`, `ab-test_*`, `video-segment_*`.
- Rationale 2–3 câu, nói thẳng quyết định và lý do theo giới hạn.

**Bẫy cần đọc bằng model (không làm bằng regex được):**
- `measurement_definition` → báo cáo nào khớp `success_event` / định nghĩa trong câu hỏi.
- Nhiều phiên bản `ad_limits` (provisional / revised / signed / next window / backup capacity) + `effective_on`, `reported_on` → giới hạn nào hiệu lực tại `as_of`.
- `ab_tests.assignment_method / changed_element / held_fixed` → test có cô lập được yếu tố không; payload thật đi theo delivery nào.
- `case_scopes.eligible` NULL ở 45 dòng; `max_spend_usd` NULL ở 593 dòng.
- **Ảnh:** ad_71/ad_74 có copy "Panchvati, Nashik" nhưng ảnh in địa chỉ Sambhajinagar → `ad-limit_02` cap $0; `ad-limit_703/705` chỉ duyệt bản ảnh **cắt còn 76% chiều cao phía trên** (bỏ địa chỉ), cap $150. → mô tả ảnh phải ghi **vị trí theo chiều dọc** của từng chữ/chi tiết để agent suy luận về bản cắt.

---

## 3. Phân vai model

| Vai | Ai | Khi nào |
|---|---|---|
| Kế hoạch, code, phân tích, tính toán, verifier, README, đóng gói | **Claude** (Claude Code) | Lúc xây dựng |
| Giám khảo trên mẫu (so đáp án, đọc trace) | **Claude** (Claude Code) | Lúc xây dựng, sau mỗi lần chạy mẫu |
| Giám khảo trong evaluator (LLM judge) | **Claude** qua Claude Code CLI `claude -p` | Chạy evaluator trên 500 case |
| Ra quyết định từng case (agent) | DeepSeek V4.1 Flash Free qua `opencode run` | Chạy pipeline |
| Mô tả 60 ảnh (một lần, cache) | DeepSeek V4.1 Flash Free qua `opencode run -f` | Pre-pass |
| Mô tả 28 video (một lần, cache) | Gemini `gemini-3.5-flash` | Pre-pass |

Smoke test đã xác nhận (13/12 08:02–08:25): Gemini đọc mp4 đúng đoạn 3–4 s; DeepSeek free **chỉ** chạy qua OpenCode (gọi HTTP trực tiếp → 429 FreeUsageLimitError; bản trả phí → 403 Account.Disabled); qua `opencode run`: trả lời ~4 s, đọc ảnh đúng ~7 s, 8 lượt song song đều đạt.

---

## 4. Kiến trúc

```
                    (Claude viết toàn bộ phần này)
dataset/ ─► data.py ─► tools.py (tra cứu + tính metric + kiểm tra) ─► mcp_server.py (stdio)
                                                                         ▲
media pre-pass: Gemini (video) + DeepSeek (ảnh) ─► .cache/media/*.json ──┘
                                                                         │ tool calls
main.py ─► mỗi case: opencode run --agent campaign-planner --format json ┘
        ─► agent gọi submit_plan(plan) ─► verifier ─► lỗi thì trả lại agent sửa (≤2 vòng)
        ─► .cache/plans/case_X.json + traces/case_X.jsonl ─► writer.py ─► output.csv
evaluation/main.py ─► kiểm tra deterministic + Claude judge ─► evaluation.md, usage_report.md
```

### 4.1 Cấu trúc `code/`
| File | Nội dung |
|---|---|
| `campaigns/data.py` | Nạp 8 SQLite + CSV + brief vào bộ nhớ; tra theo case/scope/delivery/ad; lọc theo `as_of` |
| `campaigns/metrics.py` | Tính deterministic: spend, outcome, cost/outcome, net value, rate, `meets_limit` theo operator, trạng thái (confirmed/pending/…), cushion, "thêm k lỗi thì sao", chi phí test, độ khả thi theo hạn |
| `campaigns/tools.py` | Logic các tool (mục 4.2), trả JSON gọn có ID nguồn |
| `campaigns/verify.py` | Kiểm tra cứng một plan (mục 4.3) |
| `campaigns/mcp_server.py` | MCP server stdio cho OpenCode (thư viện `mcp`) |
| `campaigns/media.py` | Pre-pass ảnh/video, cache theo hash file |
| `campaigns/runner.py` | Gọi `opencode run`, đọc event JSON, lưu trace, đếm token, retry/backoff, song song có giới hạn |
| `campaigns/writer.py` | Ghi CSV đúng header, JSON một dòng, UTF-8, LF |
| `runtime/opencode.json` + `runtime/agents/campaign-planner.md` | Cấu hình agent: model, prompt hệ thống, **tắt tool có sẵn** (bash, edit, read, webfetch), chỉ bật tool MCP |
| `main.py` | `--samples`, `--case`, `--limit`, `--workers`, `--media-only`, `--no-llm` (chỉ kiểm tra dữ liệu) |
| `evaluation/main.py` | Evaluator (mục 7) |
| `explain.py` | In lý do một case từ trace (dùng khi phỏng vấn) |
| `smoke_test.py` | Đã có |

**Cô lập runtime:** OpenCode đọc `AGENTS.md` của thư mục làm việc → `AGENTS.md` gốc repo (hướng dẫn ghi `log.txt` cho dev) **không được** lọt vào agent runtime. Chạy `opencode run` với thư mục làm việc riêng ngoài repo (tạo từ `code/runtime/`), kiểm tra bằng một lần chạy thử rằng agent không thấy `AGENTS.md`.

### 4.2 Tool cho agent (qua MCP)
| Tool | Trả về |
|---|---|
| `get_request(case_id)` | Dòng request (budget, objective, success_event, giới hạn, as_of, deadline, giá trị) |
| `get_brief(campaign_id)` | Nội dung brief |
| `list_scopes(case_id)` | Scope: thị trường, khán giả, kênh, ngôn ngữ, eligible, cap |
| `get_deliveries(scope_id)` | Delivery + ad_id + spend/impressions/clicks |
| `get_outcomes(delivery_id)` | Outcome report kèm `measurement_definition`, `reported_on`, `settles_on`, nhãn trước/sau cutoff |
| `get_secondary(delivery_id)` | Secondary report kèm tử/mẫu số, cửa sổ, nhãn cutoff |
| `get_ad_limits(ad_id, scope_id)` | Mọi phiên bản limit + lý do + ngày |
| `get_ad(ad_id)` | Copy, CTA, media, nguồn (client/peer) |
| `inspect_creative(ad_id)` | Mô tả ảnh/video từ cache (cảnh theo ms, chữ, CTA, vị trí theo chiều dọc) |
| `get_video_segments(delivery_id)` | Segment metrics |
| `get_ab_test(comparison_id | case_id)` | Arm, delivery, yếu tố đổi/giữ |
| `compute_metrics(rows, objective, ...)` | Số liệu tính sẵn cho các cặp ad×scope agent chọn |
| `check_plan(plan)` / `submit_plan(plan)` | Verifier; `submit_plan` lưu plan khi đạt, trả danh sách lỗi khi không đạt |

### 4.3 Verifier (chạy trong `submit_plan` và lại trong evaluator)
Scope tồn tại, thuộc case, `eligible=1`; ad thuộc campaign và là `campaign` (không phải peer); allocation ≤ cap scope và ≤ ad limit hiệu lực tại `as_of`; Σ allocation ≤ budget; `unallocated` = budget − Σ; số trong `decision_metrics` khớp số tính lại; `meets_limit` đúng operator; ad được cấp tiền không có secondary fail/pending; mọi `source_id` tồn tại và `reported_on ≤ as_of`; comparison đúng trường bắt buộc, chi phí test đúng công thức; JSON đúng schema `output_json.md`.

---

## 5. Lộ trình hôm nay (giờ VN) và cổng kiểm tra

| Giờ | Pha | Ai | Cổng phải đạt trước khi sang pha sau |
|---|---|---|---|
| 08:45–10:15 | **P1 Dữ liệu + metric + verifier** (không API) | Claude | Tính lại `spend_usd`, `qualifying_outcomes`, giá trị primary/secondary, `meets_limit` của 37 mẫu: ≥ 95% dòng khớp đáp án. Verifier chấm 37 đáp án mẫu: 0 lỗi |
| 10:15–10:45 | **P2 Media pre-pass** | Gemini + DeepSeek | Đã thử 1 video + 3 ảnh (đạt). Chạy 28 video (gộp vài video/lần, tôn trọng quota) + 60 ảnh; Claude soát 5 mô tả ngẫu nhiên |
| 10:45–12:15 | **P3 Agent trong OpenCode**: MCP server, cấu hình agent, prompt, `submit_plan`, runner | Claude viết; DeepSeek chạy | Dry-run MCP bằng script (không model). Chạy 1 mẫu → đọc trace; 5 mẫu → Claude chấm; 37 mẫu → điểm so đáp án |
| 12:15–13:45 | **P4 Lặp cải thiện** theo kết quả Claude chấm (prompt, tool, verifier) | Claude | Điểm mẫu ổn định; 0 lỗi verifier; mỗi case ≤ ~15 lượt tool |
| 13:45–15:00 | **P5 Chạy 500** (nền, 6–8 luồng, cache, tiếp tục được khi đứt) | DeepSeek | `output.csv` đủ 500 dòng, header đúng, mọi case_id khớp, verifier 0 lỗi |
| 13:45–15:30 | **P6 Evaluator** (song song với P5): deterministic + Claude judge + `usage_report.md` | Claude | Chạy trên 37 mẫu trước (so verdict với đáp án), rồi trên 500 |
| 15:30–16:30 | **P7 Sửa lỗi theo evaluator**, chạy lại các case lỗi bằng pipeline (không vá tay), hoặc chạy lại cả 500 nếu sửa prompt | Claude + DeepSeek | Lần chạy cuối là lần nộp; usage report khớp lần chạy đó |
| 16:30–17:45 | **P8 README + đóng gói**: stage sạch, `code.zip`, xuất trace, `agent-trace.zip`, `chat_transcript.zip`, kiểm tra theo SUBMISSION | Claude | Giải nén thử, chạy lệnh trong README được |
| 17:45–18:30 | **P9 Nộp** (bạn upload hoặc qua Orchestrate MCP) | Bạn | Nộp trước 18:30 |
| ≤1 giờ sau nộp | Phỏng vấn AI 30 phút, **bật camera** | Bạn | Đọc README + mục 9 trước |

**Phương án cắt nếu trễ** (theo thứ tự): giảm vòng sửa của `submit_plan` xuống 1 → bỏ judge cho case PASS deterministic (judge chỉ chạy case WARN/FAIL + mẫu ngẫu nhiên) → bỏ mô tả ảnh không liên quan đến câu hỏi nào.

---

## 6. Tính điểm cục bộ trên 37 mẫu (Claude viết, không API)
Phân bổ (ad, scope, số tiền) khớp; `unallocated` khớp; metric khớp (±0,01); trạng thái và `meets_limit` khớp; comparison đúng `status` và trường; độ phủ evidence (giao nguồn với đáp án); Claude đọc rationale/finding và chấm định tính.

## 7. Evaluator – Claude là giám khảo
1. **Deterministic cho mọi case** (code): toàn bộ verifier + kiểm tra trace: agent đã gọi `get_request`, `get_brief`, `list_scopes`, outcome/secondary của các delivery đã trích; gọi `inspect_creative` khi câu hỏi nhắc creative/timestamp/ảnh; không trích record sau cutoff.
2. **Claude judge** (`claude -p`, gộp ~10 case/lần): đọc câu hỏi + plan + bằng chứng đã trích, chấm Evidence / Reasoning / Decision → `PASS / WARN / FAIL` + lý do + bước liên quan. Model judge khác model agent → không tự chấm.
3. **Trên 37 mẫu**: thêm so với đáp án để hiệu chỉnh judge.
4. Xuất `evaluation/evaluation.md` (mỗi case một dòng) và `evaluation/usage_report.md` (DeepSeek, Gemini, Claude judge: số lần gọi, token vào/ra, chi phí; DeepSeek free ghi $0 kèm chi phí quy đổi theo giá bản trả phí).
- **Cần bạn quyết:** script cần lệnh `claude` trong PATH. Máy chỉ có bản đi kèm app desktop (đường dẫn riêng, đổi theo phiên bản). Nên cài Claude Code CLI chính thức, hoặc cho phép trỏ `CLAUDE_BIN` tới bản đi kèm. Judge tiêu hạn mức Claude của bạn (ước tính ~50 lần gọi cho 500 case).

## 8. Rủi ro và cách giảm
| Rủi ro | Giảm thiểu |
|---|---|
| DeepSeek free bị giới hạn theo ngày giữa chừng | Cache từng case; runner chạy tiếp từ chỗ dừng; theo dõi tỉ lệ lỗi; dự phòng: đổi `--model` sang model khác trong OpenCode |
| Quota Gemini free | Chỉ 28 video, gộp lần gọi, cache; xong trước 11:00 |
| Agent runtime đọc nhầm `AGENTS.md` dev | Thư mục làm việc riêng, kiểm tra ở P3 |
| Model tự nhẩm sai số | Mọi số lấy từ `compute_metrics`; verifier so lại |
| JSON hỏng / thiếu trường | `submit_plan` kiểm tra schema, trả lỗi cho agent sửa |
| Hết giờ | Cổng theo giờ ở mục 5; phương án cắt |
| Lộ key | `.env` trong `.gitignore`; quét key trước khi zip |

## 9. Chuẩn bị phỏng vấn AI
Phân vai model và lý do; vì sao agent dùng tool + verifier thay vì code thuần; cách xử lý `as_of`/pending; cách chọn ad limit hiệu lực; ví dụ bẫy ảnh Amul (Sambhajinagar, bản cắt 76%); cách Claude chấm; chi phí; điểm yếu đã biết.

## 10. Checklist nộp (SUBMISSION.md)
- [ ] `output.csv` ở gốc repo: header đúng, đúng 500 record, mọi case_id khớp, JSON một dòng, `null`/`0` đúng nghĩa, UTF-8 + LF
- [ ] `code.zip`: nội dung `code/` (không bọc thư mục), README + một lệnh tái tạo, dependency, prompt, cấu hình mẫu (`.env.example`), trace các case chấm, `evaluation/evaluation.md`, `evaluation/usage_report.md`; không `.env`, `.venv`, cache, dataset, zip lồng
- [ ] `chat_transcript.zip`: `log.txt` + `agent-trace.zip` ở gốc; trace Claude Code từ `%USERPROFILE%\.claude\projects\` (phiên này nằm ở `E--obsidian`, lẫn việc vault → chỉ lấy phần liên quan hoặc ghi chú redaction trong `log.txt`); trace OpenCode nếu bạn dùng OpenCode làm trợ lý code
- [ ] Quét key/secret trong mọi file nộp

## 11. Việc cần bạn quyết / làm
- [ ] Lệnh `claude` cho judge: cài Claude Code CLI chính thức, hay dùng bản đi kèm app (mục 7)
- [x] Cài thư viện `mcp` cho Python (đã cài mcp 2.3.0 lúc ~08:55) – Claude sẽ ghi vào `code/requirements.txt`
- [ ] Superpowers cho repo: có/không (khuyên **không** vì còn ít giờ)
- [ ] Nên mở phiên Claude Code mới tại gốc repo cho phần code (trace gọn, không lẫn vault)
