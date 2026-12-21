# Exactly one stage per Vivado process. No project runs and no implicit restarts.
proc staged {phase part top directive} {
    set_param general.maxThreads 4
    if {$phase eq "synth"} {
        create_project -in_memory -part $part
        read_verilog -sv gate.sv
        read_xdc input.xdc
    } else {
        open_checkpoint parent.dcp
        if {[get_property PART [current_design]] ne $part} { error "Wrong checkpoint part" }
    }
    puts "STAGED_BEGIN $phase"
    switch -exact -- $phase {
        synth { synth_design -mode out_of_context -part $part -top $top }
        opt   { opt_design }
        place { place_design -directive $directive }
        route { route_design -directive $directive }
        report {
            report_utilization -file utilization.rpt
            report_timing_summary -delay_type min_max -report_unconstrained -max_paths $directive -file timing.rpt
            report_route_status -file routing.rpt
            check_timing -verbose -file checks.rpt
            foreach delay {max min} {
                if {![llength [get_timing_paths -delay_type $delay -max_paths 1]]} {error "Missing $delay path"}
            }
        }
        default { error "Unknown stage" }
    }
    if {[llength [get_clocks]] != 1} { error "Expected one active clock" }
    if {$phase ne "report"} { write_checkpoint -force stage.dcp }
    puts "STAGED_PASS $phase [version -short]"
}
if {[catch {staged {*}$argv} message options]} {
    puts stderr [dict get $options -errorinfo]
    exit 1
}
