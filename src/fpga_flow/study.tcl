# One independent out-of-context measurement per trial. No checkpoint fallback.
proc measure {part top placement routing} {
    set_param general.maxThreads 4
    create_project -in_memory -part $part
    read_verilog -sv gate.sv
    read_xdc input.xdc
    synth_design -mode out_of_context -part $part -top $top
    opt_design
    place_design -directive $placement
    route_design -directive $routing
    report_utilization -file utilization.rpt
    report_timing_summary -delay_type min_max -report_unconstrained -file timing.rpt
    report_route_status -file routing.rpt
    check_timing -verbose -file checks.rpt
    if {[llength [get_clocks]] != 1} {error "Single-clock study required"}
    foreach kind {max min} {
        if {![llength [get_timing_paths -delay_type $kind -max_paths 1]]} {error "Missing $kind path"}
    }
    puts "FPGAFLOW_MEASURED"
}
if {[catch {measure {*}$argv} message opts]} {
    puts stderr [dict get $opts -errorinfo]
    exit 1
}
