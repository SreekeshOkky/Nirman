import csv
import io
import json
import os
import re

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_ANON_KEY", "anon")
os.environ.setdefault("SUPABASE_SECRET_KEY", "secret")

import pytest
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from api.config import get_settings
from api.features import FEATURE_AUDIT_LOG, DEFAULT_FEATURES, get_features, is_enabled
from api.main import app


def test_health_endpoint():
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "nirmanam-api"}


def test_protected_route_requires_bearer_token():
    response = TestClient(app).get("/api/me")

    assert response.status_code == 401


def test_feature_routes_are_registered():
    paths = {route.path for route in app.routes}

    assert "/api/sites/{site_id}/members/invite" in paths
    assert "/api/invitations/{token}/accept" in paths
    assert "/api/sites/{site_id}/reports/export" in paths
    assert "/api/sites/{site_id}/attachments" in paths
    assert "/api/overview" in paths
    assert "/api/audit-logs" in paths
    assert "/api/features" in paths


def test_site_status_routes_are_registered():
    paths = {route.path for route in app.routes}

    assert "/api/sites/{site_id}/archive" in paths
    assert "/api/sites/{site_id}/activate" in paths


def test_profile_update_route_is_registered():
    paths = {route.path for route in app.routes}

    assert "/api/me" in paths
    assert any(route.path == "/api/me" and "PATCH" in route.methods for route in app.routes)


def test_archived_sites_are_read_only():
    from fastapi import HTTPException

    from api.dependencies import ensure_site_active

    with pytest.raises(HTTPException) as exc:
        ensure_site_active({"status": "archived"})
    assert exc.value.status_code == 409

    ensure_site_active({"status": "active"})
    ensure_site_active({"status": "planning"})


def test_features_endpoint_defaults_to_all_enabled(monkeypatch):
    monkeypatch.setenv("FEATURE_FLAGS", "")
    get_settings.cache_clear()
    get_features.cache_clear()
    response = TestClient(app).get("/api/features")

    assert response.status_code == 200
    assert response.json() == DEFAULT_FEATURES
    assert all(DEFAULT_FEATURES.values())


@pytest.fixture
def feature_flags_env(monkeypatch):
    def _set(raw: str):
        monkeypatch.setenv("FEATURE_FLAGS", raw)
        get_settings.cache_clear()
        get_features.cache_clear()
    yield _set
    get_settings.cache_clear()
    get_features.cache_clear()


def test_env_json_disables_features_in_api_and_ui_payload(feature_flags_env):
    feature_flags_env(
        json.dumps(
            {"audit_log": False, "notes": False, "categories": False, "signup": False}
        )
    )
    client = TestClient(app)

    features = client.get("/api/features").json()
    assert features["audit_log"] is False
    assert features["notes"] is False
    assert features["categories"] is False
    assert features["signup"] is False

    # Feature dependency is declared before auth, so a disabled feature is
    # rejected with 403 even without a bearer token.
    assert client.get("/api/audit-logs").status_code == 403
    assert client.get("/api/sites/some-id/audit-logs").status_code == 403
    assert client.get("/api/sites/some-id/notes").status_code == 403
    assert client.post("/api/categories", json={"name": "x", "type": "expense"}).status_code == 403

    # Unrelated routes still behave as before (401 without a token).
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/sites").status_code == 401


def test_invalid_feature_flags_json_falls_back_to_defaults(feature_flags_env):
    feature_flags_env("not-json")

    assert get_features() == DEFAULT_FEATURES
    assert is_enabled(FEATURE_AUDIT_LOG) is True


def test_unknown_and_non_boolean_flags_are_ignored(feature_flags_env):
    feature_flags_env(json.dumps({"made_up_feature": True, "notes": "no"}))

    features = get_features()
    assert "made_up_feature" not in features
    # Non-boolean values are ignored, so notes keeps its default (enabled).
    assert features["notes"] is True


# --- In-memory Supabase stand-in -------------------------------------------
# Mirrors the supabase-py behaviour that matters here: maybe_single() returns
# None (not an empty response) when no row matches.


class _Resp:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count


