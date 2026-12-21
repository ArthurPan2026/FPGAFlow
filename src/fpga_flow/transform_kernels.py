"""Closed RTL templates and independent cycle-level oracles. No project source is rewritten."""
from __future__ import annotations

import difflib


def describe(case):
    kind = case["kind"]
    if kind == "storage":
        depth = 1 << case["address_bits"]
        return {"operation": "simple-dual-port", "write_ports": 1, "read_ports": 1,
                "common_clock": True, "initial": "zero", "reset": "outputs-only-synchronous-active-low",
                "collision": "forward-new-data", "latency_edges": [1, 1],
                "word_bits": case["word_bits"], "words": depth,
                "baseline": "block", "candidate": "distributed",
                "coverage": "all-addresses-plus-directed-collisions-and-reset"}
    a, b = case["left_bits"], case["right_bits"]
    maximum = ((1 << a) - 1) * (1 << b)
    needed = maximum.bit_length()
    if case["port_bits"] <= needed or a + b > 12:
        raise ValueError("Expected a wider output and <=4096 exhaustive operand pairs")
    return {"operation": "x * (y + 1)", "signed": False, "domain": "all-two-state-inputs",
            "result_range": [0, maximum], "operand_pairs": 1 << (a + b),
            "output_bits": case["port_bits"], "minimum_result_bits": needed,
            "register_bits": [case["port_bits"], needed if kind == "narrow" else needed + a + case["port_bits"]],
            "reset": "synchronous-active-low", "throughput_per_enabled_edge": 1,
            "latency_enabled_edges": [1, 2 if kind == "pipeline" else 1]}


def _rtl(case, variant):
    memory = case["kind"] == "storage"
    pipeline = case["kind"] == "pipeline" and variant != "base"
    port = case["word_bits" if memory else "port_bits"]
    head = f"""module {variant}(input wire clk, rst_n, en, vin,
    input wire [31:0] x, y, din, output wire vout, output wire [{port-1}:0] data);
  reg valid;
  assign vout = valid;
"""
    if memory:
        w, depth = case["address_bits"], 1 << case["address_bits"]
        style = "block" if variant == "base" else "distributed"
        bypass = "1'b0" if variant == "mutant" else "en && wa == ra"
        core = f"""  (* ram_style = "{style}" *) reg [{port-1}:0] mem [0:{depth-1}];
  integer i;
  initial for (i=0; i<{depth}; i=i+1) mem[i] = 0;
  wire [{w-1}:0] wa=x[{w-1}:0], ra=y[{w-1}:0];
  reg [{port-1}:0] rd, forwarded;
  reg same;
  always @(posedge clk) begin
    if (rst_n && en) mem[wa] <= din[{port-1}:0];
    rd <= mem[ra];
    same <= {bypass};
    forwarded <= din[{port-1}:0];
    valid <= rst_n && vin;
  end
  assign data = !valid ? 0 : same ? forwarded : rd;
"""
    else:
        a, b = case["left_bits"], case["right_bits"]
        width = port if variant == "base" else a + b
        operand = f"x[{a-1}:0]"
        rhs = f"y[{b-1}:0]"
        if pipeline:
            core = f"""  reg [{width-1}:0] product;
  reg [{a-1}:0] carry;
  reg [{port-1}:0] result;
  reg pending;
  always @(posedge clk) begin
    if (!rst_n) begin result <= 0; product <= 0; carry <= 0; valid <= 0; pending <= 0; end
    else if (en) begin
      product <= {operand} * {rhs};
      carry <= {operand};
      pending <= vin;
      valid <= pending;
      result <= pending ? product + {"0" if variant == "mutant" else "carry"} : 0;
    end
  end
"""
        else:
            n = 0 if variant == "mutant" else 1
            core = f"""  reg [{width-1}:0] result;
  always @(posedge clk) begin
    if (!rst_n) begin result <= 0; valid <= 0; end
    else if (en) begin
      valid <= vin;
      result <= vin ? {operand} * ({rhs} + {b+1}'d{n}) : 0;
    end
  end
"""
        core += "  assign data = result;\n"
    return head + core + "endmodule\n"


