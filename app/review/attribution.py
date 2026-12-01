"""Public model attribution from successful, durable review-pass metadata."""

from collections.abc import Sequence

from app.jobs.models import ReviewJob, ReviewPass
from app.review.model_catalog import CLI_DEFAULT, MODEL_ID_RE

MODEL_NAMES = {
    "gpt-6.2-sol": "GPT-6.2 Sol",
    "gpt-6.2-astra": "GPT-6.2 Astra",
    "gpt-6.1-sol": "GPT-6.1 Sol",
    "gpt-6.1-terra": "GPT-6.1 Terra",
    "gpt-6-sol": "GPT-6 Sol",
    "gpt-6-luna": "GPT-6 Luna",
    "gpt-5.6-sol": "GPT-5.6 Sol",
    "gpt-5.6-terra": "GPT-5.6 Terra",
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "gpt-5.5": "GPT-5.5",
}
EFFORT_NAMES = {"low": "Low", "medium": "Medium", "high": "High", "default": "Default effort"}
UNKNOWN_ATTRIBUTION = "*Review model: Unknown*"


def _configuration(model: str | None, effort: str) -> str:
    if model is None:
        name = "Codex CLI default"
    elif MODEL_ID_RE.fullmatch(model):
        name = MODEL_NAMES.get(model, model)
    else:
        name = "Unknown"
    effort_name = EFFORT_NAMES.get(effort)
    return f"{name} · {effort_name}" if effort_name else name


def attribution_for(job: ReviewJob, passes: Sequence[ReviewPass]) -> str:
    """Never infer an actual provider model from mutable global policy.

    A verified explicit Job snapshot plus a successful matching pass supports
    the concise 'Reviewed with' wording. Other outcomes describe the recorded
    execution configuration without claiming provider-confirmed identity.
    """

    successful = [record for record in passes if record.state == "SUCCEEDED"]
    if not successful:
        return UNKNOWN_ATTRIBUTION
    configurations = list(
        dict.fromkeys(_configuration(record.model, record.effort) for record in successful)
    )
    if len(configurations) > 1:
        return f"*Review configurations: {'; '.join(configurations)}*"
    record = successful[0]
    description = configurations[0]
    if record.model is None:
        return f"*Review model: {description}*"
    if (
        record.model == job.model
        and record.effort == job.reasoning_effort
        and job.model_verification_id is not None
        and job.model_source != CLI_DEFAULT
        and MODEL_ID_RE.fullmatch(record.model)
    ):
        return f"*Reviewed with {description}*"
    if not MODEL_ID_RE.fullmatch(record.model):
        return UNKNOWN_ATTRIBUTION
    return f"*Review configuration: {description}*"
