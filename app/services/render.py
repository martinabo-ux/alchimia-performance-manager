"""Rendering HTML dei report e generazione PDF (WeasyPrint)."""
from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from app.config import BASE_DIR, get_settings
from app.meta.catalog import FORMAT_LABELS
from app.models import Report
from app.services import charts
from app.services.analytics import OBJ_BY_KEY, OBJECTIVES

TEMPLATES = BASE_DIR / "app" / "templates"


def _pct(v, signed=True):
    if v is None:
        return "n/d"
    return f"{'+' if signed and v >= 0 else ''}{v:.0f}%".replace(".", ",")


def _dec(v, nd=1, unit=""):
    if v is None:
        return "n/d"
    return f"{v:.{nd}f}".replace(".", ",") + unit


def build_env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
    env.filters["num"] = charts.fmt_num
    env.filters["pct"] = _pct
    env.filters["dec"] = _dec
    env.filters["fmt_label"] = lambda f: FORMAT_LABELS.get(f, f)
    env.filters["svg"] = lambda s: Markup(s)
    env.globals.update(charts=charts, OBJECTIVES=OBJECTIVES, OBJ_BY_KEY=OBJ_BY_KEY, settings=get_settings(), Markup=Markup)
    return env


_env: Environment | None = None


def env() -> Environment:
    global _env
    if _env is None:
        _env = build_env()
    return _env


def render_report(rep: Report, *, for_pdf: bool = False, thumb_base: str = "/media/") -> str:
    tpl = env().get_template(f"reports/{rep.kind}.html")
    media_map = {c["media_id"]: c for c in rep.data.get("contents", [])} if rep.data else {}
    return tpl.render(r=rep, d=rep.data or {}, n=rep.narrative or {}, client=rep.client, for_pdf=for_pdf,
                      thumb_base=thumb_base, media_map=media_map)


def generate_pdf(rep: Report) -> Path:
    from weasyprint import HTML

    s = get_settings()
    media_uri = s.media_dir.resolve().as_uri() + "/"
    html = render_report(rep, for_pdf=True, thumb_base=media_uri)
    slug = rep.client.slug if rep.client else "agenzia"
    out = s.reports_dir / f"{slug}_{rep.kind}_{rep.period_start:%Y%m%d}_{rep.id}.pdf"
    HTML(string=html, base_url=str(TEMPLATES)).write_pdf(str(out))
    rep.pdf_path = out.name
    return out
