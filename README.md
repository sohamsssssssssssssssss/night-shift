# Night Shift

**Status:** work in progress · Built with Tirion, runs on Omega

Night Shift is a night crew of agents for open-source projects. It aims to find flaky pytest tests, propose test-only fixes without weakening assertions, and show whether the evidence supports each fix. Python runs the probes and validation, SQLite keeps the trial record, and exact binomial bounds quantify how much flakiness could remain.

## Running the tests

With Python 3.11+ and pytest 7+ available, run `python3 -m pytest` from the repository root. Night Shift itself uses only the standard library.

## Reading the bounds

`cp_interval` returns two one-sided Clopper–Pearson bounds, each at the requested confidence. For example, zero failures in 100 trials gives a 95% upper bound of about 2.95%. For a central 95% interval, request 97.5% confidence per bound. A fix meets the statistical threshold only when the upper bound is strictly below the maximum failure rate.

## Other AI tools used

- Claude for planning
- GPT-6.3 Astra for planning review

## Licence

[MIT](LICENSE)