class _Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.op, self.payload, self.single = [], "select", None, False
        self.window = (0, 999)
        self.count = None

    def select(self, columns="*", count=None, **_):
        self.db.selects.append((self.table, columns))
        self.count = count
        return self

    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self

    def neq(self, key, value):
        self.filters.append(lambda row: row.get(key) != value)
        return self

    def gte(self, key, value):
        self.filters.append(lambda row: str(row.get(key)) >= value)
        return self

    def lte(self, key, value):
        self.filters.append(lambda row: str(row.get(key)) <= value)
        return self

    def ilike(self, key, pattern):
        # LIKE semantics: % is any text, _ any character, backslash escapes.
        # PostgREST turns every * into %, and that can't be escaped.
        parts = re.findall(r"\\.|.", pattern.replace("*", "%"))
        regex = "".join({"%": ".*", "_": "."}.get(p) or re.escape(p[-1]) for p in parts)
        self.filters.append(lambda row: re.fullmatch(regex, row.get(key) or "", re.I) is not None)
        return self

    def limit(self, count):
        self.window = (0, count - 1)
        return self

    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self

    def is_(self, key, _value):
        self.filters.append(lambda row: row.get(key) is None)
        return self

    def order(self, *_, **__):
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def or_(self, expr):
        self.db.or_filters.append(expr)
        return self

    def maybe_single(self):
        self.single = True
        return self

    def insert(self, row):
        self.op, self.payload = "insert", row
        return self

    def update(self, changes):
        self.op, self.payload = "update", changes
        return self

    def delete(self):
        self.op = "delete"
        return self

    def upsert(self, row, **_):
        self.op, self.payload = "upsert", row
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "upsert":
            match = [row for row in rows if row.get("site_id") == self.payload.get("site_id") and row.get("user_id") == self.payload.get("user_id")]
            if match:
                match[0].update(self.payload)
                return _Resp(match)
            self.op = "insert"
        if self.op == "insert":
            row = {"id": f"{self.table}-{len(rows) + 1}", "token": "tok", **self.payload}
            rows.append(row)
            return _Resp([row])
        matched = [row for row in rows if all(check(row) for check in self.filters)]
        if self.op == "update":
            for row in matched:
                row.update(self.payload)
        elif self.op == "delete":
            self.db.tables[self.table] = [row for row in rows if row not in matched]
        if self.single:
            return _Resp(matched[0]) if matched else None
        if self.op == "select":
            # Like Supabase, never return more than max_rows at once, and
            # refuse a range past the end when the total was asked for.
            start, end = self.window
            total = len(matched) if self.count else None
            if total is not None and start and start >= total:
                raise APIError({"code": "PGRST103", "message": "Requested range not satisfiable"})
            return _Resp(matched[start : min(end + 1, start + self.db.max_rows)], total)
        return _Resp(matched)


class _FakeDB:
    def __init__(self, tables=None, auth_user_id="builder-1"):
        self.tables = {name: [dict(row) for row in rows] for name, rows in (tables or {}).items()}
        self.selects = []
        self.or_filters = []
        self.max_rows = 1000
        self.invites = []
        db = self

        class _Admin:
            def invite_user_by_email(self, email, options=None):
                db.invites.append((email, (options or {}).get("redirect_to")))

        class _Auth:
            admin = _Admin()

            def get_user(self, _token):
                return type("R", (), {"user": type("U", (), {"id": auth_user_id, "email": ""})()})()

        self.auth = _Auth()

    def table(self, name):
        return _Query(self, name)


BUILDER = {"id": "builder-1", "email": "b@example.com", "role": "builder", "full_name": "Builder"}
SUPERVISOR = {"id": "super-1", "email": "s@example.com", "role": "supervisor", "full_name": "Sup"}
SITE = {"id": "site-1", "owner_id": "builder-1", "name": "Tower A / Phase 2", "status": "active"}


@pytest.fixture
def fake_db(monkeypatch, feature_flags_env):
    import api.dependencies as dependencies
    import api.routes as routes
    from api.dependencies import CurrentUser, get_current_user

    feature_flags_env("")

    def _install(tables=None, user=BUILDER):
        db = _FakeDB(tables)
        monkeypatch.setattr(dependencies, "get_admin_client", lambda: db)
        monkeypatch.setattr(routes, "get_admin_client", lambda: db)
        app.dependency_overrides[get_current_user] = lambda: CurrentUser(**user)
        return db

    yield _install
    app.dependency_overrides.clear()


