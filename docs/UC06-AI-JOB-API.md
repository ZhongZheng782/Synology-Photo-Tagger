# UC-06 general AI job API — proposed contract (T1)

Mission: PHOTO-TAGGER-API-001. 2026-12-08. Design draft, not deployed.

## Boundary and authentication
Use a separate `/api/v1/ai/jobs` namespace; preserve existing travel and metadata endpoints. HTTPS only; separate high-entropy analysis and write credentials, neither equal to existing metadata/travel credentials or each other. Both disabled by default; explicit scope and enable flag required. Bind every job to the registered NAS owner and personal space, never accept a caller-selected owner. Return 404 for foreign jobs; never expose NAS credentials/session, raw images, sensitive OCR or internal exception details. MLX stays on the existing private analysis path. Analysis token cannot write; write token cannot create/launch analysis. No automatic write on analysis completion.

## Proposed endpoints
| Method/path | Scope | Semantics |
|---|---|---|
| POST /api/v1/ai/jobs | ai:analyze | Create immutable candidate snapshot from complete catalog; require Idempotency-Key |
| GET /api/v1/ai/jobs/{id} | ai:analyze | Owner-scoped status and counts |
| POST /api/v1/ai/jobs/{id}/start | ai:analyze | Start dry-run analysis only |
| POST /api/v1/ai/jobs/{id}/pause | ai:analyze | Cooperative pause after current item |
| POST /api/v1/ai/jobs/{id}/resume | ai:analyze | Resume safe pending items, never uncertain writes |
| GET /api/v1/ai/jobs/{id}/report | ai:analyze | Paginated sanitized results and snapshot digest |
| POST /api/v1/ai/jobs/{id}/write-preview | ai:write | Produce expiring owner/job/snapshot/result-bound confirmation |
| POST /api/v1/ai/jobs/{id}/write | ai:write | Explicit human-approved confirmation; single-use replay-safe operation |

Creation body: space=personal, date_from/date_to required (ISO dates, inclusive, proposed maximum 31 days per job), optional country/location/tags, max_candidates default 100 and maximum 5000, skip_processed=true, dry_run=true. Reject unknown fields and invalid bounds. Country/location are catalog filters, not proof of presence; missing GPS remains unknown. For annual coverage use consecutive date windows and paginate; disclose truncation and catalog last_success_at. Deterministic candidate ordering, persist photo IDs and metadata revision/digest, analysis profile version, criteria and counts. Exclude confirmed successful current-profile items, not merely renamed photos. Idempotency binds owner, credential class, operation and normalized request; mismatched replay 409; transactionally enforce uniqueness and owner concurrency. Proposed status codes 400 invalid, 401 invalid token, 403 scope/HTTPS, 404 unknown or foreign, 409 state/conflict/incomplete catalog, 429 rate/concurrency, 503 disabled/unavailable; 202 accepted, 200 replay/status.

## Lifecycle and threat model
States: preparing -> ready -> analyzing -> analyzed; analyzing -> pausing -> paused -> analyzing; explicit write preview and confirmation -> writing -> completed or needs_review. Failed analysis may retry only eligible items. Persist state and per-item outcomes transactionally. Restart reconciles queued/analysis work, marks uncertain writes needs_review, no blind retry. Reuse existing engine through shared service functions rather than spoofing Web UI sessions. Use locks and transactional claims for concurrent starts and writes; preserve nonempty descriptions and existing tags; read back every mutation; rollback only tags proven added by this job. Reject stale snapshot/preview or changed metadata; confirmation expires and is bound to exact proposed changes. Audit actor class, timestamp, job ID, digest and outcome, never token or private content. Rate-limit by credential and owner; bound payload, pagination and queue size. Treat photo text and model output as untrusted data; no command execution or arbitrary URLs from output. No external OCR or arbitrary image retrieval. Test unauthorized scopes, cross-owner IDs, disabled feature, replay, concurrent starts, restart, stale confirmation, partial failure and redaction. Production enablement and real writes require separate authorization.

