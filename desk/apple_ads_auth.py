"""Apple Ads web sign-in, for Apple's exact keyword popularity.

The desk signs in to app-ads.apple.com as a separate, read-only Apple ID
(its email and normal password, from read_credentials()), the way a browser does: SRP sign-in at idmsa.apple.com, a 2FA code
when Apple asks for one (typed into the desk page), then "trust this browser"
so codes are needed rarely. With the session cookies it reads popularity from
the Apple Ads web app's own endpoint (getKeywordPopularitiesGql). Read only.

Rules:
- automatic sign-in at most once per 6 hours and 3 times per 24 hours;
- 24 hours of rest after anything that looks like a rate limit or lockout;
- a wrong password, or a code that wasn't entered, waits for you ("Sign in now");
- never asks for a second code while one is pending; never loops.

Secrets (cookies, trust token, a pending 2FA's session headers) live only in
SESSION_FILE (chmod 600). The sign-in state (no secrets) is in desk.sqlite.
Nothing here logs the password, cookies or tokens.

"Connect Apple Ads" in the app (connect()) saves the password with Vault: in
the macOS Keychain (through `security -i`, so it never appears in a process
list), else in PASSWORD_STORE (chmod 600). disconnect() deletes it and the
session. When Apple sends a 2FA code the desk notifies you once per code
(macOS notification, and ASO_DESK_NOTIFY_URL if set).

Only the desk service (server.py) signs in (`start()`); other processes (the
MCP) reuse its saved session read-only and fall back quietly without it.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import requests

import apple
import config

SESSION_FILE = config.DATA_DIR / ".apple_ads_session.json"
PASSWORD_STORE = config.DATA_DIR / ".apple_ads_password"  # used off macOS by "Connect Apple Ads"
SERVICE = config.KEYCHAIN_SERVICE
# The public widget key app-ads.apple.com's own sign-in page sends (not a secret).
WIDGET = "a01459d797984726ee0914a7097e53fad42b70e1f08d09294d14523a1d4f61e1"
AUTH = "https://idmsa.apple.com/appleauth/auth"
ADS = "https://app-ads.apple.com"
GRAPHQL = ADS + "/booking/graphql"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
      "Version/18.0 Safari/605.1.15")

HOUR = 3600
MIN_GAP = 6 * HOUR  # between automatic sign-ins
MAX_PER_DAY = 3  # sign-in attempts per rolling 24 hours (automatic and "Sign in now")
BACKOFF = 24 * HOUR  # after a rate limit or lockout
KEEPALIVE = 15 * 60  # a small authenticated read this often while signed in
CODE_TTL = 15 * 60  # a 2FA code request older than this is treated as expired
REQ_GAP = 2.0  # seconds between Apple Ads requests
CHUNK = 25  # terms per popularity request

POP_QUERY = """query getKeywordPopularitiesGql($adamId: String!, $storefronts: [String!]!, $keywordTerms: [String!]!) {
  recommendationV2 {
    getKeywordPopularities(adamId: $adamId, storefronts: $storefronts, keywordTerms: $keywordTerms) {
      id
      name
      popularity
      matchType
      __typename
    }
    __typename
  }
}"""


# ── SRP (Apple's GSA variant: 2048-bit group, SHA-256, s2k / s2k_fo) ──────

N = int("ac6bdb41324a9a9bf166de5e1389582faf72b6651987ee07fc3192943db56050a37329cbb4a099ed8193e0757767a13dd52312ab4"
        "b03310dcd7f48a9da04fd50e8083969edb767b0cf6095179a163ab3661a05fbd5faaae82918a9962f0b93b855f97993ec975eeaa80d"
        "740adbf4ff747359d041d5c33ea71d281e446b14773bca97b43a23fb801676bd207a436c6481f1d2b9078717461a5b9d32e688f8774"
        "8544523b524b0d57d5ea77a2775d2ecfa032cfbdbf52fb3786160279004e57ae6af874e7303ce53299ccc041c7bc308d82a5698f3a8"
        "d0c38271ae35f8e9dbfbb694b5c803d89f7ae435de236d525f54759b65e372fcd68ef20fa7111f9e4aff73", 16)
G = 2
NLEN = 256


def _h(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return h.digest()


def _b(v):
    return v.to_bytes((v.bit_length() + 7) // 8, "big")


def _pad(v):
    return v.to_bytes(NLEN, "big")


def _i(bs):
    return int.from_bytes(bs, "big")


def derive_password(password, protocol, salt, iterations):
    if protocol not in ("s2k", "s2k_fo"):
        raise ValueError(f"unsupported sign-in protocol {protocol}")
    ph = hashlib.sha256(password.encode()).digest()
    if protocol == "s2k_fo":
        ph = ph.hex().encode()
    return hashlib.pbkdf2_hmac("sha256", ph, salt, iterations, 32)


class SRPClient:
    def __init__(self, account, a=None):
        self.I = account.encode()
        self.a = a if a is not None else _i(secrets.token_bytes(NLEN))
        self.A = pow(G, self.a, N)

    def init_body(self):
        return {"a": base64.b64encode(_b(self.A)).decode(), "accountName": self.I.decode(), "protocols": ["s2k", "s2k_fo"]}

    def proof(self, password, protocol, salt, B, iterations):
        """(m1, m2) for the server's salt and public key B (bytes)."""
        p = derive_password(password, protocol, salt, iterations)
        Bn = _i(B)
        if Bn % N == 0:
            raise ValueError("bad server key")
        k = _i(_h(_b(N), _pad(G)))
        u = _i(_h(_pad(self.A), _pad(Bn)))
        x = _i(_h(salt, _h(b":", p)))
        S = pow((Bn - k * pow(G, x, N)) % N, self.a + u * x, N)
        K = _h(_b(S))
        hx = bytes(p1 ^ p2 for p1, p2 in zip(_h(_b(N)), _h(_pad(G))))
        m1 = _h(hx, _h(self.I), salt, _b(self.A), _b(Bn), K)
        m2 = _h(_b(self.A), m1, K)
        return m1, m2