def test_maybe_one_returns_none_when_nothing_matches():
    from api.dependencies import maybe_one

    db = _FakeDB({"sites": [SITE]})
    assert maybe_one(db.table("sites").select("*").eq("id", "missing")) is None
    assert maybe_one(db.table("sites").select("*").eq("id", "site-1")) == SITE


def test_unknown_site_is_404_and_non_member_supervisor_is_403(fake_db):
    fake_db({"sites": [SITE]})
    assert TestClient(app).get("/api/sites/missing").status_code == 404

    fake_db({"sites": [SITE]}, user=SUPERVISOR)
    assert TestClient(app).get("/api/sites/site-1").status_code == 403


def test_missing_profile_is_403(monkeypatch, signing_key):
    import api.dependencies as dependencies

    monkeypatch.setattr(dependencies, "get_admin_client", lambda: _FakeDB({"profiles": []}))
    response = TestClient(app).get("/api/me", headers={"Authorization": f"Bearer {signing_key()}"})

    assert response.status_code == 403


def test_invite_succeeds_when_no_pending_invitation(fake_db):
    db = fake_db({"sites": [SITE]})
    response = TestClient(app).post("/api/sites/site-1/members/invite", json={"email": "New@Example.com"}, headers={"Origin": "https://acme.example"})

    assert response.status_code == 201
    assert response.json()["added"] is False
    assert [email for email, _ in db.invites] == ["new@example.com"]
    assert db.invites[0][1] == "https://acme.example/welcome"
    assert db.tables["invitations"][0]["email"] == "new@example.com"
    assert "site_members" not in db.tables


def test_invite_adds_existing_supervisor_immediately(fake_db):
    db = fake_db({"sites": [SITE], "profiles": [SUPERVISOR]})
    response = TestClient(app).post("/api/sites/site-1/members/invite", json={"email": "s@example.com"})

    assert response.status_code == 201
    assert response.json()["added"] is True
    assert db.invites == []
    assert db.tables["site_members"][0]["user_id"] == "super-1"
    assert db.tables["invitations"][0]["status"] == "accepted"


def test_invite_rejects_builder_accounts_and_duplicates(fake_db):
    other_builder = {**BUILDER, "id": "builder-2", "email": "b2@example.com"}
    fake_db(
        {
            "sites": [SITE],
            "profiles": [other_builder, SUPERVISOR],
            "site_members": [{"id": "m-1", "site_id": "site-1", "user_id": "super-1"}],
        }
    )
    client = TestClient(app)

    assert client.post("/api/sites/site-1/members/invite", json={"email": "b2@example.com"}).status_code == 409
    assert client.post("/api/sites/site-1/members/invite", json={"email": "s@example.com"}).status_code == 409
    assert client.post("/api/sites/site-1/members/invite", json={"email": "b@example.com"}).status_code == 400


def test_accept_pending_joins_invited_sites_on_sign_in(fake_db):
    future = "2999-01-01T00:00:00+00:00"
    db = fake_db(
        {
            "sites": [SITE],
            "invitations": [
                {"id": "i-1", "site_id": "site-1", "email": "s@example.com", "status": "pending", "invited_by": "builder-1", "expires_at": future},
                {"id": "i-2", "site_id": "site-2", "email": "s@example.com", "status": "pending", "invited_by": "builder-1", "expires_at": "2000-01-01T00:00:00+00:00"},
            ],
        },
        user=SUPERVISOR,
    )
    response = TestClient(app).post("/api/invitations/accept-pending")

    assert response.json() == {"accepted": ["site-1"]}
    assert [row["site_id"] for row in db.tables["site_members"]] == ["site-1"]


def test_pending_invitations_can_be_listed_and_cancelled(fake_db):
    db = fake_db({"sites": [SITE], "invitations": [{"id": "i-1", "site_id": "site-1", "email": "x@example.com", "status": "pending"}]})
    client = TestClient(app)

    assert [row["id"] for row in client.get("/api/sites/site-1/invitations").json()] == ["i-1"]
    assert client.delete("/api/sites/site-1/invitations/i-1").status_code == 200
    assert db.tables["invitations"][0]["status"] == "cancelled"
    assert client.get("/api/sites/site-1/invitations").json() == []


