"""Standalone, offline IP Product Guides from a project's own Markdown."""

from base64 import b64encode
from html import escape
from io import BytesIO
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree


_STYLE = """
* { box-sizing: border-box }
body { margin: 0; color: #0f172a; overflow-wrap: anywhere;
       font: 11pt/1.58 "Noto Sans", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif }
body:lang(zh-CN) { line-height: 1.65; line-break: strict }
body { font-synthesis: none }
h1,h2,h3,h4,h5,h6,strong,th { font-weight: 700 }
a { color: #1d4ed8; text-decoration: underline }
header { border-top: 6pt solid #1d4ed8; padding: 18pt; background: #f1f5f9; break-inside: avoid }
.kind { font-size: 11pt; font-weight: bold; letter-spacing: .09em; color: #1d4ed8 }
.version { string-set: version content(); font-weight: bold; color: #475569 }
header h1 { font-size: 32pt; margin: 26pt 0 6pt; string-set: product content() }
.scope { margin-top: 18pt; padding-top: 9pt; border-top: .6pt solid #cbd5e1;
         color: #475569; font-size: 9.5pt; break-inside: avoid }
.subtitle { font-size: 15pt; color: #475569; margin: 4pt 0 12pt }
nav { margin-top: 28pt; font-size: 10.5pt }
nav a { display: block; color: #0f172a; text-decoration: none; break-inside: avoid;
        padding: 4pt 0; border-bottom: .6pt solid #cbd5e1 }
nav a.sub { padding-left: 14pt; color: #475569; font-size: 10pt }
nav a:hover { color: #1d4ed8 }
main { break-before: page }
h1,h2,h3,h4,h5,h6 { break-after: avoid; line-height: 1.27; margin: 16pt 0 7pt }
h1 { font-size: 20pt }
h2 { font-size: 16pt; color: #1e3a8a; border-bottom: 1pt solid #cbd5e1; padding-bottom: 5pt }
h3 { font-size: 13pt }
p, li { widows: 2; orphans: 2 }
p { margin: 5pt 0 9pt }
ul,ol { padding-left: 1.5em; margin: 6pt 0 11pt }
table { border-collapse: collapse; margin: 8pt 0 12pt; width: 100%; font-size: 10.5pt;
        line-height: 1.32; border-top: 1.2pt solid #334155; border-bottom: 1.2pt solid #334155;
        font-variant-numeric: tabular-nums }
caption, figcaption { text-align: center; font-size: 11pt; font-weight: 400; line-height: 1.4; color: #334155 }
caption { caption-side: top; padding-bottom: 6pt; break-after: avoid }
thead { display: table-header-group }
tr, pre, figure, blockquote { break-inside: avoid }
th,td { text-align: left; padding: 2.7pt 5pt; vertical-align: top }
th { border-bottom: .65pt solid #475569; color: #0f172a; overflow-wrap: normal; word-break: normal }
tbody tr:nth-child(even) { background: #f8fafc }
code { font: .92em/1.5 "DejaVu Sans Mono", Consolas, "Noto Sans CJK SC", monospace;
       color: #1e3a8a; background: #eff6ff }
pre, blockquote { margin: 10pt 0; padding: 8pt 10pt; background: #f1f5f9;
                  border-left: 2pt solid #1d4ed8 }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 10pt }
pre code { color: #0f172a; background: none }
figure { margin: 12pt 0; text-align: center }
img { max-width: 100%; max-height: 175mm; height: auto }
figcaption { margin-top: 6pt; break-before: avoid }
@media print {
  .new-page { break-before: page }
  p,li { hyphens: manual }
  table { break-inside: avoid }
  table code { font-size: 10pt; background: none }
}
@media screen {
  body { max-width: 960px; margin: auto; padding: 24px; font-size: 16px }
  table { display: block; overflow-x: auto; font-size: 14px }
  main { margin-top: 32pt }
}
@media print {
  nav a::after { content: leader(" ") target-counter(attr(href), page) }
  @page {
    size: A4; margin: 24mm 20mm 22mm;
    font: 9pt "Noto Sans", "Noto Sans CJK SC", sans-serif; color: #475569;
    @top-left { content: string(product); color: #1e3a8a; font-weight: bold }
    @top-right { content: "FPGAFlow" }
    @bottom-left { content: string(version) }
    @bottom-right { content: counter(page) " / " counter(pages) }
  }
  @page :first {
    @top-left { content: none } @top-right { content: none }
    @bottom-left { content: none } @bottom-right { content: none }
  }
}
"""


