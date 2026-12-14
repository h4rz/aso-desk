#!/usr/bin/env python3
"""Offline tests for apple_ads_auth.py: the SRP maths and the sign-in state
machine against a fake Apple (no network, no Keychain, no desk.sqlite).
Run: make test   (or .venv/bin/python tests/test_apple_ads.py)"""

import base64
import hashlib
import json
import os
import shlex
import stat
import sys
import tempfile
import unittest
from pathlib import Path

import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desk"))
import apple_ads_auth as A  # noqa: E402

EMAIL, PASSWORD = "reader@example.com", "s3cret-Passw0rd"


class SRPMaths(unittest.TestCase):
    # Reference values from @foxt/js-srp (Mode.GSA, SHA-256, 2048), the library
    # andrewstoliarov/apple-search-ads signs in with, for fixed a, salt, B.
    A_PRIV = 0x1f2e3d4c5b6a79881726354453627180aabbccddeeff00112233445566778899
    SALT = base64.b64decode("c2FsdHNhbHRzYWx0MTIzNA==")
    B = pow(2, 0xabcdef1234567890fedcba, A.N).to_bytes(256, "big")
    REF = {"s2k": ("f64ba21b5c16cfd2a360c08030572b9ef0eaad67d356cd2325ed8c26eb6fde6e",
                   "f21c9465e1c2bbb95bb98622bf0b70c349c1b692cd0f506b4fbad87c79e8788e"),
           "s2k_fo": ("f4d440fe10e6538d7689bddfd413deaec9fa1cfdc610be9195bf322320f5d23c",
                      "06a7a278f5cf66b90b647bd89832f168503c5d56f895968332f1ecc51467aafc")}

    def test_matches_reference_library(self):
        for proto, (m1, m2) in self.REF.items():
            c = A.SRPClient("test@example.com", a=self.A_PRIV)
            got = c.proof("correct horse battery", proto, self.SALT, self.B, 1000)
            self.assertEqual((got[0].hex(), got[1].hex()), (m1, m2), proto)

    def test_server_agrees(self):
        """A toy SRP server holding only the verifier derives the same key and accepts m1."""
        salt, iters = os.urandom(16), 500
        p = A.derive_password(PASSWORD, "s2k", salt, iters)
        x = A._i(A._h(salt, A._h(b":", p)))
        v = pow(A.G, x, A.N)
        k = A._i(A._h(A._b(A.N), A._pad(A.G)))
        b = A._i(os.urandom(32))
        B = (k * v + pow(A.G, b, A.N)) % A.N
        c = A.SRPClient(EMAIL)
        m1, m2 = c.proof(PASSWORD, "s2k", salt, A._b(B), iters)
        u = A._i(A._h(A._pad(c.A), A._pad(B)))
        S = pow(c.A * pow(v, u, A.N), b, A.N)
        K = A._h(A._b(S))
        hx = bytes(p1 ^ p2 for p1, p2 in zip(A._h(A._b(A.N)), A._h(A._pad(A.G))))
        self.assertEqual(m1, A._h(hx, A._h(EMAIL.encode()), salt, A._b(c.A), A._b(B), K))
        self.assertEqual(m2, A._h(A._b(c.A), m1, K))
        wrong, _ = c.proof("wrong", "s2k", salt, A._b(B), iters)
        self.assertNotEqual(wrong, m1)

    def test_s2k_fo_differs(self):
        self.assertNotEqual(A.derive_password("x", "s2k", b"salt", 10), A.derive_password("x", "s2k_fo", b"salt", 10))

    def test_hashcash(self):
        s = A.hashcash(11, "4d74fb15eb23f465f1f6fcbf534e5877", "20261213120000")
        self.assertTrue(s.startswith("1:11:20261213120000:4d74fb15eb23f465f1f6fcbf534e5877::"))
        self.assertEqual(A._i(hashlib.sha1(s.encode()).digest()) >> (160 - 11), 0)


# ── A fake Apple ──────────────────────────────────────────────────────────

