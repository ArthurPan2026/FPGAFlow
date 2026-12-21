import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fpga_flow import bundle, checkpoints, iteration, task_journal


class AtomicRecords(unittest.TestCase):
    def test_all_writers_keep_previous_record_on_failure(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            for owner in (iteration, checkpoints, bundle, task_journal):
                with self.subTest(owner=owner.__name__):
                    owner._atomic_json(path, {"b":2,"a":"验证"})
                    original = path.read_bytes()
                    self.assertEqual(original, (json.dumps({"a":"验证","b":2}, ensure_ascii=False,
                                                         indent=2)+"\n").encode())
                    with patch("fpga_flow.atomic.os.replace",side_effect=OSError("interrupted")):
                        with self.assertRaises(OSError):
                            owner._atomic_json(path,{"b":3})
                    self.assertEqual(path.read_bytes(),original)
                    self.assertEqual(list(path.parent.iterdir()),[path])

    def test_serialization_policy(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            for owner in (bundle,task_journal):
                with self.assertRaises(ValueError):
                    owner._atomic_json(path,{"value":float("nan")})
            self.assertFalse(path.exists())
            for owner in (iteration,checkpoints):
                owner._atomic_json(path,{"value":float("nan")})
                self.assertIn("NaN",path.read_text())
