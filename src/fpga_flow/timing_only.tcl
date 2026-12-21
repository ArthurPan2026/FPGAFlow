# A fresh, disposable process per scenario. No project scripts or user XDC.
proc one {objects label} {
    if {[llength $objects] != 1} { error "Expected one $label" }
    return [lindex $objects 0]
}
proc pin {name} {
    return [one [get_pins -quiet -hier -filter "NAME =~ *$name"] $name]
}
proc profile {settings} {
    if {[llength $settings] != 17} { error "Bad clock profile" }
    lassign $settings suffix selector prefix group expected feedback master period select d0 d1 d2 d3 p0 p1 p2 p3
    set mmcm [one [get_cells -quiet -hier -filter "REF_NAME == MMCME2_ADV && NAME =~ *$suffix"] $suffix]
    if {[get_property CLKFBOUT_MULT_F $mmcm] != $feedback || [get_property DIVCLK_DIVIDE $mmcm] != 1} {
        error "Clock feedback mismatch"
    }
    # Model runtime divider selection in memory only; never save the design.
    foreach key {CLKOUT0_DIVIDE_F CLKOUT1_DIVIDE CLKOUT2_DIVIDE CLKOUT3_DIVIDE} value [list $d0 $d1 $d2 $d3] {
        set_property $key $value $mmcm
    }
    set inv [get_property IS_CLKINSEL_INVERTED $mmcm]
    if {$inv ni {0 1 1'b0 1'b1}} { error "Unknown reference polarity" }
    set active [expr {$select ^ [string index $inv end]}]
    write_xdc -force -type timing -file original.xdc
    set in [open original.xdc r]
    set out [open analysis.xdc w]
    set removed 0
    set group_count 0
    set skip 0
    while {[gets $in line] >= 0} {
        if {$skip} {
            set skip [string match "*\\" $line]
            continue
        }
        if {[regexp {^\s*set_clock_groups\s+-name\s+(\S+)} $line full name] && $name eq $group} {
            incr group_count
            set skip [string match "*\\" $line]
            continue
        }
        if {[regexp {^\s*create_generated_clock\s+-name\s+(\S+)} $line full name] && [string first $prefix $name] == 0} {
            if {!$removed} {
                foreach suffix_name [list $selector/S0 $selector/S1 $suffix/CLKINSEL] val [list 1 0 $active] {
                    pin $suffix_name
                    puts $out [format {set_case_analysis %d [get_pins -quiet -hier -filter {NAME =~ *%s}]} $val $suffix_name]
                }
            }
            incr removed
            continue
        }
        puts $out $line
    }
    close $in
    close $out
    if {$removed != $expected || $group_count != 1 || $skip} { error "Clock set mismatch" }
    reset_timing
    read_xdc -no_add analysis.xdc
    update_timing
    foreach name [list $p0 $p1 $p2 $p3] divide [list $d0 $d1 $d2 $d3] {
        set clocks [get_clocks -quiet -of_objects [pin $name]]
        puts "Check $name with clocks $clocks and CLKINSEL $active"
        set clk [one $clocks $name]
        if {$name eq $p0 && [get_property MASTER_CLOCK $clk] ne $master} { error "Reference mismatch" }
        if {abs([get_property PERIOD $clk] - $period * $divide / $feedback) > 0.003} {
            error "Period mismatch $name"
        }
    }
    puts "Verified reference $master selector $active"
}
lassign $argv part top release build digits
if {[llength $argv] ni {5 22} || [version -short] ne $release ||
    [string first "SW Build $build " [version]] == -1} { error "Vivado mismatch" }
set_param general.maxThreads 4
open_checkpoint input.dcp
if {[get_property PART [current_design]] ne $part} {
    error "Device mismatch"
}
if {[llength $argv] > 5} { profile [lrange $argv 5 end] }
report_timing_summary -delay_type min_max -significant_digits $digits -file timing_summary.rpt
close_design
puts FPGA_FLOW_TIMING_ONLY_PASS
