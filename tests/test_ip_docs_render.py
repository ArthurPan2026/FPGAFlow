"""Offline Product Guide publishing and project input boundaries."""

from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fpga_flow.ip_docs_render import render_guide


_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="48">
<rect fill="#eff6ff" width="100%" height="100%"/>
<text x="20" y="30">Sink</text></svg>"""


@unittest.skipUnless(find_spec("markdown_it"), "optional Markdown renderer")
class GuideTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.source = self.root / "docs" / "guide.md"
        self.source.parent.mkdir(parents=True)
        self.image = self.root / "overview.svg"
        self.image.write_text(_SVG, encoding="utf-8")
        self.output = self.root / "guide.html"

    def publish(self, text, language="en", pdf=False):
        self.source.write_text(text, encoding="utf-8")
        render_guide(self.source, self.root, self.output, title="Bridge <n>",
                     version="1.0.0", language=language, pdf=pdf)

    def test_standalone_guide(self):
        self.publish("""# 寄存器

## 读写

![系统结构](../overview.svg)

| 偏移 | 名称 |
|---|---|
| 0x00 | CTRL |

### 启动

```c
if (n < 2) start(n);
```

## 读写

[第一节](#读写)
<script>alert(1)</script>
""", "zh-CN")
        html = self.output.read_text(encoding="utf-8")
        for part in ('lang="zh-CN"', "目录", "版本 1.0.0", "Bridge &lt;n&gt;", "寄存器",
                     'href="#读写"', 'id="读写-1"', "if (n &lt; 2)", "<table>", "0x00",
                     "data:image/svg+xml;base64,", "<figcaption>图 1　系统结构</figcaption>",
                     "<caption>表 1　读写</caption>"):
            self.assertIn(part, html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("../overview.svg", html)

    def test_rejects_external_or_escaped_images_and_missing_anchors(self):
        (self.root.parent / "external.svg").write_text(_SVG, encoding="utf-8")
        for text in ("![remote](https://example.org/a.svg)", "![local](../../external.svg)",
                     "![missing](missing.svg)", "[missing](#absent)", "![skip](//host/a.svg)",
                     "![](../overview.svg)", "# Empty"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.publish(text)
        self.assertFalse(self.output.exists())

    def test_manual_page_break_is_not_arbitrary_html(self):
        self.publish("## A\n\nFirst\n\n<!-- pagebreak -->\n\n## B\n\nSecond\n\n<script>bad()</script>")
        html = self.output.read_text(encoding="utf-8")
        self.assertEqual(html.count('<h2 class="new-page"'), 1)
        self.assertNotIn("<script>", html)

    def test_rejects_dynamic_svg_and_external_references(self):
        for payload in ("<script/>", "<foreignObject/>", '<g onload="alert(1)"/>',
                        '<use href="file:///home/private.svg"/>', '<style>@import "u";</style>',
                        '<rect fill="url(https://example.org/a.svg)"/>'):
            self.image.write_text(_SVG.replace("</svg>", payload + "</svg>"), encoding="utf-8")
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.publish("![external](../overview.svg)")
        self.assertFalse(self.output.exists())

    def test_rejects_broken_raster_instead_of_omitting_figure(self):
        self.image.with_suffix(".png").write_bytes(b"\x89PNG\r\n\x1a\n")
        with self.assertRaises(ValueError):
            self.publish("![bad](../overview.png)")
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(find_spec("weasyprint"), "optional PDF renderer")
    def test_real_pdf(self):
        self.output = self.output.with_suffix(".pdf")
        self.publish("# Input\n\n## Clock\n\n![Diagram](../overview.svg)\n\nTiming.", pdf=True)
        self.assertTrue(self.output.read_bytes().startswith(b"%PDF-"))
