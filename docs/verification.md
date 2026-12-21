# Verification and release checks

**English** · [简体中文](verification.zh-CN.md)

## What each check establishes

| Question | Evidence to inspect | What still needs checking |
| --- | --- | --- |
| Which design produced this result? | Input fingerprints, tool versions, run ID and artifact hashes | Functional requirements |
| Did the interfaces agree? | Matched stimulus, validity conditions, first divergence and sample range | Untested inputs and timing scenarios |
| Did implementation meet constraints? | Routed setup, hold and pulse-width checks, failing endpoints and DRC reports | Constraint coverage, other modes and board behavior |
| Can a reviewer reproduce the decision? | Independently saved receipt digest, raw reports, ranking and patch | Adoption under current conditions and deployment approval |

For example, positive setup and hold slack can coexist with failing pulse-width endpoints. That scenario still fails. Keep the scenario name and original report. Record global and per-scenario counts separately to avoid double counting.

For IP projects, `ip acceptance status` reads existing records and `ip acceptance audit` checks current requirements. A successful query may still report `incomplete`. See the [optimization guide](optimization.md) for bundle verification levels.

## Local regression

Use a clean Python 3.15 environment at repository root. To test defaults, isolate HOME, XDG_CONFIG_HOME and XDG_STATE_HOME and unset FPGA_FLOW_LOCAL_CONFIG and FPGA_FLOW_OUTPUT_DIR.

```sh
python -m pip install build ".[simulation]"
python scripts/check_docs.py
PYTHONPATH=src python -m unittest discover -s tests -v
python -m build
python scripts/check_distribution.py dist
```

Start from a clean checkout without old build outputs. Review skipped tests for platform, tool and dependency requirements. Install the wheel in a separate environment and check the version, help and [offline example](walkthrough.md) from outside the repository. Then run `plan` on a trusted project. Install the `uart` extra separately and verify actual responses on the target board.

## Release checks

Strip the v prefix and match the tag against pyproject.toml and exactly one second-level changelog heading. The release job checks versions, tests, builds wheel and source archives, verifies installation and produces SHA256SUMS. Download all three assets together and run `sha256sum -c SHA256SUMS`.

## Regression criteria

- Repeat imports preserve the lock. Modified packages fail verification.
- Only declared Vivado metadata can change during a stage.
- Targeted release requires complete simulation and catalog evidence.
- Changed UART thresholds change the fingerprint and require fresh results.
