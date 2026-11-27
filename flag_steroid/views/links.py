"""Deep links into the Flagsmith UI (FLAGSMITH_UI_URL)."""
from ..config import settings


def ui() -> str:
    return settings().flagsmith_ui_url.rstrip("/")


def feature(project_id: int | None, env_key: str | None, feature_id: int | None) -> str:
    return f"{ui()}/project/{project_id}/environment/{env_key}/features?feature={feature_id}"


def identities(project_id: int | None, env_key: str | None) -> str:
    return f"{ui()}/project/{project_id}/environment/{env_key}/users"


def experiment(project_id: int | None, env_key: str | None, exp_id: int) -> str:
    return f"{ui()}/project/{project_id}/environment/{env_key}/experiments/{exp_id}"


def segment(project_id: int | None, segment_id: int | None) -> str:
    return f"{ui()}/project/{project_id}/segments?id={segment_id}" if project_id else "#"
