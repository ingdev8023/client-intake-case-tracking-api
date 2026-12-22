# M4-04 — Persistent Notification System

## Objective

Provide persistent in-app notifications for operational assignment events, allowing users to identify new responsibilities through a personal notification inbox.

## Supported events

| Event | Trigger |
|---|---|
| `case_assigned` | Initial case assignment or addition of a new case member. |
| `task_assigned` | Creation of a task assigned to another user. |
| `task_reassigned` | Transfer of an existing task to another user. |

Self-notifications are suppressed.

## API endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/notifications` | Paginated notification inbox. |
| GET | `/notifications/unread-count` | Retrieve unread notification count. |
| PATCH | `/notifications/{notification_id}/read` | Mark an owned notification as read. |

## Architecture and design decisions

- PostgreSQL is the persistent source of truth.
- Notifications are created within the originating business transaction.
- Notification creation helpers do not independently commit transactions.
- Recipient isolation prevents access to another user's notifications.
- Conditional atomic updates preserve read-operation idempotency.
- Case membership updates acquire a parent row lock before refreshing ORM relationship state.
- Set differences determine genuinely new case assignment recipients.
- Composite indexes support inbox retrieval and unread counts.

## Database migration

- Previous revision: `a111c4e03b01`
- Target revision: `a118c4e04b01`
- New table: `notifications`
- Four foreign keys.
- Event-reference check constraint.
- Two composite operational indexes.

## Validation results

Date: December 22, 2026.

Windows regression suite:
- 293 passed.
- 9 expected skips.
- Zero failures.

Ubuntu PostgreSQL validation:
- Upgrade, downgrade and re-upgrade successful.
- Schema and indexes verified.
- Real concurrent transaction blocking confirmed.
- Exactly one membership, notification and assignment audit event under concurrent duplicate assignment attempts.
- All three notification event types verified.
- Recipient isolation verified.
- Read-operation idempotency verified.
- Persistent state independently inspected using SQL.

Final synthetic database state:
- Four notifications.
- Three unread.
- One read.

## Current limitations and future enhancements

- In-app notifications only.
- Frontend integration pending.
- Email and real-time push delivery are outside the current scope.
- Notification preferences and retention policies are deferred.
- Larger case membership audit payloads require future review.

## Deployment

Target release: Release 3.

Status: Implementation and isolated PostgreSQL validation completed. Deployment pending.