def _vectors(case):
    # Active-low synchronous reset, enable/write, valid/read, x/wa, y/ra, write data.
    yield 0, 0, 0, 0, 0, 0
    if case["kind"] == "storage":
        d = 1 << case["address_bits"]
        mask = (1 << case["word_bits"]) - 1
        for a in range(d):
            yield 1, 0, 1, 0, a, 0
        for a in range(d):
            yield 1, 1, 1, a, a, (a + 1) & mask
            yield 1, 0, 1, 0, a, 0
        yield 0, 1, 1, 0, 0, mask
        for a in range(d):
            yield 1, 1, 1, a, (a+1) % d, (a ^ mask) & mask
        for a in reversed(range(d)):
            yield 1, 0, 1, 0, a, 0
    else:
        yield 1, 1, 1, 1, 1, 0
        yield 0, 0, 1, 1, 1, 0
        for a in range(1 << case["left_bits"]):
            for b in range(1 << case["right_bits"]):
                yield 1, 1, 1, a, b, 0
                if (a + b) % 13 == 0:
                    yield 1, 0, 1, 0, 0, 0
                if (a + b) % 19 == 0:
                    yield 1, 1, 0, a, b, 0
    yield 1, 1 if case["kind"] != "storage" else 0, 0, 0, 0, 0
    yield 1, 0, 0, 0, 0, 0


def _reference(case, vectors, candidate):
    memory = {}
    pending = None
    current = None
    for rst_n, en, vin, x, y, din in vectors:
        if not rst_n:
            current = pending = None
        elif case["kind"] == "storage":
            if en:
                memory[x] = din
            current = memory.get(y, 0) if vin else None
        elif en:
            incoming = x*(y+1) if vin else None
            if candidate and case["kind"] == "pipeline":
                current, pending = pending, incoming
            else:
                current = incoming
        yield int(current is not None), current or 0


def _packed(rows):
    return "".join("".join(format(n, "08x") for n in row) + "\n" for row in rows)


def _miter(width, delayed):
    expected = "lagged" if delayed else "{a_valid, a_data}"
    return f"""module miter(input wire clk, rst_n, en, vin, input wire [31:0] x,y,din, output wire ok);
  wire a_valid,b_valid;
  wire [{width-1}:0] a_data,b_data;
  base a(clk,rst_n,en,vin,x,y,din,a_valid,a_data);
  gate b(clk,rst_n,en,vin,x,y,din,b_valid,b_data);
  reg [{width}:0] lagged;
  always @(posedge clk)
    if (!rst_n) lagged <= 0;
    else if (en) lagged <= {{a_valid, a_data}};
  assign ok = ({{b_valid,b_data}} == {expected});
endmodule
"""


def generate(case):
    describe(case)
    vectors = list(_vectors(case))
    files = {name+".sv":_rtl(case, name) for name in ("base","gate","mutant")}
    files["change.diff"] = "".join(difflib.unified_diff(
        files["base.sv"].splitlines(True), files["gate.sv"].splitlines(True), "base.sv", "gate.sv"))
    files["stimulus.hex"] = _packed(vectors)
    files["base.hex"] = _packed(_reference(case, vectors, False))
    files["gate.hex"] = _packed(_reference(case, vectors, True))
    n = len(vectors)
    width = case["word_bits" if case["kind"] == "storage" else "port_bits"]
    if case["kind"] != "storage":
        files["miter.sv"] = _miter(width,case["kind"] == "pipeline")
    for name in ("base","gate","mutant"):
        golden = "base" if name=="base" else "gate"
        files["tb_"+name+".sv"] = f"""module tb;
  reg [191:0] stim [0:{n-1}];
  reg [63:0] gold [0:{n-1}];
  reg [31:0] rst_n,en,vin,x,y,din;
  reg clk = 0;
  wire [{width-1}:0] data;
  wire valid;
  {name} dut(clk,rst_n[0],en[0],vin[0],x,y,din,valid,data);
  integer i;
  initial begin
    $readmemh("stimulus.hex",stim);
    $readmemh("{golden}.hex",gold);
    for(i=0;i<{n};i=i+1)begin
      {{rst_n,en,vin,x,y,din}}=stim[i];
      #1;clk=1;#1;
      if(valid !== gold[i][32] || data !== gold[i][{width-1}:0])
          $fatal(1,"ORACLE_MISMATCH vector=%0d",i);
      clk=0;
    end
    $display("TRANSFORM_PASS vectors={n}");
    $finish;
  end
endmodule
"""
    return files, n