def hashcash(bits, challenge, date=None):
    """Apple's X-Apple-HC proof of work (SHA-1 with `bits` leading zero bits)."""
    date = date or time.strftime("%Y%m%d%H%M%S", time.gmtime())
    n = 0
    while True:
        s = f"1:{bits}:{date}:{challenge}::{n}"
        if _i(hashlib.sha1(s.encode()).digest()) >> (160 - int(bits)) == 0:
            return s
        n += 1


# ── State ─────────────────────────────────────────────────────────────────

class SignInError(Exception):
    """kind: bad_password | locked | rate | repair | no_access | bad_code | code_expired | credentials | error"""

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


class NotSignedIn(Exception):
    pass


BACKOFF_KINDS = ("locked", "rate")
MANUAL_KINDS = ("bad_password", "repair", "no_access", "code_expired", "credentials")


def _state(value=None):
    con = apple.db()
    with con:
        con.execute("create table if not exists cache (kind text, key text, ts real, body text, primary key (kind, key))")
        if value is None:
            row = con.execute("select body from cache where kind='state' and key='adsAuth'").fetchone()
            return json.loads(row[0]) if row else {}
        con.execute("insert or replace into cache values ('state','adsAuth',?,?)", (time.time(), json.dumps(value)))
        return value


def read_keychain(service=SERVICE, account=None, run=subprocess.run):
    """(email, password) from the macOS Keychain, or None if the item isn't there."""
    who = ["-a", account] if account else []
    try:
        attrs = run(["security", "find-generic-password", "-s", service, *who],
                    capture_output=True, text=True, timeout=15)
        if attrs.returncode != 0:
            return None
        m = re.search(r'"acct"<blob>="([^"]*)"', attrs.stdout)
        pw = run(["security", "find-generic-password", "-s", service, *who, "-w"],
                 capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        raise SignInError("credentials", "The Keychain didn't answer (it may be asking for permission on this Mac's screen).")
    if not m or pw.returncode != 0 or not pw.stdout.strip("\n"):
        return None
    return m.group(1), pw.stdout.rstrip("\n")


class Vault:
    """Where "Connect Apple Ads" keeps the password: the macOS Keychain (service
    ASO_DESK_KEYCHAIN_SERVICE, one item), else a chmod-600 file in the data dir.
    `run` is subprocess.run; tests pass a fake, so they never touch a real Keychain."""

    def __init__(self, service=None, file=None, run=subprocess.run, keychain=None):
        self.service = service or SERVICE
        self.file = Path(file or PASSWORD_STORE)
        self.run = run
        self.keychain = shutil.which("security") is not None if keychain is None else keychain

    @staticmethod
    def _q(v):  # a double-quoted argument for `security -i`
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def save(self, apple_id, password):
        """Returns where it went: "keychain" or "file"."""
        if self.keychain:
            self.delete()
            # The command goes in on stdin, so the password is never in a process's arguments.
            cmd = f"add-generic-password -U -s {self._q(self.service)} -a {self._q(apple_id)} -w {self._q(password)}\n"
            try:
                self.run(["security", "-i"], input=cmd, capture_output=True, text=True, timeout=15)
                got = read_keychain(self.service, apple_id, run=self.run)
            except subprocess.TimeoutExpired:
                got = None
            if not got or got[1] != password:
                raise SignInError("credentials", "Couldn't save the password in the Keychain "
                                                 "(it may be asking for permission on this Mac's screen).")
            return "keychain"
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(password)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.file)
        return "file"

    def read(self):
        """The password from the data-dir file (off macOS), or None."""
        try:
            if self.file.stat().st_mode & 0o077:
                raise SignInError("credentials", f"The password file can be read by others. Run: chmod 600 {self.file}")
            return self.file.read_text() or None
        except FileNotFoundError:
            return None

    def delete(self):
        """Delete every saved password of the desk's. True if one was there."""
        removed = False
        if self.keychain:
            for _ in range(10):  # one item per account; there is normally one
                try:
                    r = self.run(["security", "delete-generic-password", "-s", self.service],
                                 capture_output=True, text=True, timeout=15)
                except subprocess.TimeoutExpired:
                    break
                if r.returncode != 0:
                    break
                removed = True
        try:
            self.file.unlink()
            removed = True
        except FileNotFoundError:
            pass
        return removed


