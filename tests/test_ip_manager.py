import json
from pathlib import Path
import tempfile
import tomllib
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

    def test_catalog_git_and_wheel_match_reviewed_entries(self):
        root = Path(__file__).resolve().parents[1]
        config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        data = config["tool"]["setuptools"]["package-data"]["fpga_flow"]
        self.assertCountEqual([item for item in data if item.startswith("catalog/")],
                              ["catalog/" + name for name in ip.CATALOG_FILES])
        rules = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
        prefix = "/src/fpga_flow/catalog/"
        self.assertEqual([r for r in rules if r.lstrip("!").startswith(prefix)],
                         [prefix + "*", *["!" + prefix + name for name in ip.CATALOG_FILES]])

    def test_private_manifests_stay_local(self):
        current, releases = ip.catalog(), ip.releases()
        folder = self.root / "catalog"
        folder.mkdir()
        for name in ip.CATALOG_FILES:
            (folder / name).write_bytes((ip.CATALOG / name).read_bytes())
        (folder / "Example.toml").write_bytes(self.manifest.read_bytes())
        (folder / "draft.toml").write_text("invalid = [")
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        with patch.object(ip, "CATALOG", folder):
            self.install()
            ip.apply(self.root, "sync", offline=True)
            self.assertIn("Example", ip.load_lock(self.root)["packages"])
            self.assertEqual(ip.catalog(), current)
            self.assertEqual(ip.releases(), releases)
            self.assertNotIn("Example", current)
            self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)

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

    def test_receiver_is_an_independent_source(self):
        from fpga_flow import pcm_adapter
        entries = {k: dict(spec=v, settings=ip.options(v, {})) for k, v in ip.catalog().items()}
        video = entries["EmbeddedVideoIP"]
        spec = video["spec"]
        self.assertEqual(spec["version"], "2.1.0")
        self.assertEqual(set(spec["parameters"]["SUPPORTED_VICS"]), set(range(1, 512, 2)))
        video["settings"]["DIRECTION"] = 1
        entries["EmbeddedAudioIP"]["settings"]["RATE"] = 96000
        ip.validate_set(entries)
        self.assertEqual(pcm_adapter.endpoint(spec, video["settings"])["role"], "pcm_source")
        lines = []
        pcm_adapter.connect({"pcm_source": (), "pcm_monitor": ()}, lines)
        self.assertEqual(lines, [])
        for override in ({"SUPPORTED_VICS": 2}, {"SUPPORTED_VICS": 513}, {"SUPPORTED_VICS": 1},
                         {"DIRECTION": 2}, {"DVI_ONLY": 1}, {"AUDIO_SAMPLE_RATE_HZ": 32000}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                video["settings"] = ip.options(spec, dict(DIRECTION=1) | override)
                ip.validate_set(entries)

    def test_catalog_pair(self):
        entries = {k: dict(spec=v, settings=ip.options(v, {})) for k, v in ip.catalog().items()}
        ip.validate_set(entries)
        monitor = next(x for x in entries.values() if x["spec"]["role"] == "pcm_monitor")
        monitor["settings"]["RATE"] = 96000
        with self.assertRaisesRegex(ValueError, 'rate mismatch'):
            ip.validate_set(entries)
