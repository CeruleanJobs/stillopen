from django.conf import settings
from django.shortcuts import get_object_or_404
from ninja import NinjaAPI, Schema
from ninja.errors import HttpError
from ninja.security import django_auth

from ..context import staff_flags
from ..models import Application, Bucket, Event, JobSource, ScoreBand, SiteConfig, Status, UserProfile
from ..services import ai, assist, board, careerops, dashviz, geo, guide, knowledge, liveness, notifications, preferences, quiz, scan, sourcehealth, tz, updatecheck, weekly
from ..services import apply as apply_service
from ..services.cards import card_for
from ..services.pipeline import upcoming_interviews
from ..services.throttle import throttled
from .common import ApiFormError, owned_job, too_many
from .mobileauth import BearerAuth

api = NinjaAPI(
    title="StillOpen",
    version="1",
    urls_namespace="api",
    # a personal access token (Authorization: Bearer so_...) for a native mobile client, or session cookie plus CSRF
    # for the web app -- tried in order, first one that authenticates wins. BearerAuth must come first: django_auth's
    # CSRF check runs unconditionally on every unsafe method before it even looks for a session, which would reject
    # a bearer-authenticated POST before BearerAuth got a turn. Unauthenticated -> 401.
    auth=[BearerAuth(), django_auth],
    docs_url=None,
)


@api.exception_handler(HttpError)
def _plain_errors(request, exc):
    return api.create_response(request, {"error": str(exc)}, status=exc.status_code)


@api.exception_handler(ApiFormError)
def _form_errors(request, exc):
    return api.create_response(request, {"error": str(exc), "fields": exc.fields}, status=400)


owned = owned_job


class StatusIn(Schema):
    status: int
    note: str = ""  # a line for the timeline the person confirmed (for example a sentence of a reply they pasted); optional


# --- who am I ------------------------------------------------------------------------------------

@api.get("/me", summary="The signed-in person")
def me(request):
    user = request.user
    site = SiteConfig.load()
    config = SiteConfig.for_user(user)
    profile = UserProfile.for_user(user)
    flags = staff_flags(site) if user.is_staff else {}
    return {
        "id": user.pk,
        "name": guide.first_name(user),
        "email": user.email,
        "is_staff": user.is_staff,
        "greeting": guide.greeting(user, tz.now_for(user)),
        "site_title": site.site_title,
        "prep_enabled": config.prep_enabled,
        "assistant_enabled": site.mcp_remote_enabled,
        "preferences": preferences.read(profile),
        "timezone": profile.timezone,
        "contact_email": site.contact_email,
        "site_timezone": settings.TIME_ZONE,
        "version": updatecheck.running_version(),
        "update_check_enabled": bool(user.is_staff and site.update_check_enabled),  # staff only; the dashboard asks /update-check only when this is true
        "writing_check_enabled": bool(site.effective_languagetool_url),
        "translate_enabled": bool(site.effective_libretranslate_url),
        # the banners only a site admin sees (the same rule the classic pages used)
        "email_unverified_signups": bool(flags.get("email_unverified_signups")),
        "legal_has_blanks": bool(flags.get("legal_needs_attention")),
        "no_search_keys": bool(flags.get("no_search_keys")),
        "jooble_sources_dormant": bool(flags.get("jooble_sources_dormant")),
        "usajobs_sources_dormant": bool(flags.get("usajobs_sources_dormant")),
    }


# --- dashboard -----------------------------------------------------------------------------------

def _iso(value):
    return value.isoformat() if value else None


def _repost(signal) -> dict | None:
    if not signal:
        return None
    return {
        "distinct_urls": signal["distinct_urls"], "distinct_dates": signal["distinct_dates"],
        "first_seen": _iso(signal["first_seen"].date()), "last_seen": _iso(signal["last_seen"].date()),
    }


def _fit_badge(card, has_areas: bool) -> str | None:
    """Fits / Check fit always show; Fit unknown only when the person has told us where they would work (the classic rule)."""
    if card["fit_level"] == "warn":
        return "check"
    if card["fit_level"] == "ok":
        return "fits"
    return "unknown" if has_areas else None


