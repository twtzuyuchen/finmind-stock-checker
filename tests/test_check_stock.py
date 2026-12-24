#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_stock.py 離線單元測試（全部 mock，不打 FinMind API）。"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "check_stock", os.path.join(ROOT, "scripts", "check_stock.py"))
cs = importlib.util.module_from_spec(_spec)
sys.modules["check_stock"] = cs
_spec.loader.exec_module(cs)


def margin_row(date, balance, buy, note=""):
    return {"date": date, "MarginPurchaseTodayBalance": balance,
            "MarginPurchaseBuy": buy, "Note": note}


class TestComputeEstCost(unittest.TestCase):
    def test_weighted_average(self):
        rows = [margin_row("2026-01-02", 100, 100),
                margin_row("2026-01-05", 150, 50)]
        prices = {"2026-01-02": 100.0, "2026-01-05": 130.0}
        balance, cost, close, _ = cs.compute_est_cost(rows, prices)
        self.assertEqual(balance, 150)
        self.assertAlmostEqual(cost, (100 * 100 + 130 * 50) / 150)
        self.assertEqual(close, 130.0)

    def test_empty_and_zero_balance(self):
        self.assertEqual(cs.compute_est_cost([], {}), (0, None, None, ""))
        rows = [margin_row("2026-01-02", 0, 0)]
        balance, cost, close, _ = cs.compute_est_cost(rows, {"2026-01-02": 50.0})
        self.assertEqual((balance, cost), (0.0, None))

    def test_trace_and_seed(self):
        rows = [margin_row("2026-01-02", 10, 10)]
        trace = []
        cs.compute_est_cost(rows, {"2026-01-02": 80.0}, trace=trace)
        self.assertTrue(trace[0]["seed"])
        self.assertEqual(trace[0]["est_cost"], 80.0)

    def test_maintenance_ratio(self):
        self.assertAlmostEqual(cs.maintenance_ratio_pct(120, 100, 0.6), 200.0)
        self.assertAlmostEqual(cs.maintenance_ratio_pct(78, 100, 0.6), 130.0)


class TestValidation(unittest.TestCase):
    def test_stock_id_ok(self):
        self.assertEqual(cs.validate_stock_id("2330"), "2330")
        self.assertEqual(cs.validate_stock_id(" 006208 "), "006208")
        self.assertEqual(cs.validate_stock_id("2887a"), "2887A")

    def test_stock_id_rejected(self):
        for bad in ["../2330", "2330.html", "abc", "123", "1234567", "", "23 30", "2330;rm"]:
            with self.assertRaises(ValueError, msg=bad):
                cs.validate_stock_id(bad)

    def test_parse_stock_ids(self):
        self.assertEqual(cs.parse_stock_ids(["2330,3138", "6785", "2330"]),
                         ["2330", "3138", "6785"])
        with self.assertRaises(ValueError):
            cs.parse_stock_ids(["2330", "../etc"])

    def test_lookback_and_ratio(self):
        self.assertEqual(cs.validate_lookback_days("60"), 60)
        for bad in [0, 4, 251, "x"]:
            with self.assertRaises(ValueError):
                cs.validate_lookback_days(bad)
        self.assertEqual(cs.validate_financing_ratio("0.4"), 0.4)
        for bad in [0, -0.5, 1.5, "x"]:
            with self.assertRaises(ValueError):
                cs.validate_financing_ratio(bad)


class TestParsePayload(unittest.TestCase):
    def test_ok_and_empty(self):
        self.assertEqual(cs.parse_finmind_payload({"status": 200, "data": [{"a": 1}]}), [{"a": 1}])
        self.assertEqual(cs.parse_finmind_payload({"status": 200, "data": []}), [])

    def test_quota(self):
        with self.assertRaises(cs.FinMindQuotaError):
            cs.parse_finmind_payload({"status": 402, "msg": "Requests reach the upper limit."})
        with self.assertRaises(cs.FinMindQuotaError):
            cs.parse_finmind_payload({"status": 200, "msg": "reach api request limit"})

    def test_other_error(self):
        with self.assertRaises(cs.FinMindError):
            cs.parse_finmind_payload({"status": 400, "msg": "bad dataset"})
        with self.assertRaises(cs.FinMindError):
            cs.parse_finmind_payload("not a dict")