def saved_apple_id():
    """The Apple ID saved by "Connect Apple Ads", if any (not a secret)."""
    try:
        return _state().get("appleId")
    except sqlite3.Error:
        return None


def read_credentials(vault=None):
    """(email, password) for the desk's Apple ID, or None when none is set up.
    In order: a password file (ASO_DESK_APPLE_PASSWORD_FILE, must be chmod 600,
    with ASO_DESK_APPLE_ID), then what "Connect Apple Ads" saved: the macOS
    Keychain (service ASO_DESK_KEYCHAIN_SERVICE), or off macOS the data-dir file."""
    email = config.APPLE_ID
    if config.PASSWORD_FILE:
        f = Path(config.PASSWORD_FILE).expanduser()
        if not f.exists():
            return None
        if f.stat().st_mode & 0o077:
            raise SignInError("credentials", f"The password file can be read by others. Run: chmod 600 {f}")
        pw = f.read_text().strip("\n")
        return (email, pw) if email and pw else None
    vault = vault or Vault()
    email = saved_apple_id() or email
    if vault.keychain:
        return read_keychain(vault.service, email, run=vault.run)
    pw = vault.read()
    return (email, pw) if email and pw else None


CODE_MSG = "Apple Ads sent a 2FA code. Open ASO desk and type it in within 15 minutes."


def notify_code_needed(log=print):
    """Tell you a 2FA code is waiting: a macOS notification, and a POST of a plain
    line to the notification URL (Settings, else ASO_DESK_NOTIFY_URL; ntfy or any webhook) when set. In the background;
    failures are logged without the URL (it may hold a private topic)."""
    def send():
        if shutil.which("osascript") and not config.OFFLINE:
            try:
                subprocess.run(["osascript", "-e", f'display notification "{CODE_MSG}" with title "ASO desk"'],
                               capture_output=True, timeout=15)
            except (OSError, subprocess.TimeoutExpired) as e:
                log(f"apple ads: macOS notification failed ({type(e).__name__})")
        url = (apple.cached_only("state", "settings") or {}).get("notifyUrl") or config.NOTIFY_URL  # set in the app, else env
        if url and url.lower().startswith(("https://", "http://")):
            try:
                req = urllib.request.Request(url, data=CODE_MSG.encode(), method="POST",
                                             headers={"Title": "ASO desk", "Content-Type": "text/plain; charset=utf-8"})
                urllib.request.urlopen(req, timeout=15).close()
            except Exception as e:  # noqa: BLE001
                log(f"apple ads: notify URL failed ({type(e).__name__})")
        elif url:
            log("apple ads: the notification URL must start with http:// or https://")
    threading.Thread(target=send, daemon=True).start()


def context_app_id():
    """The app id Apple Ads' popularity query is sent with (the number doesn't
    depend on it): ASO_DESK_ADS_APP_ID, else the first app the desk tracks,
    else the first rival."""
    if config.ADS_APP_ID:
        return config.ADS_APP_ID
    try:
        con = apple.db()
        row = (con.execute("select id from apps order by added, rowid limit 1").fetchone()
               or con.execute("select rival_id from rivals order by rowid limit 1").fetchone())
    except sqlite3.OperationalError:
        return None
    return row[0] if row else None


def _errors(r):
    try:
        body = r.json()
    except ValueError:
        return [], {}
    if not isinstance(body, dict):
        return [], {}
    errs = body.get("serviceErrors") or body.get("service_errors") or []
    return [str(e.get("code", "")) for e in errs if isinstance(e, dict)], body


def classify(r):
    """A failed idmsa answer as a SignInError with a plain-English reason."""
    codes, body = _errors(r)
    s = r.status_code
    if s == 429 or s == 503 or "-20209" in codes or "-20283" in codes or "-29004" in codes:
        kind = "locked" if "-20209" in codes or "-20283" in codes else "rate"
        return SignInError(kind, "Apple says too many tries (or the Apple ID is locked) and asked us to wait."
                           if kind == "locked" else f"Apple asked us to slow down (HTTP {s}).")
    if s == 401 and ("-20101" in codes or not codes):
        return SignInError("bad_password", "Apple rejected the Apple ID's email or password.")
    if s == 403:
        return SignInError("locked", "Apple refused the sign-in (HTTP 403); this usually means too many tries.")
    return SignInError("error", f"Apple answered HTTP {s}" + (f" ({', '.join(codes)})" if codes else "") + ".")