def _job(card, has_areas: bool, prep: dict | None = None) -> dict:
    app = card["app"]
    cv = card["cv"]
    return {
        "id": app.pk,
        "company": app.company,
        "role": app.role,
        "url": app.url,
        "status_id": app.status_id,
        "bucket_key": card["bucket_key"],
        "percent": card["percent"],
        "band": {"label": card["band"].label, "color": card["band"].color} if card["band"] else None,
        "decision": app.decision,
        "risk": app.risk,
        "summary": app.summary,
        "next_action": app.next_action,
        "notes": app.notes,
        "source": app.source.name if app.source_id else "",
        "advertised_pay": app.advertised_pay,
        "location": app.location_text,
        "country": app.country,
        "country_name": geo.country_name(app.country) if app.country else "",
        "arrangement": app.arrangement,
        "found_date": app.found_date.isoformat(),
        "applied_date": _iso(app.applied_date),
        "applied_channel": app.get_applied_channel_display() if app.applied_channel else "",
        "applied_cv": {"id": app.applied_cv_id, "label": f"CV v{app.applied_cv_id}"} if app.applied_cv_id else None,
        "follow_up_date": _iso(app.follow_up_date),
        "counts_as_applied": app.status.counts_as_applied,
        "deadline": _iso(app.deadline),
        "days_left": card["days_left"],
        "urgent": card["urgent"],
        "overdue": card["overdue"],
        "live_state": app.live_state,
        "live_detail": app.live_detail,
        "strengths": [i.text for i in card["strengths"]],
        "gaps": [i.text for i in card["gaps"]],
        "fit_level": card["fit_level"],
        "fit_text": card["fit_text"],
        "fit_badge": _fit_badge(card, has_areas),
        "has_cv": cv is not None,
        "cv": {"id": cv.pk, "label": f"CV v{cv.pk}", "flagged": cv.flagged, "approved": cv.approved} if cv else None,
        "repost": _repost(card["repost"]),
        "apply_address": card["apply_address"],
        "skill_matched": card["skill_matched"],
        "credit": app.posting.source_credit if app.posting_id else None,
        "tech_skills": card["tech_skills"],
        "evaluated": app.ai_evaluated_at is not None or app.score is not None,
        "ai_evaluated": app.ai_evaluated_at is not None,
        "ai_method": app.ai_method,
        "has_description": bool(app.description),
        "ai_summary": app.ai_summary or None,  # the saved reading of the posting (services/assist.py), shown in Details
        "prep": (prep or {}).get(app.pk),  # {"id", "percent"} of the job's started prep plan, or None
        "documents": [
            {"id": d.pk, "kind": d.kind.name, "title": d.title, "paperless_id": d.paperless_id, "paperless_error": d.paperless_error}
            for d in card["documents"]
        ],
    }


def _archived(user) -> list[dict]:
    """The jobs the person archived, newest first: just enough to list them and bring one back (they are not on the dashboard or in its counts)."""
    rows = Application.objects.filter(owner=user, archived_at__isnull=False).select_related("status").order_by("-archived_at", "-id")[:200]
    return [
        {"id": a.pk, "company": a.company, "role": a.role, "status": board.label_for(a.status.name), "archived_at": _iso(a.archived_at), "url": a.url}
        for a in rows
    ]


