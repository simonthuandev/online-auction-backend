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

## F17 - Post-auction fraud scoring and cases

- Added `auction.ended` post-auction scoring after P04 projection updates.
- Added `FraudCase` with unique `(auctionId,bidderId)`, PENDING initial status,
  nullable F18 review fields, and a reference to the originating `FraudScore`.
- Added transactional `fraud.flagged` enqueueing only when a new case is inserted.
- Added runtime-compatible model selection, rules fallback, positive SHAP
  reason selection, bidder-limit configuration, and post-auction score metadata.
- F17 does not lock accounts or add a Notification consumer or `FRAUD_ALERT`
  enum; those remain owned by F18/P07.