class FakeResp:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class TestFinmindGet(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cs._limiter, "wait", lambda: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher2 = mock.patch.object(cs.time, "sleep", lambda s: None)
        patcher2.start()
        self.addCleanup(patcher2.stop)

    def test_quota_http_fast_fail_no_retry(self):
        with mock.patch.object(cs._session, "get", return_value=FakeResp(402)) as m:
            with self.assertRaises(cs.FinMindQuotaError):
                cs.finmind_get("TaiwanStockPrice", data_id="2330")
            self.assertEqual(m.call_count, 1)

    def test_no_data_returns_empty(self):
        with mock.patch.object(cs._session, "get",
                               return_value=FakeResp(200, {"status": 200, "data": []})):
            self.assertEqual(cs.finmind_get("TaiwanStockPrice", data_id="9999"), [])

    def test_http_error_retries_then_raises(self):
        with mock.patch.object(cs._session, "get", return_value=FakeResp(500)) as m:
            with self.assertRaises(cs.FinMindError):
                cs.finmind_get("TaiwanStockPrice", data_id="2330", max_retries=3)
            self.assertEqual(m.call_count, 3)


class TestWriteHtmlOutputs(unittest.TestCase):
    def _success(self):
        return {"stock_id": "2330", "stock_name": "台積電", "market": "twse",
                "industry": "半導體", "close_price": 100.0, "margin_balance_lots": 10,
                "est_cost": 90.0, "financing_ratio": 0.6, "ratio_source": "程式預設",
                "ratio_pct": 185.19, "note": "", "latest_data_date": "2026-12-23",
                "daily_trace": [{"date": "2026-12-23", "close": 100.0, "buy": 1,
                                 "balance": 10, "est_cost": 90.0, "note": "", "seed": True}]}

    def test_failure_preserves_manifest_and_page(self):
        tz = timezone(timedelta(hours=8))
        with tempfile.TemporaryDirectory() as d:
            n = cs.write_html_outputs([self._success()], d, datetime(2026, 12, 24, tzinfo=tz))
            self.assertEqual(n, 1)
            with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
                before = json.load(f)
            self.assertEqual(before[0]["latest_data_date"], "2026-12-23")
            with open(os.path.join(d, "2330.html"), encoding="utf-8") as f:
                self.assertIn("最新資料日期：2026-12-23", f.read())

            fail = {"stock_id": "2330", "error": "quota", "error_type": "quota"}
            n = cs.write_html_outputs([fail], d, datetime(2026, 12, 25, tzinfo=tz))
            self.assertEqual(n, 0)
            with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
                after = json.load(f)
            self.assertEqual(after, before)  # 成功紀錄未被失敗覆寫

    def test_mixed_only_success_written(self):
        tz = timezone(timedelta(hours=8))
        with tempfile.TemporaryDirectory() as d:
            fail = {"stock_id": "9999", "error": "no_margin_data", "error_type": "no_data"}
            n = cs.write_html_outputs([self._success(), fail], d,
                                      datetime(2026, 12, 24, tzinfo=tz))
            self.assertEqual(n, 1)
            self.assertFalse(os.path.exists(os.path.join(d, "9999.html")))


class TestMainExitCode(unittest.TestCase):
    def test_failure_exit_1_success_exit_0(self):
        ok = {"stock_id": "2330", "ratio_pct": 150.0}
        bad = {"stock_id": "9999", "error": "no_margin_data", "error_type": "no_data"}
        with mock.patch.object(cs, "check_one", return_value=ok):
            self.assertEqual(cs.main(["2330", "--no-html"]), 0)
        with mock.patch.object(cs, "check_one", return_value=bad):
            self.assertEqual(cs.main(["9999", "--no-html"]), 1)

    def test_quota_aborts_and_exit_1(self):
        with mock.patch.object(cs, "check_one",
                               side_effect=cs.FinMindQuotaError("額度用完")) as m:
            self.assertEqual(cs.main(["2330", "3138", "--no-html"]), 1)
            self.assertEqual(m.call_count, 1)  # 第二檔不再查

    def test_invalid_id_argparse_exit_2(self):
        with self.assertRaises(SystemExit) as ctx:
            cs.main(["../2330", "--no-html"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
