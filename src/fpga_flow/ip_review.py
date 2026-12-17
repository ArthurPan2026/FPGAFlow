"""Read-only IP contract review. A pass here never certifies RTL or timing."""
from __future__ import annotations

import hashlib
from fractions import Fraction
import math
from pathlib import Path, PureWindowsPath
import tomllib
from typing import Any

from .project import _relative


_TEMPLATES = ("custom", "axis-async-bridge", "axi4-lite-peripheral")
_GROUPS = (
    "clocks", "resets", "clock_relations", "buffers", "crossings", "transactions",
    "counters", "throughput", "timing", "requirements",
)


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() != value:
        raise ValueError(f"{field} must be a nonempty, trimmed string")
    return value


def _choice(row: dict, field: str, choices: tuple[str, ...]) -> str:
    value = _text(row.get(field), field)
    if value not in choices:
        raise ValueError(f"{field} must be one of {', '.join(choices)}")
    return value


def _flag(row: dict, field: str, default: bool | None = None) -> bool:
    value = row.get(field, default)
    if type(value) is not bool:
        raise ValueError(f"{field} must be boolean")
    return value


def _number(row: dict, field: str, *, zero=False) -> int | float:
    value = row.get(field)
    if (type(value) not in (int, float) or not 0 <= value <= 1e30
            or (value != 0 and value < 1e-18) or (not zero and value == 0)):
        raise ValueError(f"{field} must be finite in [1e-18, 1e30]" + (" or zero" if zero else ""))
    return value