def _local(root: Path, path: Path) -> Path:
    path = path.resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Guide input outside the project or not a file: {path}")
    return path


def _svg(data: bytes) -> bytes:
    # Preserve native Draw.io text and document-local markers. Re-serializing
    # drops external DTD references and XML stylesheet processing instructions.
    text = data.decode("utf-8-sig")
    if re.search(r"<!ENTITY", text, re.I):
        raise ValueError("SVG entities are not supported")
    svg = ElementTree.fromstring(text)
    if svg.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError("Expected a namespaced SVG diagram")
    for element in svg.iter():
        tag = element.tag.split("}")[-1].lower()
        if tag in {"script", "foreignobject", "image", "feimage", "iframe", "a",
                   "animate", "animatetransform", "animatemotion", "set"}:
            raise ValueError(f"Guide requires static SVG, found {tag}")
        for key, value in element.attrib.items():
            key = key.split("}")[-1].lower()
            if key.startswith("on") or key == "base" or (key == "href" and not value.startswith("#")):
                raise ValueError(f"Unsafe SVG attribute: {key}")
        styles = list(element.attrib.values())
        if tag == "style":
            styles.append("".join(element.itertext()))
        for style in styles:
            style = re.sub(r"""url\(\s*['"]?#[\w.:-]+['"]?\s*\)""", "", style, flags=re.I)
            if re.search(r"@import|url\s*\(|\\|/\*", style, re.I):
                raise ValueError("SVG must use self-contained, static styles")
    return ElementTree.tostring(svg, encoding="utf-8")


