# Discovery attempt (21 Dec 2026)

Seven single-test candidates were tried. Qualification required at least one real failure in 40 parent runs and 40/40 passes at the fix, in Docker with 1 CPU and no network. No new targets qualified.

| Repo | Fix | Test | Qualification result | Outcome | Evidence |
| --- | --- | --- | --- | --- | --- |
| uvicorn | `098b206` | `test_multiprocess_sighup` | Parent 40/40 pass | Not reproduced | [JSON](uvicorn-098b206ff7b0-86850803cf79.json) |
| uvicorn | `7d1a005` | `test_multiprocess_health_check` | Parent 40/40 pass | Not reproduced | [JSON](uvicorn-7d1a0055aee5-d44a72cc90aa.json) |
| filelock | `98b4ee9` | `test_write_non_starvation` | Parent 40/40 pass | Not reproduced | [JSON](filelock-98b4ee96a465-a788e5854542.json) |
| filelock | `56879c7` | `test_sticky_bit_fallback_handles_concurrent_unlink` | Parent 40/40 pass | Not reproduced | [JSON](filelock-56879c7fcbc2-0d00aff38327.json) |
| urllib3 | `08237ad` | `TestSSL::test_ssl_failure_midway_through_conn` | 0 counted runs | Old code fails to import under Python 3.12 (environment) | [JSON](urllib3-08237ad0729f-58c9c3a0dc22.json) |
| urllib3 | `2ec3438` | `TestSocketClosing::test_timeout_errors_cause_retries` | Image build failed | Environment | No qualification JSON |
| apscheduler | `c81b080` | `TestAsyncScheduler::test_add_get_schedule` | Image build failed | Environment | No qualification JSON |
