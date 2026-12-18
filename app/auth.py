"""Team logins: user accounts, passwords and sessions, kept in the store's key/value table.

* The first account is made on the setup page, which only answers on this PC (not through the
  tunnel), and is the admin. The admin adds teammates up to the user limit they set.
* Passwords: PBKDF2-SHA256, 200k rounds, random salt. Sessions: a signed token in an HttpOnly
  cookie (user, expiry, HMAC). Nothing has to be stored for it, so a login survives a restart
  of a server without a database (Render). The key comes from SESSION_SECRET, else from the
  admin password + Databento key in the environment, else a random key kept in the store.
  Changing a password, switching a user off or deleting them ends their sessions.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

SESSION_DAYS = 30
NAME_RE = re.compile(r"^[a-z0-9_]{2,20}$")
ROUNDS = 200_000


def _hash(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), ROUNDS).hex()


def _tok(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.cache: dict[str, tuple[str, float]] = {}      # token hash -> (user, expiry)
        self.fails: dict[str, list[float]] = {}             # ip -> recent failed logins

    # ------------------------------------------------------------ storage
    def _secret(self) -> bytes:
        if getattr(self, "_key", None):
            return self._key
        env = os.getenv("SESSION_SECRET") or ""
        if not env and os.getenv("ADMIN_PASSWORD"):
            env = "edge|" + os.getenv("ADMIN_PASSWORD", "") + "|" + os.getenv("DATABENTO_API_KEY", "")
        if not env:
            env = self.store.get_kv("auth:secret") or ""
            if not env:
                env = secrets.token_hex(32)
                self.store.set_kv("auth:secret", env)
        self._key = hashlib.sha256(env.encode()).digest()
        return self._key

    def _sign(self, name: str, exp: int, ver: int) -> str:
        return hmac.new(self._secret(), f"{name}.{exp}.{ver}".encode(), hashlib.sha256).hexdigest()[:40]

    def users(self) -> dict:
        try:
            return json.loads(self.store.get_kv("auth:users") or "{}")
        except ValueError:
            return {}

    def _save(self, users: dict):
        self.store.set_kv("auth:users", json.dumps(users))
        self.store.flush()

    def settings(self) -> dict:
        try:
            s = json.loads(self.store.get_kv("auth:settings") or "{}")
        except ValueError:
            s = {}
        s.setdefault("user_limit", 5)
        return s

    def set_limit(self, n: int):
        s = self.settings()
        s["user_limit"] = max(1, min(100, int(n)))
        self.store.set_kv("auth:settings", json.dumps(s))

    def has_users(self) -> bool:
        return bool(self.users())

    # ------------------------------------------------------------ accounts
    @staticmethod
    def clean_name(name: str) -> str:
        return (name or "").strip().lower()

    def create(self, name: str, pw: str, role: str = "user", team_edit: bool = True) -> str | None:
        """Returns an error message, or None when the account was made."""
        name = self.clean_name(name)
        if not NAME_RE.match(name):
            return "Username: 2-20 characters, letters, digits or _"
        if len(pw or "") < 8:
            return "Password: at least 8 characters"
        with self.lock:
            users = self.users()
            if name in users:
                return "That username is taken"
            if role != "admin" and sum(1 for u in users.values() if u.get("role") != "admin") >= self.settings()["user_limit"]:
                return f"User limit reached ({self.settings()['user_limit']}). Raise the limit or remove a user first."
            salt = secrets.token_hex(16)
            users[name] = {"salt": salt, "hash": _hash(pw, salt), "role": role, "active": True,
                           "team_edit": bool(team_edit), "created": int(time.time())}
            self._save(users)
        return None

    def update(self, name: str, **kw) -> str | None:
        with self.lock:
            users = self.users()
            u = users.get(name)
            if not u:
                return "No such user"
            if "password" in kw and kw["password"] is not None:
                if len(kw["password"]) < 8:
                    return "Password: at least 8 characters"
                u["salt"] = secrets.token_hex(16)
                u["hash"] = _hash(kw["password"], u["salt"])
                self.drop_user_sessions(name, users)
            for k in ("active", "team_edit"):
                if k in kw and kw[k] is not None:
                    u[k] = bool(kw[k])
            if u.get("role") == "admin":
                u["active"] = True                       # the admin can never lock themself out
            elif not u["active"]:
                self.drop_user_sessions(name, users)
            self._save(users)
        return None

    def delete(self, name: str) -> str | None:
        with self.lock:
            users = self.users()
            if name not in users:
                return "No such user"
            if users[name].get("role") == "admin":
                return "The admin account can't be deleted"
            users.pop(name)
            self._save(users)
            self.drop_user_sessions(name)
        return None

    def public(self) -> list[dict]:
        return [{"name": n, "role": u.get("role", "user"), "active": u.get("active", True),
                 "team_edit": u.get("team_edit", True), "created": u.get("created")}
                for n, u in sorted(self.users().items())]

    def info(self, name: str) -> dict | None:
        u = self.users().get(name)
        if not u:
            return None
        return {"user": name, "role": u.get("role", "user"), "active": u.get("active", True),
                "team_edit": u.get("role") == "admin" or u.get("team_edit", True)}

    # ------------------------------------------------------------ login / sessions
    def too_many(self, ip: str) -> bool:
        now = time.time()
        f = self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < 600]
        return len(f) >= 8

    def login(self, name: str, pw: str, ip: str) -> tuple[str | None, str]:
        if self.too_many(ip):
            return None, "Too many failed logins. Wait 10 minutes."
        name = self.clean_name(name)
        u = self.users().get(name)
        ok = bool(u) and hmac.compare_digest(_hash(pw or "", u["salt"]), u["hash"])
        if not ok:
            self.fails.setdefault(ip, []).append(time.time())
            return None, "Wrong username or password"
        if not u.get("active", True):
            return None, "This account is switched off. Ask the admin."
        exp = int(time.time() + SESSION_DAYS * 86400)
        return f"v2.{name}.{exp}.{self._sign(name, exp, int(u.get('sess_ver', 0)))}", ""

    def user_for(self, token: str | None) -> dict | None:
        if not token:
            return None
        if token.startswith("v2."):
            return self._user_v2(token)
        h = _tok(token)
        hit = self.cache.get(h)
        if hit is None:
            try:
                d = json.loads(self.store.get_kv(f"auth:sess:{h}") or "null")
            except ValueError:
                d = None
            if not d:
                return None
            hit = self.cache[h] = (d["user"], d["exp"])
        name, exp = hit
        if exp < time.time():
            self.logout(token)
            return None
        info = self.info(name)
        if not info or not info["active"]:
            return None
        return info

    def _user_v2(self, token: str) -> dict | None:
        try:
            _, name, exp, sig = token.split(".", 3)
            exp = int(exp)
        except ValueError:
            return None
        if exp < time.time() or _tok(token) in self.revoked:
            return None
        u = self.users().get(name)
        if not u or not hmac.compare_digest(sig, self._sign(name, exp, int(u.get("sess_ver", 0)))):
            return None
        info = self.info(name)
        return info if info and info["active"] else None

    @property
    def revoked(self) -> set:
        if getattr(self, "_revoked", None) is None:
            try:
                self._revoked = set(json.loads(self.store.get_kv("auth:revoked") or "[]"))
            except ValueError:
                self._revoked = set()
        return self._revoked

    def logout(self, token: str | None):
        if not token:
            return
        if token.startswith("v2."):
            self.revoked.add(_tok(token))
            self.store.set_kv("auth:revoked", json.dumps(sorted(self.revoked)[-2000:]))
            return
        h = _tok(token)
        self.cache.pop(h, None)
        self.store._write("DELETE FROM kv WHERE k=?", (f"auth:sess:{h}",))

    def drop_user_sessions(self, name: str, users: dict | None = None):
        # signed sessions: bump the user's session version. With `users` given the caller
        # saves them; a deleted user simply no longer passes the check.
        own = users is None
        users = self.users() if own else users
        if name in users:
            users[name]["sess_ver"] = int(users[name].get("sess_ver", 0)) + 1
            if own:
                self._save(users)
        for h, (u, _) in list(self.cache.items()):
            if u == name:
                self.cache.pop(h, None)
        for r in self.store._query("SELECT k, v FROM kv WHERE k LIKE 'auth:sess:%'"):
            try:
                if json.loads(r["v"]).get("user") == name:
                    self.store._write("DELETE FROM kv WHERE k=?", (r["k"],))
            except ValueError:
                pass