def _integer(row: dict, field: str, *, minimum=1, maximum=2**63 - 1, default=None) -> int:
    value = row.get(field, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be an integer in [{minimum}, {maximum}]")
    return value


class _Review:
    def __init__(self, root: Path, manifest: dict):
        self.root = root
        self.manifest = manifest
        self.features: set[str] = set()
        self.findings: list[dict] = []
        self.contracts: dict[str, str] = {}
        self.groups: dict[str, list[tuple[str, dict]]] = {key: [] for key in _GROUPS}
        self.clocks: dict[str, dict] = {}
        self.resets: set[str] = set()
        self.relations: dict[frozenset[str], str] = {}
        self.buffers: dict[str, dict] = {}
        self.requirements: list[dict] = []
        self.analyses: dict[str, list[dict]] = {key: [] for key in _GROUPS if key != "requirements"}
        self.constraints: dict[str, str] = {}

    def flag(self, code: str, where: str, message: str, severity: str = "error") -> None:
        self.findings.append(dict(code=code, severity=severity, location=where, message=message))

    def read_contract(self, alias: str, path: str) -> None:
        where = f"ip.contracts.{alias}"
        try:
            path = _text(path, where)
            if PureWindowsPath(path).drive or ":" in path or not path.lower().endswith(".toml"):
                raise ValueError("expected a project-relative TOML file")
            path = _relative(self.root, path, where)
            if path in self.contracts:
                raise ValueError(f"duplicate contract {path}")
            source = self.root / path
            if not source.is_file():
                raise ValueError("not a regular file")
            data = source.read_bytes()
            self.contracts[path] = hashlib.sha256(data).hexdigest()
            contract = tomllib.loads(data.decode("utf-8-sig"))
        except (ValueError, OSError, OverflowError, RecursionError) as exc:
            self.flag("contract.read", where, str(exc))
            return
        version = contract.pop("schema_version", 1)
        if type(version) is not int or version != 1:
            self.flag("contract.version", path, "contract schema_version must be 1")
        if not contract:
            self.flag("contract.empty", path, "empty contract")
        for group, rows in contract.items():
            if group not in self.groups:
                self.flag("contract.section", path, f"unsupported contract section {group}")
                continue
            if group == "timing" and isinstance(rows, dict):
                rows = [{"name": "default", **rows}]
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                self.flag("contract.shape", path, f"expected [[{group}]] tables")
                continue
            for i, row in enumerate(rows):
                self.groups[group].append((f"{path}:{group}[{i}]", row))

    def clock(self, row: dict, field: str = "clock") -> str:
        name = _text(row.get(field), field)
        if name not in self.clocks:
            raise ValueError(f"unknown {field} {name!r}")
        return name

    def pair(self, row: dict, a: str, b: str) -> frozenset[str]:
        pair = frozenset((self.clock(row, a), self.clock(row, b)))
        if len(pair) != 2:
            raise ValueError(f"{a} and {b} must be different clocks")
        return pair

    def clocks_check(self, name, row, where):
        dynamic = _flag(row, "dynamic", False)
        hz = _number(row, "frequency_hz") if "frequency_hz" in row or not dynamic else None
        stop = _flag(row, "may_stop", False)
        if stop:
            self.features.add("clock_stop")
        constraint = row.get("constraint")
        if "constraint" in row:
            _text(constraint, "constraint")
            if constraint not in ("generated", "external"):
                if ":" in constraint or not constraint.lower().endswith(".xdc"):
                    raise ValueError("constraint must be external, generated or a relative XDC path")
                constraint = _relative(self.root, constraint, "constraint")
                path = self.root / constraint
                if not path.is_file():
                    raise ValueError("constraint must be a regular file")
                data = path.read_bytes()
                if not data.strip():
                    raise ValueError("empty XDC constraint file")
                self.constraints[constraint] = hashlib.sha256(data).hexdigest()
        else:
            self.flag("clock.constraint", where, "Declare XDC ownership (external, generated or a file path).", "warning")
        self.analyses["clocks"].append(dict(name=name, frequency_hz=hz, dynamic=dynamic, may_stop=stop,
                                            constraint=constraint))
        self.clocks[name] = row

    def clock_relations_check(self, name, row, where):
        pair = self.pair(row, "from", "to")
        if pair in self.relations:
            raise ValueError("duplicate clock pair")
        self.relations[pair] = _choice(row, "relationship", ("synchronous", "asynchronous", "exclusive"))
        self.analyses["clock_relations"].append({k: row[k] for k in ("from", "to", "relationship")})

    def resets_check(self, name, row, where):
        clock = self.clock(row)
        active = _choice(row, "active", ("high", "low"))
        release = _choice(row, "release", ("sync", "async"))
        if release == "async":
            self.flag("reset.release", where, "Justify asynchronous reset release and check recovery/removal.", "warning")
        if "tied_level" in row:
            level = _integer(row, "tied_level", minimum=0, maximum=1)
            if level == int(active == "high"):
                self.flag("reset.held", where, "The declared constant holds this domain in reset.")
        self.analyses["resets"].append(dict(name=name, clock=clock, active=active, release=release))
        self.resets.add(clock)

    def crossings_check(self, name, row, where):
        pair = self.pair(row, "source_clock", "destination_clock")
        kind = _choice(row, "kind", ("level", "event", "stream", "coherent_bus", "counter"))
        self.features.add(kind)
        implementation = _choice(row, "implementation", (
            "sync", "pulse", "toggle", "handshake", "snapshot", "async_fifo", "gray", "custom"))
        loss = _flag(row, "loss_allowed", False)
        self.analyses["crossings"].append(dict(id=name, source_clock=row["source_clock"],
            destination_clock=row["destination_clock"], kind=kind, implementation=implementation,
            relationship=self.relations.get(pair), loss_allowed=loss))
        if pair not in self.relations:
            self.flag("cdc.relation", where, "Declare the clock relationship independently of the nominal rates.", "warning")
        if self.relations.get(pair) == "exclusive":
            self.flag("cdc.exclusive", where, "Explain transfer across mutually exclusive clocks.", "warning")
        if implementation == "custom":
            _text(row.get("rationale"), "rationale")
            self.flag("cdc.custom", where, "Review custom CDC protocol, structure and constraints.", "warning")
        elif implementation == "async_fifo":
            self.features.add("asynchronous_fifo")
            buffer = _text(row.get("buffer"), "buffer")
            if buffer not in self.buffers:
                raise ValueError(f"unknown buffer {buffer!r}")
            if not loss and self.buffers[buffer]["overflow_unbounded"]:
                self.flag("cdc.lossless", where, "Lossless operation conflicts with an unbounded backlog.")
        elif kind == "coherent_bus" and implementation not in ("handshake", "snapshot"):
            self.flag("cdc.coherence", where, "A coherent bus needs an atomic transfer mechanism.")
        elif kind == "stream" and implementation != "handshake":
            self.flag("cdc.stream", where, "Ordered streams require a queue or acknowledged transfer.")
        elif implementation == "gray" and kind != "counter":
            self.flag("cdc.gray", where, "Independent bits and arbitrary buses do not form a Gray counter.")
        elif kind == "event" and not loss and implementation != "handshake":
            if not row.get("spacing_guarantee") or self.clocks[row["destination_clock"]].get("may_stop"):
                self.flag("cdc.event", where, "Provide event spacing guarantees and a running receiver, or acknowledge events.")
            else:
                _text(row["spacing_guarantee"], "spacing_guarantee")
                self.flag("cdc.spacing", where, "Verify pulse width, spacing, clock drift and reset assumptions.", "warning")
        elif kind == "counter":
            if implementation not in ("gray", "handshake", "snapshot"):
                self.flag("cdc.counter", where, "Select a coherent counter transfer.")
            if implementation == "gray":
                self.flag("cdc.gray", where, "Verify adjacent transitions, bus skew and whether skipped counts are allowed.", "warning")
        if self.clocks[row["destination_clock"]].get("may_stop"):
            self.flag("cdc.stop", where, "Test a stopped receiver, pending transfers and restart.", "warning")

    def transactions_check(self, name, row, where):
        self.features.add("transactions")
        for field in ("accepted_on", "completed_on", "reset_behavior"):
            _text(row.get(field), field)
        if "runtime_configuration" in self.features or "configuration_bound_on" in row:
            _text(row.get("configuration_bound_on"), "configuration_bound_on")
        for field in ("allow_partial", "allow_duplicate", "allow_reorder", "loss_allowed"):
            if field in row:
                _flag(row, field)
        if _flag(row, "accept_during_retire", False):
            retired = _choice(row, "retire_scope", ("committed_only", "entire_queue"))
            if retired == "entire_queue" and not row.get("loss_allowed", False):
                self.flag("transaction.same_cycle_loss", where,
                          "Clearing the whole queue including newly accepted data violates lossless operation.")
        self.analyses["transactions"].append(dict(name=name, accepted_on=row["accepted_on"],
            completed_on=row["completed_on"], reset_behavior=row["reset_behavior"],
            configuration_bound_on=row.get("configuration_bound_on")))

    def buffers_check(self, name, row, where):
        self.features.add("buffers")
        depth = _integer(row, "depth")
        width = _integer(row, "width_bits")
        fill = _integer(row, "initial_fill", minimum=0, maximum=depth, default=0)
        source = _number(row, "input_rate_hz")
        sink = _number(row, "output_rate_hz")
        ppm = _number(row, "relative_drift_ppm", zero=True)
        if ppm > 1_000_000:
            raise ValueError("relative_drift_ppm cannot exceed 1000000")
        mechanism = _choice(row, "rate_matching", ("none", "asrc", "backpressure"))
        backpressure = _flag(row, "backpressure")
        continuous = _flag(row, "continuous_output", False)
        if mechanism == "backpressure" and not backpressure:
            raise ValueError("backpressure rate matching requires a throttleable source")
        # Continuous, unregulated operating point. Treat ppm as a +/- source
        # rate error relative to the sink. Endpoints are alternatives, not simultaneous.
        uncertainty = source * ppm / 1e6
        grow = max(0, source - sink + uncertainty)
        shrink = max(0, sink - source + uncertainty)
        incompatible = grow > 0 and mechanism == "none"
        analysis = dict(name=name, capacity_bits=width * depth, rate_matching=mechanism,
                        max_growth_per_second=grow, max_drain_per_second=shrink,
                        unregulated_full_seconds=(depth - fill) / grow if grow else None,
                        unregulated_empty_seconds=fill / shrink if shrink else None,
                        overflow_unbounded=incompatible)
        self.analyses["buffers"].append(analysis)
        self.buffers[name] = analysis
        if incompatible:
            self.flag("fifo.drift", where, "Unregulated continuous input can exceed capacity. Verify duration or rate matching.", "warning")
        if shrink and continuous and mechanism != "asrc":
            self.flag("fifo.drain", where, "Backpressure cannot maintain uninterrupted output during a persistent input deficit.", "warning")

    def counters_check(self, name, row, where):
        self.features.add("counters")
        bits = _integer(row, "width_bits", maximum=256)
        rate = _number(row, "max_rate_hz")
        window = _number(row, "window_seconds")
        events = math.ceil(Fraction(str(rate)) * Fraction(str(window)))
        self.analyses["counters"].append(dict(name=name, wrap_seconds=(1 << bits) / rate,
                                               maximum_events=events, minimum_width_bits=events.bit_length()))
        if events >= 1 << bits:
            self.flag("counter.wrap", where, "Two snapshots cannot distinguish all possible deltas over this window.")

    def throughput_check(self, name, row, where):
        self.features.add("throughput")
        clock = self.clocks[self.clock(row)]
        hz = _number(clock, "frequency_hz")
        width = _integer(row, "bits_per_beat")
        efficiency = _number(row, "efficiency")
        if efficiency > 1:
            raise ValueError("efficiency must not exceed 1")
        required = _number(row, "required_bps")
        capacity = hz * width * efficiency
        self.analyses["throughput"].append(dict(name=name, available_bps=capacity,
                                                 required_bps=required, margin_bps=capacity - required))
        if capacity < required:
            self.flag("throughput.deficit", where, "Declared throughput exceeds the sustained channel capacity.")

    def timing_check(self, name, row, where):
        self.features.add("timing")
        setup = _number(row, "setup_margin_ns", zero=True)
        hold = _number(row, "hold_margin_ns", zero=True)
        for key in ("require_zero_tns", "require_zero_ths", "require_no_unconstrained_paths", "require_pulse_width_check"):
            if key in row:
                _flag(row, key)
        self.analyses["timing"].append(dict(name=name, setup_margin_ns=setup, hold_margin_ns=hold,
                                              evidence="policy_only"))

    def requirements_check(self, name, row, where):
        tests = row.get("tests")
        if not isinstance(tests, list) or not tests:
            raise ValueError("tests must be a nonempty list of test stages or suites")
        flow = self.manifest.get("workflow", {})
        suites, stages = flow.get("suites", {}), flow.get("stages", {})
        targets: list[str] = []
        for test in tests:
            _text(test, "tests[]")
            members = suites.get(test, [test])
            if not isinstance(members, list) or not members:
                raise ValueError(f"empty or malformed test suite {test}")
            for member in members:
                _text(member, "stage")
                stage = stages.get(member)
                if not isinstance(stage, dict) or stage.get("kind") not in ("test", "validate"):
                    raise ValueError(f"unknown or non-test stage {member}")
                if member not in targets:
                    targets.append(member)
        self.requirements.append(dict(id=name, tests=tests, stages=targets))

    def validate_rows(self):
        for group in _GROUPS:
            seen = set()
            for where, row in self.groups[group]:
                try:
                    if group == "clock_relations":
                        key = _text(row.get("from"), "from")
                        identity = (key, _text(row.get("to"), "to"))
                    else:
                        field = "id" if group in ("requirements", "crossings") else "name"
                        key = _text(row.get(field), field)
                        identity = (key, self.clock(row)) if group == "resets" else key
                    if identity in seen:
                        raise ValueError(f"duplicate {group} entry {identity!r}")
                    seen.add(identity)
                    getattr(self, group + "_check")(key, row, where)
                except (ValueError, OSError) as exc:
                    self.flag(f"{group}.invalid", where, str(exc))

    def run(self, ip: dict) -> None:
        unknown = set(ip) - {"enabled", "template", "top", "features", "contracts", "quality", "acceptance"}
        if unknown:
            raise ValueError(f"Unknown ip fields: {sorted(unknown)}")
        if "top" in ip:
            _text(ip["top"], "top")
        template = _choice({"template": ip.get("template", "custom")}, "template", _TEMPLATES)
        features = ip.get("features", {})
        contracts = ip.get("contracts", {})
        quality = ip.get("quality", {})
        if not all(isinstance(t, dict) for t in (features, contracts, quality)):
            raise ValueError("features, contracts and quality must be TOML tables")
        if set(quality) - {"timing"}:
            raise ValueError("ip.quality supports only timing targets")
        for key in features:
            if _flag(features, key):
                self.features.add(key)
        if template == "axis-async-bridge":
            self.features.update(("multiple_clocks", "asynchronous_fifo", "axi4_stream"))
        elif template == "axi4-lite-peripheral":
            self.features.add("axi4_lite")
        for alias, filename in contracts.items():
            self.read_contract(alias, filename)
        if "timing" in quality:
            if not isinstance(quality["timing"], dict):
                raise ValueError("ip.quality.timing must be a table")
            self.groups["timing"].append(("ip.quality.timing", {"name": "default", **quality["timing"]}))
        self.validate_rows()
        if not self.requirements:
            self.flag("requirement.missing", "ip.contracts", "Map at least one requirement to a real test stage or suite.")
        if len(self.clocks) > 1:
            self.features.add("multiple_clocks")
        if "combinational" in self.features:
            if self.clocks or template != "custom":
                self.flag("clock.conflict", "ip.features", "Combinational design conflicts with declared clocks or template.")
        elif not self.clocks:
            self.flag("clock.missing", "ip.contracts", "Declare clocks or specify a combinational IP.")
        for name in sorted(self.clocks.keys() - self.resets):
            self.flag("reset.missing", name, "Explain power-up behavior for this clock domain.", "warning")
        if "multiple_clocks" in self.features and len(self.clocks) < 2:
            self.flag("clock.count", "ip.contracts", "Expected at least two clocks.")
        if len(self.clocks) > 1 and not self.groups["crossings"]:
            self.flag("cdc.inventory", "ip.contracts", "Confirm that these clocks exchange no data.", "warning")
        if "asynchronous_fifo" in self.features and not any(
            row.get("implementation") == "async_fifo" for _, row in self.groups["crossings"]
        ):
            self.flag("fifo.missing", "ip.contracts", "Declare the asynchronous FIFO crossing and its buffer.")
        if "runtime_configuration" in self.features and not self.groups["transactions"]:
            self.flag("transaction.missing", "ip.contracts", "Specify when runtime configuration takes effect.")
        for name in sorted(self.features):
            if features.get(name) is False:
                self.flag("feature.conflict", f"ip.features.{name}", "Feature disabled but implied by the contract.")


def review(root: Path, manifest: dict) -> dict:
    """Return deterministic declaration-level findings, without running any project code."""
    check = _Review(Path(root).resolve(strict=True), manifest)
    status = "not_configured"
    if "ip" in manifest:
        try:
            ip = manifest["ip"]
            if not isinstance(ip, dict):
                raise ValueError("ip must be a table")
            if _flag(ip, "enabled", True):
                status = "pass"
                flow = manifest.get("workflow", {})
                if not isinstance(flow, dict) or not all(
                    isinstance(flow.get(section, {}), dict) for section in ("stages", "suites")
                ):
                    raise ValueError("workflow, stages and suites must be tables")
                check.run(ip)
        except ValueError as exc:
            check.flag("ip.invalid", "ip", str(exc))
        if any(f["severity"] == "error" for f in check.findings):
            status = "blocked"
    return dict(status=status, scope="declarations_only", findings=check.findings,
                clock_count=len(check.clocks), constraints=check.constraints,
                features=sorted(check.features), contracts=check.contracts,
                requirements=check.requirements, analyses=check.analyses)
