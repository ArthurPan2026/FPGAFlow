# One authorised contiguous prefix per process. Python validates each checkpoint
# before acknowledging the next command. No project runs, fallback or deployment.
proc barrier {name} {
    puts "STAGED_WAIT $name"
    flush stdout
    set until [expr {[clock milliseconds] + 90000}]
    while {![file exists [file join ack $name]]} {
        if {[clock milliseconds] >= $until} {error "No supervisor acknowledgement at $name"}
        after 50
    }
}
proc execute {part top first args} {
    set_param general.maxThreads 4
    if {![regexp {SW Build ([0-9]+)} [version] all build]} {error "Missing Vivado build"}
    puts "STAGED_ENV [version -short] $build [get_param general.maxThreads]"
    barrier env
    set before [clock milliseconds]
    if {$first eq "synth"} {
        create_project -in_memory -part $part
        read_verilog -sv gate.sv
        read_xdc input.xdc
    } else {
        open_checkpoint parent.dcp
        if {[get_property PART [current_design]] ne $part} {error "Wrong part"}
    }
    set opening [expr {[clock milliseconds]-$before}]
    foreach {phase directive} $args {
        file mkdir $phase
        puts "STAGED_BEGIN $phase"
        flush stdout
        set before [clock milliseconds]
        switch -exact -- $phase {
            synth { synth_design -mode out_of_context -part $part -top $top }
            opt { opt_design }
            place { place_design -directive $directive }
            route { route_design -directive $directive }
            report {
                report_utilization -file report/utilization.rpt
                report_timing_summary -delay_type min_max -report_unconstrained -max_paths $directive -file report/timing.rpt
                report_route_status -file report/routing.rpt
                check_timing -verbose -file report/checks.rpt
                foreach delay {max min} {
                    if {![llength [get_timing_paths -delay_type $delay -max_paths 1]]} {error "Missing $delay path"}
                }
            }
            default {error "Unknown stage"}
        }
        if {[llength [get_clocks]] != 1} {error "Expected exactly one clock"}
        set writing [clock milliseconds]
        if {$phase ne "report"} {write_checkpoint -force [file join $phase stage.dcp]}
        puts "STAGED_TIME $phase $opening [expr {$writing-$before}] [expr {[clock milliseconds]-$writing}]"
        set opening 0
        puts "STAGED_PASS $phase [version -short]"
        barrier $phase
    }
    puts STAGED_COMPLETE
}
if {[catch {execute {*}$argv} message options]} {
    puts stderr [dict get $options -errorinfo]
    exit 1
}