## T6 acceptance cases
1. Japan 2017–2026: bounded historical travel windows, evidence-linked fruit observations, distinguish purchase/consumption/display; no GPS inference.
2. Kaohsiung 2025-12-08 through 2026-12-08: read-only catalog query in bounded windows, group GPS/photo labels by date and place, expose photo IDs/count and uncertainty, reconcile hotel/Uber/invoice/map evidence without treating bookings as visits. Known anchors: Han Hsien hotel (Feb 19–21), Feb 19 Chenggong 1st Rd 264-1, Feb 21 Dream Mall address. Exclude future Dec 24 trip. Record coverage, missing GPS and unverified places; do not require anchors to have photos. Any actual tagging pilot requires separate approval.

T1 proposal requires review/approval before implementation; T2–T6 remain pending. No production changes.

## T3 implementation evidence (2026-12-08)
The six analysis-only endpoints are implemented with persistent isolated run/item tables. Restart recovery pauses in-flight runs; start/resume requires trusted session, MLX key and explicit private-MLX verification. External analysis requests specify ocr_engine=none; actual MLX compliance is not yet validated. Reports currently contain only photo IDs, statuses, attempt counts and bounded summary counts, not raw proposals or OCR. T4 must add controlled proposal retention and write confirmation; T5 must validate real private MLX behavior, concurrent execution and credential revocation. Defaults remain disabled. No production deployment or photo writes.

## T4 implementation evidence (2026-12-08)
Controlled-write pilot is tag-only: 1–20 explicit photo IDs per preview, live metadata digest, 15-minute preview, separate ai:write and ai:approve credentials, persisted one-use approval, per-item before/after verification, and restart-to-needs_review for ambiguous writes. Undo requires independent approver and exact verified added tag IDs; changed metadata fails closed. Analysis reports continue to redact raw proposals, while write preview shows proposed new tags. Descriptions are not written, AI version success markers are not set, and real NAS metadata compatibility, concurrent external edits, credential custody and private MLX behavior require T5 validation. The approval credential must be held by a human-controlled client, never by the writing agent; possession is not itself proof of human review. Undo preview expiry is client supplied and not a server-persisted approval; hardening remains required. Defaults disabled; no real photos modified.

## T5 partial hardening evidence (2026-12-08)
Mac-mini remote commit 361a6782: server.py photo_analyze accepts an empty OCR engine and only queues OCR if the value is nonempty; config permits baidu/glm, not none. Client now sends an empty value and rejects responses lacking explicit null OCR state. Source-level compatibility only; deployed service and private transport still require live verification. Undo preview now persists exact digest, owner, job, expiry and single-use state server-side; expired unused write approvals no longer permanently lock the job. 29/29 local tests passed, including expiry tampering and renewed preview. No production enablement or writes.


## Read-only location results (T6.1)

`GET /api/v1/ai/jobs/{job_id}/results?offset=0&limit=50` is disabled by default. Configure a separate >=32-character `PHOTO_TAGGER_AI_RESULTS_TOKEN` (or `_TOKEN_FILE`), `PHOTO_TAGGER_AI_RESULTS_ENABLED=true`, and `PHOTO_TAGGER_AI_RESULTS_SCOPES=ai:read-results`. Never reuse analysis, metadata, travel, write or approval credentials. HTTPS and current trusted owner are required. Limit 1–100, offset 0–5000. Responses use Cache-Control: no-store.

The response exposes photo ID, state, capture time, geographic metadata from the fixed candidate snapshot, GPS presence (not coordinates), and AI tag matches that exactly equal geographic fields in the same item. It does not expose arbitrary model prose, original tags, filename, street/route, raw image, credentials or OCR. Exact matches are corroboration of existing metadata, not independent visual confirmation. Geographic metadata itself may be private; issue credentials only to the authorized owner agent. The snapshot may be stale, GPS presence is not accuracy, and a date/location-filtered candidate set does not prove annual coverage. Existing analysis results can be reused without rerunning MLX or enabling photo writes. Unknown job or other owner returns 404; no mutation endpoints are granted.

Future work: independently reviewed novel landmark extraction, explicit per-job result authorization, result-specific rate limiting, live metadata freshness checks and annual coverage.
