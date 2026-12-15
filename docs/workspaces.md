# Cross-project workspaces

**English** · [简体中文](workspaces.zh-CN.md)

Connect stages across projects while each project owns its manifest, scripts, inputs and products. The workspace specifies paths, order and import rules.

## Commands

    fpga-flow --workspace fpga-workspace.toml plan --json
    fpga-flow --workspace fpga-workspace.toml run --json
    fpga-flow --workspace fpga-workspace.toml status --json
    fpga-flow --workspace fpga-workspace.toml history --limit 20 --json

Plan checks the DAG without starting tools. Run follows dependency order. Status reports the latest run and history lists prior runs. To refresh an archive with valid simulation and package evidence, use this command.

    fpga-flow --project ../EmbeddedVideoIP/fpga-project.toml release --stage release

A release node with `stage = "release"` runs only that stage after dependency checks. Omit stage for a full release. Declare board or external effects with `side_effects = true` and pass `--allow-side-effects`. Destructive nodes also need `destructive = true` and `--allow-destructive`. Optional tests default to skipped and permit downstream work. Use `--include-optional` for full acceptance.

## Manifest

Paths are relative to the workspace TOML file.

    schema_version = 1

    [workspace]
    id = "video-product-release"
    output_dir = "build/fpga-flow/workspace"

    [projects.canonical_ip]
    manifest = "../EmbeddedVideoIP/fpga-project.toml"

    [projects.consumer]
    manifest = "fpga-project.toml"

    [[nodes]]
    name = "canonical_release"
    kind = "flow"
    project = "canonical_ip"
    action = "release"
    stage = "release"
    resources = ["vivado", "python"]

    [[nodes]]
    name = "import_ip"
    kind = "artifact_import"
    source_project = "canonical_ip"
    source_node = "canonical_release"
    target_project = "consumer"
    release_stage = "release"
    expected_version = "0.3.0"
    expected_vlnv = "vendor.example:video:core:1.0"
    expected_core_revision = 5
    ip_asset = "VideoIP-0.3.0-vivado-2025.2.1.zip"
    ps_asset = "VideoIP-PS-0.3.0.zip"
    ip_prefix = "video-ip"
    ps_prefix = "video-ip-ps/Video/Lib"
    ip_target = "ip-repo/video-ip"
    ps_target = "src/ps/Video/Lib"
    dependency_name = "video_ip"
    dependency_lock_file = "ip-repo/video-ip-DEPENDENCY-LOCK.json"
    needs = ["canonical_release"]
    resources = ["ip-package-import"]

    [[nodes]]
    name = "consumer_build"
    kind = "flow"
    project = "consumer"
    action = "build"
    stage = "hardware"
    needs = ["import_ip"]
    resources = ["vivado"]

A `flow` node calls validate, build, release or deploy. `needs` names predecessors. Cycles fail validation. An `artifact_import` node locates a successful release_stage and checks SHA256SUMS, ZIP paths, version, VLNV, core revision and matching IP/PS commits. Absolute paths, traversal, duplicates and symlinks fail.

For custom layouts use full archive-relative `ip_metadata_path`, `ps_metadata_path` and `component_xml_path`. An explicit XML triggers comparison of vendor, library, name and version against `expected_vlnv`. Omit for legacy layouts. Give each dependency separate destinations and locks. Extraction uses adjacent staging directories. All targets must be ready before replacement. Failure restores snapshots. Runs retain snapshot locations and both tree hashes.

## Reuse

FPGAFlow searches the last 500 successful runs for matching content, dependencies, tools and configuration with verified output hashes. An older valid match can survive a newer invalid entry. Adapters can use `FPGA_FLOW_PYTHONPATH` for the active fingerprint and verification APIs.

`mutable_inputs` lists writable Vivado metadata such as .bd, .xci and .xpr. Only listed changes are accepted. Final content enters the fingerprint. Empty lists preserve existing caches. Generated run hooks derive from tracked templates and policy.

A consumer includes device, board, top, Vivado version, sources and recipe revision. Check DCP SHA-256 and `NEEDS_REFRESH=false` before continuing. Reusing routed outputs requires matching canonical IP version, revision, RTL/XDC and contract, identical embedded and standalone bitstreams and passing current QoR gates. Source, constraint, IP parameter or recipe changes require rebuilding. Policy changes trigger report review. Failure blocks release.

## Records and locks

`runs/<run-id>/run.json` and node logs retain manifest and configuration hashes, edges, child run IDs, artifacts, tree hashes and status. Failures block descendants. Shared `resources` use host locks in the default state directory or `FPGA_FLOW_STATE_ROOT` or `workspace.resource_lock_dir`. Include each dependency lock in consumer metadata so future fingerprints follow imports. Keep device and port policy in the consumer.
