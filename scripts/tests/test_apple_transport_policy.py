"""Shipping resources: the Apple trust anchor must not relax other providers."""
import hashlib
import json
import ssl
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit


APP = Path(__file__).resolve().parents[2] / "app/src/main"
ANDROID = "{http://schemas.android.com/apk/res/android}"
APPLE = "sylvan.apple.com"


class AppleTransportPolicyTest(unittest.TestCase):
    def policy(self):
        app = ET.parse(APP / "AndroidManifest.xml").getroot().find("application")
        resource = app.get(ANDROID + "networkSecurityConfig", "")
        self.assertRegex(resource, r"^@xml/[a-z_]+$")
        return ET.parse(APP / ("res/" + resource[1:] + ".xml")).getroot()

    def test_only_the_exact_bundled_cdn_gets_the_extra_anchor(self):
        config = self.policy()
        base = config.find("base-config")
        # LAN playback has always allowed user-configured HTTP media.
        self.assertEqual(base.get("cleartextTrafficPermitted"), "true")
        self.assertEqual([c.get("src") for c in base.findall(".//certificates")], ["system"])
        # Even debug builds must not add an application-wide CA for this fix.
        scoped = [c for c in config if c.find(".//certificates[@src='@raw/apple_root_ca']") is not None]
        self.assertEqual(len(scoped), 1)
        domain = scoped[0]
        self.assertEqual(domain.tag, "domain-config")
        self.assertEqual(domain.get("cleartextTrafficPermitted"), "false")
        self.assertEqual([(d.text, d.get("includeSubdomains", "false")) for d in domain.iter("domain")],
                         [(APPLE, "false")])
        self.assertEqual({c.get("src") for c in domain.findall("trust-anchors/certificates")},
                         {"system", "@raw/apple_root_ca"})
        videos = json.loads((APP / "res/raw/tvos26.json").read_bytes())["assets"]
        self.assertTrue(videos)
        for item in videos:
            for key, value in item.items():
                if key.startswith("url-") and value:
                    uri = urlsplit(value)
                    self.assertEqual((uri.scheme, uri.hostname), ("https", APPLE))

    def test_public_root_matches_apples_published_fingerprint(self):
        # Apple Support's trusted-root list: https://support.apple.com/103252
        pem = APP / "res/raw/apple_root_ca.pem"
        self.assertTrue(pem.is_file(), "Missing CDN trust anchor")
        der = ssl.PEM_cert_to_DER_cert(pem.read_text())
        self.assertEqual(hashlib.sha256(der).hexdigest(),
                         "b0b1730ecbc7ff4505142c49f1295e6eda6bcaed7e2c68c5be91b5a11001f024")
