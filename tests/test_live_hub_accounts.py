# -*- coding: utf-8 -*-
"""LiveHub 一账号一实例回归测试 (不启动真实轮询)。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from console.live_hub import LiveHub


class LiveHubAccountsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        LiveHub._instances.clear()
        LiveHub._default_hub = None
        self.client_a = object()
        self.client_b = object()
        self.acct_a = SimpleNamespace(account_id="A")
        self.acct_b = SimpleNamespace(account_id="B")

    async def asyncTearDown(self) -> None:
        await LiveHub.stop_all_hubs()

    async def test_for_account_returns_independent_hubs(self) -> None:
        hub_a = LiveHub.for_account("A")
        hub_b = LiveHub.for_account("B")

        self.assertIsNot(hub_a, hub_b)
        self.assertEqual(hub_a.account_id, "A")
        self.assertEqual(hub_b.account_id, "B")
        self.assertIs(LiveHub.for_account("A"), hub_a)
        self.assertIs(LiveHub.for_account("B"), hub_b)
        self.assertEqual(hub_a.public()["account_id"], "A")
        self.assertEqual(hub_b.public()["account_id"], "B")
        self.assertEqual(hub_a._task_name(), "live-hub:A")
        self.assertEqual(hub_b._task_name(), "live-hub:B")

    async def test_bind_rejects_cross_account(self) -> None:
        hub = LiveHub.for_account("A")
        hub.bind(self.client_a, self.acct_a)

        with self.assertRaises(ValueError):
            hub.bind(self.client_b, self.acct_b)

        self.assertIs(hub._client, self.client_a)
        self.assertIs(hub._acct, self.acct_a)
        self.assertEqual(hub.account_id, "A")

    async def test_instance_is_compatible_default_hub(self) -> None:
        hub = LiveHub.instance()
        self.assertIsNone(hub.account_id)

        hub.bind(self.client_a, self.acct_a)
        self.assertEqual(hub.account_id, "A")
        self.assertIs(LiveHub.instance(), hub)
        self.assertIs(LiveHub.for_account("A"), hub)

    async def test_unbound_account_hub_is_not_reused_for_real_account(self) -> None:
        hub_none = LiveHub.for_account(None)
        hub_a = LiveHub.for_account("A")

        self.assertIsNot(hub_none, hub_a)
        self.assertIsNone(hub_none.account_id)
        self.assertEqual(hub_a.account_id, "A")

    async def test_stop_all_hubs_clears_registry(self) -> None:
        LiveHub.for_account("A")
        LiveHub.for_account("B")

        stopped = await LiveHub.stop_all_hubs()

        self.assertEqual(stopped, 2)
        self.assertEqual(LiveHub._instances, {})
        self.assertIsNone(LiveHub._default_hub)


if __name__ == "__main__":
    unittest.main()