def test_remove_member_uses_unambiguous_profiles_join(fake_db):
    db = fake_db({"sites": [SITE], "site_members": [{"id": "m-1", "site_id": "site-1", "user_id": "super-1"}]})
    client = TestClient(app)

    assert client.delete("/api/sites/site-1/members/m-1").status_code == 200
    assert ("site_members", "*, profiles!site_members_user_id_fkey(email)") in db.selects
    assert client.delete("/api/sites/site-1/members/m-1").status_code == 404


def test_attachment_rejects_entry_from_another_site(fake_db):
    fake_db({"sites": [SITE], "ledger_entries": [{"id": "e-other", "site_id": "site-2", "deleted_at": None}]})
    response = TestClient(app).post(
        "/api/sites/site-1/attachments?ledger_entry_id=e-other",
        files={"file": ("r.png", b"png", "image/png")},
    )

    assert response.status_code == 404


def test_workspace_audit_logs_only_cover_owned_sites(fake_db):
    fake_db(
        {
            "sites": [SITE, {"id": "site-2", "owner_id": "someone-else", "name": "Other", "status": "active"}],
            "site_members": [{"id": "m-1", "site_id": "site-2", "user_id": "builder-1"}],
            "audit_logs": [{"id": "a-1", "site_id": "site-1"}, {"id": "a-2", "site_id": "site-2"}],
        }
    )
    items = TestClient(app).get("/api/audit-logs").json()["items"]

    assert [item["id"] for item in items] == ["a-1"]


def test_export_filename_uses_site_name(fake_db):
    fake_db({"sites": [SITE]})
    response = TestClient(app).get("/api/sites/site-1/reports/export")

    assert response.status_code == 200
    assert 'filename="tower-a-phase-2-ledger.csv"' in response.headers["content-disposition"]


def test_deleted_entry_can_be_restored(fake_db):
    db = fake_db({"sites": [SITE], "ledger_entries": [{"id": "e-1", "site_id": "site-1", "deleted_at": None}]})
    client = TestClient(app)

    assert client.post("/api/sites/site-1/ledger/e-1/restore").status_code == 404
    assert client.delete("/api/sites/site-1/ledger/e-1").status_code == 200
    assert client.post("/api/sites/site-1/ledger/e-1/restore").status_code == 200
    assert db.tables["ledger_entries"][0]["deleted_at"] is None


def test_ledger_entry_saves_paid_to(fake_db):
    category_id = "00000000-0000-0000-0000-000000000001"
    category = {"id": category_id, "site_id": "site-1", "name": "Labour", "type": "expense", "is_active": True}
    db = fake_db({"sites": [SITE], "categories": [category]})
    response = TestClient(app).post(
        "/api/sites/site-1/ledger",
        json={"entry_type": "expense", "category_id": category_id, "amount": 12000, "entry_date": "2026-10-19", "paid_to": "Mani & team"},
    )

    assert response.status_code == 201
    assert db.tables["ledger_entries"][-1]["paid_to"] == "Mani & team"
    assert db.tables["audit_logs"][-1]["description"] == "Added expense for Labour to Mani & team"


def test_ledger_search_matches_paid_to_and_strips_separators(fake_db):
    db = fake_db({"sites": [SITE], "ledger_entries": []})
    response = TestClient(app).get("/api/sites/site-1/ledger", params={"search": "Durga, (traders)"})

    assert response.status_code == 200
    assert db.or_filters == ["description.ilike.*Durga   traders*,paid_to.ilike.*Durga   traders*"]


