"""Deterministic SMART evidence, approved language and maintenance guidance.

The LLM may choose an emphasis, never a fact, diagnosis, date or action.
The temperature threshold is the existing Uyamaa review rule, not a
manufacturer-specific operating limit. Non-zero counters are observations,
not proof of imminent failure or a particular physical fault.
"""
from datetime import datetime, timezone
from math import isfinite

RISK_LEVELS = {"low": "Low", "medium": "Medium", "high": "High"}
RISK_ORDER = {"Low": 0, "Medium": 1, "High": 2}

# Stable vocabulary shared with the fleet API's existing anomaly labels.
# metric, human label, focus group, unit, accepted legacy labels
RULES = (
    ("reallocated_sectors", "reallocated sectors", "media", "count",
     ("high reallocated sectors", "reallocated sectors")),
    ("current_pending_sector", "pending sectors", "media", "count",
     ("pending sectors detected", "pending sectors", "current pending sectors")),
    ("offline_uncorrectable", "offline uncorrectable sectors", "media", "count",
     ("offline uncorrectable sectors", "offline uncorrectable")),
    ("reported_uncorrectable", "reported uncorrectable errors", "integrity", "count",
     ("reported uncorrectable errors", "reported uncorrectable", "uncorrectable errors")),
    ("end_to_end_error", "end-to-end errors", "integrity", "count",
     ("end-to-end errors", "end to end errors", "end-to-end error")),
    ("spin_retry_count", "spin retries", "mechanical", "count",
     ("spin retries", "spin retry count", "high spin retry count")),
    ("temperature", "temperature", "thermal", "C",
     ("high temperature", "elevated temperature")),
    ("command_timeout", "command timeouts", "communication", "count",
     ("command timeouts", "command timeout")),
)

FOCUS_GROUPS = ("overview", "media", "integrity", "mechanical", "thermal", "communication")
TEMPERATURE_REVIEW_C = 45
MAX_MESSAGE = 400

BACKUP = "Verify that a current, recoverable backup exists before disruptive maintenance."
STEPS = {
    "High": [BACKUP, "Prioritise technician review and prepare a compatible replacement if indicated."],
    "Medium": ["Arrange a technician inspection and continue monitoring the drive."],
}
GROUP_ACTIONS = {
    "media": "Review sector-error history and follow the approved storage diagnostic procedure after protecting data.",
    "integrity": "Review data-integrity errors, controller events and storage system logs.",
    "mechanical": "Investigate spin-retry errors and power delivery with a technician.",
    "thermal": "Inspect cooling and airflow; compare temperature with the manufacturer's operating limits.",
    "communication": "Review timeout events, storage logs, connections and the controller path.",
}


def _normalise(text: str) -> str:
    return " ".join(text.casefold().split())