def _image(root: Path, source: Path, href: str) -> str:
    url = urlsplit(href)
    path = unquote(url.path)
    if (url.scheme or url.netloc or url.query or url.fragment or not path
            or path.startswith("/") or "\\" in path or ":" in path):
        raise ValueError(f"Expected a relative project image: {href}")
    image = _local(root, source.parent / path)
    mime = {".svg": "svg+xml", ".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}.get(image.suffix.lower())
    if not mime:
        raise ValueError(f"Unsupported guide image type: {href}")
    data = image.read_bytes()
    if mime == "svg+xml":
        data = _svg(data)
    else:
        # A broken image can otherwise be silently omitted by a PDF renderer.
        try:
            from PIL import Image
        except ImportError as exc:
            raise ValueError("Install fpga-flow[docs] for raster images") from exc
        with Image.open(BytesIO(data), formats=[mime.upper()]) as raster:
            raster.verify()
    return f"data:image/{mime};base64," + b64encode(data).decode("ascii")


def _document(source, root, title, version, language):
    try:
        from markdown_it import MarkdownIt
    except ImportError as exc:
        raise ValueError("Install fpga-flow[docs] for Markdown guides") from exc

    zh = language == "zh-CN"
    kind, contents, fig = ("产品手册", "目录", "图") if zh else ("Product Guide", "Contents", "Figure")
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    env = {}
    tokens = md.parse(source.read_text(encoding="utf-8-sig"), env)
    anchors, refs, toc = set(), set(), []
    subtitle, cover_id, number = "", "", 0
    tables, section = [], ""
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            heading = "".join(t.content for t in tokens[index + 1].children).strip()
            section = heading
            slug = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") or "section"
            anchor, suffix = slug, 0
            while anchor in anchors:
                suffix += 1
                anchor = f"{slug}-{suffix}"
            anchors.add(anchor)
            if index == 0 and token.tag == "h1":
                cover_id = f' id="{anchor}"'
                if heading != title:
                    subtitle = f'<div class="subtitle">{escape(heading)}</div>'
            else:
                token.attrSet("id", anchor)
                if token.tag in ("h1", "h2", "h3"):
                    style = ' class="sub"' if token.tag == "h3" else ""
                    toc.append(f'<a{style} href="#{anchor}">{escape(heading)}</a>')
        if token.type == "table_open":
            # Use the nearest section topic unless the author supplied an explicit title.
            topic = section or title
            if index >= 3 and tokens[index-3].type == "paragraph_open":
                text = tokens[index-2].content
                label = re.fullmatch(r"\*\*(.+?)\*\*", text)
                if label:
                    topic = label[1]
                    for prev in tokens[index-3:index]:
                        prev.hidden = True
                    tokens[index-2].children = []
            tables.append(("表" if zh else "Table") + f" {len(tables)+1}　{escape(topic)}")
        if token.type != "inline":
            continue
        for part in token.children:
            if part.type == "image":
                part.attrSet("src", _image(root, source, part.attrGet("src")))
                opening = tokens[index - 1]
                if len(token.children) == 1 and opening.type == "paragraph_open" and not opening.hidden:
                    number += 1
                    caption = part.attrGet("title") or part.content
                    if not caption.strip():
                        raise ValueError("Standalone diagrams need an image description")
                    opening.tag = "figure"
                    close = tokens[index + 1]
                    close.type, close.content = "html_block", (
                        f"<figcaption>{fig} {number}　{escape(caption)}</figcaption></figure>\n")
            if part.type == "link_open":
                href = part.attrGet("href")
                if href.startswith("#"):
                    refs.add(unquote(href[1:]))
                elif urlsplit(href).scheme not in {"http", "https"}:
                    # A standalone guide cannot resolve links back to checkout files.
                    del part.attrs["href"]
    if missing := refs - anchors:
        raise ValueError(f"Missing guide anchors: {sorted(missing)}")
    if cover_id:
        tokens = tokens[3:]
    body = md.renderer.render(tokens, md.options, env)
    titles = iter(tables)
    body = re.sub("<table>", lambda m: f"<table><caption>{next(titles)}</caption>", body)
    # Keep short explanations and small tables with their heading in print.
    # Only an isolated directive before a chapter starts a page. Keep raw HTML disabled.
    body = re.sub(r"<p>&lt;!-- pagebreak --&gt;</p>\s*<h2 ", '<h2 class="new-page" ', body)
    parts = re.split(r"(?=<h2\b)", body)
    body = "".join(f'<section style="break-inside: avoid">{part}</section>'
                   if (part.startswith("<h2 id=") and part.count("<tr>") < 9
                       and len(re.sub(r"<[^>]*>", "", part)) < 600 and "<figure>" not in part)
                   else part for part in parts)
    if not body.strip():
        raise ValueError("Guide has no body")
    navigation = f"<nav><h2>{contents}</h2>{''.join(toc)}</nav>" if toc else ""
    title = escape(title)
    revision = ("版本 " if zh else "Version ") + escape(version)
    scope = ("本手册由 FPGAFlow 排版。工具与接口名称用于说明适配范围。" if zh else
             "Prepared with FPGAFlow. Tool and interface names identify intended use.")
    return f"""<!doctype html>
<html lang="{language}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>{title} · {kind} · {revision}</title><style>{_STYLE}</style></head>
<body><header{cover_id}><div class="kind">FPGAFlow · {kind}</div>
<h1>{title}</h1>{subtitle}<div class="version">{revision}</div></header>
{navigation}<aside class="scope">{scope}</aside><main>{body}</main></body></html>
"""


def render_guide(source: Path, root: Path, output: Path, *, title: str,
                 version: str, language: str, pdf: bool) -> None:
    """Write one self-contained guide. Caller owns staging and publication."""
    if language not in {"en", "zh-CN"}:
        raise ValueError(f"Unsupported guide language: {language}")
    try:
        root = root.resolve(strict=True)
        html = _document(_local(root, source), root, title, version, language)
        if pdf:
            try:
                from weasyprint import HTML, URLFetcher
            except (ImportError, OSError) as exc:
                raise ValueError("Install fpga-flow[docs] and Pango for PDF guides") from exc
            fetcher = URLFetcher(allowed_protocols=["data"], allow_redirects=False, fail_on_errors=True)
            data = HTML(string=html, url_fetcher=fetcher).write_pdf()
        else:
            data = html.encode("utf-8")
        output.write_bytes(data)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not render guide {source.name}: {exc}") from exc
