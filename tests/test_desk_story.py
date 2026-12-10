"""Tests for the counter inquiry-list story.

Covers every clause of the task narrative:

* eight approved terms with ten orders each (80 rows) on one whole list;
* verbatim re-save of an approved term keeps meaning -> orders stay 待答;
* a meaning change leaves the linked orders on the list as 待核;
* reading the whole list 40 times, at least 38 reads within 2 ms;
* the oldest waiting buyer (甲, since last year) wins the single follow-up
  over 乙 with several orders this year;
* two tellers claiming concurrently have exactly one winner; a keyed retry
  after a disconnect keeps the same buyer; reopening the store shows the
  appointment; every other pending-verification order is still present.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from domain import desk, followups, queries
from runtime import dispatch, storage
from runtime.errors import BusinessError

ROOT = Path(__file__).resolve().parents[1]


class DeskStoryCase(unittest.TestCase):
    """A fresh file-backed store in the final story state (changed term)."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="desk-story-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "desk.sqlite3"
        with storage.transaction(self.path) as conn:
            desk.seed_scenario(conn)
            # 译员把八个核准词原样重存一遍（全部只前进修订号，词义不变）。
            for ref in [spec[0] for spec in desk.TERM_SPECS]:
                row = desk.translations_module.current(conn, ref)
                desk.reaffirm_translation(
                    conn, {"ref": ref, "expected_revision": row["revision"]}, "operator")
            # 同一句译词改了词义：desk-tr-01 的十个单转为待核。
            row = desk.translations_module.current(conn, desk.STORY_TERM_REF)
            desk.translations_module.apply(conn, {
                "ref": desk.STORY_TERM_REF,
                "expected_revision": row["revision"],
                "nib_key": row["nib_key"],
                "language": row["language"],
                "term": desk.CHANGED_TERM,
                "approved": True,
                "nibs": row["nibs_ref"],
                "source": "译员更正词义",
            }, "operator")

    def read_list(self, conn=None, **body):
        conn = conn or self.conn
        body.setdefault("limit", 1000)
        return desk.list_orders(conn, body, "viewer")

    def test_eight_terms_each_carry_ten_orders(self):
        with storage.transaction(self.path, write=False) as conn:
            seed_report = desk.seed_scenario(conn)  # idempotent: no duplicates
            listing = desk.list_orders(conn, {"limit": 1000}, "viewer")
        self.assertEqual(seed_report["orders"], 80)
        self.assertEqual(seed_report["created_orders"], 0)
        self.assertEqual(len(listing["entries"]), 80)
        by_translation = {}
        for entry in listing["entries"]:
            by_translation.setdefault(entry["translations_ref"], 0)
            by_translation[entry["translations_ref"]] += 1
        self.assertEqual(len(by_translation), 8)
        self.assertEqual(set(by_translation.values()), {10})

    def test_verbatim_resave_keeps_meaning_and_orders_pending_answer(self):
        # The eight re-saves in setUp all bumped revisions to 2 with same term.
        with storage.transaction(self.path, write=False) as conn:
            for ref in [spec[0] for spec in desk.TERM_SPECS[1:]]:
                row = desk.translations_module.current(conn, ref)
                self.assertEqual(row["revision"], 2)
                self.assertEqual(desk.meaning_key(row["term"]),
                                 desk.meaning_key(desk.TERM_SPECS[int(ref[-2:]) - 1][2]))
            listing = desk.list_orders(conn, {"state": "待答", "limit": 1000}, "viewer")
        # Seven untouched-meaning terms x 10 = 70 orders stay 待答.
        self.assertEqual(listing["count"], 70)
        self.assertTrue(all(e["state"] == "pending_answer" for e in listing["entries"]))
        self.assertTrue(all(e["state_label"] == "待答" for e in listing["entries"]))
        self.assertTrue(all(e["meaning_changed"] is False for e in listing["entries"]))

    def test_changed_meaning_keeps_ten_orders_on_list_as_pending_verification(self):
        with storage.transaction(self.path, write=False) as conn:
            listing = desk.list_orders(conn, {"limit": 1000}, "viewer")
            pending = desk.fetch_worklist(conn, state="pending_verification")
        self.assertEqual(listing["pending_verification"], 10)
        self.assertEqual(listing["pending_answer"], 70)
        self.assertEqual(len(pending), 10)
        self.assertEqual({e["translations_ref"] for e in pending}, {desk.STORY_TERM_REF})
        for entry in pending:
            self.assertEqual(entry["state"], "pending_verification")
            self.assertEqual(entry["state_label"], "待核")
            self.assertTrue(entry["meaning_changed"])
            self.assertEqual(entry["pinned_term"], "fein")
            self.assertEqual(entry["current_term"], desk.CHANGED_TERM)
        refs = {entry["ref"] for entry in pending}
        self.assertEqual(refs, {f"desk-q-01-{j:02d}" for j in range(1, 11)})

    def test_bulk_verbatim_reaffirm_keeps_all_meanings(self):
        with storage.transaction(self.path) as conn:
            report = desk.reaffirm_all(conn, {}, "operator")
        self.assertEqual(report["reaffirmed"], 8)
        self.assertEqual(report["meaning_changed"], 0)
        self.assertTrue(all(item["meaning_changed"] is False for item in report["items"]))
        with storage.transaction(self.path, write=False) as conn:
            listing = desk.list_orders(conn, {"limit": 1000}, "viewer")
        # The changed term stays 待核 (its current meaning is feinspitz); the
        # bulk re-save itself introduced no further meaning change.
        self.assertEqual(listing["pending_verification"], 10)
        self.assertEqual(listing["pending_answer"], 70)

    def test_state_filter_accepts_english_and_chinese_aliases(self):
        with storage.transaction(self.path, write=False) as conn:
            for value in ("待核", "pending_verification", "needs_verification", "review"):
                rows = desk.fetch_worklist(conn, state=value)
                self.assertEqual(len(rows), 10, value)
            for value in ("待答", "pending_answer", "awaiting_answer"):
                rows = desk.fetch_worklist(conn, state=value)
                self.assertEqual(len(rows), 70, value)
        with self.assertRaises(BusinessError) as failure:
            desk.normalize_state("nonsense")
        self.assertEqual(failure.exception.code, "invalid_state")

    def test_legacy_query_list_shows_classified_orders_and_keeps_withdrawn_hidden(self):
        with storage.transaction(self.path, write=False) as conn:
            result = queries.available(conn, {"limit": 100}, "viewer")
        # limit max is 100 and the story has exactly 80 query orders.
        self.assertEqual(len(result["entries"]), 80)
        self.assertIn("state", result["entries"][0])
        changed = [e for e in result["entries"] if e["state"] == "pending_verification"]
        self.assertEqual(len(changed), 10)

    def test_priority_picks_jia_waiting_since_last_year(self):
        with storage.transaction(self.path, write=False) as conn:
            candidate = desk.select_candidate(conn, {"scope": "当班"}, "operator")
            read = desk.next_followup(conn, {"scope": "当班"}, "operator")
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate["buyer"], "甲")
        self.assertEqual(candidate["query_ref"], desk.JIA_QUERY)
        self.assertEqual(candidate["year"], 2025)
        self.assertEqual(candidate["reason"], "oldest_waiting")
        self.assertEqual(read["buyer"], "甲")
        # 乙 has three affected orders this year but is newer.
        with storage.transaction(self.path, write=False) as conn:
            yi_orders = [e for e in desk.fetch_worklist(conn, state="pending_verification")
                         if e["buyer"] == "乙"]
        self.assertEqual({e["ref"] for e in yi_orders}, set(desk.YI_QUERIES))
        self.assertEqual(candidate["affected_order_count"], 1)

    def test_whole_list_read_40_times_at_least_38_under_2ms(self):
        conn = storage.connect(self.path)
        try:
            desk.list_orders(conn, {"limit": 1000}, "viewer")  # warm caches
            elapsed = []
            for _ in range(40):
                started = time.perf_counter()
                desk.list_orders(conn, {"limit": 1000}, "viewer")
                elapsed.append((time.perf_counter() - started) * 1000.0)
            fast = sum(duration <= 2.0 for duration in elapsed)
            self.assertGreaterEqual(fast, 38, f"durations ms: {sorted(elapsed)!r}")
            self.assertLessEqual(sorted(elapsed)[37], 2.0)
        finally:
            conn.close()

    def test_concurrent_claims_one_winner_keyed_retry_stable_and_reopen_persists(self):
        scope = "当班回访"
        outcomes = []
        barrier = threading.Barrier(2)

        def teller(name, key):
            def run():
                barrier.wait()
                try:
                    result = dispatch.invoke(
                        "claim-followup",
                        {"scope": scope, "teller": name, "request_key": key},
                        "operator", self.path, request_key=key,
                    )
                    outcomes.append((name, "ok", result))
                except BusinessError as error:
                    outcomes.append((name, "error", error.code))
            return run

        threads = [
            threading.Thread(target=teller("柜员甲", "race-key-jia")),
            threading.Thread(target=teller("柜员乙", "race-key-yi")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())

        successes = [item for item in outcomes if item[1] == "ok"]
        conflicts = [item for item in outcomes if item[1] == "error"]
        self.assertEqual(len(successes), 1, outcomes)
        self.assertEqual(len(conflicts), 1, outcomes)
        self.assertEqual(conflicts[0][2], "followup_already_claimed")

        winner_name, _, winner = successes[0]
        self.assertEqual(winner["buyer"], "甲")
        self.assertEqual(winner["query_ref"], desk.JIA_QUERY)
        self.assertEqual(winner["claimed_by"], winner_name)

        # 断线重试：获胜柜员用同一个幂等键重放，买家绝不改换。
        retry = dispatch.invoke(
            "claim-followup",
            {"scope": scope, "teller": winner_name, "request_key": winner["claim_token"]},
            "operator", self.path, request_key=winner["claim_token"],
        )
        self.assertEqual(retry["buyer"], "甲")
        self.assertEqual(retry["claim_token"], winner["claim_token"])

        # 领域层带键重试同样返回同一约定。
        with storage.transaction(self.path) as conn:
            replayed = followups.claim(conn, {
                "scope": scope, "teller": winner_name,
                "request_key": winner["claim_token"],
            }, "operator")
            claim_rows = conn.execute("SELECT COUNT(*) AS n FROM desk_followups").fetchone()["n"]
        self.assertTrue(replayed["replayed"])
        self.assertEqual(replayed["buyer"], "甲")
        self.assertEqual(claim_rows, 1)

        # 重开清单（全新连接）能查到约了谁，且其余待核单一笔不少。
        with storage.transaction(self.path, write=False) as conn:
            listing = desk.list_orders(conn, {"limit": 1000, "scope": scope}, "viewer")
            inspection = followups.inspect_claim(conn, {"scope": scope}, "viewer")
            verification = desk.fetch_worklist(conn, state="pending_verification")
            total_queries = conn.execute(
                "SELECT COUNT(*) AS n FROM queries_current WHERE withdrawn=0"
            ).fetchone()["n"]
        self.assertEqual(listing["claim"]["buyer"], "甲")
        self.assertEqual(listing["claim"]["teller"], winner_name)
        self.assertEqual(inspection["claim"]["buyer"], "甲")
        self.assertEqual(inspection["claimed_by"], winner_name)
        self.assertEqual(len(verification), 10)
        self.assertEqual(listing["pending_verification"], 10)
        self.assertEqual(listing["pending_answer"], 70)
        self.assertEqual(len(listing["entries"]), 80)
        self.assertEqual(total_queries, 80)
        appointed = [e for e in listing["entries"] if e.get("followup_claimed")]
        self.assertEqual([(e["ref"], e["buyer"], e["claimed_by"]) for e in appointed],
                         [(desk.JIA_QUERY, "甲", winner_name)])

    def test_complete_and_release_free_the_shift_slot(self):
        with storage.transaction(self.path) as conn:
            claimed = followups.claim(conn, {"scope": "lifecycle", "teller": "T1"}, "operator")
            self.assertEqual(claimed["status"], "claimed")
            done = followups.complete(conn, {"scope": "lifecycle", "note": "已回访"}, "operator")
            self.assertEqual(done["status"], "completed")
        with storage.transaction(self.path) as conn:
            reclaimed = followups.claim(conn, {"scope": "lifecycle", "teller": "T2"}, "operator")
            self.assertEqual(reclaimed["buyer"], "甲")
            released = followups.release(conn, {"scope": "lifecycle"}, "operator")
            self.assertEqual(released["status"], "released")
        with storage.transaction(self.path) as conn:
            third = followups.claim(conn, {"scope": "lifecycle", "teller": "T3"}, "operator")
            self.assertEqual(third["status"], "claimed")
            self.assertEqual(third["claimed_by"], "T3")

    def test_two_direct_connections_race_under_unique_index(self):
        # Separate connections + threads without dispatch idempotency keys:
        # the partial unique index / IMMEDIATE transaction yields one winner.
        scope = "direct-race"
        results = []
        barrier = threading.Barrier(2)

        def claim(name):
            barrier.wait()
            try:
                with storage.transaction(self.path) as conn:
                    result = followups.claim(conn, {"scope": scope, "teller": name}, "operator")
                results.append((name, "ok", result["buyer"]))
            except BusinessError as error:
                results.append((name, "error", error.code))

        threads = [threading.Thread(target=claim, args=(f"柜员{n}",)) for n in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sum(1 for r in results if r[1] == "ok"), 1, results)
        self.assertTrue(any(r[1] == "error" for r in results), results)
        with storage.transaction(self.path, write=False) as conn:
            rows = conn.execute(
                "SELECT COUNT(*) AS n FROM desk_followups WHERE scope=? AND status='claimed'",
                (scope,),
            ).fetchone()["n"]
        self.assertEqual(rows, 1)

    def test_cli_exposes_desk_commands_and_lists_the_story(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        commands = subprocess.run(
            [sys.executable, "-m", "app", "commands", "--role", "operator"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(commands.returncode, 0, commands.stderr)
        for name in ("list-desk", "claim-followup", "next-followup",
                     "reaffirm-translation", "inspect-followup"):
            self.assertIn(name, commands.stdout, name)

        call = subprocess.run(
            [sys.executable, "-m", "app", "--database", str(self.path),
             "call", "list-desk", "--body", json.dumps({"limit": 1000}),
             "--role", "viewer"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(call.returncode, 0, call.stderr)
        payload = json.loads(call.stdout)
        self.assertEqual(len(payload["entries"]), 80)
        self.assertEqual(payload["pending_verification"], 10)


class DeskDemoReplayTests(unittest.TestCase):
    def test_desk_demo_cli_replays_full_story(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        run = subprocess.run(
            [sys.executable, "-m", "app", "desk-demo"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["counts"]["pending_verification"], 10)
        self.assertEqual(report["counts"]["pending_answer"], 70)
        self.assertEqual(report["candidate"]["buyer"], "甲")
        self.assertEqual(report["claim"]["buyer"], "甲")


if __name__ == "__main__":
    unittest.main()
