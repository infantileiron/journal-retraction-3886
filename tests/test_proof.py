import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

from app.access import Actor, ROLE_PERMISSIONS
from app.domain import proof
from app.errors import BusinessError, Conflict, Forbidden, Missing
from app.service import CatalogService
from tests.support import CatalogCase, EDITOR, PUBLISHER, VIEWER

DUTY = Actor("duty-proofreader", "publisher")


def sample_slips(verified=7, pending=9):
    """前 verified 个未登记（可证实留白），后 pending 个有登记但缺卷（待查）。"""
    slips = []
    for index in range(verified):
        slips.append({"doi": f"10.8811/blank.{index}", "registered": False})
    for index in range(pending):
        slips.append({"doi": f"10.8811/missing.{index}", "registered": True,
                      "volume_arrived": False})
    return slips


class SlipRuleTests(unittest.TestCase):
    def test_unregistered_doi_is_verifiable_blank(self):
        self.assertEqual(proof.verify_slip(False, False), proof.VERIFIED)

    def test_registered_missing_volume_is_undecidable(self):
        self.assertEqual(proof.verify_slip(True, False), proof.PENDING)

    def test_arrived_volume_returns_slip_for_correction(self):
        self.assertEqual(proof.verify_slip(True, True), proof.RETURNED)

    def test_summaries_keep_returned_out_of_both_counts(self):
        slips = proof.build_batch([
            {"doi": "10.1000/a", "registered": False},
            {"doi": "10.1000/b", "registered": True, "volume_arrived": False},
            {"doi": "10.1000/c", "registered": True, "volume_arrived": True},
        ])
        summary = proof.summarize(slips)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["verified_count"], 1)
        self.assertEqual(summary["pending_dois"], ["10.1000/b"])
        self.assertEqual(summary["returned_dois"], ["10.1000/c"])

    def test_invalid_and_duplicate_doi_rejected(self):
        with self.assertRaises(ValueError):
            proof.build_batch([{"doi": "not-a-doi", "registered": False}])
        with self.assertRaises(ValueError):
            proof.build_batch([
                {"doi": "10.1000/a", "registered": False},
                {"doi": "10.1000/a", "registered": True},
            ])

    def test_arrived_volume_on_unregistered_slip_rejected(self):
        with self.assertRaises(ValueError):
            proof.build_batch([{"doi": "10.1000/a", "registered": False,
                                "volume_arrived": True}])

    def test_print_opinion_must_be_one_of_two_wordings(self):
        self.assertEqual(proof.opinion_text("本期付印"), "本期付印")
        self.assertEqual(proof.opinion_text("等卷合印"), "等卷合印")
        with self.assertRaises(ValueError):
            proof.opinion_text("随便印")


