"""Check paired guides and native Draw.io figures using only the standard library."""
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIG = ROOT / 'docs/figures'
PAGES = ["CHANGELOG.md","README.md"]
FIGURES = ["flow-overview","workspace-dag","simulation","platform","agent-workflow"]


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def localized(path):
    return path.with_name(path.stem + '.zh-CN' + path.suffix)


def read(path):
    return path.read_text(encoding='utf-8')


def figure(path):
    cells = ET.parse(path).findall('.//mxCell')
    ids = {c.get('id') for c in cells}
    require(len(ids) == len(cells) and None not in ids, f'{path}: invalid cell IDs')
    svg = ET.parse(path.with_suffix('.svg'))
    require(not svg.findall('.//{*}image') and not svg.findall('.//{*}foreignObject'),
            f'{path}: use native vector labels')
    rendered = Counter(''.join(t.itertext()).strip() for t in svg.findall('.//{*}text'))
    labels = Counter(line.strip() for c in cells for line in c.get('value', '').splitlines()
                     if line.strip())
    require(labels and labels == rendered, f'{path}: stale SVG labels')
    require(bool(re.search(r'[\u4e00-\u9fff]', ''.join(labels))) == ('.zh-CN.' in path.name),
            f'{path}: wrong figure language')
    layout = {}
    for cell in cells:
        for attr in ('source', 'target', 'parent'):
            if attr in cell.attrib:
                require(cell.get(attr) in ids, f'{path}: dangling {attr}')
        cell.attrib.pop('value', None)
        if 'style' in cell.attrib:
            cell.set('style', re.sub('fontFamily=[^;]*;', '', cell.get('style')))
        layout[cell.get('id')] = [(e.tag, e.attrib) for e in cell.iter()]
    return layout


def links(path, other):
    targets = set()
    for url in re.findall(r'\]\(([^)]+)\)', read(path)):
        if url.startswith(('http:', 'https:')):
            continue
        name, _, anchor = url.partition('#')
        dest = (path.parent / name).resolve() if name else path
        require(dest.is_relative_to(ROOT) and dest.exists(), f'{path}: broken {url}')
        if anchor:
            titles = re.findall('^#+ (.+)$', read(dest), re.M)
            slugs = {re.sub(r'[^\w -]', '', t.lower()).replace(' ', '-') for t in titles}
            require(anchor in slugs, f'{path}: missing {anchor}')
        if dest.parent == FIG or (dest != other and dest.suffix == '.md' and dest.name != 'SKILL.md'):
            require(('.zh-CN.' in dest.name) == ('.zh-CN.' in path.name), f'{path}: wrong {url}')
        targets.add(dest)
    require(other in targets, f'{path}: missing language switch')
    return targets


def check():
    subprocess.run([sys.executable, str(ROOT / 'scripts/plot_led.py'), '--check'], check=True)
    pages = {ROOT / name for name in PAGES} | set((ROOT / 'docs').glob('*.md'))
    pages = {p.with_name(p.name.replace('.zh-CN.md', '.md')) for p in pages}
    targets = set()
    for en in sorted(pages):
        zh = localized(en)
        require(en.is_file() and zh.is_file(), f'{en}: missing translation')
        targets.update(links(en, zh))
        targets.update(links(zh, en))
        for pattern in (r'```[^`]*?```', r'\b0x[0-9a-fA-F]+\b', r'\b[a-f0-9]{64}\b',
                        r'\b\d{8}T\d{6}Z-[0-9a-f]+\b', r'https://github.com/[^ )]+/releases/[^ )]+'):
            require(Counter(re.findall(pattern, read(en))) == Counter(re.findall(pattern, read(zh))),
                    f'{en}: translations differ for {pattern}')
    names = {p.stem.removesuffix('.zh-CN') for p in FIG.iterdir() if p.suffix in ('.drawio', '.svg')}
    require(names == set(FIGURES), 'Review figure inventory')
    for name in sorted(names):
        en = FIG / (name + '.drawio')
        zh = localized(en)
        require(figure(en) == figure(zh), f'{name}: layouts differ')
        for source in (en, zh):
            require({source, source.with_suffix('.svg')} <= targets, f'{source}: missing links')
    for page in (ROOT / 'README.md', ROOT / 'README.zh-CN.md'):
        for name in ("platform", "agent-workflow"):
            suffix = ".zh-CN" if ".zh-CN" in page.name else ""
            require(f'](docs/figures/{name}{suffix}.svg)' in read(page), f'{page}: missing {name}')
    print(f'Checked {len(pages)} document pairs and {len(names)} figure pairs')


if __name__ == '__main__':
    check()
