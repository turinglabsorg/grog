#!/usr/bin/env python3
"""Country table and the site-domain header stamp. No network."""

import datetime
import ipaddress
import os
import tempfile
import unittest

import build_country
import country
import relay


def v4(text):
    return int(ipaddress.IPv4Address(text))


class CountryTest(unittest.TestCase):
    def setUp(self):
        self._contexts = dict(relay.site_contexts)
        self._env = os.environ.get("GROG_COUNTRY_DB")
        ranges = build_country.cover([
            (v4("1.2.0.0"), v4("1.2.255.255"), "US"),
            (v4("1.2.3.0"), v4("1.2.3.255"), "IT"),
            (v4("1.2.3.10"), v4("1.2.3.10"), "FR"),
            (v4("8.8.8.0"), v4("8.8.8.255"), "US"),
            (v4("9.9.9.0"), v4("9.9.9.10"), "DE"),
            (v4("9.9.9.11"), v4("9.9.9.20"), "DE"),
        ])
        self.assertEqual(ranges, [
            (v4("1.2.0.0"), v4("1.2.2.255"), "US"),
            (v4("1.2.3.0"), v4("1.2.3.9"), "IT"),
            (v4("1.2.3.10"), v4("1.2.3.10"), "FR"),
            (v4("1.2.3.11"), v4("1.2.3.255"), "IT"),
            (v4("1.2.4.0"), v4("1.2.255.255"), "US"),
            (v4("8.8.8.0"), v4("8.8.8.255"), "US"),
            (v4("9.9.9.0"), v4("9.9.9.20"), "DE"),
        ])
        blob = build_country.pack(ranges, [
            (int(ipaddress.IPv6Address("2001:678::")), int(ipaddress.IPv6Address("2001:678::ffff")), "IT"),
        ])
        self.file = tempfile.NamedTemporaryFile(delete=False)
        self.file.write(blob)
        self.file.close()
        os.environ["GROG_COUNTRY_DB"] = self.file.name
        country._loaded_path = None

    def tearDown(self):
        relay.site_contexts = self._contexts
        country._loaded_path = None
        if self._env is None:
            os.environ.pop("GROG_COUNTRY_DB", None)
        else:
            os.environ["GROG_COUNTRY_DB"] = self._env
        os.unlink(self.file.name)

    def test_lookup(self):
        self.assertEqual(country.country_of("1.2.3.4"), "IT")
        self.assertEqual(country.country_of("1.2.3.10"), "FR")
        self.assertEqual(country.country_of("1.2.4.1"), "US")
        self.assertEqual(country.country_of("::ffff:1.2.3.4"), "IT")
        self.assertEqual(country.country_of("2001:678::1"), "IT")
        self.assertEqual(country.country_of("2001:679::1"), "")
        self.assertEqual(country.country_of("9.9.9.9"), "DE")
        self.assertEqual(country.country_of("127.0.0.1"), "")
        self.assertEqual(country.country_of("10.1.1.1"), "")
        self.assertEqual(country.country_of("::1"), "")
        self.assertEqual(country.country_of(""), "")
        self.assertEqual(country.country_of("not-an-ip"), "")

    def test_stamp_only_rewrites_a_site_domain(self):
        relay.site_contexts = {"alien.test": object()}
        head = b"GET /a?token=1 HTTP/1.1\r\nHost: www.alien.test\r\nX-Grog-Country: US\r\n\r\nBODY"
        stamped = relay.prepare_head(head, "www.alien.test", "1.2.3.4")
        self.assertIn(b"x-grog-country: IT", stamped)
        self.assertNotIn(b"US", stamped)
        self.assertTrue(stamped.endswith(b"\r\n\r\nBODY"))
        self.assertTrue(stamped.startswith(b"GET /a?token=1 HTTP/1.1\r\nHost: www.alien.test\r\n"))
        untouched = b"GET / HTTP/1.1\r\nHost: www.alien.test\r\n\r\n"
        self.assertEqual(relay.prepare_head(untouched, "www.alien.test", "127.0.0.1"), untouched)
        public = b"GET / HTTP/1.1\r\nHost: demo.grog.test\r\nX-Grog-Country: US\r\n\r\n"
        self.assertEqual(relay.prepare_head(public, "demo.grog.test", "8.8.8.8"), public)
        self.assertIn(b"x-grog-network: 1.2.3.0/24", stamped)
        self.assertIn(b"x-grog-visitor: ", stamped)
        self.assertNotIn(b"1.2.3.4", stamped)
        self.assertIsNone(relay.site_of("demo.grog.test"))
        self.assertEqual(relay.site_of("www.alien.test"), "alien.test")

    def test_network_and_visitor_anonymization_and_antispoof(self):
        relay.site_contexts = {"alien.test": object()}
        self.assertEqual(relay.network_of("1.2.3.4"), "1.2.3.0/24")
        self.assertEqual(relay.network_of("::ffff:1.2.3.4"), "1.2.3.0/24")
        self.assertEqual(relay.network_of("2001:678:abcd:1234::99"), "2001:678:abcd::/48")
        self.assertEqual(relay.network_of("127.0.0.1"), "")
        self.assertEqual(relay.network_of("10.0.0.5"), "")
        self.assertEqual(relay.network_of("::1"), "")
        self.assertEqual(relay.network_of("bad-ip"), "")

        day1 = datetime.datetime(2026, 12, 19, 10, 0, tzinfo=datetime.timezone.utc)
        day2 = datetime.datetime(2026, 12, 20, 0, 5, tzinfo=datetime.timezone.utc)
        v1 = relay.visitor_of("1.2.3.4", now_utc=day1)
        v1_again = relay.visitor_of("::ffff:1.2.3.4", now_utc=day1)
        v2_same_net = relay.visitor_of("1.2.3.5", now_utc=day1)
        v1_next_day = relay.visitor_of("1.2.3.4", now_utc=day2)
        self.assertEqual(len(v1), 16)
        self.assertEqual(v1, v1_again)
        self.assertNotEqual(v1, v2_same_net)
        self.assertNotEqual(v1, v1_next_day)
        self.assertEqual(relay.visitor_of("127.0.0.1", now_utc=day1), "")

        spoofed = (
            b"POST /mcp HTTP/1.1\r\n"
            b"Host: www.alien.test\r\n"
            b"X-Grog-Country: CN\r\n"
            b"X-Grog-Network: 9.9.9.0/24\r\n"
            b"X-Grog-Visitor: deadbeefdeadbeef\r\n"
            b"\r\n{}"
        )
        cleaned_public = relay.stamp_country(spoofed, "1.2.3.4", now_utc=day1)
        self.assertNotIn(b"CN", cleaned_public)
        self.assertNotIn(b"9.9.9.0/24", cleaned_public)
        self.assertNotIn(b"deadbeefdeadbeef", cleaned_public)
        self.assertIn(b"x-grog-country: IT", cleaned_public)
        self.assertIn(b"x-grog-network: 1.2.3.0/24", cleaned_public)
        self.assertIn(b"x-grog-visitor: " + v1.encode("ascii"), cleaned_public)
        self.assertTrue(cleaned_public.endswith(b"\r\n\r\n{}"))

        cleaned_local = relay.stamp_country(spoofed, "127.0.0.1", now_utc=day1)
        self.assertNotIn(b"x-grog-country", cleaned_local.lower())
        self.assertNotIn(b"x-grog-network", cleaned_local.lower())
        self.assertNotIn(b"x-grog-visitor", cleaned_local.lower())


if __name__ == "__main__":
    unittest.main()
