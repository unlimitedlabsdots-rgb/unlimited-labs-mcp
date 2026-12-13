import multiprocessing
import os
import tempfile
import unittest

from receiver import PersistentReceiver, ReceiverError


def apply_in_child(db_path, resource_id, key, payload, fence, queue):
    try:
        receipt = PersistentReceiver(db_path).apply(resource_id, key, payload, fence)
        queue.put(("ok", receipt))
    except Exception as exc:
        queue.put(("error", type(exc).__name__))


class ReceiverScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "receiver.sqlite")
        self.receiver = PersistentReceiver(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_scope_replay_returns_same_receipt(self):
        a = self.receiver.apply("account-A", "order-1", {"amount": 10}, 1)
        b = self.receiver.apply("account-A", "order-1", {"amount": 10}, 1)
        self.assertEqual(a, b)
        self.assertEqual(self.receiver.effect_count(), 1)

    def test_same_key_different_resources_are_isolated(self):
        a = self.receiver.apply("account-A", "order-1", {"amount": 10}, 7)
        b = self.receiver.apply("account-B", "order-1", {"amount": 10}, 1)
        self.assertNotEqual(a, b)
        self.assertEqual(self.receiver.effect_count(), 2)

    def test_same_scope_key_different_payload_rejected(self):
        self.receiver.apply("account-A", "order-1", {"amount": 10}, 1)
        with self.assertRaises(ReceiverError):
            self.receiver.apply("account-A", "order-1", {"amount": 11}, 1)
        self.assertEqual(self.receiver.effect_count(), 1)

    def test_non_finite_json_rejected(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ReceiverError):
                self.receiver.apply("account-A", "bad-json", {"value": value}, 1)
        self.assertEqual(self.receiver.effect_count(), 0)

    def test_bool_fence_rejected(self):
        with self.assertRaises(ReceiverError):
            self.receiver.apply("account-A", "bool-fence", {"ok": True}, True)

    def test_spawn_same_scope_is_single_effect(self):
        ctx = multiprocessing.get_context("spawn")
        queue = ctx.Queue()
        args = (self.db, "account-A", "concurrent-order", {"amount": 4}, 2, queue)
        processes = [ctx.Process(target=apply_in_child, args=args) for _ in range(2)]
        for p in processes:
            p.start()
        for p in processes:
            p.join(15)
            self.assertEqual(p.exitcode, 0)
        results = [queue.get(timeout=3) for _ in processes]
        self.assertEqual([x[0] for x in results], ["ok", "ok"])
        self.assertEqual(results[0][1], results[1][1])
        self.assertEqual(self.receiver.effect_count(), 1)

    def test_spawn_same_key_different_resources_creates_two_effects(self):
        ctx = multiprocessing.get_context("spawn")
        queue = ctx.Queue()
        jobs = [
            (self.db, "account-A", "same-key", {"amount": 4}, 1, queue),
            (self.db, "account-B", "same-key", {"amount": 4}, 1, queue),
        ]
        processes = [ctx.Process(target=apply_in_child, args=job) for job in jobs]
        for p in processes:
            p.start()
        for p in processes:
            p.join(15)
            self.assertEqual(p.exitcode, 0)
        results = [queue.get(timeout=3) for _ in processes]
        self.assertEqual([x[0] for x in results], ["ok", "ok"])
        self.assertNotEqual(results[0][1], results[1][1])
        self.assertEqual(self.receiver.effect_count(), 2)


if __name__ == "__main__":
    unittest.main()
