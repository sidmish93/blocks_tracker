"""Tests for turning a request into companies and their search windows (no network)."""

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException  # noqa: E402

from app import companies  # noqa: E402
from app.config import BSE_DATA_START  # noqa: E402
from app.main import (  # noqa: E402
    TrackerRequest,
    _filename,
    _plans,
    _resolve_companies,
    split_terms,
)
from tests.test_companies import FIXTURES  # noqa: E402


class TermSplitting(unittest.TestCase):
    def test_a_single_name_is_one_term(self):
        self.assertEqual(split_terms("Delhivery"), ["Delhivery"])

    def test_names_are_split_on_semicolons_and_trimmed(self):
        self.assertEqual(
            split_terms(" Delhivery ;  Lodha Developers;Vedanta "),
            ["Delhivery", "Lodha Developers", "Vedanta"],
        )

    def test_stray_separators_do_not_create_blank_terms(self):
        self.assertEqual(split_terms(";; Delhivery ;;; Vedanta ;"), ["Delhivery", "Vedanta"])

    def test_the_same_name_twice_is_searched_once(self):
        self.assertEqual(split_terms("Delhivery; delhivery ; DELHIVERY"), ["Delhivery"])

    def test_nothing_typed_is_no_terms(self):
        self.assertEqual(split_terms(""), [])
        self.assertEqual(split_terms(None), [])
        self.assertEqual(split_terms("   ;  "), [])


class Resolution(unittest.TestCase):
    def setUp(self):
        companies._index = {company.key: company for company in FIXTURES}
        companies._extended_loaded = True

    def tearDown(self):
        companies._index = None
        companies._extended_loaded = False

    def request(self, **kwargs):
        kwargs.setdefault("from_date", date(2026, 6, 1))
        kwargs.setdefault("to_date", date(2026, 6, 30))
        return TrackerRequest(**kwargs)

    def test_no_company_means_the_whole_market(self):
        self.assertEqual(_resolve_companies(self.request()), [])

    def test_several_names_resolve_together(self):
        found = _resolve_companies(self.request(company="Delhivery; Biocon; MCX"))
        self.assertEqual({item.nse_symbol for item in found}, {"DELHIVERY", "BIOCON", "MCX"})

    def test_companies_come_back_alphabetically_whatever_the_typed_order(self):
        # The market data and news tables are alphabetical, so this one is too.
        for typed in ("Delhivery; Biocon; MCX", "MCX; Delhivery; Biocon"):
            with self.subTest(typed=typed):
                found = _resolve_companies(self.request(company=typed))
                self.assertEqual(
                    [item.nse_symbol for item in found], ["BIOCON", "DELHIVERY", "MCX"]
                )

    def test_spellings_of_the_same_company_collapse_to_one(self):
        found = _resolve_companies(self.request(company="Delhivery Ltd; DELHIVERY; Delhivery"))
        self.assertEqual(len(found), 1)

    def test_pinned_keys_and_typed_names_combine(self):
        found = _resolve_companies(
            self.request(company_keys=["INE148O01028"], company="Biocon")
        )
        self.assertEqual([item.nse_symbol for item in found], ["BIOCON", "DELHIVERY"])

    def test_a_key_and_a_name_for_the_same_company_are_not_searched_twice(self):
        found = _resolve_companies(
            self.request(company_keys=["INE148O01028"], company="Delhivery Ltd")
        )
        self.assertEqual(len(found), 1)

    def test_every_unknown_name_is_reported_at_once(self):
        with self.assertRaises(HTTPException) as caught:
            _resolve_companies(self.request(company="Delhivery; qwertyuiop asdfgh; zxcvbnm qwerty"))
        self.assertEqual(caught.exception.status_code, 404)
        self.assertIn("qwertyuiop asdfgh", caught.exception.detail)
        self.assertIn("zxcvbnm qwerty", caught.exception.detail)

    def test_an_ambiguous_name_says_which_one_it_is(self):
        with self.assertRaises(HTTPException) as caught:
            _resolve_companies(self.request(company="Delhivery; Bajaj"))
        detail = caught.exception.detail
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(detail["term"], "Bajaj")
        self.assertGreaterEqual(len(detail["candidates"]), 2)

    def test_an_unknown_name_is_raised_before_an_ambiguous_one(self):
        # A typo has to be retyped, so there is no point choosing a listing first.
        with self.assertRaises(HTTPException) as caught:
            _resolve_companies(self.request(company="Bajaj; qwertyuiop asdfgh"))
        self.assertEqual(caught.exception.status_code, 404)

    def test_a_buyer_seller_keyword_is_not_combined_with_a_company(self):
        found = _resolve_companies(self.request(company="Delhivery", party_keyword="Alphawave"))
        self.assertEqual(found, [])