class ProofSheetTests(CatalogCase):
    def open_batch(self, *args, **kwargs):
        return self.catalog.proof_batch(PUBLISHER, {
            "batch_id": "issue-17", "slips": sample_slips(*args, **kwargs)})

    def test_sixteen_slip_sheet_counts_seven_and_lists_nine_pending(self):
        batch = self.open_batch()
        self.assertEqual(batch["total"], 16)
        self.assertEqual(batch["verified_count"], 7)
        self.assertEqual(len(batch["pending_dois"]), 9)
        self.assertEqual(batch["returned_dois"], [])
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "issue-17", "print_opinion": "本期付印"})
        # 换版预演不能给待查签打勾：已核只算能证实留白的 7 张。
        self.assertEqual(sheet["verified_count"], 7)
        self.assertEqual(len(sheet["pending_dois"]), 9)
        self.assertEqual(sheet["total"], 16)
        self.assertFalse(sheet["stale"])
        self.assertEqual(sheet["print_opinion"], "本期付印")

    def test_other_papers_missing_volumes_do_not_block_verified_slips(self):
        batch = self.open_batch()
        # 未登记签的结论不依赖任何公报卷册。
        self.assertEqual(
            [slip["status"] for slip in batch["slips"] if not slip["registered"]],
            [proof.VERIFIED] * 7)

    def test_volume_arrival_moves_one_pending_to_returned_and_raises_version(self):
        self.open_batch()
        arrived = "10.8811/missing.3"
        updated = self.catalog.proof_arrive(PUBLISHER, "issue-17", arrived)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["verified_count"], 7)
        self.assertEqual(len(updated["pending_dois"]), 8)
        self.assertEqual(updated["returned_dois"], [arrived])
        self.assertNotIn(arrived, updated["pending_dois"])

    def test_double_arrival_and_unknown_doi_are_rejected(self):
        self.open_batch()
        self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.8811/missing.0")
        with self.assertRaises(Conflict):
            self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.8811/missing.0")
        with self.assertRaises(Missing):
            self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.9999/absent.9")
        with self.assertRaises(BusinessError):
            self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.8811/blank.0")

    def test_sheet_is_immutable_snapshot_of_its_proof_version(self):
        self.open_batch()
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "issue-17", "print_opinion": "本期付印"})
        self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.8811/missing.0")
        # 旧单上的数字与 DOI 仍停留在出单那一版。
        old = self.catalog.proof_sheet_view(PUBLISHER, sheet["sheet_id"])
        self.assertEqual(old["verified_count"], 7)
        self.assertEqual(len(old["pending_dois"]), 9)
        self.assertEqual(old["returned_dois"], [])
        self.assertTrue(old["stale"])

    def test_stale_sheet_submit_reports_expired_seal_and_adds_no_print_run(self):
        self.open_batch()
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "issue-17", "print_opinion": "本期付印"})
        self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.8811/missing.0")
        with self.assertRaisesRegex(Conflict, "签章过期"):
            self.catalog.proof_print(DUTY, sheet["sheet_id"], "run-key-1")
        self.assertEqual(self.catalog.proof_runs(PUBLISHER, "issue-17")["print_runs"], [])
        # 旧版单据保留，仍可读取。
        self.assertTrue(self.catalog.proof_sheet_view(PUBLISHER, sheet["sheet_id"])["stale"])

    def test_successful_submit_creates_one_run_and_replay_does_not_add_another(self):
        self.open_batch()
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "issue-17", "print_opinion": "本期付印"})
        first = self.catalog.proof_print(DUTY, sheet["sheet_id"], "daily-key")
        self.assertEqual(first["run_no"], 1)
        self.assertFalse(first["replayed"])
        replay = self.catalog.proof_print(DUTY, sheet["sheet_id"], "daily-key")
        self.assertEqual(replay["run_no"], 1)
        self.assertTrue(replay["replayed"])
        runs = self.catalog.proof_runs(PUBLISHER, "issue-17")["print_runs"]
        self.assertEqual(len(runs), 1)

    def test_replay_key_cannot_be_reused_for_another_sheet(self):
        self.open_batch()
        first = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "issue-17", "print_opinion": "本期付印"})
        self.catalog.proof_print(DUTY, first["sheet_id"], "shared")
        self.catalog.proof_arrive(PUBLISHER, "issue-17", "10.8811/missing.0")
        second = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "issue-17", "print_opinion": "等卷合印"})
        with self.assertRaises(Conflict):
            self.catalog.proof_print(DUTY, second["sheet_id"], "shared")
        # 失败的重试没有新增印次。
        self.assertEqual(len(self.catalog.proof_runs(PUBLISHER, "issue-17")["print_runs"]), 1)

    def test_editor_can_issue_sheet_but_cannot_send_to_print(self):
        self.open_batch()
        sheet = self.catalog.proof_sheet(EDITOR, {
            "batch_id": "issue-17", "print_opinion": "本期付印"})
        with self.assertRaises(Forbidden):
            self.catalog.proof_print(EDITOR, sheet["sheet_id"], "key")
        with self.assertRaises(Forbidden):
            self.catalog.proof_batch(VIEWER, {"batch_id": "x", "slips": sample_slips(1, 1)})

    def test_invalid_opinion_rejected(self):
        self.open_batch()
        with self.assertRaises(BusinessError):
            self.catalog.proof_sheet(PUBLISHER,
                                     {"batch_id": "issue-17", "print_opinion": "下周再说"})

    def test_full_batch_thirty_two_each_then_one_arrival(self):
        slips = [{"doi": f"10.8811/b.{i}", "registered": False} for i in range(32)]
        slips += [{"doi": f"10.8811/m.{i}", "registered": True} for i in range(32)]
        batch = self.catalog.proof_batch(PUBLISHER, {"batch_id": "full", "slips": slips})
        self.assertEqual(batch["total"], 64)
        self.assertEqual(batch["verified_count"], 32)
        self.assertEqual(len(batch["pending_dois"]), 32)
        updated = self.catalog.proof_arrive(PUBLISHER, "full", "10.8811/m.0")
        self.assertEqual(updated["verified_count"], 32)
        self.assertEqual(len(updated["pending_dois"]), 31)
        self.assertEqual(updated["returned_dois"], ["10.8811/m.0"])
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "full", "print_opinion": "等卷合印"})
        self.assertEqual(sheet["verified_count"], 32)
        self.assertEqual(len(sheet["pending_dois"]), 31)
        self.assertEqual(len(sheet["returned_dois"]), 1)