class FakeApple(BaseAdapter):
    """Answers like idmsa.apple.com and app-ads.apple.com. `complete` sets what
    signin/complete does: 200, 409 (2FA), 401 (bad password), 429; `alive`
    whether the Apple Ads session is valid."""

    def __init__(self):
        super().__init__()
        self.complete = 200
        self.init_status = 200
        self.alive = True
        self.code = "123456"
        self.calls = []
        self.session = None
        self.pops = {"habit tracker": 31, "sleep sounds": 22}

    def send(self, req, **kw):
        path = req.url.split("?")[0]
        self.calls.append((req.method, path))
        body = json.loads(req.body) if req.body else {}
        st, hdr, out = 404, {}, {}
        if path == A.AUTH + "/signin":
            st, hdr = 200, {"X-Apple-HC-Bits": "4", "X-Apple-HC-Challenge": "abc"}
        elif path.endswith("/signin/init"):
            st = self.init_status
            out = {"iteration": 10, "salt": base64.b64encode(b"salt").decode(), "protocol": "s2k",
                   "b": base64.b64encode(A._b(pow(2, 12345, A.N))).decode(), "c": "c-token"} if st == 200 else {}
            if req.headers.get("X-Apple-HC", "").count(":") != 5:
                st = 400
        elif path.endswith("/signin/complete"):
            st = self.complete
            hdr = {"scnt": "scnt-1", "X-Apple-ID-Session-Id": "sid-1"}
            if st == 200:
                self.alive = True
                self.session.cookies.set("myacinfo", "MYAC", domain=".apple.com", path="/")
            if st == 401:
                out = {"serviceErrors": [{"code": "-20101", "message": "Check the account information"}]}
            if st == 409:
                out = {"authType": "hsa2"}
        elif path == A.AUTH and req.method == "GET":
            assert req.headers.get("scnt") and req.headers.get("X-Apple-ID-Session-Id")
            st, out = 200, {"securityCode": {"length": 6}, "trustedPhoneNumbers": [{"id": 1, "numberWithDialCode": "+1 (•••) •••-••12"}]}
        elif path.endswith("/verify/trusteddevice/securitycode"):
            st = 204 if body["securityCode"]["code"] == self.code else 400
        elif path.endswith("/2sv/trust"):
            st = 204
            self.session.cookies.set("DES-trust", "TRUST", domain=".idmsa.apple.com", path="/")
            self.session.cookies.set("myacinfo", "MYAC", domain=".apple.com", path="/")
        elif path == A.ADS + "/cm/app":
            st = 200
        elif path == A.GRAPHQL:
            if self.alive and self.session.cookies.get("myacinfo"):
                terms = body["variables"]["keywordTerms"]
                st, out = 200, {"data": {"recommendationV2": {"getKeywordPopularities": [
                    {"id": t, "name": t.upper(), "popularity": self.pops.get(t, 5), "matchType": "EXACT"} for t in terms]}}}
            else:
                st = 401
        r = requests.Response()
        r.status_code, r.headers, r._content = st, CaseInsensitiveDict(hdr), json.dumps(out).encode()
        r.url, r.request, r.encoding = req.url, req, "utf-8"
        return r

    def close(self):
        pass


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeAppleCase(unittest.TestCase):
    """An owner AppleAds against the fake Apple, a fake clock and in-memory state."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.apple = FakeApple()
        self.clock = Clock()
        self.state = {}
        self.logs = []
        self.creds = (EMAIL, PASSWORD)
        self.ads = self.make()

    def make(self):
        http = requests.Session()
        http.mount("https://", self.apple)
        self.apple.session = http

        def state(value=None):
            if value is None:
                return json.loads(json.dumps(self.state))
            self.state = json.loads(json.dumps(value))
            return value
        return A.AppleAds(owner=True, http=http, credentials=lambda: self.creds, session_file=Path(self.dir.name) / "s.json",
                          state=state, clock=self.clock, sleep=self.clock.sleep, log=self.logs.append,
                          app_id=lambda: "123456789")

    def tearDown(self):
        self.dir.cleanup()

    def n(self, suffix):
        return sum(1 for _, p in self.apple.calls if p.endswith(suffix))

    def assert_no_secrets(self):
        text = json.dumps(self.state) + "\n".join(self.logs)
        for secret in (PASSWORD, "MYAC", "TRUST", "scnt-1", "sid-1", "c-token"):
            self.assertNotIn(secret, text)


class Machine(FakeAppleCase):
    def test_signed_in(self):
        st = self.ads.sign_in()
        self.assertEqual(st["status"], "signed_in")
        f = Path(self.dir.name) / "s.json"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertIn("MYAC", f.read_text())
        self.assertNotIn(PASSWORD, f.read_text())
        self.assertEqual(self.ads.popularities(["Habit Tracker", "sleep sounds", "rare"], "gb"),
                         {"habit tracker": 31, "sleep sounds": 22, "rare": 5})
        self.assert_no_secrets()

    def test_2fa_then_trust(self):
        self.apple.complete = 409
        st = self.ads.sign_in()
        self.assertEqual(st["status"], "code_needed")
        self.assertIn("devices", st["codeHint"])
        # waiting: no new code is asked for, by the keeper or by "Sign in now"
        before = len(self.apple.calls)
        self.clock.t += 120
        self.ads.tick()
        self.assertEqual(self.ads.sign_in(manual=True)["status"], "code_needed")
        self.assertRaises(ValueError, self.ads.sign_in_now)
        self.assertEqual(len(self.apple.calls), before)
        st = self.ads.submit_code("000000")
        self.assertEqual(st["status"], "code_needed")
        self.assertTrue(st["codeError"])
        st = self.ads.submit_code("123 456")
        self.assertEqual(st["status"], "signed_in")
        self.assertEqual(self.n("/2sv/trust"), 1)
        self.assertIn("TRUST", (Path(self.dir.name) / "s.json").read_text())
        self.assert_no_secrets()

    def test_code_survives_restart(self):
        self.apple.complete = 409
        self.ads.sign_in()
        self.ads = self.make()  # the service restarted; the jar is new
        self.ads._load_secrets()
        self.assertEqual(self.ads.submit_code("123456")["status"], "signed_in")

    def test_code_not_entered(self):
        self.apple.complete = 409
        self.ads.sign_in()
        self.clock.t += A.CODE_TTL + 60
        self.ads.tick()
        st = self.ads.status()
        self.assertEqual(st["status"], "failed")
        self.assertIsNone(st["retryAt"])  # waits for you: no new codes by itself
        n = self.n("/signin/init")
        self.clock.t += 7 * A.HOUR
        self.ads.tick()
        self.assertEqual(self.n("/signin/init"), n)
        self.assertTrue(st["canSignInNow"])

    def test_bad_password_waits_for_you(self):
        self.apple.complete = 401
        st = self.ads.sign_in()
        self.assertEqual(st["status"], "failed")
        self.assertIn("email or password", st["reason"])
        self.assertIsNone(st["retryAt"])
        for _ in range(5):
            self.clock.t += 7 * A.HOUR
            self.ads.tick()
        self.assertEqual(self.n("/signin/init"), 1)
        self.assert_no_secrets()

    def test_rate_limited_backs_off_a_day(self):
        self.apple.init_status = 429
        st = self.ads.sign_in()
        self.assertEqual(st["status"], "failed")
        self.assertAlmostEqual(st["backoffUntil"], self.clock.t + A.BACKOFF, delta=10)
        self.assertFalse(st["canSignInNow"])
        self.apple.init_status = 200
        for _ in range(3):
            self.clock.t += 7 * A.HOUR
            self.ads.tick()
        self.assertEqual(self.n("/signin/init"), 1)
        self.clock.t += 4 * A.HOUR  # past 24 hours
        self.ads.tick()
        self.assertEqual(self.ads.status()["status"], "signed_in")
        self.assertEqual(self.n("/signin/init"), 2)

    def test_expired_session_signs_in_again_within_limits(self):
        self.ads.sign_in()
        self.assertEqual(self.ads.status()["status"], "signed_in")
        # keep-alive while the session lives
        self.clock.t += A.KEEPALIVE
        self.ads.tick()
        self.assertEqual(self.n("/booking/graphql"), 2)
        # Apple ends every session soon after it starts; auto sign-in respects 6 h / 3 a day
        start, inits = self.clock.t, []
        while self.clock.t < start + 48 * A.HOUR:
            if self.ads.status()["status"] == "signed_in":
                self.apple.alive = False
            self.clock.t += 60 * 20
            n = self.n("/signin/init")
            self.ads.tick()
            if self.n("/signin/init") > n:
                inits.append(self.clock.t)
        self.assertGreaterEqual(len(inits), 3)
        for t in inits:
            self.assertLessEqual(len([u for u in inits if t - 24 * A.HOUR < u <= t]), A.MAX_PER_DAY)
        gaps = [b - a for a, b in zip([start] + inits, inits)]
        self.assertTrue(all(g >= A.MIN_GAP - 1 for g in gaps[1:]), gaps)
        self.assertTrue(self.state["sessions"])
        self.assertIn("end", self.state["sessions"][0])

    def test_popularity_401_marks_session_ended(self):
        self.ads.sign_in()
        self.apple.alive = False
        with self.assertRaises(A.NotSignedIn):
            self.ads.popularities(["habit tracker"])
        self.assertEqual(self.ads.status()["status"], "signed_out")

    def test_no_credentials_no_requests(self):
        self.creds = None
        st = self.ads.sign_in()
        self.assertEqual(st["status"], "no_account")
        self.assertEqual(self.apple.calls, [])

    def test_reader_process_never_signs_in(self):
        self.ads.sign_in()
        reader = self.make()
        reader.owner = False
        self.assertEqual(reader.popularities(["habit tracker"]), {"habit tracker": 31})
        self.apple.alive = False
        n = self.n("/signin/init")
        with self.assertRaises(A.NotSignedIn):
            reader.popularities(["habit tracker"])
        self.assertEqual(self.n("/signin/init"), n)
        self.assertEqual(self.ads.status()["status"], "signed_in")  # only the service decides


class FakeSecurity:
    """Stands in for macOS `security` (as subprocess.run), so no test touches a
    real Keychain. Records every argv to check the password is never in one."""

    def __init__(self):
        self.items = {}  # (service, account) -> password
        self.argvs = []

    def __call__(self, argv, input=None, **kw):
        self.argvs.append(list(argv))
        out, rc = "", 0
        if argv[1] == "-i":
            for line in (input or "").splitlines():
                a = shlex.split(line)
                if a[0] == "add-generic-password":
                    self.items[(a[a.index("-s") + 1], a[a.index("-a") + 1])] = a[a.index("-w") + 1]
        else:
            svc = argv[argv.index("-s") + 1]
            acct = argv[argv.index("-a") + 1] if "-a" in argv else None
            hits = [k for k in self.items if k[0] == svc and (acct is None or k[1] == acct)]
            if not hits:
                rc = 44
            elif argv[1] == "delete-generic-password":
                del self.items[hits[0]]
            elif "-w" in argv:
                out = self.items[hits[0]] + "\n"
            else:
                out = f'keychain: "login"\n    "acct"<blob>="{hits[0][1]}"\n'
        return type("R", (), {"returncode": rc, "stdout": out, "stderr": ""})()


class Connect(FakeAppleCase):
    """POST /api/ads/connect and /api/ads/disconnect, against the fake Apple and a fake Keychain."""
    TRICKY = 'p a"ss\\w\'rd $(x)'

    def make(self):
        self.security = getattr(self, "security", None) or FakeSecurity()
        self.notified = getattr(self, "notified", [])
        ads = super().make()
        ads.vault = A.Vault(service="aso-desk-test", file=Path(self.dir.name) / "pw", run=self.security, keychain=True)
        ads.notify = lambda log: self.notified.append(1)
        ads.credentials = lambda: A.read_keychain("aso-desk-test", self.state.get("appleId"), run=self.security)
        return ads

    def connect(self, pw=PASSWORD):
        out = self.ads.connect(EMAIL, pw)
        if self.ads.signin_thread:
            self.ads.signin_thread.join(10)
        return out

    def test_saves_to_keychain_without_argv_and_signs_in(self):
        out = self.connect(self.TRICKY)
        self.assertEqual(out["savedTo"], "keychain")
        self.assertEqual(self.security.items, {("aso-desk-test", EMAIL): self.TRICKY})
        self.assertFalse(any(self.TRICKY in " ".join(a) for a in self.security.argvs))
        st = self.ads.status()
        self.assertEqual((st["status"], st["appleId"], st["connectedInApp"]), ("signed_in", EMAIL, True))
        self.assertNotIn(self.TRICKY, json.dumps(out) + json.dumps(self.state) + "\n".join(self.logs))

    def test_code_needed_notifies_once(self):
        self.apple.complete = 409
        self.connect()
        st = self.ads.status()
        self.assertEqual((st["status"], st["codeNeeded"]), ("code_needed", True))
        self.assertEqual(len(self.notified), 1)
        for _ in range(3):
            self.clock.t += 60
            self.ads.tick()
        self.ads = self.make()  # a restart reloads the pending code: still no second notification
        self.ads._load_secrets()
        self.ads._notify_once()
        self.assertEqual(len(self.notified), 1)
        # a new code request (after the old one expired) notifies again, once
        self.clock.t += A.CODE_TTL + 60
        self.ads.tick()
        self.clock.t += A.MIN_GAP
        self.ads.sign_in(manual=True)
        self.assertEqual(self.ads.status()["status"], "code_needed")
        self.assertEqual(len(self.notified), 2)
        self.assert_no_secrets()

    def test_disconnect_deletes_everything_but_keeps_limits(self):
        self.connect()
        attempts = list(self.state["attempts"])
        out = self.ads.disconnect()
        self.assertTrue(out["removedPassword"])
        self.assertEqual(self.security.items, {})
        self.assertFalse((Path(self.dir.name) / "s.json").exists())
        self.assertEqual(len(self.ads.http.cookies), 0)
        self.assertEqual((out["status"], out["appleId"], out["connectedInApp"]), ("no_account", None, False))
        self.assertEqual(self.state["attempts"], attempts)
        n = len(self.apple.calls)
        self.clock.t += 7 * A.HOUR
        self.ads.tick()  # no password: no request to Apple
        self.assertEqual(len(self.apple.calls), n)

    def test_connect_respects_sign_in_limits(self):
        self.apple.init_status = 429
        self.connect()
        self.assertEqual(self.ads.status()["status"], "failed")
        n = self.n("/signin/init")
        out = self.connect("an0ther")  # saved, but no new sign-in while Apple asked us to wait
        self.assertEqual(self.n("/signin/init"), n)
        self.assertTrue(out["signInBlock"])
        self.assertEqual(self.security.items[("aso-desk-test", EMAIL)], "an0ther")

    def test_bad_input_and_reader_refused(self):
        self.assertRaises(ValueError, self.ads.connect, "not-an-email", PASSWORD)
        self.assertRaises(ValueError, self.ads.connect, EMAIL, "")
        self.assertRaises(ValueError, self.ads.connect, EMAIL, "two\nlines")
        self.ads.owner = False
        self.assertRaises(ValueError, self.ads.connect, EMAIL, PASSWORD)
        self.assertEqual(self.security.items, {})


class FileVault(unittest.TestCase):
    """Off macOS: a chmod-600 file in the data dir."""

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            v = A.Vault(file=Path(d) / "pw", keychain=False, run=None)
            self.assertEqual(v.save(EMAIL, PASSWORD), "file")
            self.assertEqual(stat.S_IMODE((Path(d) / "pw").stat().st_mode), 0o600)
            self.assertEqual(v.read(), PASSWORD)
            self.assertTrue(v.delete())
            self.assertIsNone(v.read())
            self.assertFalse(v.delete())


class Credentials(unittest.TestCase):
    """read_credentials() from a password file: only when it is private."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.f = Path(self.dir.name) / "pw"
        self.f.write_text(PASSWORD + "\n")
        self.saved = (A.config.APPLE_ID, A.config.PASSWORD_FILE)
        A.config.APPLE_ID, A.config.PASSWORD_FILE = EMAIL, str(self.f)

    def tearDown(self):
        A.config.APPLE_ID, A.config.PASSWORD_FILE = self.saved
        self.dir.cleanup()

    def test_private_file(self):
        os.chmod(self.f, 0o600)
        self.assertEqual(A.read_credentials(), (EMAIL, PASSWORD))

    def test_readable_file_is_refused(self):
        os.chmod(self.f, 0o644)
        with self.assertRaises(A.SignInError) as e:
            A.read_credentials()
        self.assertEqual(e.exception.kind, "credentials")
        self.assertNotIn(PASSWORD, str(e.exception))

    def test_no_email_no_credentials(self):
        os.chmod(self.f, 0o600)
        A.config.APPLE_ID = None
        self.assertIsNone(A.read_credentials())


class Classify(unittest.TestCase):
    def r(self, status, codes=()):
        r = requests.Response()
        r.status_code = status
        r._content = json.dumps({"serviceErrors": [{"code": c} for c in codes]}).encode()
        return r

    def test_kinds(self):
        self.assertEqual(A.classify(self.r(401, ["-20101"])).kind, "bad_password")
        self.assertEqual(A.classify(self.r(429)).kind, "rate")
        self.assertEqual(A.classify(self.r(403)).kind, "locked")
        self.assertEqual(A.classify(self.r(400, ["-20209"])).kind, "locked")
        self.assertEqual(A.classify(self.r(500)).kind, "error")


if __name__ == "__main__":
    unittest.main(verbosity=1)
