# Batch-only extractor. The working directory contains an isolated DCP copy.
proc emit {stream args} {
    foreach field $args {
        if {[regexp {[\t\r\n]} $field]} {error "Unsupported delimiter in checkpoint property"}
    }
    puts $stream [join $args "\t"]
}

proc extract {mode} {
    set_param general.maxThreads 4
    open_checkpoint input.dcp
    set fh [open metadata.tsv w]
    emit $fh [version -short] [get_property PART [current_design]] [get_property NAME [current_design]]
    close $fh
    report_utilization -file utilization.rpt
    if {$mode eq "rapidwright"} {
        write_edif netlist.edf
    }
    set cells [get_cells -hierarchical -filter {IS_PRIMITIVE == 1}]
    set fh [open cells.tsv w]
    foreach name [get_property NAME $cells] ref [get_property REF_NAME $cells] \
            loc [get_property LOC $cells] bel [get_property BEL $cells] {
        emit $fh $name $ref $loc $bel
    }
    close $fh
    set fh [open memory.tsv w]
    foreach c [filter $cells {REF_NAME =~ RAMB* || REF_NAME =~ FIFO*}] {
        set fields [list [get_property NAME $c]]
        foreach key {READ_WIDTH_A READ_WIDTH_B WRITE_WIDTH_A WRITE_WIDTH_B RAM_MODE DOA_REG DOB_REG DATA_WIDTH} {
            lappend fields [get_property -quiet $key $c]
        }
        emit $fh {*}$fields
    }
    close $fh
    if {[llength [filter $cells {LOC != ""}]] > 0} {
        set fh [open sites.tsv w]
        foreach cr [get_clock_regions -quiet] {
            set sites [get_sites -quiet -of_objects $cr -filter {SITE_TYPE =~ SLICE* || SITE_TYPE =~ RAMB* || SITE_TYPE =~ DSP*}]
            foreach site [get_property NAME $sites] {
                emit $fh $site $cr
            }
        }
        close $fh
        report_timing_summary -delay_type min_max -max_paths 5 -file timing_summary.rpt
    }
    # Cross-hierarchy logical flat pin counts are distinct from physical site-pin fanout.
    set nets [get_nets -hierarchical -filter {FLAT_PIN_COUNT >= 2}]
    set fh [open nets.tsv w]
    foreach name [get_property NAME $nets] pins [get_property FLAT_PIN_COUNT $nets] type [get_property TYPE $nets] {
        emit $fh $name $pins $type
    }
    close $fh
    close_design
    puts "FPGA_FLOW_PHYSICAL_DONE"
}

if {[catch {extract [lindex $argv 0]} reason details]} {
    puts stderr [dict get $details -errorinfo]
    exit 1
}
