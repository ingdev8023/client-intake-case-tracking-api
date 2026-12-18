# M4-01 — Case notes API and release evidence

Issue [#105](https://github.com/ingdev8023/client-intake-case-tracking-api/issues/105) · 2026-12-18

## Contract

Both routes require an active authenticated admin or staff user under the current single-team demo policy. No assignment or tenant isolation is implied. Do not onboard real client data on the strength of these tests alone.

### POST /cases/{case_id}/notes

Request body (JSON object, exactly these two keys):

```json
{"note_title": "Client contacted", "note_content": "Follow-up required."}
```

Title: string, 1–120 characters after trimming. Content: string, 1–500 after trimming. Unknown fields, missing fields, invalid types, blank values and NUL characters are rejected. Case ID comes from the path; author comes from authenticated identity; creation time comes from the server.

Success: `201 Created`, example response:

```json
{
  "note_id": 42,
  "note_title": "Client contacted",
  "note_content": "Follow-up required.",
  "created_at": "2026-12-18T18:00:00Z",
  "case_id": 1042,
  "created_by": 7
}
```

One transaction locks and validates the parent case, inserts the note, flushes for its ID and inserts `case_note_created` audit metadata (`new_value` is the note ID as a string, `old_value` is null). A pre-commit database failure rolls back both. Notes are append-only through the supported API.

### GET /cases/{case_id}/notes?page=1&limit=10

Success: `200 OK` with `items` (array of serialized notes) and `pagination` containing `page`, `limit`, `total_items`, `total_pages`. Default page 1, default limit 10, maximum limit 100. Results sort by `created_at DESC, note_id DESC`. Empty history and out-of-range pages return empty items, not 404. Offset pagination is not snapshot-stable across concurrent changes.

### Authorization and errors

| Condition | GET | POST |
|---|---:|---:|
| Active admin/staff, available case, valid input | 200 | 201 |
| Missing token | 401 | 401 |
| Invalid token (JWT guard) | 401/422 | 401/422 |
| Inactive user or unsupported role | 403 | 403 |
| Missing or soft-deleted parent | 404 | 404 |
| Invalid pagination / invalid payload | 400 | 400 |
| Handled database failure | 500 | 500 |

Status outcomes assume otherwise valid inputs where relevant. No edit/delete notes endpoint, file attachment, AI or cache in this release. Add these two routes to the existing authorization matrix using its established format.

## Schema

Revision `a105c4e01b01` follows `d82bbba225d9`. New constraints: `case_id`, `created_by`, `created_at` NOT NULL. Composite index: `ix_notes_case_created_id (case_id, created_at, note_id)`. Timestamps remain naive UTC by convention; serialized timestamps carry Z. The downgrade removes the index and relaxes the three constraints.

## Verified evidence

- Windows: 178 passed, 9 expected skips, 0 failures; 34 notes tests passed.
- PostgreSQL on djserver: isolated `client_intake_notes_test` database verified; baseline migration, new migration, downgrade and re-upgrade completed; valid synthetic note preserved.
- PostgreSQL introspection: six NOT NULL columns, both foreign keys, primary key, composite index, revision `a105c4e01b01`.
- Concurrency: actual notes service waited on a direct SQL soft-delete update (blocking PID 38943, waiting PID 38945). After deletion committed, note creation returned 404. Final counts remained 1 note and 0 note-creation audit events, matching baseline. The synthetic case was soft-deleted.

## Release boundaries and remaining steps

This is technical validation on synthetic data, not live deployment. The concurrency check tested deletion-first, not all interleavings. Migration data preservation tested valid synthetic data; live data compatibility has not been established. Commit documentation and validation scripts as appropriate; confirm PR CI and review, then merge/close #105. Before deploying to the running application: verify target database and revision, check for NULLs and timestamp provenance, take a fresh verified backup, plan migration and restart with a maintenance window, and smoke-test the deployed API with synthetic data. Retain historical branches per project convention. Reliable encrypted offsite recovery and stronger object/tenant authorization remain pre-real-data gates.
