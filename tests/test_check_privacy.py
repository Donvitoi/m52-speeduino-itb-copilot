"""Unit tests for scripts/check_privacy.py."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.check_privacy import mask_value, scan_text  # noqa: E402


class CheckPrivacyTest(unittest.TestCase):
    def test_detects_personal_paths_hosts_usb_and_email(self) -> None:
        sample = "\n".join(
            [
                "dir=" + "/Users" + "/alice_real/Projects",
                "host=" + "Alices" + "-MacBook-Air.local",
                "win=" + "DESKTOP-" + "AB12CD3",
                "port=/dev/cu." + "usbserial-" + "AB12_34CD",
                "contact=" + "person" + "@" + "some-domain.org",
                "key=" + "ghp_" + "A" * 36,
                "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
            ]
        )
        rules = {r for _, _, r, _ in scan_text("docs/sample.md", sample)}
        self.assertEqual(
            rules,
            {
                "unix_home",
                "hostname_mac",
                "hostname_win",
                "usb_serial",
                "email",
                "gh_token",
                "private_key",
            },
        )

    def test_allows_placeholders_and_noreply_email(self) -> None:
        sample = "\n".join(
            [
                "dir=/Users/usuario/TunerStudioProjects",
                "host=MacBook-Air",
                "win=DESKTOP-PC",
                "port=/dev/cu.usbserial-XXXXXXXX",
                "author=12345+dev@users.noreply.github.com",
                "mail=noreply@github.com",
                "url=https://github.com/home/community",
            ]
        )
        self.assertEqual(scan_text("docs/clean.md", sample), [])

    def test_allows_upstream_emails_and_fake_test_fixtures(self) -> None:
        self.assertEqual(
            scan_text("speeduino-m52-adv/lib/foo.h", "author=" + "dev" + "@" + "other.org\n"),
            [],
        )
        self.assertEqual(
            scan_text("tests/test_copilot_suite.py", 'k = "AIza' + 'B' * 35 + '"\n'),
            [],
        )

    def test_masks_values_without_exposing_secret(self) -> None:
        secret = "ghp_" + "Z" * 36
        masked = mask_value(secret)
        self.assertNotIn("ZZZZZZ", masked)
        self.assertIn("***", masked)


if __name__ == "__main__":
    unittest.main()