class Windows(unittest.TestCase):
    def setUp(self):
        companies._index = {company.key: company for company in FIXTURES}
        companies._extended_loaded = True

    def tearDown(self):
        companies._index = None
        companies._extended_loaded = False

    def chosen(self, names):
        return _resolve_companies(
            TrackerRequest(company=names, from_date=date(2026, 6, 1), to_date=date(2026, 6, 30))
        )

    def test_a_custom_range_is_the_same_for_every_company(self):
        request = TrackerRequest(
            company="Delhivery; Biocon", from_date=date(2026, 6, 1), to_date=date(2026, 6, 30)
        )
        plans = _plans(request, self.chosen("Delhivery; Biocon"))
        self.assertEqual([(plan.start, plan.end) for plan in plans],
                         [(date(2026, 6, 1), date(2026, 6, 30))] * 2)

    def test_since_listing_gives_each_company_its_own_start(self):
        request = TrackerRequest(company="Delhivery; Biocon", since_listing=True)
        plans = _plans(request, self.chosen("Delhivery; Biocon"))
        starts = {plan.company.nse_symbol: plan.start for plan in plans}
        self.assertEqual(starts, {"BIOCON": date(2004, 4, 7), "DELHIVERY": date(2022, 5, 24)})
        self.assertEqual({plan.end for plan in plans}, {date.today()})

    def test_a_company_with_no_published_listing_date_searches_all_history(self):
        request = TrackerRequest(company="Bajaj Auto", since_listing=True)
        plans = _plans(request, self.chosen("Bajaj Auto"))
        self.assertEqual(plans[0].start, BSE_DATA_START)

    def test_the_whole_market_is_one_plan_with_no_company(self):
        request = TrackerRequest(from_date=date(2026, 6, 1), to_date=date(2026, 6, 30))
        plans = _plans(request, [])
        self.assertEqual(len(plans), 1)
        self.assertIsNone(plans[0].company)


class Validation(unittest.TestCase):
    def test_since_listing_needs_a_company(self):
        with self.assertRaises(ValueError):
            TrackerRequest(since_listing=True)

    def test_a_custom_range_needs_both_dates(self):
        with self.assertRaises(ValueError):
            TrackerRequest(from_date=date(2026, 6, 1))

    def test_the_range_cannot_run_backwards(self):
        with self.assertRaises(ValueError):
            TrackerRequest(from_date=date(2026, 6, 30), to_date=date(2026, 6, 1))

    def test_a_buyer_seller_keyword_is_kept_on_a_custom_range(self):
        request = TrackerRequest(
            from_date=date(2026, 1, 1),
            to_date=date(2026, 6, 30),
            party_keyword=" Carlyle ; blackstone ; carlyle ",
        )
        self.assertEqual(request.party_filter(), "Carlyle; blackstone")

    def test_since_listing_ignores_a_buyer_seller_keyword(self):
        request = TrackerRequest(company="Delhivery", since_listing=True, party_keyword="Carlyle")
        self.assertEqual(request.party_filter(), "")

    def test_a_blank_keyword_changes_nothing(self):
        request = TrackerRequest(from_date=date(2026, 6, 1), to_date=date(2026, 6, 30), party_keyword="  ;  ")
        self.assertEqual(request.party_filter(), "")


