"""Optional AXI4-Stream PCM compatibility and block-design wiring."""


def require(value, message):
    if not value:
        raise ValueError(message)


def validate(entries):
    rates = {}
    for item in entries.values():
        spec, cfg = item["spec"], item["settings"]
        role = spec.get("role")
        if role == "pcm_monitor":
            require(cfg["BITS"] <= cfg["SLOT"], "Word exceeds slot width")
        if role in ("pcm_monitor", "pcm_sink"):
            require(role not in rates, "Ambiguous PCM topology")
            rates[role] = cfg[spec["rate_key"]]
    if len(rates) == 2:
        require(len(set(rates.values())) == 1, "PCM rate mismatch")
        for item in entries.values():
            cfg = item["settings"]
            if item["spec"].get("role") == "pcm_monitor":
                require(cfg["ENABLE_MONITOR"] and cfg["ENABLE_TX"], "Enable TX and monitor")
            if item["spec"].get("role") == "pcm_sink":
                require(not cfg["DVI_ONLY"] and cfg["ENABLE_HDMI_AUDIO"], "HDMI audio required")


def connect(ports, lines):
    if len(ports) == 2:
        src, tx, src_clk = ports["pcm_monitor"]
        dst, rx, dst_clk = ports["pcm_sink"]
        lines.append(f"connect_bd_intf_net [get_bd_intf_pins {src}/{tx}] [get_bd_intf_pins {dst}/{rx}]")
        lines.append("set pcm_clk [create_bd_port -dir I -type clk -freq_hz 100000000 pcm_aclk]")
        lines.append(f"connect_bd_net $pcm_clk [get_bd_pins {src}/{src_clk}] [get_bd_pins {dst}/{dst_clk}]")
