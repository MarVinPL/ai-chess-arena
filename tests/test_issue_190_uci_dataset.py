import hashlib
import json
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

import chess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import build_uci_format_dataset as generator
from elimination_chess import EliminationBoard, board_for_variant

DATA = ROOT / "datasets/uci_format_only"
EXPECTED_SPLITS = {"train": 500, "validation": 50, "test": 50}


class UciDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (DATA / "dataset.jsonl").read_bytes()
        cls.rows = [json.loads(line) for line in cls.raw.splitlines()]
        cls.manifest = json.loads((DATA / "manifest.json").read_text())

    def test_issue_190_dataset_is_600_legal_deduplicated_rows(self):
        self.assertEqual(len(self.rows), 600)
        self.assertEqual(Counter(r["split"] for r in self.rows), EXPECTED_SPLITS)
        self.assertEqual(len({r["id"] for r in self.rows}), 600)
        self.assertEqual(len({r["fen"] for r in self.rows}), 600)
        self.assertEqual(len({generator.position_key(r["fen"]) for r in self.rows}), 600)
        groups = defaultdict(set)
        for row in self.rows:
            groups[row["source_group"]].add(row["split"])
            with self.subTest(id=row["id"]):
                self.assertEqual(row["variant"], "elimination")
                self.assertEqual(row["license"], "CC0-1.0")
                self.assertEqual(row["task_type"], "uci_format_only")
                self.assertRegex(row["best_move"], r"^[a-h][1-8][a-h][1-8][qrbn]?$")
                board = board_for_variant(row["fen"], "elimination")
                self.assertFalse(board.is_game_over())
                self.assertEqual(row["legal_moves"], sorted(m.uci() for m in board.legal_moves))
                self.assertIn(row["best_move"], row["legal_moves"])
        self.assertTrue(all(len(splits) == 1 for splits in groups.values()))

    def test_each_split_has_variant_specific_positions(self):
        coverage = defaultdict(Counter)
        for row in self.rows:
            b = board_for_variant(row["fen"], "elimination")
            s = coverage[row["split"]]
            s["king_capture"] += bool(b.winning_king_capture_moves())
            s["check_with_nonstandard_move"] += bool(
                b.is_check() and set(row["legal_moves"]) -
                {m.uci() for m in chess.Board(row["fen"]).legal_moves})
        for split in EXPECTED_SPLITS:
            self.assertGreater(coverage[split]["king_capture"], 0)
            self.assertGreater(coverage[split]["check_with_nonstandard_move"], 0)

    def test_persisted_bytes_and_manifest_reproduce(self):
        with tempfile.TemporaryDirectory() as d:
            output, manifest = Path(d) / "dataset.jsonl", Path(d) / "manifest.json"
            report = generator.write_dataset(output, manifest)
            self.assertEqual(output.read_bytes(), self.raw)
            self.assertEqual(manifest.read_bytes(), (DATA / "manifest.json").read_bytes())
        self.assertEqual(report, self.manifest)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["dataset_id"], "uci-format-only-v2")
        self.assertEqual(report["variant"], "elimination")
        self.assertEqual(report["sha256"], hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(report["bytes"], len(self.raw))
        self.assertEqual(report["split_counts"], EXPECTED_SPLITS)
        self.assertEqual(report["supersedes"]["sha256"],
                         "34f5ca0eccacd8fb7c137605e2171ce225c14248772ce05c8ba5c3e73150c621")
        self.assertEqual(report["generator_sha256"], hashlib.sha256(
            (ROOT / report["generator"]).read_bytes()).hexdigest())
        self.assertEqual(report["rules_sha256"], hashlib.sha256(
            (ROOT / report["rules"]).read_bytes()).hexdigest())

    def test_three_configs_bind_exact_dataset_and_fail_closed(self):
        configs = [json.loads(p.read_text()) for p in (ROOT / "configs/issue-190").glob("*.json")]
        self.assertEqual(len(configs), 3)
        self.assertEqual({c["model_id"] for c in configs}, {
            "HuggingFaceTB/SmolLM2-360M-Instruct", "Qwen/Qwen2-0.5B-Instruct",
            "Qwen/Qwen2.5-0.5B-Instruct"})
        self.assertEqual(len({c["adapter_name"] for c in configs}), 3)
        for c in configs:
            self.assertEqual(c["schema_version"], 2)
            self.assertEqual(c["dataset_id"], self.manifest["dataset_id"])
            self.assertEqual(c["dataset_sha256"], self.manifest["sha256"])
            self.assertEqual(c["dataset_variant"], self.manifest["variant"])
            self.assertEqual(c["prompt_schema"], self.manifest["prompt_schema"])
            self.assertEqual(c["expected_license"], "Apache-2.0")
            self.assertIsNone(c["model_revision"])
            self.assertIsNone(c["tokenizer_revision"])
            self.assertIs(c["training_enabled"], False)
            self.assertIs(c["backend_preflight_required"], True)
            self.assertEqual(c["truncation_policy"], "reject")
            self.assertEqual([c[k] for k in ("lora_r", "lora_alpha", "lora_dropout",
                "epochs", "learning_rate", "max_seq_length", "load_in_4bit")],
                [16, 32, 0.05, 3, 0.0002, 512, True])

    def test_prompt_contract_exact_one_uci_target(self):
        for row in self.rows:
            messages = generator.prompt_messages(row)
            self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant"])
            self.assertEqual(messages[0]["content"], generator.SYSTEM)
            self.assertEqual(json.loads(messages[1]["content"]),
                {k: row[k] for k in ("variant", "fen", "legal_moves")})
            self.assertEqual(messages[2]["content"], row["best_move"])

    def test_en_passant_fen_preserves_variant_legal_move(self):
        rows = [r for r in self.rows if r["fen"] ==
                "rnbqk1nr/p5p1/2p2p1p/1p1pP3/3Q4/P6N/1PP1PbPP/RNB1KBR1 w Qkq d6 0 9"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        board = board_for_variant(row["fen"], "elimination")
        self.assertIn("e5d6", row["legal_moves"])
        self.assertNotIn("e5d6", {m.uci() for m in chess.Board(row["fen"]).legal_moves})
        self.assertEqual(board.fen(en_passant="fen"), row["fen"])
        # Since #690 the default FEN also keeps a variant-legal ep square.
        self.assertEqual(board.fen(), row["fen"])

    def test_king_capture_promotion_and_terminal_state(self):
        b = EliminationBoard("4k3/3P4/8/8/8/8/8/4K3 w - - 0 1")
        self.assertEqual({m.uci() for m in b.winning_king_capture_moves()},
                         {"d7e8q", "d7e8r", "d7e8b", "d7e8n"})
        b.push_uci("d7e8q")
        self.assertTrue(b.is_game_over())
        self.assertEqual(list(b.legal_moves), [])
        with self.assertRaises(ValueError):
            board_for_variant(b.fen(en_passant="fen"), "elimination")

    def test_generator_exhaustion_fails_closed(self):
        with patch.object(generator, "MAX_GAMES_PER_SPLIT", 0):
            with self.assertRaisesRegex(ValueError, "Unable to generate"):
                generator.make_rows()


if __name__ == "__main__":
    unittest.main()