@api.get("/dashboard", summary="Every job of the signed-in person, with the columns it can sit in")
def dashboard(request):
    user = request.user
    profile = UserProfile.for_user(user)
    config = SiteConfig.for_user(user, profile=profile)
    now = tz.now_for(user)  # the person's own clock, so "today", deadlines and the greeting turn over at their midnight
    today = now.date()
    bands = list(ScoreBand.objects.all())
    buckets = list(Bucket.objects.all())
    statuses = list(Status.objects.select_related("bucket"))
    areas = list(user.search_areas.all())
    scan.maybe_auto_start(user, profile=profile)
    apps = list(
        Application.objects.filter(owner=user, archived_at__isnull=True)
        .select_related("status", "status__bucket", "source", "posting", "posting__source", "applied_cv")
        .prefetch_related("insights", "documents__kind", "cv_versions", "events", "interviews", "offers")
    )
    prep_progress = assist.prep_progress(user)  # one query for every job's prep plan
    reposts = scan.repost_signals(a.posting for a in apps if a.posting_id)  # one lookup for the page, not two per job
    candidate_text = knowledge.all_candidate_text(config, user)
    closed = next((b for b in buckets if b.is_closed), None)
    cards = []
    for app in apps:
        card = card_for(app, config, bands, areas, profile, reposts, today, candidate_text)
        # Same rule as Application.effective_bucket, without asking the database for the closed stage once per job.
        expired = config.auto_close_expired and app.live_state == "expired" and not app.status.counts_as_applied
        card["bucket_key"] = (closed if expired and closed else app.status.bucket).key
        cards.append(card)
    cards.sort(key=lambda c: (0 if c["urgent"] else 1, -(c["percent"] if c["percent"] is not None else -1)))
    scored = [c["percent"] for c in cards if c["percent"] is not None]
    submitted = [c for c in cards if c["app"].status.counts_as_applied]
    scan_run = scan.current_run(user)
    has_areas = bool(areas)
    next_step = guide.next_step(
        profile, cards, has_areas=has_areas,
        searching=bool(scan_run and scan_run.running),
        prep_due=quiz.due_plans(user, today) if config.prep_enabled else None,
    )
    checked = [c["app"].live_checked_at for c in cards if c["app"].live_checked_at]
    # Drafts the scheduled search prepared (Draft ahead) that the person has not approved or discarded; read from the
    # versions already prefetched on each job, so this adds no queries.
    drafts = sorted(
        ((c["app"], v) for c in cards for v in c["app"].cv_versions.all() if v.draft_ahead and v.kind == "tailored" and not v.approved),
        key=lambda pair: (pair[1].created_at, pair[1].pk), reverse=True,
    )
    followup_apps = list(apply_service.due_followups(user, today))
    followups = [
        {
            "id": a.pk, "company": a.company, "role": a.role, "follow_up_date": a.follow_up_date.isoformat(),
            "applied_date": _iso(a.applied_date),
        }
        for a in followup_apps
    ]
    notifications.sync_dashboard(user, cards, followups)  # the bell: each deadline and follow-up is announced once
    coming = weekly.coming_up(user, today=today, now=now, zone=now.tzinfo)
    worth = dashviz.worth_a_look(
        [c["app"] for c in cards], followup_apps, coming, drafts, preferences.read(profile)["quiet_days"], today, now.tzinfo,
    )
    paperless_on = user.is_staff and config.paperless_enabled and bool(config.effective_paperless_url)
    return {
        "greeting": guide.greeting(user, now),
        "buckets": [{"key": b.key, "label": b.label, "description": b.description, "is_closed": b.is_closed} for b in buckets],
        "statuses": [
            {"id": s.pk, "name": s.name, "label": board.label_for(s.name), "bucket_key": s.bucket.key, "color": s.color, "counts_as_applied": s.counts_as_applied}
            for s in statuses
        ],
        "band_labels": [b.label for b in bands],
        "jobs": [_job(c, has_areas, prep_progress) for c in cards],
        "archived": _archived(user),
        "stats": {
            "total": len(cards),
            "submitted": len(submitted),
            "average_match": round(sum(scored) / len(scored)) if scored else None,
            "urgent": sum(1 for c in cards if c["urgent"]),
        },
        "followups": followups,
        "worth_a_look": worth,
        "coming_up": coming,
        "upcoming_interviews": [
            {
                "id": i.pk, "when": i.scheduled_at.isoformat(), "kind": i.get_kind_display(),
                "company": i.application.company, "role": i.application.role, "job_id": i.application_id,
            }
            for i in upcoming_interviews(user)
        ],
        "drafts": [
            {
                "id": v.pk, "job_id": a.pk, "company": a.company, "role": a.role,
                "flagged_count": len(v.check_report or []), "created_at": _iso(v.created_at),
            }
            for a, v in drafts[:10]
        ],
        "next_step": next_step,
        "can_scan": JobSource.for_user(user, enabled=True).exists(),
        "checked_at": _iso(max(checked)) if checked else None,
        "has_areas": has_areas,
        "urgent_days": config.urgent_days,
        "prep_enabled": config.prep_enabled,
        "judge_label": config.get_ai_provider_display(),
        "paperless_on": paperless_on,
        "paperless_url": config.effective_paperless_url if paperless_on else "",
        "can_import": user.is_staff and bool(config.careerops_path),
        "scan": _scan_payload(scan_run) if scan_run else None,
        "source_trouble": sourcehealth.last_search_trouble(user),  # {"total", "trouble"} of the last finished search, or None
        "search_summary": _search_summary(profile, config, areas),
        "ai_prompt": {"show": _wants_ai_key(profile, config)},
    }


def _wants_ai_key(profile, config) -> bool:
    """True when nothing but the free keyword check is set up for this person and they have not said "not now": the dashboard then
    asks, first of all, for a Google AI Studio key (a free key is the easiest way to turn the deeper fit checks on)."""
    if preferences.read(profile)["ai_prompt_dismissed"]:
        return False
    return config.ai_provider == "none" and not profile.ai_key_encrypted


def _search_summary(profile, config, areas) -> dict:
    """What drives the person's matches, in a few plain facts, for the dashboard's "Your search" card (each links to its place in the profile)."""
    def mode(area):
        kinds = [label for flag, label in ((area.allow_remote, "remote"), (area.allow_hybrid, "hybrid"), (area.allow_onsite, "on-site")) if flag]
        return ", ".join(kinds) if kinds else "any kind of work"

    return {
        "roles": [line.strip() for line in profile.target_roles.splitlines() if line.strip()][:8],
        "places": [{"place": a.place + (f", {a.city}" if a.city else ""), "mode": mode(a)} for a in areas][:8],
        "remote": profile.get_remote_preference_display(),
        "salary_floor": profile.salary_floor.strip(),
        "alerts_on": bool(profile.scan_digest_enabled),
        "alerts_available": bool(config.scan_emails_enabled),
        "has_cv": bool(profile.profile_cv.strip()),
        "ai": "keyword" if config.ai_provider == "none" else config.get_ai_provider_display(),
    }


