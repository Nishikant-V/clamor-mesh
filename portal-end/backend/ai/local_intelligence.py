"""Deterministic offline emergency intelligence.

Works without Gemini, DNS, or any network connection. The rules here never
claim to be model output: they power explicit local/fallback responses
(``/api/ai/local/triage``, offline rescue plans and briefs) while the normal
Gemini path in ``ai.process`` keeps its existing status semantics.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from packets.serial_schema import Category, decode_needs
from schemas.agent import AgentBriefOut, AgentEvidence, RescuePlan

logger = logging.getLogger(__name__)

VALID_RESPONDERS = (
    "medical_ems",
    "fire_rescue",
    "law_enforcement",
    "technical_sar",
    "humanitarian_care",
    "coast_guard",
)

CATEGORY_LABELS = {
    0: "Unknown",
    1: "Medical",
    2: "Trapped person",
    3: "Fire",
    4: "Flood",
    5: "Structural collapse",
    6: "Security",
    7: "Hazmat",
    8: "Other",
}

# ai_priority uses the Gemini convention: 5 = immediate life threat, 1 = low.
_CATEGORY_BASE_PRIORITY = {
    0: 2,
    1: 4,
    2: 5,
    3: 5,
    4: 3,
    5: 4,
    6: 3,
    7: 4,
    8: 2,
}

_CATEGORY_RESPONDERS: dict[int, list[str]] = {
    0: ["humanitarian_care"],
    1: ["medical_ems"],
    2: ["technical_sar", "fire_rescue"],
    3: ["fire_rescue"],
    4: ["coast_guard", "technical_sar"],
    5: ["technical_sar", "fire_rescue"],
    6: ["law_enforcement"],
    7: ["fire_rescue", "medical_ems"],
    8: ["humanitarian_care"],
}

_LIFE_THREAT_TERMS = (
    "not breathing",
    "can't breathe",
    "cannot breathe",
    "breathing difficulty",
    "unconscious",
    "unresponsive",
    "heavy bleeding",
    "bleeding heavily",
    "severe bleeding",
    "heart attack",
    "cardiac",
    "seizure",
    "drowning",
    "trapped",
    "pinned",
    "buried",
    "collapse",
    "collapsed",
    "explosion",
    "blast",
    "gas leak",
    "smoke",
    "flames",
    "fire",
    "electrocuted",
    "poison",
    "overdose",
    "attack",
    "weapon",
    "stabbing",
    "shooting",
    "child",
    "baby",
    "infant",
    "elderly",
    "pregnant",
)

_RESPONDER_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("medical_ems", ("injur", "bleed", "breath", "unconscious", "unresponsive", "pain", "heart", "medical", "hurt", "wound", "fracture", "burn")),
    ("fire_rescue", ("fire", "smoke", "flame", "blast", "explosion", "gas", "hazmat", "chemical", "burning")),
    ("technical_sar", ("trapp", "pinned", "stuck", "collapse", "rubble", "debris", "rescue", "stranded", "elevator")),
    ("law_enforcement", ("attack", "weapon", "gun", "shot", "stab", "rob", "threat", "violence", "riot", "security")),
    ("coast_guard", ("flood", "water", "drown", "river", "rising", "shore", "boat", "lake")),
    ("humanitarian_care", ("shelter", "food", "water", "meds", "medicine", "blanket", "vulnerable", "elderly", "child")),
)

_APPROACH_BY_CATEGORY = {
    0: "Confirm the emergency type and location from the field report, then assign the closest suitable crew.",
    1: "Send medical_ems by the mapped road access, stage clear of traffic, and confirm injury count and consciousness on arrival.",
    2: "Send technical_sar with fire_rescue support, keep an escape route open, and confirm the scene is structurally stable before entry.",
    3: "Send fire_rescue, approach upwind from the mapped road corridor, and keep civilians clear of smoke and collapse zones.",
    4: "Send coast_guard and technical_sar to the nearest mapped high-ground access; do not enter moving water.",
    5: "Send technical_sar and fire_rescue, isolate the area, and approach only from a verified stable side of the structure.",
    6: "Send law_enforcement, stage outside the immediate threat area, and coordinate safe access to the reported location.",
    7: "Send fire_rescue and medical_ems, approach upwind and uphill, and keep unprotected people out of the hazard area.",
    8: "Send humanitarian_care and confirm the actual need with the reporter before committing specialist resources.",
}

_AVOID_BY_CATEGORY = {
    4: "Avoid flooded roads, underpasses and moving water; do not cross water of unknown depth.",
    3: "Avoid smoke-filled routes, fuel spills and unstable structures; keep an upwind approach.",
    5: "Avoid damaged walls, overhangs and rubble piles; do not enter until stability is confirmed.",
    7: "Avoid the gas or chemical plume and confined spaces until the substance is identified.",
    6: "Avoid approaching the threat directly; wait for law_enforcement to secure the scene.",
}
_DEFAULT_AVOID = (
    "Avoid unverified shortcuts, blocked lanes and any hazard you cannot see; use the mapped road "
    "corridor as a preferred, not guaranteed, approach."
)


@dataclass(frozen=True)
class LocalTriage:
    summary: str
    priority: int
    category: int
    responders: list[str] = field(default_factory=list)


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 3)].rstrip()}..."


def _int_value(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _category_label(category: int) -> str:
    try:
        name = Category(category).name.lower()
    except ValueError:
        name = CATEGORY_LABELS.get(category, "emergency").lower()
    return CATEGORY_LABELS.get(category, name).lower()


def _dedupe_responders(items: Iterable[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item in VALID_RESPONDERS and item not in result:
            result.append(item)
    return result


def _base_priority(category: int, people: int, needs: list[str], message: str) -> int:
    score = _CATEGORY_BASE_PRIORITY.get(category, 2)
    text = message.lower()
    life_terms = any(term in text for term in _LIFE_THREAT_TERMS)
    if life_terms:
        score = max(score, 4)
        if category in {1, 2, 3, 4, 5, 7}:
            score = 5
    if "injured" in needs or "rescue" in needs:
        score = min(5, max(score + 1, 4))
    if "vulnerable" in needs and category in {1, 4, 5, 8}:
        score = min(5, score + 1)
    if people >= 5 and score >= 3:
        score = min(5, score + 1)
    if category in {2, 3}:
        score = 5
    return max(1, min(5, score))


def _responders_for(category: int, needs: list[str], message: str) -> list[str]:
    responders = list(_CATEGORY_RESPONDERS.get(category, ["humanitarian_care"]))
    if "injured" in needs or "meds" in needs:
        responders.insert(0, "medical_ems")
    if "rescue" in needs or "mobility" in needs:
        responders.append("technical_sar")
    if "shelter" in needs or "water" in needs or "vulnerable" in needs:
        responders.append("humanitarian_care")
    text = message.lower()
    for responder, terms in _RESPONDER_TERMS:
        if any(term in text for term in terms):
            responders.append(responder)
    return _dedupe_responders(responders) or ["humanitarian_care"]


def triage_packet(data: dict[str, Any]) -> LocalTriage:
    """Rule-based triage that mirrors the fields Gemini would write."""
    category = _int_value(data.get("category"), 0)
    if category < 0 or category > 8:
        category = 0
    people = max(0, _int_value(data.get("people"), 0))
    needs_bits = max(0, _int_value(data.get("needs"), 0))
    needs = decode_needs(needs_bits)
    message = _clip(data.get("message"), 300)
    location = _clip(data.get("location"), 120)

    priority = _base_priority(category, people, needs, message)
    responders = _responders_for(category, needs, message)

    label = _category_label(category)
    if label and not label.endswith("emergency"):
        label = f"{label} emergency"
    else:
        label = "Emergency"
    where = f" at {location}" if location else ""
    if people > 0:
        people_text = f" for {people} {'person' if people == 1 else 'people'}"
    elif category in {1, 2, 3, 4, 5, 7}:
        people_text = " (people count not reported)"
    else:
        people_text = ""
    summary_parts = [f"{label}{where}{people_text}."]
    if message:
        summary_parts.append(f'Field report: "{message}".')
    if needs:
        summary_parts.append(f"Needs: {', '.join(needs)}.")
    if data.get("gps_lat") is None or data.get("gps_lon") is None:
        summary_parts.append("No GPS coordinates were provided.")
    summary = _clip(" ".join(summary_parts), 600)
    return LocalTriage(
        summary=summary,
        priority=priority,
        category=category,
        responders=responders,
    )


def _report_data(report: Any) -> dict[str, Any]:
    return {
        "msg_id": getattr(report, "msg_id", None),
        "category": getattr(report, "category", 0),
        "people": getattr(report, "people", 0),
        "needs": getattr(report, "needs", 0),
        "location": getattr(report, "location", ""),
        "message": getattr(report, "message", ""),
        "gps_lat": getattr(report, "gps_lat", None),
        "gps_lon": getattr(report, "gps_lon", None),
    }


def _draft_for(report: Any, cluster: list[Any]) -> str:
    location = (getattr(report, "location", "") or "your reported location").strip()
    people = getattr(report, "people", 0) or "unknown number of"
    people_text = f"{people} " + ("person" if getattr(report, "people", 0) == 1 else "people")
    detail = _clip(getattr(report, "message", ""), 110)
    category = _category_label(_int_value(getattr(report, "category", 0)))
    context = f"We received your {category} report at {location} for {people_text}."
    if detail:
        context += f' You reported: "{detail}"'
    if getattr(report, "category", 0) == 3:
        question = "Reply 1 if you can move, 2 if injured, 3 if trapped, or 4 if smoke/fire is getting worse."
    elif getattr(report, "category", 0) == 4:
        question = "Reply 1 if you are above the water, 2 if injured, 3 if stranded, or 4 if water is rising."
    elif getattr(report, "category", 0) == 5:
        question = "Reply 1 if you can move, 2 if injured, 3 if trapped, or 4 if the structure shifted."
    else:
        question = "Reply 1 if you can move, 2 if injured, 3 if trapped, or 4 if conditions changed."
    if len(cluster) > 1:
        context += f" Net0 linked this with {len(cluster) - 1} nearby report(s)."
    return f"{context} {question} Stay where you are unless there is immediate danger."[:400]


def build_local_plan(
    report: Any,
    cluster: list[Any],
    *,
    draft: str | None = None,
    network: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> RescuePlan:
    """Deterministic rescue plan used when Gemini is unavailable or fails."""
    triage = triage_packet(_report_data(report))
    category = triage.category
    location = (getattr(report, "location", "") or "").strip()
    message = _clip(getattr(report, "message", ""), 260)
    people = _int_value(getattr(report, "people", 0))
    needs = decode_needs(_int_value(getattr(report, "needs", 0)))
    has_gps = getattr(report, "gps_lat", None) is not None and getattr(report, "gps_lon", None) is not None

    label = CATEGORY_LABELS.get(category, "Emergency")
    title = _clip(
        f"{label} emergency" + (f" - {location}" if location else " - location not provided"),
        160,
    )
    summary = triage.summary
    if len(cluster) > 1:
        summary = _clip(
            f"{summary} Linked with {len(cluster) - 1} nearby report(s) in the same incident.",
            600,
        )
    approach = _APPROACH_BY_CATEGORY.get(category, _APPROACH_BY_CATEGORY[0])
    avoid = _AVOID_BY_CATEGORY.get(category, _DEFAULT_AVOID)

    evidence: list[AgentEvidence] = [
        AgentEvidence(
            label="Field report",
            detail=message or "No message text was provided.",
            tone="confirmed" if message else "unknown",
        ),
        AgentEvidence(
            label="Report classification",
            detail=(
                f"{CATEGORY_LABELS.get(category, 'Unknown')}, "
                f"{people if people > 0 else 'unknown number of'} people"
                + (f", needs: {', '.join(needs)}" if needs else ", no needs flags")
            ),
            tone="confirmed",
        ),
        AgentEvidence(
            label="Location",
            detail=location or ("GPS coordinates provided" if has_gps else "No location or GPS provided."),
            tone="confirmed" if location or has_gps else "warning",
        ),
        AgentEvidence(
            label="Suggested response",
            detail=", ".join(triage.responders),
            tone="confirmed",
        ),
    ]
    if len(cluster) > 1:
        evidence.append(
            AgentEvidence(
                label="Linked reports",
                detail=f"{len(cluster)} reports clustered by proximity.",
                tone="confirmed",
            )
        )
    offline_nodes = [
        item for item in (network or []) if str(item.get("status", "")).lower() != "online"
    ]
    if offline_nodes:
        evidence.append(
            AgentEvidence(
                label="Mesh network",
                detail=f"{len(offline_nodes)} node(s) offline in the latest network snapshot.",
                tone="warning",
            )
        )

    unknowns = ["Scene safety and hazards are unconfirmed until responders arrive."]
    if not has_gps:
        unknowns.append("No GPS coordinates were provided; road routing is unavailable.")
    if not location:
        unknowns.append("Location text was not provided.")
    if people <= 0:
        unknowns.append("People count was not reported.")
    if not message:
        unknowns.append("No free-text details were provided.")
    if len(cluster) <= 1:
        unknowns.append("Whether other nearby people have unreported emergencies.")

    generated = now or datetime.now(timezone.utc)
    return RescuePlan(
        report_id=int(getattr(report, "id")),
        cluster_id=getattr(report, "cluster_id", None) or f"incident-{getattr(report, 'id')}",
        priority=triage.priority,
        title=title,
        summary=summary,
        approach=approach,
        avoid=avoid,
        confidence="MEDIUM" if has_gps and (location or message) else "LOW",
        evidence=evidence[:8],
        unknowns=unknowns[:8],
        draft=_clip(draft or _draft_for(report, cluster), 400),
        route=[],
        route_label="Route not drawn",
        route_note="Responder GPS is not available in this portal.",
        generated_at=generated,
        source="local",
    )


def build_local_brief(
    reports: list[Any],
    groups: dict[str, list[Any]],
    network: list[dict[str, Any]] | None,
    *,
    now: datetime | None = None,
) -> AgentBriefOut:
    """Deterministic operational brief for offline/no-Gemini mode."""
    generated = now or datetime.now(timezone.utc)
    network = network or []
    online = [item for item in network if str(item.get("status", "")).lower() == "online"]
    total_people = sum(_int_value(getattr(report, "people", 0)) for report in reports)

    scored = sorted(
        reports,
        key=lambda report: (
            -triage_packet(_report_data(report)).priority,
            -_int_value(getattr(report, "people", 0)),
            -_int_value(getattr(report, "id", 0)),
        ),
    )
    top = scored[0] if scored else None
    top_triage = triage_packet(_report_data(top)) if top is not None else None
    top_label = CATEGORY_LABELS.get(top_triage.category, "Emergency") if top_triage else "Emergency"
    top_location = (getattr(top, "location", "") or "").strip() if top is not None else ""

    highlights: list[str] = []
    for report in scored[:4]:
        triage = triage_packet(_report_data(report))
        location = (getattr(report, "location", "") or "location not shared").strip()
        people = _int_value(getattr(report, "people", 0))
        people_text = f"{people} people" if people else "people unknown"
        highlights.append(
            _clip(
                f"P{triage.priority} local triage: {CATEGORY_LABELS.get(triage.category, 'Emergency')} at {location} ({people_text})",
                120,
            )
        )

    if top is not None:
        insight = _clip(
            f"{len(reports)} open report(s) across {len(groups)} incident cluster(s); "
            f"most urgent local triage is {top_label.lower()}"
            + (f" at {top_location}" if top_location else "")
            + ".",
            300,
        )
        summary = _clip(
            f"Offline deterministic brief (Gemini not used): {len(reports)} report(s), "
            f"{total_people if total_people else 'unknown'} people reported. "
            f"Suggested responder types: {', '.join(top_triage.responders if top_triage else [])}. "
            "Verify hazards and location before dispatch.",
            800,
        )
    else:
        insight = "No emergency reports are currently available."
        summary = "Offline deterministic brief: the board is clear."

    signals = [
        f"{len(online)} of {len(network)} mesh node(s) online" if network else "No mesh node telemetry yet",
        f"{len(groups)} proximity cluster(s), {len(reports)} open report(s)",
    ]
    if any((getattr(report, "ai_summary", None) or "").strip() for report in reports):
        signals.append("Some reports include stored Gemini summaries")
    else:
        signals.append("No stored Gemini summaries; local rules triage shown")

    verify = ["Scene safety and hazards are unconfirmed."]
    if any(getattr(report, "gps_lat", None) is None or getattr(report, "gps_lon", None) is None for report in reports):
        verify.append("Some reports lack GPS coordinates and cannot be routed.")
    if any(_int_value(getattr(report, "people", 0)) <= 0 for report in reports):
        verify.append("Some reports do not include a people count.")
    verify = verify[:8]

    return AgentBriefOut(
        report_count=len(reports),
        incident_count=len(groups),
        insight=insight,
        highlights=highlights,
        summary=summary,
        signals=signals[:8],
        verify=verify,
        generated_at=generated,
        source="local",
    )