def _time(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def chronological_pair(current: dict, previous: dict) -> bool:
    """Do not infer chronological order from reading IDs or ingestion order."""
    if current.get("drive_id") != previous.get("drive_id"):
        return False
    if current.get("reading_id") == previous.get("reading_id"):
        return False
    now, before = _time(current.get("collected_at")), _time(previous.get("collected_at"))
    return now is not None and before is not None and before < now


def _measurement(value, unit):
    # Also safe when called from the fleet service without Pydantic validation.
    if type(value) not in (int, float) or not isfinite(value):
        return None
    if unit == "C":
        return value if -40 <= value <= 150 else None
    return int(value) if 0 <= value <= 2**63 - 1 and int(value) == value else None


def collect_evidence(anomalies=None, current=None, previous=None):
    """Return recognised, currently abnormal observations and their provenance.

    If a structured current reading is supplied, it is authoritative over legacy
    anomaly strings. Unknown labels are never repeated or sent to the model.
    Previous values are included only for demonstrably earlier, same-drive samples.
    """
    items = []
    labels = {_normalise(a) for a in (anomalies or []) if isinstance(a, str)}
    comparable = current is not None and previous is not None and chronological_pair(current, previous)
    for metric, label, group, unit, aliases in RULES:
        value = prior = delta = None
        change = None
        if current is not None:
            value = _measurement(current.get(metric), unit)
            if value is None or not (value >= TEMPERATURE_REVIEW_C if unit == "C" else value > 0):
                continue
            if comparable:
                prior = _measurement(previous.get(metric), unit)
            if prior is not None:
                delta = value - prior
                if delta > 0:
                    change = "increased"
                elif delta == 0:
                    change = "unchanged"
                elif unit == "count" and metric != "current_pending_sector":
                    change = "decreased_or_reset"  # not evidence of recovery
                else:
                    change = "decreased"
            source = "smart_reading"
        else:
            if not labels.intersection(aliases):
                continue
            source = "anomaly_label"
        items.append({"metric": metric, "label": label, "category": group, "unit": unit,
                      "value": value, "previous_value": prior, "delta": delta,
                      "change": change, "source": source})
    return items


def assessment_basis(anomalies=None, current=None):
    if current is not None:
        return "smart_reading"
    return "anomaly_labels" if collect_evidence(anomalies) else "no_recognised_evidence"


def available_focus(evidence):
    return ["overview"] + [group for group in FOCUS_GROUPS[1:]
                           if any(item["category"] == group for item in evidence)]


def default_focus(evidence):
    options = available_focus(evidence)
    return options[1] if len(options) > 1 else "overview"


def _format_value(value, unit):
    return (f"{value:g}°C" if unit == "C" else str(value))


def _describe(item):
    label = item["label"]
    if item["value"] is None:
        return "high temperature" if item["metric"] == "temperature" else label
    text = f"{label}: {_format_value(item['value'], item['unit'])}"
    if item["previous_value"] is not None:
        text += f" (previous {_format_value(item['previous_value'], item['unit'])})"
    return text


def render_message(drive_id, score, risk, evidence, basis, focus="overview"):
    """Render only deterministic, allowlisted statements; never insert LLM prose."""
    prefix = f"Drive {drive_id}: model risk score {score:.0%} ({risk}). "
    if not evidence:
        if basis == "smart_reading":
            return prefix + "No monitored anomaly was identified in the supplied values; review the reading and model result."
        return prefix + "No recognised SMART anomaly was supplied; review the reading and model result."
    ordered = sorted(evidence, key=lambda item: item["category"] != focus) if focus != "overview" else evidence
    intro = "SMART observations: " if basis == "smart_reading" else "Reported SMART indicators: "
    details = []
    omitted = " Additional indicators are recorded."
    for item in ordered:
        detail = _describe(item)
        candidate = prefix + intro + "; ".join([*details, detail]) + "."
        if len(candidate) + len(omitted) > MAX_MESSAGE:
            break
        details.append(detail)
    if not details:  # defensive; valid input sizes normally make this impossible
        return prefix + "Review the recorded SMART indicators."
    text = prefix + intro + "; ".join(details) + "."
    if len(details) < len(ordered):
        text += omitted
    return text


def recommended_steps(risk, evidence):
    """All actions come from application policy, independently of the LLM."""
    if risk not in STEPS:
        return []
    groups = set(available_focus(evidence)[1:])
    steps = []
    if risk == "High" or groups.intersection({"media", "integrity", "mechanical"}):
        steps.append(BACKUP)
    steps.extend(GROUP_ACTIONS[group] for group in FOCUS_GROUPS[1:] if group in groups)
    if risk == "High":
        steps.append(STEPS["High"][-1])
    else:
        steps.append(STEPS["Medium"][0])
    return steps


def template_message(drive_id, probability, anomalies, risk="High", current=None, previous=None):
    evidence = collect_evidence(anomalies, current, previous)
    return render_message(drive_id, probability, risk, evidence,
                          assessment_basis(anomalies, current), default_focus(evidence))


def message_is_safe(text, drive_id, probability, anomalies, risk="High"):
    """Compatibility helper: exact allowlist, not a permissive free-text check."""
    evidence = collect_evidence(anomalies)
    basis = assessment_basis(anomalies)
    return any(text == render_message(drive_id, probability, risk, evidence, basis, focus)
               for focus in available_focus(evidence))


def trend_from(history, risk):
    """Risk-category comparison only; not a diagnosis or a failure-time forecast."""
    if not history:
        return "new"
    before, now = RISK_ORDER.get(history[-1], 0), RISK_ORDER.get(risk, 0)
    return "rising" if now > before else "falling" if now < before else "steady"
