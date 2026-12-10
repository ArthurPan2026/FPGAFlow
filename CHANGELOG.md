# Changelog

## 1.1.0

- Require XSDB for Zynq JTAG deployment and remove the XSCT fallback.
- Reuse one fully SHA-256-validated dependency snapshot through JTAG dispatch, while rechecking the selected bitstream, PS initialization script and ELF immediately before XSDB runs.
- Reject legacy XSCT-only JTAG stages before tool probing or board operations.
- Keep Vitis Python API project management in project-owned `vitis -s` scripts.
- Add complete Zynq examples for Vitis platform creation and incremental CMake/Ninja application builds.
- Keep the Flow profile schema at version 1.
