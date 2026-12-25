"""Exercise the real chunk assembly without requests, a GUI or network I/O."""
import sys
import tempfile
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import MagicMock, patch


class RangeTests(unittest.TestCase):
    def run_case(self, header, payload):
        spec = spec_from_file_location('isolated_downloader', Path(__file__).with_name('downloader.py'))
        module = module_from_spec(spec)
        with patch.dict(sys.modules, requests=MagicMock()):
            spec.loader.exec_module(module)
        obj = module.Downloader.__new__(module.Downloader)
        obj._session = MagicMock()
        response = obj._session.get.return_value.__enter__.return_value
        response.status_code = 206
        response.headers = {'Content-Range': header}
        response.iter_content.return_value = [payload]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'sample')
            ok, _ = obj._download_multi_threaded('https://example.invalid/file', str(path), {}, 4, 1, lambda _: None)
            return ok, path.read_bytes() if path.exists() else None

    def test_correct(self):
        self.assertEqual(self.run_case('bytes 0-3/4', b'abcd'), (True, b'abcd'))

    def test_wrong_position_or_total(self):
        for header in ('bytes 1-4/5', 'bytes 0-3/8', ''):
            self.assertEqual(self.run_case(header, b'abcd'), (False, None))

    def test_wrong_length(self):
        for payload in (b'abc', b'abcde'):
            self.assertEqual(self.run_case('bytes 0-3/4', payload), (False, None))
