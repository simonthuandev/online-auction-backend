# AI platform changelog

## P05 - Transactional outbox and fraud contract

- Added `contracts/events/fraud.flagged.v1.json` for event
  `fraud.flagged`, schema version 1, producer `ai`.
- The event publishes to durable topic exchange `ai_exchange` with routing key
  `fraud.flagged`; `aggregateId` is `caseId` and the first version is 1.
- Added the `ai_db` `OutboxEvent` migration, transactional enqueue helper,
  confirmed publisher relay, lease/retry/backoff behavior, and readiness
  reporting.
- P07 owns the Notification consumer binding and `FRAUD_ALERT` enum. P05 does
  not add that binding or enum.
