"""Offline contract tests for the pinned Python bootstrap; no downloads."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import bootstrap_python as bootstrap


class PythonBootstrapContractTests(unittest.TestCase):
    def test_exact_profiles(self):
        expected = {
            "runtime": {"chess", "python-chess", "cryptography", "cffi", "pycparser"},
            "registry": {"pyjwt", "gunicorn", "cryptography", "cffi", "pycparser", "packaging"},
            "dev": {"chess", "python-chess", "cryptography", "cffi", "pycparser",
                    "pytest", "iniconfig", "pluggy", "pygments", "packaging", "pyjwt", "gunicorn", "pyyaml"},
        }
        for name, declaration in bootstrap.DECLARATIONS.items():
            self.assertEqual(set(bootstrap.pins(declaration)), expected[name])
        self.assertEqual(bootstrap.pins(bootstrap.BUILD), {
            "pip": "26.3.1", "setuptools": "84.2.1", "wheel": "0.48.0", "packaging": "26.4",
        })

    def test_pins_match_qualified_inputs(self):
        self.assertEqual(bootstrap.single_pin(bootstrap.BUILD, "pip"),
                         ("26.3.1", "5a08f47025d7d2502ca1434017098ba9ad26ab253cbfde8065aa4accc0d22afb"))
        self.assertEqual(bootstrap.single_pin("requirements.txt", "chess"),
                         ("1.11.2", "a8b43e5678fdb3000695bdaa573117ad683761e5ca38e591c4826eba6d25bb39"))

    def test_existing_destination_rejected_before_venv_or_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(bootstrap.venv.EnvBuilder, "create") as create:
                with self.assertRaises(FileExistsError):
                    bootstrap.bootstrap(Path(tmp), "dev")
                create.assert_not_called()

    def test_digest_mismatch_never_writes_or_executes_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with patch.object(bootstrap.urllib.request, "build_opener") as opener:
                opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"wrong"
                with self.assertRaises(ValueError):
                    bootstrap.fetch_artifact(bootstrap.PIP_URL, "pip-26.3.1-py3-none-any.whl",
                                             hashlib.sha256(b"right").hexdigest(), directory)
            self.assertEqual(list(directory.iterdir()), [])

    def test_non_pure_wheel_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            wheel = directory / "chess-1.11.2-py3-none-any.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                archive.writestr("chess/native.so", b"fixture")
            with self.assertRaises(ValueError):
                bootstrap.validate_chess_wheel(directory, "1.11.2")
