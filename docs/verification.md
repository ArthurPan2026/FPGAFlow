# Verification and release checks

**English** · [简体中文](verification.zh-CN.md)

Use a clean Python 3.15 environment at repository root. To test defaults, isolate HOME, XDG_CONFIG_HOME and XDG_STATE_HOME and unset FPGA_FLOW_LOCAL_CONFIG and FPGA_FLOW_OUTPUT_DIR.

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
python -m pip install build
python -m build
```

Install the wheel in another empty environment. Check `fpga-flow --version`, help and a plan for an existing manifest. Install the uart extra separately. Mock serial tests cover valid and out-of-range results, duplicates, stale prompts and timeout. Run board acceptance in the target project.

## Release checks

Strip the v prefix and match the tag against pyproject.toml and exactly one second-level changelog heading. The release job checks versions, tests, builds wheel and source archives, verifies installation and produces SHA256SUMS. Download all three assets together and run `sha256sum -c SHA256SUMS`.

## Regression criteria

- Repeat imports preserve the lock. Modified packages fail verification.
- Only declared Vivado metadata can change during a stage.
- Targeted release requires complete simulation and catalog evidence.
- Changed UART thresholds change the fingerprint and require fresh results.