def _plain_time(ts):
    return time.strftime("%a %H:%M", time.localtime(ts)) if ts else None


# ── The signed-in session ────────────────────────────────────────────────

class AppleAds:
    def __init__(self, owner=False, http=None, credentials=read_credentials, session_file=SESSION_FILE,
                 state=_state, clock=time.time, sleep=time.sleep, log=print, app_id=context_app_id,
                 vault=None, notify=notify_code_needed, after_sign_in=None):
        self.owner = owner
        self.vault = vault or Vault()
        self.notify = notify
        self.after_sign_in = after_sign_in  # called once signed in (the service finds the Apple Ads orgs)
        self.signin_thread = None
        self.http = http or requests.Session()
        self.http.headers.update({"User-Agent": UA})
        self.credentials = credentials
        self.app_id = app_id
        self.file = Path(session_file)
        self._state = state
        self.now = clock
        self.sleep = sleep
        self.log = log
        self.lock = threading.RLock()
        self.pending = None  # a 2FA in progress: {scnt, sid, via, phoneId, since}
        self._last_req = 0.0
        self._loaded_mtime = None
        self.thread = None

    # persistence --------------------------------------------------------
    def st(self):
        return self._state() or {}

    def put(self, **kv):
        if not self.owner:
            return
        s = self.st()
        s.update(kv)
        self._state(s)
        return s

    def _save_secrets(self):
        if not self.owner:
            return
        data = {"cookies": [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                             "expires": c.expires, "secure": c.secure} for c in self.http.cookies],
                "pending": self.pending}
        tmp = self.file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.file)
        self._loaded_mtime = self.file.stat().st_mtime

    def _load_secrets(self):
        try:
            mtime = self.file.stat().st_mtime
        except FileNotFoundError:
            return False
        if mtime == self._loaded_mtime:
            return True
        data = json.loads(self.file.read_text())
        self.http.cookies.clear()
        for c in data.get("cookies", []):
            self.http.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"],
                                  expires=c.get("expires"), secure=c.get("secure", False))
        self.pending = data.get("pending")
        self._loaded_mtime = mtime
        return True

    # requests -----------------------------------------------------------
    def _pace(self):
        wait = REQ_GAP - (self.now() - self._last_req)
        if wait > 0:
            self.sleep(wait)
        self._last_req = self.now()

    def _auth_headers(self):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/javascript, */*; q=0.01",
             "X-Apple-Widget-Key": WIDGET, "X-Requested-With": "XMLHttpRequest",
             "Origin": "https://idmsa.apple.com", "Referer": "https://idmsa.apple.com/"}
        if self.pending:
            h.update({"scnt": self.pending["scnt"], "X-Apple-ID-Session-Id": self.pending["sid"], "X-Apple-Domain-Id": "3"})
        return h

    def _keep_session_headers(self, r):
        if self.pending is not None:
            self.pending["scnt"] = r.headers.get("scnt") or self.pending["scnt"]
            self.pending["sid"] = r.headers.get("X-Apple-ID-Session-Id") or self.pending["sid"]

    # status ---------------------------------------------------------------
    def status(self):
        """What the desk page shows. No secrets."""
        s = self.st()
        out = {k: s.get(k) for k in ("status", "reason", "retryAt", "signedInAt", "lastOk", "codeVia", "codeHint",
                                     "codeSince", "codeError", "sessions")}
        out["status"] = out["status"] or "signed_out"
        out["attemptsToday"] = len([t for t in s.get("attempts", []) if t > self.now() - 24 * HOUR])
        out["backoffUntil"] = s.get("backoffUntil") if (s.get("backoffUntil") or 0) > self.now() else None
        out["canSignInNow"] = self.manual_block() is None
        out["signInBlock"] = self.manual_block()
        out["appleId"] = s.get("appleId") or config.APPLE_ID  # an email, not a secret
        out["connectedInApp"] = bool(s.get("appleId"))
        out["codeNeeded"] = out["status"] == "code_needed"
        return out

    def signed_in(self):
        return self.st().get("status") == "signed_in"

    # policy ---------------------------------------------------------------
    def _common_block(self, s):
        now = self.now()
        if (s.get("backoffUntil") or 0) > now:
            return f"Apple asked us to wait; next try after {_plain_time(s['backoffUntil'])}."
        recent = sorted(t for t in s.get("attempts", []) if t > now - 24 * HOUR)
        if len(recent) >= MAX_PER_DAY:
            return f"Already {MAX_PER_DAY} sign-ins in 24 hours; next possible {_plain_time(recent[0] + 24 * HOUR)}."
        if s.get("status") in ("signing_in", "code_needed"):
            return "A sign-in is already in progress."
        return None

    def manual_block(self):
        return self._common_block(self.st())

    def auto_retry_at(self, s=None):
        """When an automatic sign-in is next allowed (epoch), or None if only you can start one."""
        s = s or self.st()
        if s.get("manualOnly"):
            return None
        now = self.now()
        recent = sorted(t for t in s.get("attempts", []) if t > now - 24 * HOUR)
        at = max([now, (s.get("backoffUntil") or 0), (recent[-1] + MIN_GAP) if recent else 0,
                  (recent[-MAX_PER_DAY] + 24 * HOUR) if len(recent) >= MAX_PER_DAY else 0])
        return at

    # sign-in --------------------------------------------------------------
    def sign_in(self, manual=False):
        """One sign-in attempt, if the rules allow it. Returns the status."""
        with self.lock:
            s = self.st()
            if s.get("status") in ("signing_in", "code_needed"):
                return self.status()
            block = self._common_block(s)
            if block is None and not manual:
                at = self.auto_retry_at(s)
                if at is None or at > self.now():
                    block = "not yet"
            if block:
                return self.status()
            try:
                creds = self.credentials()
            except SignInError as e:
                return self._failed(e)
            if not creds:
                self.put(status="no_account", reason="No Apple ID set up yet. Connect Apple Ads in the app "
                                                   "(or see \"Apple Ads sign-in\" in the README).",
                         retryAt=None)
                return self.status()
            if config.OFFLINE:
                self.put(status="signed_out", reason="Offline mode (ASO_DESK_OFFLINE=1): no sign-in.", retryAt=None)
                return self.status()
            if not self.app_id():
                self.put(status="no_account", reason="Add an app first (or set ASO_DESK_ADS_APP_ID): "
                                                     "Apple Ads reads popularity in the context of an app.", retryAt=None)
                return self.status()
            attempts = [t for t in s.get("attempts", []) if t > self.now() - 24 * HOUR] + [self.now()]
            self.put(status="signing_in", reason=None, attempts=attempts, manualOnly=False, codeError=None)
            self.log("apple ads: signing in")
            try:
                self._srp(*creds)
            except SignInError as e:
                return self._failed(e)
            except requests.RequestException as e:
                return self._failed(SignInError("error", f"Couldn't reach Apple ({type(e).__name__})."))
            return self.status()

    def _srp(self, email, password):
        self.pending = None
        h = self._auth_headers()
        self._pace()
        r = self.http.get(f"{AUTH}/signin", params={"widgetKey": WIDGET}, headers={"Accept": "text/html"}, timeout=30)
        if r.status_code in (403, 429, 503):
            raise classify(r)
        bits, chal = r.headers.get("X-Apple-HC-Bits"), r.headers.get("X-Apple-HC-Challenge")
        if bits and chal:
            h["X-Apple-HC"] = hashcash(bits, chal)
        client = SRPClient(email)
        self._pace()
        r = self.http.post(f"{AUTH}/signin/init", json=client.init_body(), headers=h, timeout=30)
        if r.status_code != 200:
            raise classify(r)
        d = r.json()
        m1, m2 = client.proof(password, d["protocol"], base64.b64decode(d["salt"]), base64.b64decode(d["b"]), d["iteration"])
        self._pace()
        r = self.http.post(f"{AUTH}/signin/complete", params={"isRememberMeEnabled": "true"}, headers=h, timeout=30,
                           json={"accountName": email, "m1": base64.b64encode(m1).decode(),
                                 "m2": base64.b64encode(m2).decode(), "c": d["c"], "rememberMe": True})
        if r.status_code == 200:
            return self._finish()
        if r.status_code == 409:
            return self._start_2fa(r)
        if r.status_code == 412:
            return self._repair(r)
        raise classify(r)

    def _start_2fa(self, r):
        self.pending = {"scnt": r.headers.get("scnt", ""), "sid": r.headers.get("X-Apple-ID-Session-Id", ""),
                        "via": "device", "phoneId": None, "since": self.now()}
        self._pace()
        opts = self.http.get(AUTH, headers=self._auth_headers(), timeout=30)
        self._keep_session_headers(opts)
        if opts.status_code not in (200, 201):
            self.pending = None
            raise classify(opts)
        o = opts.json()
        sc = o.get("securityCode") or {}
        if sc.get("tooManyCodesSent") or sc.get("tooManyCodesValidated") or sc.get("securityCodeLocked"):
            self.pending = None
            raise SignInError("rate", "Apple says too many codes were sent or tried; it wants us to wait.")
        phones = o.get("trustedPhoneNumbers") or []
        hint = "your Apple devices"
        if o.get("noTrustedDevices") and phones:
            phone = phones[0]
            self.pending.update(via="sms", phoneId=phone.get("id"))
            hint = f"the phone number {phone.get('numberWithDialCode') or phone.get('obfuscatedNumber') or ''}".strip()
            if len(phones) > 1:  # with one number Apple has already texted it; with several we pick the first
                self._pace()
                p = self.http.put(f"{AUTH}/verify/phone", headers=self._auth_headers(), timeout=30,
                                  json={"phoneNumber": {"id": phone.get("id")}, "mode": "sms"})
                self._keep_session_headers(p)
                if p.status_code not in (200, 202):
                    self.pending = None
                    raise classify(p)
        elif o.get("noTrustedDevices"):
            self.pending = None
            raise SignInError("repair", "This Apple ID has no trusted phone or device for codes. Add one at account.apple.com.")
        self._save_secrets()
        self.put(status="code_needed", reason=None, codeVia=self.pending["via"], codeHint=hint,
                 codeSince=self.pending["since"], codeError=None, retryAt=None)
        self.log("apple ads: 2FA code needed")
        self._notify_once()

    def _notify_once(self):
        """One notification per code request, never repeated (also across restarts)."""
        since = (self.pending or {}).get("since")
        if not since or self.st().get("codeNotified") == since:
            return
        self.put(codeNotified=since)
        try:
            self.notify(self.log)
        except Exception as e:  # noqa: BLE001
            self.log(f"apple ads: notification failed ({type(e).__name__})")

    def _repair(self, r):
        """412: Apple wants the account owner to confirm something. Try the
        browser's "continue" once; otherwise you have to sign in by hand."""
        self.pending = {"scnt": r.headers.get("scnt", ""), "sid": r.headers.get("X-Apple-ID-Session-Id", ""),
                        "via": None, "phoneId": None, "since": self.now()}
        h = self._auth_headers()
        if r.headers.get("X-Apple-Repair-Session-Token"):
            h["X-Apple-Repair-Session-Token"] = r.headers["X-Apple-Repair-Session-Token"]
        self._pace()
        rr = self.http.post(f"{AUTH}/repair/complete", json={}, headers=h, timeout=30)
        self.pending = None
        if rr.status_code in (200, 204):
            return self._finish()
        raise SignInError("repair", "Apple wants this Apple ID's owner to finish a step first. Sign in once at "
                                    "ads.apple.com in a browser with the desk's Apple ID, then click Sign in now.")

    def submit_code(self, code):
        """You typed the 2FA code. Returns the status."""
        code = re.sub(r"\D", "", str(code or ""))
        if len(code) != 6:
            raise ValueError("The code has 6 digits.")
        with self.lock:
            self._load_secrets()
            if self.st().get("status") != "code_needed" or not self.pending:
                raise ValueError("No code is being waited for.")
            if self.now() - self.pending["since"] > CODE_TTL:
                return self._failed(SignInError("code_expired", "The code wasn't entered within 15 minutes."))
            try:
                self._pace()
                if self.pending["via"] == "sms":
                    r = self.http.post(f"{AUTH}/verify/phone/securitycode", headers=self._auth_headers(), timeout=30,
                                       json={"securityCode": {"code": code}, "phoneNumber": {"id": self.pending["phoneId"]},
                                             "mode": "sms"})
                else:
                    r = self.http.post(f"{AUTH}/verify/trusteddevice/securitycode", headers=self._auth_headers(),
                                       json={"securityCode": {"code": code}}, timeout=30)
                self._keep_session_headers(r)
                if r.status_code == 400:
                    tries = self.st().get("codeTries", 0) + 1
                    if tries >= 3:
                        self.pending = None
                        self._save_secrets()
                        return self._failed(SignInError("code_expired", "Three wrong codes. Click Sign in now for a new one."))
                    self.put(codeError="That code didn't work. Check it and try again.", codeTries=tries)
                    return self.status()
                if r.status_code not in (200, 204):
                    self.pending = None
                    self._save_secrets()
                    err = classify(r)
                    if err.kind in ("bad_password", "error"):
                        err = SignInError("code_expired", "Apple no longer accepts codes for this sign-in. Click Sign in now for a new one.")
                    return self._failed(err)
                self._pace()
                t = self.http.get(f"{AUTH}/2sv/trust", headers=self._auth_headers(), timeout=30)  # "trust this browser"
                self.pending = None
                if t.status_code not in (200, 204):
                    self.log(f"apple ads: trust step answered {t.status_code}")
                self._finish()
            except SignInError as e:
                return self._failed(e)
            except requests.RequestException as e:
                return self._failed(SignInError("error", f"Couldn't reach Apple ({type(e).__name__})."))
            return self.status()

    def _finish(self):
        """Signed in at Apple: open the Apple Ads web app, then prove it works."""
        self.pending = None
        self._pace()
        r = self.http.get(f"{ADS}/cm/app", timeout=30, headers={"Accept": "text/html"})
        if "idmsa.apple.com" in (r.url or "") or r.status_code >= 400:
            raise SignInError("no_access", "Signed in, but Apple Ads didn't open for this Apple ID. "
                                           "Has it accepted the invitation to the Apple Ads account?")
        ok = self._check()
        if not ok:
            raise SignInError("no_access", "Signed in, but Apple Ads refused the popularity read for this Apple ID.")
        now = self.now()
        self._save_secrets()
        self.put(status="signed_in", reason=None, signedInAt=now, lastOk=now, lastCheck=now, retryAt=None,
                 codeVia=None, codeHint=None, codeSince=None, codeError=None, codeTries=0, manualOnly=False)
        self.log("apple ads: signed in")
        if self.after_sign_in:
            try:
                self.after_sign_in()
            except Exception as e:  # noqa: BLE001
                self.log(f"apple ads: after sign-in step failed ({type(e).__name__})")

    def _failed(self, e):
        now = self.now()
        kv = {"status": "failed", "reason": str(e), "codeVia": None, "codeHint": None, "codeSince": None,
              "codeError": None, "codeTries": 0, "manualOnly": e.kind in MANUAL_KINDS}
        if e.kind in BACKOFF_KINDS:
            kv["backoffUntil"] = now + BACKOFF
        self.pending = None
        self._save_secrets()
        s = self.put(**kv) or {}
        self.put(retryAt=self.auto_retry_at(s))
        self.log(f"apple ads: sign-in failed ({e.kind})")
        return self.status()

    # reads ----------------------------------------------------------------
    def _graphql(self, terms, storefront):
        self._pace()
        return self.http.post(GRAPHQL, timeout=60, allow_redirects=False,
                              headers={"Accept": "application/json, text/plain, */*", "Content-Type": "application/json",
                                       "Origin": ADS, "Referer": f"{ADS}/cm/app"},
                              json={"operationName": "getKeywordPopularitiesGql", "query": POP_QUERY,
                                    "variables": {"adamId": str(self.app_id()), "storefronts": [storefront.upper()],
                                                  "keywordTerms": list(terms)}})

    @staticmethod
    def _parse(r):
        """(True, items) when signed in, (False, None) when the session is gone, (None, None) on other trouble."""
        if r.status_code in (401, 403) or (300 <= r.status_code < 400 and "idmsa" in r.headers.get("Location", "")):
            return False, None
        if r.status_code != 200:
            return None, None
        try:
            body = r.json()
        except ValueError:
            return (False, None) if "idmsa" in r.text else (None, None)
        errs = json.dumps(body.get("errors") or "").lower()
        if "unauth" in errs or "not authorized" in errs or "login" in errs:
            return False, None
        items = ((body.get("data") or {}).get("recommendationV2") or {}).get("getKeywordPopularities")
        if items is None:
            return None, None
        return True, items

    def _check(self):
        ok, _ = self._parse(self._graphql(["app"], "us"))
        return ok

    def popularities(self, terms, store="us"):
        """{term: popularity} for up to any number of terms in one store.
        Raises NotSignedIn without a working session."""
        terms = list(dict.fromkeys(" ".join(t.lower().split()) for t in terms if t and t.strip()))
        if config.OFFLINE:
            raise NotSignedIn("offline mode (ASO_DESK_OFFLINE=1)")
        if not self.app_id():
            raise NotSignedIn("no app to read Apple Ads popularity with (add one, or set ASO_DESK_ADS_APP_ID)")
        with self.lock:
            if not self.owner:
                self._load_secrets()
                if self.st().get("status") != "signed_in":
                    raise NotSignedIn("Apple Ads isn't signed in")
            elif not self.signed_in():
                raise NotSignedIn("Apple Ads isn't signed in")
            out = {}
            for k in range(0, len(terms), CHUNK):
                chunk = terms[k:k + CHUNK]
                try:
                    ok, items = self._parse(self._graphql(chunk, store))
                except requests.RequestException as e:
                    raise NotSignedIn(f"couldn't reach Apple Ads ({type(e).__name__})")
                if ok is False:
                    self._ended()
                    raise NotSignedIn("the Apple Ads session ended")
                if ok is None:
                    raise NotSignedIn("Apple Ads gave an unexpected answer")
                for it in items:
                    name, pop = " ".join(str(it.get("name") or "").lower().split()), it.get("popularity")
                    if name in chunk and isinstance(pop, int):
                        out[name] = pop
            if self.owner:
                self.put(lastOk=self.now())
                self._save_secrets()
            return out

    def _ended(self):
        """The session stopped working: note how long it lasted, then sign in again if allowed."""
        if not self.owner:
            return
        s = self.st()
        if s.get("status") != "signed_in":
            return
        now = self.now()
        sessions = (s.get("sessions") or [])[-9:] + [{"start": s.get("signedInAt"), "lastOk": s.get("lastOk"), "end": now}]
        self.put(status="signed_out", reason="The Apple Ads session ended.", sessions=sessions)
        self.put(retryAt=self.auto_retry_at())
        self.log(f"apple ads: session ended (signed in {_plain_time(s.get('signedInAt'))}, "
                 f"last good read {_plain_time(s.get('lastOk'))})")

    # background -----------------------------------------------------------
    def tick(self):
        """Called every minute by the service: keep the session warm, notice
        when it ends, sign in again when the rules allow."""
        with self.lock:
            s = self.st()
            now = self.now()
            st = s.get("status")
            if st == "code_needed":
                if not self.pending or now - (s.get("codeSince") or 0) > CODE_TTL:
                    self._failed(SignInError("code_expired", "The code wasn't entered within 15 minutes. "
                                                             "Click Sign in now for a new one."))
                return
            if st == "signed_in":
                if now - (s.get("lastCheck") or 0) >= KEEPALIVE:
                    try:
                        ok = self._check()
                    except requests.RequestException:
                        ok = None
                    self.put(lastCheck=now)
                    if ok:
                        self.put(lastOk=now)
                        self._save_secrets()
                    elif ok is False:
                        self._ended()
                if self.st().get("status") == "signed_in":
                    return
            if st == "signing_in":  # interrupted by a restart
                self.put(status="signed_out", reason="A sign-in was interrupted.")
        self.sign_in(manual=False)

    def start(self):
        """The service's start: reuse a saved session or sign in, then keep it."""
        with self.lock:
            self._load_secrets()
            s = self.st()
            if s.get("status") in ("signing_in",):
                self.put(status="signed_out", reason="A sign-in was interrupted.")
            if s.get("status") == "code_needed" and not self.pending:
                self.put(status="signed_out", reason=None)
            if any(c.domain.endswith("apple.com") for c in self.http.cookies) and s.get("status") == "signed_in":
                self.put(lastCheck=0)  # check at the first tick
            elif s.get("status") == "signed_in":
                self.put(status="signed_out", reason="No saved session.")
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 (keep the keeper alive)
                self.log(f"apple ads: keeper error {type(e).__name__}")
            time.sleep(60)

    def sign_in_now(self):
        """"Sign in now" from the page: runs in the background, the page polls the status."""
        block = self.manual_block()
        if block:
            raise ValueError(block)
        self.signin_thread = threading.Thread(target=self.sign_in, kwargs={"manual": True}, daemon=True)
        self.signin_thread.start()
        return {**self.status(), "status": "signing_in"}

    # connect / disconnect (from the app) -----------------------------------
    def _forget_session(self):
        self.pending = None
        self.http.cookies.clear()
        for f in (self.file, self.file.with_suffix(".tmp")):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
        self._loaded_mtime = None

    def connect(self, apple_id, password):
        """Save the Apple ID's password (Keychain, or a chmod-600 file off macOS),
        drop any old session, then start the usual sign-in (which may ask for a
        2FA code). The sign-in limits still apply: if one blocks, the password
        is saved and signInBlock says when. Never returns or logs the password."""
        apple_id = (apple_id or "").strip()
        if not re.fullmatch(r"[^@\s\"]+@[^@\s\"]+\.[^@\s\"]+", apple_id):
            raise ValueError("Type the Apple ID's email address.")
        if not isinstance(password, str) or not password or len(password) > 256 or re.search(r"[\x00-\x1f]", password):
            raise ValueError("Type the Apple ID's password.")
        if config.PASSWORD_FILE:
            raise ValueError("ASO_DESK_APPLE_PASSWORD_FILE is set, so the desk reads the password from that file. "
                             "Remove the setting to connect from the app.")
        if not self.owner:
            raise ValueError("Only the desk service can connect Apple Ads.")
        with self.lock:
            where = self.vault.save(apple_id, password)
            self._forget_session()
            self.put(appleId=apple_id, status="signed_out", reason=None, retryAt=None, manualOnly=False,
                     codeVia=None, codeHint=None, codeSince=None, codeError=None, codeTries=0)
            self.log(f"apple ads: password saved ({where})")
        if self.manual_block() is None:
            return {**self.sign_in_now(), "savedTo": where}
        return {**self.status(), "savedTo": where}

    def disconnect(self):
        """Delete the saved password and the session, and reset the sign-in state.
        Keeps the record of recent sign-in attempts and any wait Apple asked
        for, so disconnecting never loosens the limits."""
        if not self.owner:
            raise ValueError("Only the desk service can disconnect Apple Ads.")
        with self.lock:
            removed = self.vault.delete()
            self._forget_session()
            s = self.st()
            keep = {k: s[k] for k in ("attempts", "backoffUntil", "sessions") if k in s}
            self._state({**keep, "status": "no_account", "reason": "Disconnected. Connect Apple Ads to sign in again."})
            self.log("apple ads: disconnected")
        out = {**self.status(), "removedPassword": removed}
        if config.PASSWORD_FILE:
            out["note"] = "ASO_DESK_APPLE_PASSWORD_FILE is still set; that file was left alone."
        return out


_shared = None


def shared(owner=False):
    """This process's AppleAds (the service creates it with owner=True first)."""
    global _shared
    if _shared is None:
        _shared = AppleAds(owner=owner)
    return _shared