class Filenames(unittest.TestCase):
    def setUp(self):
        companies._index = {company.key: company for company in FIXTURES}
        companies._extended_loaded = True

    def tearDown(self):
        companies._index = None
        companies._extended_loaded = False

    def named(self, names):
        return _resolve_companies(
            TrackerRequest(company=names, from_date=date(2026, 6, 1), to_date=date(2026, 6, 30))
        )

    def named_file(self, names, suffix="xlsx"):
        chosen = self.named(names) if names else []
        return _filename(chosen, date(2026, 6, 1), date(2026, 6, 30), 200, suffix)

    def test_the_whole_market_is_unnamed(self):
        self.assertEqual(
            self.named_file(None), "block-bulk-deals_20260601-20260630_min200cr.xlsx"
        )

    def test_the_document_and_the_workbook_differ_only_in_their_suffix(self):
        self.assertEqual(
            self.named_file(None, "pdf"), "block-bulk-deals_20260601-20260630_min200cr.pdf"
        )

    def test_a_few_companies_are_listed_by_ticker(self):
        name = self.named_file("Delhivery; Biocon")
        self.assertTrue(name.startswith("biocon-delhivery_block-bulk-deals_"), name)

    def test_many_companies_are_counted_instead_of_listed(self):
        name = self.named_file("Delhivery; Biocon; MCX; Bajaj Auto")
        self.assertTrue(name.startswith("4-companies_block-bulk-deals_"))

    def test_punctuated_tickers_stay_filename_safe(self):
        self.assertTrue(self.named_file("Bajaj Auto").startswith("bajaj-auto_block-bulk-deals_"))


class Sections(unittest.TestCase):
    def test_at_least_one_section_is_required(self):
        with self.assertRaises(Exception):
            TrackerRequest(
                from_date=date(2026, 6, 1),
                to_date=date(2026, 6, 30),
                include_deals=False,
                include_market=False,
                include_news=False,
                include_quarters=False,
            )

    def test_non_deal_runs_need_a_company(self):
        with self.assertRaises(Exception):
            TrackerRequest(
                from_date=date(2026, 6, 1),
                to_date=date(2026, 6, 30),
                include_deals=False,
                include_market=True,
            )


class PartyFilterOnTheBuild(unittest.TestCase):
    def test_a_custom_range_keeps_only_deals_that_name_the_party(self):
        from unittest.mock import patch

        from app.main import _build
        from app.sources import BLOCK, Leg

        day = date(2026, 6, 30)

        def deal(symbol, client):
            common = dict(
                exchange="NSE",
                deal_type=BLOCK,
                trade_date=day,
                symbol=symbol,
                security_name=f"{symbol} Limited",
                scrip_code="1",
                quantity=1_000_000,
                price=1000,
            )
            return [
                Leg(client=client, side="SELL", **common),
                Leg(client="OTHER BUYER", side="BUY", **common),
            ]

        legs = deal("ONE", "THE CARLYLE GROUP") + deal("TWO", "BLACKSTONE")

        with patch("app.main.fetch_all", lambda start, end, company=None: (legs, [])), patch(
            "app.main.market.collect", lambda targets: ([], [])
        ), patch("app.main.predeal.attach", lambda rows, targets: []), patch(
            "app.main.news.collect", lambda targets: ([], [])
        ), patch("app.main.results.collect", lambda targets: ([], [])):
            matched = _build(
                TrackerRequest(
                    from_date=date(2026, 6, 1),
                    to_date=date(2026, 6, 30),
                    min_deal_size_cr=50,
                    party_keyword="carlyle",
                    include_market=False,
                    include_news=False,
                    include_quarters=False,
                )
            )
            untouched = _build(
                TrackerRequest(
                    from_date=date(2026, 6, 1),
                    to_date=date(2026, 6, 30),
                    min_deal_size_cr=50,
                    include_market=False,
                    include_news=False,
                    include_quarters=False,
                )
            )

        self.assertEqual([row["ticker"] for row in matched.rows], ["ONE"])
        self.assertEqual(matched.chosen, [])
        self.assertEqual({row["ticker"] for row in untouched.rows}, {"ONE", "TWO"})


if __name__ == "__main__":
    unittest.main()
