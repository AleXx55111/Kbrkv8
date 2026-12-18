"""Your own display name and email, and the About page."""
from tests.conftest import make_user


def test_profile_sets_display_name_and_email(env):
    r = env.client.patch("/api/auth/me", json={"display_name": "  Rohit   Krishnan ", "email": "linkwithrohitk@gmail.com"})
    assert r.status_code == 200, r.text
    me = env.client.get("/api/auth/me").json()
    assert me["display_name"] == "Rohit Krishnan" and me["email"] == "linkwithrohitk@gmail.com"
    assert me["username"] == "admin"                                  # the sign-in name does not change
    assert env.client.post("/api/auth/login", json={"username": "admin", "password": "AdminPass123"}).status_code == 200
    users = {u["username"]: u for u in env.client.get("/api/users").json()}
    assert users["admin"]["display_name"] == "Rohit Krishnan"
    assert env.ctx.db.one("SELECT 1 FROM audit WHERE action='profile.update'")
    # email is optional; bad input is refused
    assert env.client.patch("/api/auth/me", json={"display_name": "Rohit Krishnan", "email": ""}).json()["email"] is None
    for bad in ({"display_name": "", "email": None}, {"display_name": "<b>x</b>"},
                {"display_name": "R", "email": "not-an-email"}, {"display_name": "R", "email": "a@b.c, other@x.com"}):
        assert env.client.patch("/api/auth/me", json=bad).status_code in (400, 422), bad


def test_profile_is_your_own_and_sso_names_come_from_sign_in(env):
    viewer = make_user(env, "vic", "viewer")
    assert env.client.patch("/api/auth/me", json={"display_name": "Victor"}, headers=viewer).json()["display_name"] == "Victor"
    assert env.ctx.db.one("SELECT display_name FROM users WHERE username='admin'")["display_name"] is None
    env.ctx.db.execute("UPDATE users SET auth_source='sso' WHERE username='vic'")
    r = env.client.patch("/api/auth/me", json={"display_name": "Someone else"}, headers=viewer)
    assert r.status_code == 400 and "company sign-in" in r.json()["detail"]


def test_about_page_defaults_and_admin_edit(env):
    viewer = make_user(env, "vic", "viewer")
    analyst = make_user(env, "ana", "analyst")
    a = env.client.get("/api/about", headers=viewer).json()
    assert a["name"] == "Rohit Krishnan" and a["email"] == "linkwithrohitk@gmail.com" and a["version"]
    assert "email_saved" not in a and "nine agents" in a["bio"]
    body = {"name": "Rohit Krishnan", "title": "Creator of LogFix AI", "email": "linkwithrohitk@gmail.com", "show_email": False,
            "bio": "New bio.", "links": [{"label": "GitHub", "url": "https://github.com/example"}]}
    assert env.client.put("/api/about", json=body, headers=analyst).status_code == 403
    saved = env.client.put("/api/about", json=body).json()
    assert saved["bio"] == "New bio." and saved["links"][0]["url"] == "https://github.com/example"
    assert env.client.get("/api/about", headers=viewer).json()["email"] is None          # hidden from everyone else
    assert env.client.get("/api/about").json()["email_saved"] == "linkwithrohitk@gmail.com"  # admins still see it to edit
    for bad_url in ("javascript:alert(1)", "http://example.com", "https://exa mple.com"):
        r = env.client.put("/api/about", json={**body, "links": [{"label": "x", "url": bad_url}]})
        assert r.status_code in (400, 422), bad_url
    assert env.client.put("/api/about", json={**body, "email": "nope"}).status_code == 400
    assert env.client.get("/api/about").status_code == 200 and env.client.get("/api/about", headers={"Authorization": "Bearer x"}).status_code == 401
