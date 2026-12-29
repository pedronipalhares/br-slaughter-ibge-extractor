"""Offline checks. No credentials or outbound connections required."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import run
from extractors.utils import save_dataset


class ExtractorTests(unittest.TestCase):
    def test_usgs_pages_and_units(self):
        import sys
        from unittest.mock import MagicMock
        with patch.object(sys, "path", [str(run.ROOT / "extractors"), *sys.path]):
            from us_mississippi_river_levels import fetch_usgs_iv, parse_iv_series, USGS_IV_URL
        def page(code, value, unit, links):
            item = {"monitoring_location_id": "USGS-07022000", "parameter_code": code,
                    "time": "2026-06-01T00:00:00Z", "value": value, "unit_of_measure": unit}
            response = MagicMock()
            response.json.return_value = {"features": [{"properties": item}], "links": links}
            return response
        with patch("requests.Session") as session:
            get = session.return_value.__enter__.return_value.get
            get.side_effect = [page("00065", "7.5", "ft", [{"rel": "next", "href": USGS_IV_URL + "?offset=1"}]),
                               page("00060", "500", "ft^3/s", [])]
            data = parse_iv_series(fetch_usgs_iv(["07022000"], ["00060", "00065"], "P7D"))
            self.assertEqual(data.site_id.tolist(), ["07022000"])
            self.assertEqual(data.gage_height_ft.tolist(), [7.5])
            self.assertEqual(data.discharge_cfs.tolist(), [500.0])
            get.side_effect = [page("00065", "7.5", "m", [])]
            with self.assertRaises(ValueError):
                fetch_usgs_iv(["07022000"], ["00065"])

    def test_entrypoints(self):
        for step in run.PLAN["steps"]:
            path = run.ROOT / "extractors" / (step["name"] + ".py")
            compile(path.read_bytes(), str(path), "exec")
            self.assertTrue(any(step["outputs"].values()))

    def test_write_and_validate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"DATASETS_DIR": tmp}):
            path = save_dataset(pd.DataFrame({"value": [3.5]}), "test.csv")
            self.assertTrue(run.has_data(path))
            self.assertEqual(pd.read_csv(path).value.tolist(), [3.5])
            path.write_text("value\n")
            self.assertFalse(run.has_data(path))
            with self.assertRaises(ValueError):
                save_dataset(pd.DataFrame(), "../escape.csv")

    def test_redaction(self):
        self.assertEqual(run.redact("secret=x+y url?key=example", ["x y"]),
                         "secret=[redacted] url?key=[redacted]")

    def test_load_source_modules_offline(self):
        """Import the actual pipeline with temporary outputs and networking disabled."""
        import os
        import subprocess
        import sys
        bootstrap = """
import json, os, runpy, socket, sys
from pathlib import Path
def forbid_network(*args, **kwargs):
    raise AssertionError('Network access at import time')
socket.socket.connect = forbid_network
socket.getaddrinfo = forbid_network
root = Path.cwd()
sys.path.insert(1, str(root / 'extractors'))
config = json.loads((root / 'source.json').read_text())
for step in config['steps']:
    for key in step['credentials']:
        os.environ[key] = 'offline-placeholder'
    runpy.run_path(str(root / 'extractors' / (step['name'] + '.py')), run_name='offline_check')
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.environ["PATH"], "HOME": tmp, "DATASETS_DIR": tmp,
                   "ASSETS_DIR": tmp, "PYTHONDONTWRITEBYTECODE": "1"}
            result = subprocess.run([sys.executable, "-c", bootstrap], cwd=run.ROOT,
                                    env=env, capture_output=True, text=True, timeout=40)
            self.assertEqual(result.returncode, 0, result.stderr[-1200:])


if __name__ == "__main__":
    unittest.main()
