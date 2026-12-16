# Batch smoke test for a generated integration in an empty design.
if {$argc != 2} { error "Expected integration Tcl and output directory" }
create_project ip_catalog_check [lindex $argv 1] -part xc7z020clg400-1
create_bd_design ip_catalog_check
source [lindex $argv 0]
set cells [get_bd_cells -quiet flow_ip_*]
if {[llength $cells] == 0} { error "No IP instance created" }
foreach cell $cells { puts "INSTANCE $cell [get_property VLNV $cell]" }
set video [get_bd_cells -quiet -filter {VLNV == "ArthurPanFPGA:video:embedded_video_ip:2.1"}]
if {[llength $video]} {
    set rx [get_property CONFIG.DIRECTION $video]
    set audio [expr {[get_property CONFIG.ENABLE_HDMI_AUDIO $video] && ![get_property CONFIG.DVI_ONLY $video]}]
    foreach {name active} [list m_axis_video $rx s_axis_video [expr {!$rx}] \
            m_axis_audio_pcm [expr {$rx && $audio}] s_axis_audio_pcm [expr {!$rx && $audio}] \
            tmds_rx $rx tmds_tx [expr {!$rx}]] {
        if {[llength [get_bd_intf_pins -quiet $video/$name]] != $active} {error "Unexpected $video/$name"}
    }
    puts "VIDEO_PROFILE RX=$rx AUDIO=$audio MASK=[get_property CONFIG.SUPPORTED_VICS $video]"
}
if {[llength $cells] == 2 && [llength $video] && !$rx} {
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
        if {[regexp {/(s_axi_|[ms]_axis_|tmds_(tx|rx)_)} $pin]} {continue}
        if {![llength [get_bd_nets -quiet -of_objects $pin]]} {
            make_bd_pins_external $pin
        }
    }
}
foreach port [get_bd_ports -filter {TYPE == clk}] {
    set hz 100000000
    if {[string match *hdmi_ref_clk* $port]} { set hz 50000000 }
    if {[regexp {rx_(ref|axis)_clk} $port]} { set hz 200000000 }
    set_property CONFIG.FREQ_HZ $hz $port
}
assign_bd_address
validate_bd_design
save_bd_design
puts "IP_CATALOG_SMOKE_OK"
close_project
