import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from synology_dsm_sdk import Client, Credentials, DSMError, FernetProvider

import dsm_sdk_bridge as bridge


class DSMSDKBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.key_dir = self.root / "key"
        self.state_dir.mkdir(mode=0o700)
        self.key_dir.mkdir(mode=0o700)
        self.key_file = self.key_dir / "nas-schedule-key"
        self.key_file.write_bytes(Fernet.generate_key())
        self.key_file.chmod(0o600)
        self.cred_file = self.state_dir / "nas-schedule-credentials.enc"
        self.origin = "https://nas.example:7778"

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_load_via_sdk_fernet_provider(self):
        ok = bridge.save_credentials_via_sdk(
            self.cred_file,
            self.key_file,
            {
                "base_url": self.origin,
                "username": "photo-user",
                "password": "secret-password",
                "device_id": "did-abc",
            },
        )
        self.assertTrue(ok)
        # Verify the stored ciphertext is valid SDK Credentials via FernetProvider directly
        provider = FernetProvider(
            self.cred_file, self.key_file, origin=self.origin, device_name=bridge.DEVICE_NAME
        )
        sdk_creds = provider.load()
        self.assertEqual(
            sdk_creds,
            Credentials(self.origin, bridge.DEVICE_NAME, "photo-user", "secret-password", "did-abc"),
        )
        loaded = bridge.load_credentials_via_sdk(
            self.cred_file, self.key_file, expected_origin=self.origin
        )
        self.assertEqual(
            loaded,
            {
                "base_url": self.origin,
                "username": "photo-user",
                "password": "secret-password",
                "device_id": "did-abc",
            },
        )

    def test_load_legacy_credentials_backward_compatibility(self):
        legacy_payload = {
            "base_url": self.origin,
            "username": "legacy-user",
            "password": "legacy-password",
            "device_id": "legacy-did",
        }
        cipher = Fernet(self.key_file.read_bytes().strip())
        self.cred_file.write_bytes(cipher.encrypt(json.dumps(legacy_payload).encode()))
        self.cred_file.chmod(0o600)

        loaded = bridge.load_credentials_via_sdk(
            self.cred_file, self.key_file, expected_origin=self.origin
        )
        self.assertEqual(loaded, legacy_payload)

    def test_sdk_discover_and_login(self):
        fake_catalog = {"SYNO.API.Auth": {"minVersion": 1, "maxVersion": 7, "path": "auth.cgi"}}

        def fake_post(self_client, path, data):
            if data["api"] == "SYNO.API.Info":
                return fake_catalog
            if data["api"] == "SYNO.API.Auth" and data["method"] == "login":
                if data.get("enable_device_token") == "yes":
                    return {"sid": "sid-enroll", "did": "did-new"}
                return {"sid": "sid-reuse"}
            raise AssertionError(f"unexpected call: {path} {data}")

        with patch.object(Client, "_post", fake_post):
            session, prefix, catalog = bridge.sdk_discover(self.origin)
            session.close()
            self.assertEqual(prefix, "/webapi")
            self.assertEqual(catalog, fake_catalog)

            s1, _, _, sid1, did1 = bridge.sdk_login(
                self.origin, "u", "p", otp_code="123456", register_device=True
            )
            s1.close()
            self.assertEqual((sid1, did1), ("sid-enroll", "did-new"))

            s2, _, _, sid2, did2 = bridge.sdk_login(
                self.origin, "u", "p", device_id="did-new"
            )
            s2.close()
            self.assertEqual((sid2, did2), ("sid-reuse", "did-new"))

    def test_sdk_client_enforces_https_and_optional_route_ip(self):
        with self.assertRaises(ValueError):
            bridge.build_sdk_client("http://insecure.example:5000")
        c = bridge.build_sdk_client(self.origin, route_ip="100.64.0.10")
        c.http.close()


if __name__ == "__main__":
    unittest.main()