def _recent(hours_ago):
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def _update_tables():
    over = {"id": "site-2", "owner_id": "builder-1", "name": "Greenfield", "status": "active", "budget": 1000}
    archived = {"id": "site-3", "owner_id": "builder-1", "name": "Old", "status": "archived", "budget": 10}
    sup = {"full_name": "Suresh K"}
    return {
        "sites": [{**SITE, "budget": 100000}, over, archived],
        "site_members": [{"id": "m-1", "site_id": "site-1", "user_id": "super-1"}],
        "ledger_entries": [
            # Supervisor payment, no receipt, an hour ago.
            {"id": "e-1", "site_id": "site-1", "entry_type": "expense", "amount": 12000, "paid_to": "Mani", "entry_date": "2026-10-19", "created_at": _recent(1), "created_by": "super-1", "deleted_at": None, "attachments": [], "categories": {"name": "Labour"}, "profiles": sup},
            # Has a receipt: never listed as missing.
            {"id": "e-2", "site_id": "site-1", "entry_type": "expense", "amount": 9400, "entry_date": "2026-10-19", "created_at": _recent(2), "created_by": "super-1", "deleted_at": None, "attachments": [{"id": "a-1"}], "profiles": sup},
            # Builder's own payment pushes Greenfield over budget.
            {"id": "e-3", "site_id": "site-2", "entry_type": "expense", "amount": 1200, "entry_date": "2026-10-18", "created_at": _recent(30), "created_by": "builder-1", "deleted_at": None, "attachments": [], "profiles": {"full_name": "Ravi"}},
            # Archived site: ignored entirely.
            {"id": "e-4", "site_id": "site-3", "entry_type": "expense", "amount": 50, "entry_date": "2026-10-18", "created_at": _recent(1), "created_by": "super-1", "deleted_at": None, "attachments": []},
        ],
    }


def test_updates_for_builder(fake_db):
    fake_db(_update_tables())
    data = TestClient(app).get("/api/updates").json()

    assert [(s["site_id"], s["pct"]) for s in data["over_budget"]] == [("site-2", 120)]
    assert [m["entry_id"] for m in data["missing_receipts"]] == ["e-1", "e-3"]
    assert data["new_entries"] == [
        {"site_id": "site-1", "site_name": SITE["name"], "added_by": "Suresh K", "count": 2, "total": 21400, "latest_at": data["new_entries"][0]["latest_at"]}
    ]


def test_updates_since_hides_entries_already_seen(fake_db):
    fake_db(_update_tables())
    data = TestClient(app).get("/api/updates", params={"since": _recent(1.5)}).json()

    assert [(g["count"], g["total"]) for g in data["new_entries"]] == [(1, 12000)]


def test_updates_for_supervisor_only_their_missing_receipts(fake_db):
    fake_db(_update_tables(), user=SUPERVISOR)
    data = TestClient(app).get("/api/updates").json()

    assert data["over_budget"] == [] and data["new_entries"] == []
    assert [m["entry_id"] for m in data["missing_receipts"]] == ["e-1"]


# --- Local token verification ------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_auth_caches():
    import api.dependencies as dependencies
    import api.tokens as tokens

    dependencies._profiles.clear()
    tokens._keys = {}
    tokens._keys_fetched_at = 0.0
    yield
    dependencies._profiles.clear()


@pytest.fixture
def signing_key(monkeypatch):
    """Publish an EC key as the project's signing key and return a token maker."""
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec
    from jwt import PyJWK
    from jwt.algorithms import ECAlgorithm

    import api.tokens as tokens

    private = ec.generate_private_key(ec.SECP256R1())
    public_jwk = json.loads(ECAlgorithm.to_jwk(private.public_key()))
    public_jwk.update({"kid": "key-1", "alg": "ES256"})
    monkeypatch.setattr(tokens, "_keys", {"key-1": PyJWK(public_jwk)})
    monkeypatch.setattr(tokens, "_keys_fetched_at", time.monotonic())
    # Never reach the network for keys in tests.
    monkeypatch.setattr(tokens, "_refresh_keys", lambda: None)

    def make(sub="builder-1", expires_in=3600, kid="key-1", key=private):
        claims = {"sub": sub, "aud": "authenticated", "email": "b@example.com", "exp": int(time.time()) + expires_in}
        return jwt.encode(claims, key, algorithm="ES256", headers={"kid": kid})

    return make


