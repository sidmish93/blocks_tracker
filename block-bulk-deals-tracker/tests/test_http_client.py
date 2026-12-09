"""NSE client behaviour that does not need the network."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.http_client import (  # noqa: E402
    _refused_body,
    nse_get_text,
    nse_url_for_home,
    reset_nse_session,
)


class UrlAndBlockPage(unittest.TestCase):
    def test_a_com_url_is_sent_to_the_host_that_set_the_cookies(self):
        self.assertEqual(
            nse_url_for_home(
                "https://www.nseindia.com/api/historicalOR/bulk-block-short-deals?csv=true",
                "https://www.nseindia.in/",
            ),
            "https://www.nseindia.in/api/historicalOR/bulk-block-short-deals?csv=true",
        )

    def test_a_normal_file_is_not_a_block_page(self):
        self.assertFalse(_refused_body('﻿"Date ","Symbol "\n'))

    def test_an_akamai_page_is_a_refusal(self):
        self.assertTrue(_refused_body("<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD></HTML>"))


class Retry(unittest.TestCase):
    def setUp(self):
        reset_nse_session()

    def tearDown(self):
        reset_nse_session()

    def test_a_403_is_retried_with_a_fresh_session(self):
        class Response:
            def __init__(self, status, text):
                self.status_code = status
                self.text = text

        state = {"calls": 0}

        class Session:
            def __init__(self):
                self.urls = []

            def get(self, url, timeout=None):
                self.urls.append(url)
                state["calls"] += 1
                if state["calls"] == 1:
                    return Response(403, "no")
                return Response(200, "Date,Symbol\n")

        sessions = []

        def open_session(profile, home):
            session = Session()
            sessions.append((home, session))
            return session

        with patch("app.http_client._open_nse_session", side_effect=open_session):
            text = nse_get_text("https://www.nseindia.com/api/historicalOR/bulk-block-short-deals")

        self.assertEqual(text, "Date,Symbol\n")
        self.assertEqual([home for home, _session in sessions], [
            "https://www.nseindia.com/",
            "https://www.nseindia.in/",
        ])
        self.assertTrue(sessions[1][1].urls[0].startswith("https://www.nseindia.in/"))
