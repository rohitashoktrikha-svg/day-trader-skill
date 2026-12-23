"""The project setup stays paper-only: skills linked, live features off, nothing personal committed."""

import importlib
import json
import os
import unittest

from _load import ROOT, load

SKILLS = importlib.import_module("test_repo").SKILLS
risk = load("trader-risk", "check")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return json.load(fh)


class Setup(unittest.TestCase):
    def test_every_skill_is_linked_into_the_project(self):
        folder = os.path.join(ROOT, ".claude", "skills")
        self.assertEqual(sorted(os.listdir(folder)), sorted(SKILLS))
        for s in SKILLS:
            self.assertEqual(os.path.realpath(os.path.join(folder, s)),
                             os.path.realpath(os.path.join(ROOT, s)))
            self.assertTrue(os.path.isfile(os.path.join(folder, s, "SKILL.md")), s)

    def test_config_is_paper_only(self):
        cfg = read("trader", "config.json")
        self.assertIs(cfg["paper"], True)
        for k in ("allow_margin", "allow_short", "allow_options"):
            self.assertIs(cfg[k], False, k)
        self.assertIs(cfg["require_stop"], True)

    def test_no_personal_contact_is_committed(self):
        self.assertIn("you@example.com", read("trader", "config.json")["sec_user_agent"])

    def test_every_order_tool_is_blocked(self):
        s = read(".claude", "settings.json")
        p = s["permissions"]
        self.assertEqual(s["env"]["ALPACA_PAPER_TRADE"], "true")
        self.assertEqual(p.get("allow", []), [])
        self.assertEqual(p.get("ask", []), [])
        for tool in ("place_stock_order", "replace_order_by_id", "cancel_order_by_id", "close_position",
                     "place_option_order", "place_crypto_order", "exercise_options_position",
                     "do_not_exercise_options_position", "close_all_positions", "cancel_all_orders",
                     "update_account_config"):
            self.assertIn("mcp__alpaca__" + tool, p["deny"])
        self.assertIn({"serverUrl": "https://api.ibkr.com/*"}, s["deniedMcpServers"])

    def test_risk_gate_blocks_short_margin_and_options(self):
        cfg = read("trader", "config.json")
        now = risk.parse_now("2026-10-19 10:15")
        for want, order in (
                ("short", {"symbol": "TSLA", "side": "sell", "qty": "1"}),
                ("margin", {"symbol": "TSLA", "side": "buy", "qty": "100"}),
                ("option", {"symbol": "TSLA261218C00400000", "side": "buy", "qty": "1"})):
            order.update(type="market", time_in_force="day")
            r = risk.check([order], cfg, prices={"TSLA": 364.18}, now=now)["results"][0]
            self.assertEqual(r["verdict"], "BLOCK", want)
            self.assertIn(want, " ".join(r["reasons"]))


if __name__ == "__main__":
    unittest.main()