class ProofPerformanceTests(CatalogCase):
    def test_forty_concurrent_verifications_38th_under_100ms(self):
        slips = [{"doi": f"10.8811/b.{i}", "registered": False} for i in range(32)]
        slips += [{"doi": f"10.8811/m.{i}", "registered": True} for i in range(32)]
        seats, rounds = 4, 10
        gate = Barrier(seats)

        def verify(_):
            gate.wait(timeout=5)
            start = time.perf_counter()
            normalized = proof.build_batch(slips)
            summary = proof.summarize(normalized)
            elapsed = (time.perf_counter() - start) * 1000.0
            return elapsed, summary

        with ThreadPoolExecutor(max_workers=seats) as pool:
            outcomes = list(pool.map(verify, range(seats * rounds)))
        durations = sorted(elapsed for elapsed, _ in outcomes)
        # 40 次按耗时从短到长，第 38 次（索引 37）不超过 100 毫秒。
        self.assertLessEqual(durations[37], 100.0)
        for _, summary in outcomes:
            self.assertEqual(summary["verified_count"], 32)
            self.assertEqual(len(summary["pending_dois"]), 32)

    def test_concurrent_print_submits_with_same_key_share_one_run(self):
        slips = sample_slips(2, 2)
        self.catalog.proof_batch(PUBLISHER, {"batch_id": "race", "slips": slips})
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "race", "print_opinion": "本期付印"})
        gate = Barrier(2)

        def submit(_):
            gate.wait(timeout=5)
            return self.catalog.proof_print(DUTY, sheet["sheet_id"], "shared-run-key")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (1, 2)))
        # 同账号同键并发：共享一个印次，重试不新增印次。
        self.assertEqual({result["run_no"] for result in results}, {1})
        self.assertEqual(sum(1 for result in results if result["replayed"]), 1)
        runs = self.catalog.proof_runs(PUBLISHER, "race")["print_runs"]
        self.assertEqual(len(runs), 1)

    def test_stale_sheet_under_concurrent_arrival_blocks_without_new_run(self):
        slips = sample_slips(2, 2)
        self.catalog.proof_batch(PUBLISHER, {"batch_id": "race2", "slips": slips})
        sheet = self.catalog.proof_sheet(PUBLISHER, {
            "batch_id": "race2", "print_opinion": "本期付印"})
        # 清样在交印前变化：旧单交印必报签章过期，且不留印次。
        self.catalog.proof_arrive(PUBLISHER, "race2", "10.8811/missing.0")
        gate = Barrier(2)

        def submit(_):
            gate.wait(timeout=5)
            try:
                self.catalog.proof_print(DUTY, sheet["sheet_id"], f"stale-{_}")
                return "ok"
            except Conflict:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (1, 2)))
        self.assertEqual(results, ["conflict", "conflict"])
        self.assertEqual(self.catalog.proof_runs(PUBLISHER, "race2")["print_runs"], [])


class SchemaMigrationTests(unittest.TestCase):
    def test_version_one_database_gains_proof_tables_on_open(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "legacy.sqlite3"
        # 手工建一个 VERSION=1 的旧库（只有既有表）。
        legacy = sqlite3.connect(path)
        legacy.execute("CREATE TABLE documents(id TEXT PRIMARY KEY, sequence INTEGER, body TEXT, withdrawn INTEGER)")
        legacy.execute("CREATE TABLE changes(change_no INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT, sequence INTEGER, body TEXT, withdrawn INTEGER)")
        legacy.execute("PRAGMA user_version=1")
        legacy.commit()
        legacy.close()
        CatalogService(path)  # 触发迁移
        upgraded = sqlite3.connect(path)
        tables = {row[0] for row in upgraded.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        upgraded.close()
        for table in ("proof_batches", "proof_slips", "proof_sheets",
                      "print_runs", "print_requests"):
            self.assertIn(table, tables)


class PermissionMapTests(unittest.TestCase):
    def test_print_permission_only_for_publisher(self):
        self.assertIn("print", ROLE_PERMISSIONS["publisher"])
        self.assertNotIn("print", ROLE_PERMISSIONS["editor"])
        self.assertIn("proof", ROLE_PERMISSIONS["editor"])
        self.assertNotIn("proof", ROLE_PERMISSIONS["viewer"])
