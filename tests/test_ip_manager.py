import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fpga_flow import ip_manager as ip


class IPManagerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / 'custom.toml'
        self.manifest.write_text("""name = "Example"
repository = "example/Example"
version = "2.0"
vivado = "2025.2.1"
expected_vlnv = "Example:logic:block:1.0"
expected_core_revision = 8
ip_asset = "logic.zip"
ps_asset = "drivers.zip"
ip_prefix = "logic"
ps_prefix = "drivers/lib"
component_xml_path = "logic/ip_repo/custom/block/component.xml"
includes = ["."]
[parameters]
WIDTH = [8, 16]
""")
        self.package()

    def package(self, vendor="Example", source='same'):
        meta = dict(version='2.0', source_commit='same', canonical_source_sha256='1'*64,
                    vlnv='Example:logic:block:1.0', core_revision=8, vivado_version='2025.2.1')
        with ZipFile(self.root/'logic.zip', 'w') as archive:
            archive.writestr('logic/RELEASE-METADATA.json', json.dumps(meta))
            archive.writestr('logic/VERSION', '2.0')
            archive.writestr('logic/ip_repo/custom/block/component.xml',
                             f'<component xmlns="urn:example"><vendor>{vendor}</vendor>'
                             '<library>logic</library><name>block</name><version>1.0</version>'
                             '<coreRevision>8</coreRevision><parameters><parameter>'
                             '<name>WIDTH</name></parameter></parameters></component>')
        with ZipFile(self.root/'drivers.zip', 'w') as archive:
            archive.writestr('drivers/RELEASE-METADATA.json', json.dumps(dict(meta, source_commit=source)))
            archive.writestr('drivers/lib/block.c', 'int block;')
        (self.root / 'SHA256SUMS').write_text(''.join(
            ip._sha_file(f) + '  ' + f.name + '\n' for f in self.root.glob('*.zip')))

    def install(self, width=8):
        return ip.apply(self.root, 'add', ['Example@2.0'], custom=self.manifest,
                        local=self.root, offline=True, settings={'Example': {'WIDTH': width}})

    def test_local_offline_generate_and_rollback(self):
        self.install()
        initial = (self.root / 'fpga-flow.lock').read_bytes()
        with patch('urllib.request.urlopen', side_effect=AssertionError):
            ip.apply(self.root, 'sync', offline=True)
        self.assertEqual(initial, (self.root / 'fpga-flow.lock').read_bytes())
        self.install(16)
        tcl, drivers = ip.integration(self.root, ip.load_lock(self.root)['packages'])
        self.assertIn('CONFIG.WIDTH {16}', tcl)
        self.assertEqual(len(drivers['Example']['sources']), 1)
        ip.apply(self.root, 'rollback', ['Example'])
        self.assertEqual(initial, (self.root / 'fpga-flow.lock').read_bytes())

    def test_modified_driver_is_preserved(self):
        self.install()
        path = next(self.root.rglob("block.c"))
        path.write_text("changed")
        with self.assertRaises(ValueError):
            ip.apply(self.root, 'sync', offline=True)
        self.assertEqual(path.read_text(), "changed")

    def test_wrong_vendor(self):
        self.package(vendor='Different')
        with self.assertRaisesRegex(ValueError, 'VLNV'):
            self.install()

    def test_mismatched_source(self):
        self.package(source='different')
        with self.assertRaisesRegex(ValueError, 'source commits'):
            self.install()

    def test_tampered_archive(self):
        (self.root / 'logic.zip').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.install()
        self.assertFalse((self.root / 'fpga-flow.lock').exists())

    def test_invalid_setting(self):
        with self.assertRaisesRegex(ValueError, 'WIDTH'):
            self.install(32)
        self.assertFalse((self.root / 'fpga-flow.lock').exists())

    def test_official_pair(self):
        entries = {k: dict(spec=v, settings=ip.options(v, {})) for k, v in ip.catalog().items()}
        ip.validate_set(entries)
        monitor = next(x for x in entries.values() if x["spec"]["role"] == "pcm_monitor")
        monitor["settings"]["RATE"] = 96000
        with self.assertRaisesRegex(ValueError, 'rate mismatch'):
            ip.validate_set(entries)
