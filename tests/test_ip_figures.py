import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fpga_flow.ip_figures import check_figures


class FigureTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def put(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def check(self, md, width=910):
        return check_figures(self.root, [self.put("guide.md", md)], display_width=width)

    def draw(self, name="en", source="a", target="b", swap=False, old=False):
        a, b = ("m_port", "s_port") if swap else ("s_port", "m_port")
        first, second = (b, a) if old else (a, b)
        width = 222 if name == "en" else 150
        self.put(f"fig.{name}.drawio", f'''<mxGraphModel><root>
          <mxCell id="a" value="{a}" vertex="1"><mxGeometry width="{width}"/></mxCell>
          <mxCell id="b" value="{b}" vertex="1"/>
          <mxCell id="line" source="{source}" target="{target}" edge="1"/>
          <mxCell id="rule-{name}" edge="1"/>
        </root></mxGraphModel>''')
        self.put(f"fig.{name}.svg", f'''<svg viewBox="0 0 1000 100">
          <g style="font-size: 20px" transform="scale(1,0.8)">
            <g data-cell-id="a"><text>{first}</text></g>
            <g data-cell-id="b"><text>{second}</text></g>
            <g data-cell-id="line"><path d="M10 10L20 20"/></g>
          </g></svg>''')

    def test_adjusted_geometry_and_free_decoration(self):
        self.draw()
        self.draw("zh-CN")
        result = self.check("![flow](fig.en.svg) ![流](fig.zh-CN.svg)")
        self.assertEqual(result["errors"] + result["warnings"], [])
        self.assertEqual(result["figures"][0]["min_font_px"], 14.56)
        self.assertIn("12px", str(self.check("![flow](fig.en.svg)", 500)["warnings"]))

    def test_swapped_labels_unchanged_text_inventory(self):
        self.draw(old=True)
        self.assertIn("stale SVG label", str(self.check("![flow](fig.en.svg)")["errors"]))

    def test_edge_direction_dangling_and_token_mismatch(self):
        self.draw()
        md = "![flow](fig.en.svg) ![流](fig.zh-CN.svg)"
        self.draw("zh-CN", source="b", target="a")
        self.assertIn("topology", str(self.check(md)["errors"]))
        self.draw("zh-CN", source="unknown")
        self.assertIn("dangling", str(self.check(md)["errors"]))
        self.draw("zh-CN", swap=True)
        self.assertIn("identifiers moved", str(self.check(md)["errors"]))

    def test_wavedrom_binding_and_names(self):
        wave = self.put("clk.wave.json", '{"signal":[["input",{"name":"clk","wave":"P.."}]]}')
        digest = hashlib.sha256(wave.read_bytes()).hexdigest()
        self.put("clk.svg", f'<svg width="40" data-source-sha256="{digest}">'
                 '<style>text{font-size:11pt;}</style><text>clk</text></svg>')
        md = "![timing][W]\n\n[w]: clk.svg"
        self.assertEqual(self.check(md)["errors"] + self.check(md)["warnings"], [])
        self.assertEqual(self.check(md)["figures"][0]["min_font_px"], 14.67)
        self.put("clk.wave.json", '{"signal":[{"name":"clk","wave":"1.0"}]}')
        self.assertIn("SHA-256", str(self.check(md)["errors"]))
        self.put("clk.svg", "<svg><text>wrong</text></svg>")
        self.assertIn("missing WaveDrom", str(self.check(md)["errors"]))

    def test_examples_are_not_dependencies(self):
        self.put("a b.svg", "<svg/>")
        result = self.check("~~~md\n![example](x)\n~~~\n\x60![example](y)\x60\n![](<a b.svg>)\n![again](a%20b.svg)")
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["figures"]), 1)
        self.assertIn("missing image description", str(result["warnings"]))
        self.assertIn("editable source", str(result["warnings"]))

    def test_unsafe_or_missing_inputs(self):
        self.put("fig.svg", "<svg><script/></svg>")
        result = self.check("![A](missing.png) ![B](../x.svg) ![C](fig.svg) ![D](C:/private.svg)")
        self.assertEqual(len(result["errors"]), 4)
        self.assertFalse(result["figures"])
        self.put("fig.svg", '<!DOCTYPE svg [<!ENTITY text "foo">]><svg/>')
        self.assertIn("entities", str(self.check("![x](fig.svg)")["errors"]))

    def test_no_id_fallback(self):
        self.draw()
        self.put("fig.en.svg", "<svg><text>m_port</text><text>s_port</text></svg>")
        result = self.check("![No IDs](fig.en.svg)")
        self.assertFalse(result["errors"])
        self.assertIn("review label placement", str(result["warnings"]))
        self.put("fig.en.svg", "<svg><text>m_port</text></svg>")
        self.assertIn("stale", str(self.check("![flow](fig.en.svg)")["errors"]))
