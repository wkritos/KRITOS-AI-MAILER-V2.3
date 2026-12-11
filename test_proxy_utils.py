import unittest
from io import StringIO
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import kritos_proxy
from proxy_utils import (
    create_proxy_socket,
    mask_proxy,
    normalize_proxy,
    parse_proxy_info,
)


class ProxyParsingTests(unittest.TestCase):
    def test_cli_reconfigures_cp1252_console_for_unicode_output(self):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "cp1252"
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import kritos_proxy; "
                "kritos_proxy.configure_output_encoding(); "
                "print('🎯 الفحص بدأ')",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=True,
        )
        self.assertIn("🎯 الفحص بدأ", result.stdout)

    def test_unmarked_proxy_defaults_to_http(self):
        self.assertEqual(
            normalize_proxy("proxy.example:8080"),
            "http://proxy.example:8080",
        )

    def test_authenticated_proxy_preserves_encoded_credentials(self):
        value = "http://mail%40user:p%40ss%3Aword@proxy.example:8080"
        self.assertEqual(normalize_proxy(value), value)
        parsed = parse_proxy_info(value)
        self.assertEqual(parsed.username, "mail@user")
        self.assertEqual(parsed.password, "p@ss:word")
        self.assertEqual(mask_proxy(value), "http://proxy.example:8080")

    def test_legacy_authenticated_proxy_is_converted_without_losing_credentials(self):
        value = normalize_proxy("proxy.example:8080:user@name:pass")
        parsed = parse_proxy_info(value)
        self.assertEqual(parsed.username, "user@name")
        self.assertEqual(parsed.password, "pass")

    def test_ipv6_proxy_is_parsed_and_masked(self):
        value = "socks5://user:secret@[2001:db8::1]:1080"
        parsed = parse_proxy_info(value)
        self.assertEqual((parsed.scheme, parsed.host, parsed.port), ("socks5", "2001:db8::1", 1080))
        self.assertEqual(mask_proxy(value), "socks5://[2001:db8::1]:1080")

    def test_unsupported_or_ambiguous_addresses_are_rejected(self):
        for value in (
            "https://proxy.example:8080",
            "2001:db8::1:8080",
            "proxy.example:not-a-port",
            "proxy.example:70000",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_proxy_info(value)

    def test_socket_setup_uses_proxy_scheme_credentials_and_ipv6(self):
        class FakeSocket:
            def settimeout(self, timeout):
                self.timeout = timeout

            def set_proxy(self, *args):
                self.proxy_args = args

            def connect(self, destination):
                self.destination = destination

        fake_socket = FakeSocket()

        def make_socket(family, kind):
            self.assertEqual(family, 10)
            self.assertEqual(kind, 1)
            return fake_socket

        socks_module = SimpleNamespace(
            HTTP=1,
            SOCKS4=2,
            SOCKS5=3,
            socksocket=make_socket,
        )
        socket_module = SimpleNamespace(AF_INET=2, AF_INET6=10, SOCK_STREAM=1)

        result = create_proxy_socket(
            "socks5://user:p%40ss@[2001:db8::1]:1080",
            "imap.test.example",
            993,
            4,
            socks_module,
            socket_module,
        )

        self.assertIs(result, fake_socket)
        self.assertEqual(fake_socket.timeout, 4)
        self.assertEqual(fake_socket.proxy_args, (3, "2001:db8::1", 1080, True, "user", "p@ss"))
        self.assertEqual(fake_socket.destination, ("imap.test.example", 993))

    def test_config_requires_explicit_test_server_and_ignores_credentials(self):
        config = '{"watch_server": "imap.test.example", "watch_pass": "unused"}'
        with patch.object(kritos_proxy.os.path, "exists", return_value=True):
            with patch("builtins.open", return_value=StringIO(config)):
                self.assertEqual(
                    kritos_proxy.load_imap_config(),
                    {"server": "imap.test.example"},
                )

        with patch.object(kritos_proxy.os.path, "exists", return_value=True):
            with patch(
                "builtins.open",
                return_value=StringIO('{"watch_user": "user@example.test"}'),
            ):
                with self.assertRaises(ValueError):
                    kritos_proxy.load_imap_config()


@unittest.skipIf(
    kritos_proxy.socks is None or kritos_proxy.ProxyIMAP4_SSL is None,
    "PySocks and IMAP SSL support are required",
)
class ImapProxyCheckTests(unittest.TestCase):
    def test_success_requires_tls_greeting_but_never_logs_in(self):
        class FakeImap:
            welcome = b"* OK test server ready"

            def login(self, *_args):
                raise AssertionError("The connectivity check must not log in.")

            def shutdown(self):
                self.closed = True

        fake_mail = FakeImap()
        with patch.object(kritos_proxy, "ProxyIMAP4_SSL", return_value=fake_mail):
            result, reason = kritos_proxy.check_proxy(
                "http://user:secret@proxy.example:8080",
                2,
                {"server": "imap.test.example"},
            )

        self.assertEqual(result, "http://user:secret@proxy.example:8080")
        self.assertIsNone(reason)
        self.assertTrue(fake_mail.closed)

    def test_failure_categories_distinguish_tls_and_proxy_errors(self):
        with patch.object(
            kritos_proxy,
            "ProxyIMAP4_SSL",
            side_effect=kritos_proxy.ssl.SSLError("test"),
        ):
            result, reason = kritos_proxy.check_proxy(
                "proxy.example:8080", 2, {"server": "imap.test.example"}
            )
        self.assertIsNone(result)
        self.assertEqual(reason, "IMAP TLS handshake failed")

        with patch.object(
            kritos_proxy,
            "ProxyIMAP4_SSL",
            side_effect=kritos_proxy.socks.ProxyError("test"),
        ):
            result, reason = kritos_proxy.check_proxy(
                "proxy.example:8080", 2, {"server": "imap.test.example"}
            )
        self.assertIsNone(result)
        self.assertTrue(reason.startswith("proxy negotiation failed"))


if __name__ == "__main__":
    unittest.main()
