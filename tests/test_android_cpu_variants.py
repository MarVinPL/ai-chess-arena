"""The Android llama.cpp build ships one CPU library per instruction set."""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import verify_android_native as native  # noqa: E402

RECIPE = (ROOT / "remote_worker_gui/android/build_embedded_llama.sh").read_text()
BRIDGE = (ROOT / "remote_worker_gui/android/arena_llama_bridge.cpp").read_text()


def variants():
    names = re.search(r"^CPU_VARIANTS=\(([^)]*)\)$", RECIPE, re.M).group(1).split()
    return {f"ggml-cpu-{name}" for name in names}


class CpuVariantsTests(unittest.TestCase):
    def test_baseline_and_dotprod_variants_are_built(self):
        self.assertIn("ggml-cpu-android_armv8.0_1", variants())
        self.assertIn("ggml-cpu-android_armv8.2_1", variants())
        self.assertIn("-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON", RECIPE)

    def test_every_consumer_requires_the_same_variants(self):
        required = {n[3:-3] for n in native.WORKER if n.startswith("libggml-cpu")}
        self.assertEqual(required, variants())
        for path, count in ((".github/workflows/android-worker-apk.yml", 1),
                            (".github/workflows/worker-android-trusted-release.yml", 4),
                            (".github/workflows/worker-qwen4-test-apk.yml", 1),
                            ("scripts/gradle_local_verify_apk.sh", 1),
                            ("scripts/gradle_local_cold_warm.sh", 1)):
            loops = re.findall(r"for (?:name|lib) in (llama ggml .*?);", (ROOT / path).read_text())
            self.assertEqual(len(loops), count, path)
            for loop in loops:
                found = {n for n in loop.split() if n.startswith("ggml-cpu")}
                self.assertEqual(found, variants(), path)

    def test_bridge_loads_cpu_backend_before_llama_and_fails_closed(self):
        load = BRIDGE.index("if (!load_cpu_backend())")
        self.assertLess(load, BRIDGE.index("llama_backend_init();"))
        self.assertIn("return -5;", BRIDGE[load:load + 160])
        # Never the default search path (executable and current directory).
        self.assertNotIn("ggml_backend_load_all()", BRIDGE)
        self.assertNotIn("load_all_from_path(nullptr)", BRIDGE)


if __name__ == "__main__":
    unittest.main()
