"""About page: who built LogFix AI and what it does. Anyone signed in can read it; admins edit the "About me" part."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..context import AppContext
from .auth import _CONTROL, clean_email
from .deps import get_ctx, require

router = APIRouter(prefix="/api")
SETTING = "about"

DEFAULTS = {
    "name": "Rohit Krishnan",
    "title": "Creator of LogFix AI",
    "email": "linkwithrohitk@gmail.com",
    "show_email": True,
    "bio": (
        "I built LogFix AI to cut the time engineers lose jumping between Azure, AWS, GCP and pipeline logs "
        "when something breaks in production.\n\n"
        "I designed and built it end to end: the log collectors, the incident pipeline and its nine agents, "
        "the Agent builder and Flows, and the security controls that keep logs masked and access read-only. "
        "Every answer LogFix gives comes with the log lines behind it, so people can check it instead of just trusting it."
    ),
    "links": [],
}

_URL = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d{2,5})?(?:/[^\s<>\"']*)?$")


class LinkIn(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=9, max_length=300)


class AboutIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=120)
    email: str | None = Field(default=None, max_length=254)
    show_email: bool = True
    bio: str = Field(default="", max_length=2000)
    links: list[LinkIn] = Field(default_factory=list, max_length=4)


def get_about(ctx: AppContext) -> dict:
    saved = ctx.db.get_setting(SETTING, {}) or {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def _out(ctx: AppContext) -> dict:
    from ..main import VERSION            # here, not at the top: main imports this module
    a = get_about(ctx)
    return {**a, "email": a["email"] if a["show_email"] else None, "email_saved": a["email"], "version": VERSION}


@router.get("/about")
def read_about(user: dict = Depends(require("viewer")), ctx: AppContext = Depends(get_ctx)):
    out = _out(ctx)
    if user["role"] != "admin":
        out.pop("email_saved")            # a hidden email stays hidden from everyone but admins
    return out


@router.put("/about")
def save_about(body: AboutIn, admin: dict = Depends(require("admin")), ctx: AppContext = Depends(get_ctx)):
    name, title = " ".join(body.name.split()), " ".join(body.title.split())
    if not name or _CONTROL.search(name) or _CONTROL.search(title):
        raise HTTPException(400, "Use plain text for the name and title")
    links = []
    for link in body.links:
        url = link.url.strip()
        if not _URL.match(url):
            raise HTTPException(400, f"{link.label}: links must start with https://")
        links.append({"label": " ".join(link.label.split()), "url": url})
    value = {"name": name, "title": title, "email": clean_email(body.email), "show_email": body.show_email,
             "bio": body.bio.replace("\r\n", "\n").strip(), "links": links}
    ctx.db.set_setting(SETTING, value)
    ctx.db.audit(admin["username"], "settings.about", "about", {"name": name, "links": len(links)})
    return _out(ctx)
