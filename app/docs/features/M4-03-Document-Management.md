# M4-03 — Document Management API

## Objective

Provide secure document upload, metadata retrieval and binary downloads for existing cases.

## Architecture

- PostgreSQL BYTEA storage through SQLAlchemy LargeBinary.
- Deferred loading of binary content.
- Transactional persistence of document metadata, content and audit events.
- SHA-256 content integrity verification.
- Composite index on case_id, created_at and document_id.

## API endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| POST | /cases/{case_id}/documents | Upload a document |
| GET | /cases/{case_id}/documents | Retrieve paginated metadata |
| GET | /cases/{case_id}/documents/{document_id}/download | Download document content |

## Security and business rules

- Active authenticated staff and administrators.
- Documents must belong to an existing, non-deleted case.
- PDF, JPEG and PNG formats supported.
- Filename, extension, MIME type and binary signature validation.
- Maximum file size: 5 MiB.
- Maximum multipart request size: 6 MiB.
- Attachment-only downloads.
- Cache-Control: no-store, private.
- X-Content-Type-Options: nosniff.
- SHA-256 verification before binary transmission.
- Transactional audit event: case_document_uploaded.

## Database migration

Revision: a111c4e03b01

Previous revision: a108c4e02b01

The migration creates the documents table, foreign keys, primary key, size constraint and composite index.

Downgrading removes the documents table and is destructive once documents have been stored.

## Validation evidence

- Document-specific tests: 17 passed.
- Windows regression suite: 260 passed, 9 expected skips.
- PostgreSQL migration upgrade, downgrade and re-upgrade: passed.
- PostgreSQL BYTEA storage verification: passed.
- Binary upload/download round-trip: passed.
- Document audit persistence: passed.
- PostgreSQL logical backup: passed.
- Backup archive checksum verification: passed.
- Independent database restoration: passed.
- Restored document SHA-256 verification: passed.
- Source/restored data comparison: identical, diff exit code 0.

## Recovery experiment

Synthetic document: recovery-test.png

Original and recovered size: 68 bytes.

SHA-256:

431ced6916a2a21a156e38701afe55bbd7f88969fbbfc56d7fe099d47f265460

The experiment confirms that PostgreSQL logical backups preserve document metadata, binary content and associated audit records.

## Known limitations

- Bounded demonstration MVP.
- Single-team authorization model.
- Signature validation is not malware scanning.
- No document versioning, replacement or deletion.
- No OCR or AI extraction.
- No external object storage.
- Storage and backup capacity must be reassessed before real customer onboarding.

## Deployment requirements

- Configure Nginx request body limit to 6 MiB.
- Verify application database permissions for the new table and sequence.
- Verify backup-role read permissions.
- Apply the Alembic migration.
- Execute authenticated HTTP smoke tests.
- Verify post-deployment backup creation.

Status: Implementation validated. Deployment pending.