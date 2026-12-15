"""Web UI: runs, URL inventory, word clouds, summary. FastAPI + Jinja2 + HTMX, no front-end build.

The UI never scrapes or tokenizes: it requests runs (the worker executes them) and reads stored
analyses. Counting terms for a new combination of settings happens in a background thread here.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select

from cwc import queue, render, views
from cwc.analysis import LAYERS
from cwc.config import Settings, site_slugs
from cwc.db import make_engine, session_factory
from cwc.models import AppState, Document, FetchJob, Run, RunEvent, Stopword, Synonym, Url, Vendor
from cwc.worker import STAGES, analysis_window_run, request_run, set_run_status

HERE = Path(__file__).resolve().parent
PAGE_SIZE = 50
LAYER_LABELS = {
    "web": "Web boilerplate (learn more, webinar, job titles)",
    "marketing": "Generic marketing words (solution, platform)",
    "brands": "Own brand and product names",
    "persons": "Person names",
}
KIND_LABELS = {
    "full": "Everything: discover, scrape, analyze",
    "discover": "Discover URLs only",
    "scrape": "Scrape pages only",
    "analyze": "Analyze stored pages only",
}
JOB_STATES = ("done", "excluded", "failed", "pending", "retry_wait", "in_progress")


ADMIN_COOKIE = "cwc_admin"


def is_admin(request: Request) -> bool:
    """Admin mode: Runs, tuning and manual decisions are shown and allowed.

    This is a switch, not security: anyone who opens /admin gets it. It keeps operations out of a
    reader's way until real roles exist (docs/BACKLOG.md).
    """
    return not request.app.state.reader_only and request.cookies.get(ADMIN_COOKIE) == "1"


def require_admin(request: Request) -> None:
    if request.app.state.reader_only:  # the published instance has no operations at all
        raise HTTPException(404)
    if not is_admin(request):
        raise HTTPException(403, "This action belongs to admin mode.")


def parse_query(request: Request) -> views.CloudQuery:
    """The cloud settings carried in the query string (shared by the cloud and summary screens).

    Readers choose a scope, a view and whether product names show. Admin mode can also set the
    stopword layers one by one (`layers_set` + `layer`), which then wins over `names`.
    """
    q = request.query_params
    if q.get("layers_set") and is_admin(request):
        layers = frozenset(q.getlist("layer")) & frozenset(LAYERS)
    else:
        layers = frozenset(LAYERS) - ({"brands"} if q.get("names") else set())
    scope = q.get("scope", "all")
    if scope == "custom" or (q.get("types_set") and scope not in views.SCOPES):
        scope, types = "custom", frozenset(q.getlist("type"))
    elif scope in views.SCOPES:
        types = views.SCOPES[scope][1]
    else:
        scope, types = "all", None
    view = q.get("view", "mixed")
    try:
        top = min(max(int(q.get("top", 80)), 10), 200)
    except ValueError:
        top = 80
    return views.CloudQuery(layers=layers, press_history=bool(q.get("history")), page_types=types,
                            view=view if view in views.VIEWS else "mixed", top=top, scope=scope)


def query_string(query: views.CloudQuery, **extra) -> str:
    pairs: list[tuple[str, str]] = [("scope", query.scope)]
    if query.scope == "custom":
        pairs += [("type", name) for name in sorted(query.page_types or ())]
    if query.layers == frozenset(LAYERS) - {"brands"}:
        pairs.append(("names", "1"))
    elif query.layers != frozenset(LAYERS):
        pairs += [("layers_set", "1")] + [("layer", name) for name in sorted(query.layers)]
    if query.press_history:
        pairs.append(("history", "1"))
    pairs += [("view", query.view), ("top", str(query.top))]
    pairs += [(k, str(v)) for k, v in extra.items() if v not in (None, "")]
    return urlencode(pairs)


def ago(moment: datetime | None) -> str:
    if moment is None:
        return "never"
    seconds = int((datetime.now(timezone.utc) - moment).total_seconds())
    if seconds < 90:
        return f"{max(seconds, 0)} s ago"
    if seconds < 5400:
        return f"{seconds // 60} min ago"
    if seconds < 129600:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} days ago"


def create_app(database_url: str | None = None, count_in_background: bool = True, reader_only: bool | None = None,
               frame_ancestors: str | None = None) -> FastAPI:
    """Build the app.

    `reader_only` (env `CWC_READER_ONLY=1`) is for the instance published outside the LAN: admin mode
    cannot be entered and every operation answers 404, whatever cookie the request carries.
    `frame_ancestors` (env `CWC_FRAME_ANCESTORS`, space-separated origins) names the sites allowed to
    show the app in a frame, such as a SharePoint tenant; unset, no framing rule is sent.
    """
    import os

    database_url = database_url or Settings.from_env().database_url
    if reader_only is None:
        reader_only = os.environ.get("CWC_READER_ONLY", "").strip().lower() in ("1", "true", "yes", "on")
    if frame_ancestors is None:
        frame_ancestors = os.environ.get("CWC_FRAME_ANCESTORS", "").strip()
    app = FastAPI(title="Messaging clouds", docs_url=None, redoc_url=None)
    app.state.database_url = database_url
    app.state.reader_only = reader_only
    if frame_ancestors:
        @app.middleware("http")
        async def framing_rule(request: Request, call_next):
            response = await call_next(request)
            response.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {frame_ancestors}"
            return response
    app.state.sessions = session_factory(make_engine(database_url))
    app.state.counting = {}  # analysis key -> error text or None while a count is in flight
    app.state.lock = threading.Lock()
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters["ago"] = ago
    templates.env.filters["thousands"] = lambda n: f"{n:,}" if n is not None else ""
    templates.env.globals.update(layer_labels=LAYER_LABELS, kind_labels=KIND_LABELS, vendor_colours=render.VENDOR_COLOURS, ramp=render.RAMP,
                                 scopes=views.SCOPES, view_labels=views.VIEW_LABELS)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    def page(request: Request, name: str, **context) -> HTMLResponse:
        return templates.TemplateResponse(request, name, {"admin": is_admin(request), "reader_only": reader_only, **context})

    @app.get("/admin")
    def enter_admin():
        if reader_only:
            raise HTTPException(404)
        response = RedirectResponse("/runs", status_code=303)
        response.set_cookie(ADMIN_COOKIE, "1", max_age=60 * 60 * 24 * 365, httponly=True, samesite="lax")
        return response

    @app.get("/admin/leave")
    def leave_admin():
        response = RedirectResponse("/clouds", status_code=303)
        response.delete_cookie(ADMIN_COOKIE)
        return response

    # ---- shared ------------------------------------------------------------------------------

    @app.get("/healthz")
    def healthz():
        with app.state.sessions() as session:
            session.execute(select(1))
        return {"status": "ok"}

    @app.get("/")
    def home():
        return RedirectResponse("/clouds")

    # ---- runs --------------------------------------------------------------------------------

    def runs_context(session) -> dict:
        runs = []
        for run in session.scalars(select(Run).where(Run.kind.in_(tuple(STAGES))).order_by(Run.id.desc()).limit(25)):
            progress = queue.progress(session, run.id) if run.kind in ("scrape", "full") else {}
            events = list(session.scalars(select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.id.desc()).limit(4)))
            if run.kind == "analyze" and not events:
                continue  # bookkeeping rows left by early command-line counts, not runs anyone requested
            failed = sum(states.get("failed", 0) for states in progress.values())
            runs.append({"run": run, "progress": progress, "events": events, "failed": failed})
        state = session.get(AppState, "worker")
        seen = state.updated_at if state else None
        alive = seen is not None and (datetime.now(timezone.utc) - seen).total_seconds() < 90
        return {"runs": runs, "worker_seen": seen, "worker_alive": alive, "job_states": JOB_STATES,
                "worker_run": (state.value_json or {}).get("run_id") if state else None}

    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request):
        require_admin(request)
        with app.state.sessions() as session:
            return page(request, "runs.html", vendors=site_slugs(), active="runs", **runs_context(session))

    @app.get("/runs/table", response_class=HTMLResponse)
    def runs_table(request: Request):
        require_admin(request)
        with app.state.sessions() as session:
            return page(request, "_runs_table.html", **runs_context(session))

    @app.post("/runs", response_class=HTMLResponse)
    async def start_run_route(request: Request):
        require_admin(request)
        form = await request.form()
        kind = str(form.get("kind", ""))
        vendors = [str(v) for v in form.getlist("vendor")] or None
        limit = str(form.get("limit") or "").strip()
        params = {"limit": int(limit)} if limit.isdigit() and int(limit) > 0 else {}
        if form.get("force"):
            params["force"] = True
        with app.state.sessions() as session:
            try:
                request_run(session, kind, vendors, params=params or None)
            except ValueError as exc:
                return PlainTextResponse(str(exc), status_code=400)
            session.commit()
            return page(request, "_runs_table.html", **runs_context(session))

    def run_action(request: Request, run_id: int, status: str, kind: str, message: str, allowed: tuple[str, ...]) -> HTMLResponse:
        with app.state.sessions() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "No such run")
            if run.status in allowed:
                set_run_status(session, run_id, status, kind, message)
                session.commit()
            return page(request, "_runs_table.html", **runs_context(session))

    @app.post("/runs/{run_id}/pause", response_class=HTMLResponse)
    def pause_run(request: Request, run_id: int):
        require_admin(request)
        return run_action(request, run_id, "paused", "paused", "Paused from the UI", ("queued", "running", "interrupted"))

    @app.post("/runs/{run_id}/resume", response_class=HTMLResponse)
    def resume_run(request: Request, run_id: int):
        require_admin(request)
        return run_action(request, run_id, "queued", "resumed", "Resumed from the UI", ("paused", "interrupted", "failed"))

    @app.post("/runs/{run_id}/cancel", response_class=HTMLResponse)
    def cancel_run(request: Request, run_id: int):
        require_admin(request)
        return run_action(request, run_id, "cancelled", "cancelled", "Cancelled from the UI", ("queued", "running", "paused", "interrupted", "failed"))

    @app.post("/runs/{run_id}/retry-failed", response_class=HTMLResponse)
    def retry_failed(request: Request, run_id: int):
        require_admin(request)
        with app.state.sessions() as session:
            run = session.get(Run, run_id)
            if run is None:
                raise HTTPException(404, "No such run")
            count = queue.resubmit_failed(session, run_id)
            if count and run.status in ("done", "failed", "cancelled", "interrupted", "paused"):
                stages = STAGES[run.kind]
                run.params_json = {**run.params_json, "stage_index": stages.index("scrape") if "scrape" in stages else 0}
                set_run_status(session, run_id, "queued", "resumed", f"{count} failed URLs put back in the queue")
                run.finished_at = None
            session.commit()
            return page(request, "_runs_table.html", **runs_context(session))

    # ---- urls --------------------------------------------------------------------------------

    @app.get("/urls", response_class=HTMLResponse)
    def urls_page(request: Request, vendor: str = "", page_type: str = "", decision: str = "", reason: str = "",
                  q: str = "", has_document: str = "", on_site: str = "", p: int = 1):
        admin = is_admin(request)
        if not admin:  # a reader browses the pages that are counted, nothing else
            decision, reason, has_document, on_site = "include", "", "yes", "present"
        with app.state.sessions() as session:
            has_doc = select(Document.id).where(Document.url_id == Url.id, Document.is_current).exists()
            title = select(Document.title).where(Document.url_id == Url.id, Document.is_current).limit(1).scalar_subquery()
            query = select(Url, Vendor.slug, has_doc.label("has_doc"), title.label("title")).join(Vendor, Vendor.id == Url.vendor_id)
            if vendor:
                query = query.where(Vendor.slug == vendor)
            if page_type:
                query = query.where(views.PAGE_TYPE == page_type)
            if decision:
                query = query.where(Url.decision == decision)
            if reason:
                query = query.where(Url.exclude_reason == reason)
            if q:
                needle = f"%{q.strip()}%"
                query = query.where(or_(Url.url.ilike(needle), title.ilike(needle)))
            if on_site == "removed":
                query = query.where(Url.removed_at.is_not(None))
            elif on_site == "present":
                query = query.where(Url.removed_at.is_(None))
            if has_document == "yes":
                query = query.where(has_doc)
            elif has_document == "no":
                query = query.where(~has_doc)
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            p = max(p, 1)
            rows = session.execute(query.order_by(Vendor.slug, Url.url).limit(PAGE_SIZE).offset((p - 1) * PAGE_SIZE)).all()
            reasons = [r for (r,) in session.execute(select(Url.exclude_reason).where(Url.exclude_reason.is_not(None)).distinct().order_by(Url.exclude_reason))]
            kind = views.PAGE_TYPE.label("kind")
            types = [t for (t,) in session.execute(select(kind).group_by(kind).order_by(kind))]
            filters = {"vendor": vendor, "page_type": page_type, "decision": decision, "reason": reason, "q": q,
                       "has_document": has_document, "on_site": on_site}
            base = urlencode({k: v for k, v in filters.items() if v})
            context = dict(rows=rows, total=total, p=p, pages=max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1), filters=filters, base=base,
                           vendors=[slug for slug, _ in views.vendor_list(session)], reasons=reasons, types=types, active="urls")
            name = "_urls_table.html" if request.headers.get("hx-request") else "urls.html"
            return page(request, name, **context)

    def url_context(session, url_id: int) -> dict:
        row = session.get(Url, url_id)
        if row is None:
            raise HTTPException(404, "No such URL")
        document = session.scalar(select(Document).where(Document.url_id == url_id, Document.is_current))
        jobs = session.execute(
            select(FetchJob, Run.kind).join(Run, Run.id == FetchJob.run_id).where(FetchJob.url_id == url_id).order_by(FetchJob.id.desc()).limit(10)
        ).all()
        return {"url": row, "vendor": session.get(Vendor, row.vendor_id), "document": document, "jobs": jobs, "active": "urls"}

    @app.get("/urls/{url_id}", response_class=HTMLResponse)
    def url_detail(request: Request, url_id: int):
        with app.state.sessions() as session:
            return page(request, "url_detail.html", **url_context(session, url_id))

    @app.post("/urls/{url_id}/decision", response_class=HTMLResponse)
    def url_decision(request: Request, url_id: int, decision: str = Form(...)):
        require_admin(request)
        with app.state.sessions() as session:
            row = session.get(Url, url_id)
            if row is None:
                raise HTTPException(404, "No such URL")
            if decision == "auto":  # give the decision back to the rules; the next discovery decides
                row.manual_override = False
            elif decision in ("include", "exclude"):
                row.decision, row.manual_override = decision, True
                row.exclude_reason = None if decision == "include" else "manual"
                row.validation_reason = None
            else:
                raise HTTPException(400, "decision must be include, exclude or auto")
            session.commit()
            return page(request, "_url_actions.html", **url_context(session, url_id))

    @app.post("/urls/{url_id}/rescrape", response_class=HTMLResponse)
    def url_rescrape(request: Request, url_id: int):
        require_admin(request)
        with app.state.sessions() as session:
            context = url_context(session, url_id)
            run = request_run(session, "scrape", [context["vendor"].slug], params={"url_ids": [url_id], "force": True})
            session.commit()
            return page(request, "_url_actions.html", requested_run=run.id, **url_context(session, url_id))

    # ---- analyses ----------------------------------------------------------------------------

    def analysis_or_wait(session, query: views.CloudQuery):
        """(analysis, None) when counted; (None, state) while a count runs, where state is "counting" or an error."""
        analysis, key = views.find_analysis(session, query)
        if analysis is not None:
            return analysis, None
        if not count_in_background:
            return views.ensure_analysis(session, query), None
        with app.state.lock:
            if key in app.state.counting:
                error = app.state.counting[key]
                if error:
                    del app.state.counting[key]  # show it once; the next request tries again
                    return None, error
                return None, "counting"
            app.state.counting[key] = None

        def work() -> None:
            try:
                with app.state.sessions() as background:
                    views.ensure_analysis(background, query)
                with app.state.lock:
                    app.state.counting.pop(key, None)
            except Exception as exc:  # shown to the user instead of an endless spinner
                with app.state.lock:
                    app.state.counting[key] = f"{type(exc).__name__}: {exc}"

        threading.Thread(target=work, daemon=True).start()
        return None, "counting"

    def filter_context(session, query: views.CloudQuery, analysis=None, **extra) -> dict:
        return {"query": query, "qs": query_string(query), "page_types": views.page_type_choices(session), "layers": LAYERS,
                "views": views.VIEWS, "facts": views.collection_facts(session, analysis), "vendors": views.vendor_list(session), **extra}

    # ---- word clouds -------------------------------------------------------------------------

    @app.get("/clouds", response_class=HTMLResponse)
    def clouds_page(request: Request):
        with app.state.sessions() as session:
            focus = request.query_params.get("focus", "")
            query = parse_query(request)
            return page(request, "clouds.html", active="clouds", panel_url="/clouds/panel", focus=focus,
                        **filter_context(session, query, views.find_analysis(session, query)[0]))

    @app.get("/clouds/panel", response_class=HTMLResponse)
    def clouds_panel(request: Request):
        query = parse_query(request)
        with app.state.sessions() as session:
            analysis, state = analysis_or_wait(session, query)
            focus = request.query_params.get("focus", "")
            if analysis is None:
                return page(request, "_counting.html", state=state, poll_url=f"/clouds/panel?{query_string(query, focus=focus)}")
            clouds = views.vendor_clouds(session, analysis, query)
            top = render.scale_max(clouds)
            chosen = next((c for c in clouds if c.slug == focus), None)
            if chosen is not None:  # one vendor on its own, as large as the screen allows
                rows = views.analysis_rows(session, analysis)
                types = set(query.page_types) if query.page_types is not None else None
                from cwc.analysis import distinctive

                return page(request, "_cloud_focus.html", cloud=chosen, clouds=clouds, svg=render.cloud_svg(chosen, top, 1500, 760),
                            scale_top=top, distinctive=distinctive(rows, chosen.slug, top=12, page_types=types),
                            **filter_context(session, query, analysis))
            # wide and short, so two rows of clouds fit on one screen
            svgs = {cloud.slug: render.cloud_svg(cloud, top, 900, 520) for cloud in clouds}
            return page(request, "_clouds_panel.html", clouds=clouds, svgs=svgs, scale_top=top, **filter_context(session, query, analysis))

    def cloud_for(session, query: views.CloudQuery, vendor: str):
        analysis = views.ensure_analysis(session, query)
        clouds = views.vendor_clouds(session, analysis, query)
        cloud = next((c for c in clouds if c.slug == vendor), None)
        if cloud is None:
            raise HTTPException(404, "No such vendor")
        return clouds, cloud, analysis

    @app.get("/clouds/export.pdf")
    def clouds_pdf(request: Request):
        query = parse_query(request)
        with app.state.sessions() as session:
            analysis = views.ensure_analysis(session, query)
            clouds = views.vendor_clouds(session, analysis, query)
            run = analysis_window_run(session)
            pdf = render.clouds_pdf(clouds, views.summary(session, analysis, query), query.describe(), (run.window_start, run.window_end))
        return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="messaging-clouds.pdf"'})

    @app.get("/clouds/{vendor}.{fmt}")
    def cloud_image(request: Request, vendor: str, fmt: str, download: int = 0):
        if fmt not in ("png", "svg"):
            raise HTTPException(404, "PNG or SVG")
        query = parse_query(request)
        with app.state.sessions() as session:
            clouds, cloud, _ = cloud_for(session, query, vendor)
            top = render.scale_max(clouds)
            body = render.cloud_png(cloud, top, 1600, 1000) if fmt == "png" else render.cloud_svg(cloud, top)
        headers = {"Content-Disposition": f'attachment; filename="{vendor}-cloud.{fmt}"'} if download else {}
        return Response(body, media_type="image/png" if fmt == "png" else "image/svg+xml", headers=headers)

    @app.get("/terms/panel", response_class=HTMLResponse)
    def term_panel(request: Request, vendor: str, term: str):
        query = parse_query(request)
        with app.state.sessions() as session:
            analysis = views.ensure_analysis(session, query)
            wide = views.CloudQuery(query.layers, query.press_history, query.page_types, query.view, 100_000)
            across = []
            for cloud in views.vendor_clouds(session, analysis, wide):
                match = next((t for t in cloud.terms if t.term == term), None)
                across.append((cloud, match))
            pages = {cloud.slug: views.pages_with_term(session, query, cloud.slug, term, limit=12) for cloud, _ in across}
            return page(request, "_term_drawer.html", term=term, vendor=vendor, across=across, pages=pages, qs=query_string(query))

    @app.post("/stopwords", response_class=HTMLResponse)
    def add_stopword(request: Request, term: str = Form(...), scope: str = Form("global")):
        require_admin(request)
        term = term.strip().lower()
        if not term or not (scope in ("global", "web", "marketing", "persons") or scope.startswith("vendor:")):
            raise HTTPException(400, "A term and a valid scope are needed")
        with app.state.sessions() as session:
            if not session.scalar(select(Stopword.id).where(Stopword.term == term, Stopword.scope == scope)):
                session.add(Stopword(term=term, scope=scope, reason="added from the word cloud"))
                session.commit()
        return HTMLResponse(f'<p class="note" role="status">“{term}” is now hidden. The clouds are being counted again.</p>',
                            headers={"HX-Trigger": "settings-changed"})

    @app.post("/synonyms", response_class=HTMLResponse)
    def add_synonym(request: Request, variant: str = Form(...), canonical: str = Form(...)):
        require_admin(request)
        variant, canonical = variant.strip(), canonical.strip()
        if not variant or not canonical or variant.lower() == canonical.lower():
            raise HTTPException(400, "Two different terms are needed")
        with app.state.sessions() as session:
            if not session.scalar(select(Synonym.id).where(Synonym.variant == variant)):
                session.add(Synonym(variant=variant, canonical=canonical))
            run = request_run(session, "analyze")
            session.commit()
            run_id = run.id
        return HTMLResponse(
            f'<p class="note" role="status">“{variant}” will be counted as “{canonical}”. Pages have to be read again: '
            f'<a href="/runs">run {run_id}</a> was requested and takes about 15 minutes.</p>'
        )

    # ---- summary -----------------------------------------------------------------------------

    @app.get("/summary", response_class=HTMLResponse)
    def summary_page(request: Request):
        with app.state.sessions() as session:
            query = parse_query(request)
            return page(request, "summary.html", active="summary", panel_url="/summary/panel",
                        **filter_context(session, query, views.find_analysis(session, query)[0]))

    @app.get("/summary/panel", response_class=HTMLResponse)
    def summary_panel(request: Request):
        query = parse_query(request)
        with app.state.sessions() as session:
            analysis, state = analysis_or_wait(session, query)
            if analysis is None:
                return page(request, "_counting.html", state=state, poll_url=f"/summary/panel?{query_string(query)}")
            return page(request, "_summary_panel.html", summaries=views.summary(session, analysis, query),
                        changes=views.collection_changes(session, query), **filter_context(session, query, analysis))

    def summaries_for(request: Request):
        query = parse_query(request)
        with app.state.sessions() as session:
            return views.summary(session, views.ensure_analysis(session, query), query)

    @app.get("/summary/export.csv")
    def summary_csv(request: Request):
        return Response(render.summary_csv(summaries_for(request)), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="messaging-summary.csv"'})

    @app.get("/summary/export.xlsx")
    def summary_xlsx(request: Request):
        return Response(render.summary_xlsx(summaries_for(request)),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="messaging-summary.xlsx"'})

    return app


def __getattr__(name: str):
    """`uvicorn web.main:app` builds the app on first use, from the environment."""
    if name == "app":
        return create_app()
    raise AttributeError(name)