# --- actions on one job --------------------------------------------------------------------------

@api.patch("/jobs/{job_id}/status", summary="Move a job to another status")
def set_job_status(request, job_id: int, payload: StatusIn):
    app = owned(request, job_id)
    status = get_object_or_404(Status.objects.select_related("bucket"), pk=payload.status)
    changed = board.change_status(app, status)
    note = payload.note.strip()
    if note:
        Event.objects.create(application=app, kind="note", text=f"Reply pasted: {note}"[:500])
    return {"ok": True, "changed": changed, "status_id": status.pk, "status": status.name, "label": board.label_for(status.name), "bucket_key": status.bucket.key}


@api.post("/jobs/{job_id}/evaluate", summary="Check how well a job fits")
def evaluate_job(request, job_id: int):
    app = owned(request, job_id)
    if throttled(request.user, "evaluate", settings.STILLOPEN_EVALS_PER_HOUR):
        raise too_many()
    try:
        result = ai.evaluate_application(app, SiteConfig.for_user(request.user))
    except ai.AIError as exc:
        raise HttpError(400, str(exc))
    return {"ok": True, "match_percent": result["match_percent"], "method": app.ai_method}


# --- search and open/closed progress -------------------------------------------------------------

def _progress(run, extra=False) -> dict:
    if run is None:
        out = {"running": False, "done": 0, "total": 0, "error": ""}
        if extra:
            out.update({"found": 0, "added": 0})
        return out
    out = {"running": run.running, "done": run.done, "total": run.total, "error": run.error}
    if extra:
        out.update({"found": run.found, "added": run.added})
    return out


def _scan_payload(run, log: bool = False) -> dict:
    """A search run as the dashboard's search card needs it: progress and the plain note.

    What each source gave (about a hundred rows) only comes with `log=True`: it is the one big part, and it is only looked at
    when the person opens the log, so the dashboard and the progress polling leave it out and say how many rows there are."""
    if run is None:
        return {**_progress(None, extra=True), "note": "", "started_at": None, "finished_at": None, "phase": "done", "entries_count": 0, **({"entries": []} if log else {})}
    phase = "done" if not run.running else "sorting" if run.total > 0 and run.done >= run.total else "reading"
    out = {
        **_progress(run, extra=True),
        "note": run.note, "started_at": _iso(run.started_at), "finished_at": _iso(run.finished_at), "phase": phase,
        "entries_count": run.entries.count(),
    }
    if log:
        out["entries"] = [
            {
                "source": e.source_name, "connector": e.get_connector_display(), "found": e.found, "matched": e.matched,
                "added": e.added, "duplicates": e.duplicates, "outside": e.outside, "error": e.error,
            }
            for e in run.entries.all()
        ]
    return out


@api.post("/scan", summary="Search for new jobs")
def scan_start(request):
    if throttled(request.user, "scan", settings.STILLOPEN_SCANS_PER_HOUR):
        raise too_many()
    return _scan_payload(scan.start_run(request.user))


@api.get("/scan/status", summary="Progress of the person's latest search")
def scan_status(request, log: bool = False):
    return _scan_payload(scan.current_run(request.user), log=log)


@api.post("/liveness", summary="Check which jobs are still open")
def liveness_start(request):
    if throttled(request.user, "liveness", settings.STILLOPEN_CHECKS_PER_HOUR):
        raise too_many()
    return _progress(liveness.start_run(request.user))


@api.get("/liveness/status", summary="Progress of the latest open/closed check")
def liveness_status(request):
    return _progress(liveness.current_run(request.user))


# --- career-ops import (site admins only) ---------------------------------------------------------------------

@api.post("/import", summary="Import the career-ops tracker, reports and PDFs (site admins only)")
def import_tracker(request):
    if not request.user.is_staff:
        raise HttpError(403, "Only site admins can do that.")
    try:
        counts = careerops.import_all(SiteConfig.for_user(request.user), request.user)
    except careerops.ImportErrorMessage as exc:
        raise HttpError(400, str(exc))
    return {"ok": True, **counts, "message": f"Imported: {counts.get('created', 0)} new, {counts.get('updated', 0)} refreshed"}


# --- the rest of the app: every other module in this package that defines `router` is mounted here ---------

import importlib  # noqa: E402
import pkgutil  # noqa: E402

for _info in pkgutil.iter_modules(importlib.import_module(__package__).__path__):
    if _info.name in ("routes", "common"):
        continue
    _module = importlib.import_module(f"{__package__}.{_info.name}")
    if hasattr(_module, "router"):
        api.add_router("", _module.router)