def _auth_db(monkeypatch, profiles=(BUILDER,)):
    import api.dependencies as dependencies
    import api.routes as routes

    db = _FakeDB({"profiles": list(profiles)})
    calls = []
    real_get_user = db.auth.get_user

    def counting_get_user(token):
        calls.append(token)
        return real_get_user(token)

    db.auth.get_user = counting_get_user
    monkeypatch.setattr(dependencies, "get_admin_client", lambda: db)
    monkeypatch.setattr(routes, "get_admin_client", lambda: db)
    return db, calls


def test_valid_token_is_checked_without_calling_supabase_auth(monkeypatch, signing_key):
    _, calls = _auth_db(monkeypatch)
    response = TestClient(app).get("/api/me", headers={"Authorization": f"Bearer {signing_key()}"})

    assert response.status_code == 200
    assert response.json()["role"] == "builder"
    assert calls == []


def test_expired_or_tampered_tokens_are_rejected(monkeypatch, signing_key):
    from cryptography.hazmat.primitives.asymmetric import ec

    _, calls = _auth_db(monkeypatch)
    client = TestClient(app)
    expired = signing_key(expires_in=-60)
    forged = signing_key(key=ec.generate_private_key(ec.SECP256R1()))

    assert client.get("/api/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    assert client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401
    assert calls == []


def test_unknown_signing_key_falls_back_to_supabase_auth(monkeypatch, signing_key):
    _, calls = _auth_db(monkeypatch)
    token = signing_key(kid="rotated-key")
    response = TestClient(app).get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert calls == [token]


def test_profile_cache_is_cleared_when_renaming(monkeypatch, signing_key):
    _auth_db(monkeypatch)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {signing_key()}"}

    assert client.get("/api/me", headers=headers).json()["full_name"] == "Builder"
    assert client.patch("/api/me", headers=headers, json={"full_name": "Ravi Kumar"}).status_code == 200
    assert client.get("/api/me", headers=headers).json()["full_name"] == "Ravi Kumar"


# --- Regressions -------------------------------------------------------------

CATEGORY_ID = "00000000-0000-0000-0000-000000000001"


def _many_entries(count):
    return [
        {"id": f"e-{i}", "site_id": "site-1", "entry_type": "expense", "amount": 10, "entry_date": "2026-10-19", "created_at": _recent(1), "created_by": "super-1", "category_id": CATEGORY_ID, "deleted_at": None, "attachments": []}
        for i in range(count)
    ]


def test_totals_and_export_cover_more_than_one_page_of_rows(fake_db):
    fake_db({"sites": [{**SITE, "budget": 25000}], "ledger_entries": _many_entries(2500)})
    client = TestClient(app)

    assert client.get("/api/overview").json()["totals"]["expenses"] == 25000
    assert client.get("/api/sites/site-1/summary").json()["entry_count"] == 2500
    assert client.get("/api/sites/site-1/reports/monthly").json()[0]["expenses"] == 25000
    updates = client.get("/api/updates").json()
    assert updates["over_budget"][0]["pct"] == 100
    assert updates["new_entries"][0]["count"] == 2500
    export = client.get("/api/sites/site-1/reports/export", params={"month": "2026-10"})
    assert len(export.text.strip().splitlines()) == 2501


def test_export_neutralises_formulas_in_every_text_column(fake_db):
    entry = {**_many_entries(1)[0], "paid_to": "=1+1", "description": "@x", "notes": [{"content": "=HYPERLINK(1)"}], "categories": {"name": "+cat"}, "profiles": {"full_name": "-me"}, "attachments": [{"file_name": "=r.png"}]}
    fake_db({"sites": [SITE], "ledger_entries": [entry]})
    row = list(csv.DictReader(io.StringIO(TestClient(app).get("/api/sites/site-1/reports/export").text)))[0]

    for column in ("Paid to / from", "Description", "Note", "Category", "Added by", "Receipt"):
        assert row[column].startswith("'"), column


def test_export_rejects_bad_month(fake_db):
    fake_db({"sites": [SITE]})
    for month in ("2026-13", "26-10", "2026-1", "0000-01"):
        assert TestClient(app).get("/api/sites/site-1/reports/export", params={"month": month}).status_code == 422


def test_edit_clears_optional_fields_but_not_required_ones(fake_db):
    db = fake_db({"sites": [SITE], "ledger_entries": [{**_many_entries(1)[0], "payment_method": "UPI", "reference": "R1"}]})
    response = TestClient(app).patch("/api/sites/site-1/ledger/e-0", json={"payment_method": None, "amount": None})

    assert response.status_code == 200
    entry = db.tables["ledger_entries"][0]
    assert entry["payment_method"] is None
    assert entry["amount"] == 10
    assert entry["reference"] == "R1"  # not sent, so untouched


def test_adding_a_disabled_category_brings_it_back(fake_db):
    db = fake_db({"categories": [{"id": "c-1", "site_id": None, "created_by": "builder-1", "name": "Plumbing", "type": "expense", "is_active": False}]})
    client = TestClient(app)

    assert client.post("/api/categories", json={"name": "plumbing", "type": "expense"}).json()["id"] == "c-1"
    assert db.tables["categories"][0]["is_active"] is True
    assert client.post("/api/categories", json={"name": "Plumbing", "type": "expense"}).status_code == 409
    # Wildcards are literal: this is a new name, not a match for "Plumbing".
    assert client.post("/api/categories", json={"name": "Plumb%", "type": "expense"}).status_code == 201
    assert client.post("/api/categories", json={"name": "Plumb*", "type": "expense"}).status_code == 201
    assert client.patch("/api/categories/c-1", json={"name": "Pl*"}).status_code == 200


def test_a_disabled_category_keeps_a_type_its_entries_fit(fake_db):
    db = fake_db({"categories": [{"id": "c-1", "site_id": None, "created_by": "builder-1", "name": "Plumbing", "type": "expense", "is_active": False}]})
    client = TestClient(app)

    refused = client.post("/api/categories", json={"name": "Plumbing", "type": "income"})
    assert refused.status_code == 409
    assert "expense" in refused.json()["detail"]
    assert db.tables["categories"][0]["is_active"] is False
    assert client.post("/api/categories", json={"name": "Plumbing", "type": "both"}).json()["type"] == "both"


def test_ledger_page_past_the_end_is_empty_with_the_real_total(fake_db):
    fake_db({"sites": [SITE], "ledger_entries": _many_entries(50)})
    response = TestClient(app).get("/api/sites/site-1/ledger", params={"page": 2, "page_size": 50})

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 50


def test_totals_are_complete_when_the_server_returns_fewer_rows_per_page(fake_db):
    db = fake_db({"sites": [SITE], "ledger_entries": _many_entries(250)})
    db.max_rows = 100

    assert TestClient(app).get("/api/sites/site-1/summary").json()["entry_count"] == 250


def test_ledger_search_matches_category_names(fake_db):
    category = {"id": CATEGORY_ID, "site_id": None, "created_by": "builder-1", "name": "Labour", "is_active": True}
    other = {**category, "id": "someone-elses", "created_by": "builder-2"}
    db = fake_db({"sites": [SITE], "categories": [category, other]})

    assert TestClient(app).get("/api/sites/site-1/ledger", params={"search": "labo"}).status_code == 200
    assert db.or_filters[0].endswith(f",category_id.in.({CATEGORY_ID})")


def test_invitations_follow_the_token_email_not_the_profile(monkeypatch, signing_key):
    tampered = {**SUPERVISOR, "id": "builder-1", "email": "victim@example.com"}
    _auth_db(monkeypatch, profiles=[tampered])
    response = TestClient(app).get("/api/me", headers={"Authorization": f"Bearer {signing_key()}"})

    assert response.json()["email"] == "b@example.com"


def test_receipt_limits_and_storage_names(fake_db):
    from api.routes import MAX_RECEIPT_BYTES, _storage_name

    fake_db({"sites": [SITE]})
    too_big = {"file": ("r.png", b"0" * (MAX_RECEIPT_BYTES + 1), "image/png")}
    assert TestClient(app).post("/api/sites/site-1/attachments", files=too_big).status_code == 413
    assert _storage_name("WhatsApp Image (1).jpeg") == "WhatsApp-Image-1-.jpeg"
    assert "/" not in _storage_name("../../other-site/x.png")
    assert _storage_name("രസീത്") == "receipt"
