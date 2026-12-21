"""Render the published LED case summary. This does not run Vivado."""
import argparse
from pathlib import Path

# Plan 23665790148def504e2320d6. Routed OOC results in LUTs, ns, ns.
ROWS = (("Original", 264, 2.767, 0.128), ("Compact", 253, 3.222, 0.160),
        ("Factored", 223, 3.988, 0.145))
AXES = (("LUT", 300), ("WNS (ns)", 5), ("WHS (ns)", 0.2))
OUTPUT = Path(__file__).resolve().parents[1] / "docs" / "plots" / "led.svg"


def render():
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="286" '
             'viewBox="0 0 1200 286" role="img" aria-labelledby="title">',
             '<title id="title">LED · XC7Z020 · 100 MHz · Vivado 2025.2.1 · OOC</title>',
             '<rect width="1200" height="286" fill="#f4f7fa"/>',
             '<g font-family="Arial, sans-serif" font-size="22" fill="#16324f">']
    for row, (name, *values) in enumerate(ROWS):
        y = 85 + 65 * row
        parts.append(f'<text x="26" y="{y+20}" font-weight="bold">{name}</text>')
        for col, ((label, maximum), value) in enumerate(zip(AXES, values, strict=True)):
            x = 168 + col * 345
            if row == 0:
                parts.append(f'<text x="{x}" y="43" font-weight="bold">{label}</text>')
                parts.append(f'<text x="{x+225}" y="43" fill="#506480" font-size="18" '
                             f'text-anchor="end">0 – {maximum}</text>')
            best = value == (min if col == 0 else max)(r[col+1] for r in ROWS)
            color = "#087f77" if best else "#567899"
            number = str(value) if col == 0 else f"{value:.3f}"
            parts.append(f'<rect x="{x}" y="{y}" width="225" height="24" fill="#dce5ef"/>')
            parts.append(f'<rect x="{x}" y="{y}" width="{225*value/maximum:.2f}" height="24" fill="{color}"/>')
            weight = "bold" if best else "normal"
            parts.append(f'<text x="{x+240}" y="{y+20}" font-weight="{weight}">{number}</text>')
    return "\n".join([*parts, "</g></svg>", ""])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    if parser.parse_args().check:
        if OUTPUT.read_text(encoding="utf-8") != render():
            raise SystemExit("Regenerate the LED chart with python scripts/plot_led.py")
    else:
        OUTPUT.parent.mkdir(exist_ok=True)
        OUTPUT.write_text(render(), encoding="utf-8", newline="\n")
