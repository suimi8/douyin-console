import os
import tempfile
import time
import unittest

from console import im_ws_store
from console.im_ws import device_id_for


class ImWsStoreTest(unittest.TestCase):
    def test_submit_flush_close(self):
        path = os.path.join(tempfile.mkdtemp(prefix="dy-ws-test-"), "f.sqlite3")
        row = {"ts": time.time(), "wall": "t", "channel": "frontier-pc",
               "dir": "RECV", "command": "1", "service": "2",
               "msg_id": "m1", "body_json": "{}", "payload_b64": "",
               "raw_len": 0}
        self.assertEqual(im_ws_store.submit(path, [row]), 1)
        im_ws_store.flush(path, timeout=5)
        self.assertEqual(im_ws_store.count(path), 1)
        self.assertEqual(im_ws_store.tail(path, 1)[0]["msg_id"], "m1")
        im_ws_store.close(path)

    def test_device_id_is_stable_per_account(self):
        a = {"webid": "1234567890123456789"}
        b = {"webid": "9876543210987654321"}
        one = device_id_for("frontier-pc", a)
        self.assertEqual(one, device_id_for("frontier-pc", dict(a)))
        self.assertNotEqual(one, device_id_for("frontier-pc", b))
        self.assertEqual(len(one), 19)
        self.assertTrue(one.isdigit())


if __name__ == "__main__":
    unittest.main()
