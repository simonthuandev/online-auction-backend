# Fraud Bug Log - T-F04

| ID | Description | Reproduction | Severity | Found / fixed by | Status |
| --- | --- | --- | --- | --- | --- |
| T-F04-E5-001 | E5 config used rounded rule weights/threshold (`0.333333` / `0.666667`) instead of runtime defaults (`1/3` / `2/3`). This made suspicious-legit pairs not flag and produced a non-runtime-equivalent E5. | Run `python -m fraud.e5` with `fraud/e5_config.json`; compare `load_e5_config(...).rule_config` to `DEFAULT_RULE_CONFIG`. | High | Copilot / Copilot | Fixed; regression test `test_default_e5_config_matches_runtime_rule_defaults` |

## Known limitations / not fixed

| ID | Description | Owner / status |
| --- | --- | --- |
| T-F04-E5-L01 | Current RF/LGBM artifacts have `runtime_compatible=false`; model-mode E5 cannot run without a compatible artifact. | Fraud owner; blocked by F16 artifact |
| T-F04-E5-L02 | Postgres handler-equivalence test exists but was skipped because `AI_TEST_DATABASE_URL` was not set. | Fraud owner; needs Docker/Postgres |
| T-F04-E5-L03 | Notification/outbox/gateway/system latency issues are outside this task and were not changed. | Tuấn / not in scope |
