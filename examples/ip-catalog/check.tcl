# Batch smoke test for a generated integration in an empty design.
if {$argc != 2} { error "Expected integration Tcl and output directory" }
create_project ip_catalog_check [lindex $argv 1] -part xc7z020clg400-1
create_bd_design ip_catalog_check
source [lindex $argv 0]
set cells [get_bd_cells -quiet flow_ip_*]
if {[llength $cells] == 0} { error "No IP instance created" }
foreach cell $cells { puts "INSTANCE $cell [get_property VLNV $cell]" }
if {[llength $cells] == 2} {
    set net [get_bd_intf_nets -of_objects [get_bd_intf_pins flow_ip_0/m_axis_pcm_monitor]]
    if {[llength [get_bd_intf_pins -of_objects $net]] != 2} { error "Missing PCM link" }
}
foreach cell $cells {
    foreach intf [get_bd_intf_pins -quiet -of_objects $cell] {
        if {![llength [get_bd_intf_nets -quiet -of_objects $intf]]} {
            make_bd_intf_pins_external $intf
        }
    }
    foreach pin [get_bd_pins -quiet -of_objects $cell] {
        if {[regexp {/(s_axi_|[ms]_axis_|tmds_tx_)} $pin]} {continue}
        if {![llength [get_bd_nets -quiet -of_objects $pin]]} {
            make_bd_pins_external $pin
        }
    }
}
foreach port [get_bd_ports -filter {TYPE == clk}] {
    set hz 100000000
    if {[string match *hdmi_ref_clk* $port]} { set hz 50000000 }
    set_property CONFIG.FREQ_HZ $hz $port
}
assign_bd_address
validate_bd_design
save_bd_design
puts "IP_CATALOG_SMOKE_OK"
close_project
