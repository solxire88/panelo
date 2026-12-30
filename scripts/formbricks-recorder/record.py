"""Drive the throwaway Formbricks to record webhook fixtures (task 6). Standard library only.

    python record.py setup     create the survey and a signed webhook that points at the capture sink
    python record.py send      submit sample responses through the public client API
    python record.py export    copy the captured webhooks to tests/contract/fixtures/formbricks/

Settings come from .env (gitignored): FB_API_KEY, plus FB_BASE_URL (default http://127.0.0.1:3055).
Everything here is synthetic: no real respondent data is ever used.
"""

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = os.environ.get("FB_BASE_URL", "http://127.0.0.1:3055")
STATE = HERE / "state.json"  # ids created by `setup` (gitignored)


def env() -> dict[str, str]:
    values = {}
    for line in (HERE / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    return values


def call(
    method: str, path: str, body: dict | None = None, *, key: str | None = None
) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["x-api-key"] = key
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def cuid2_like(seed: str) -> str:
    """Formbricks wants cuid2-shaped ids for blocks and endings: a letter, then 23 lowercase alphanumerics."""
    digest = hashlib.sha256(seed.encode()).hexdigest()
    return "b" + digest[:23]


def setup() -> None:
    key = env()["FB_API_KEY"]
    status, me = call("GET", "/api/v1/management/me", key=key)
    assert status == 200, me
    workspace_id = me["workspace"]["id"]

    if STATE.exists():
        survey_id = json.loads(STATE.read_text(encoding="utf-8"))["survey_id"]
        print("survey already created:", survey_id)
        return create_webhook(key, workspace_id, survey_id)

    survey = json.loads((HERE / "survey.json").read_text(encoding="utf-8"))
    survey["workspaceId"] = workspace_id
    for block in survey["blocks"]:
        block["id"] = cuid2_like("block:" + block["id"])
    for ending in survey["endings"]:
        ending["id"] = cuid2_like("ending:" + ending["id"])
    status, created = call("POST", "/api/v1/management/surveys", survey, key=key)
    print("create survey:", status, json.dumps(created)[:600])
    assert status in (200, 201), created
    survey_id = created["data"]["id"]
    STATE.write_text(
        json.dumps({"workspace_id": workspace_id, "survey_id": survey_id}), encoding="utf-8"
    )
    create_webhook(key, workspace_id, survey_id)


def create_webhook(key: str, workspace_id: str, survey_id: str) -> None:
    webhook = {
        "workspaceId": workspace_id,
        "name": "contract-fixtures",
        "url": "http://capture:8000/hooks/formbricks_main",
        "source": "user",
        "triggers": ["responseCreated", "responseUpdated", "responseFinished"],
        "surveyIds": [survey_id],
    }
    status, hook = call("POST", "/api/v1/webhooks", webhook, key=key)
    assert status == 200, hook
    state = json.loads(STATE.read_text(encoding="utf-8"))
    # Formbricks generates the signing secret itself. It is a test-only secret for a throwaway instance.
    state["webhook_id"], state["webhook_secret"] = hook["data"]["id"], hook["data"]["secret"]
    STATE.write_text(json.dumps(state), encoding="utf-8")
    print("webhook created:", hook["data"]["id"], "(secret saved to state.json)")


RESPONDENTS = {
    # name: (hidden fields, [partial answer steps]); every step is sent as a delta on purpose, to find
    # out whether the webhook body carries cumulative answers or only what changed.
    "adult_smoker": (
        {"panelist_id": "P-FR-000101", "panel_source": "panel_fr_a", "sample_cell": "A"},
        [
            {"consent": "accepted"},
            {"age_band": "35-44", "smoker_type": "I smoke every day"},
            {
                "overall_liking": "Like moderately",
                "jar_strength": "Just about right",
                "purchase_intent": "Probably would buy",
                "comment": "Smooth taste, a bit light. Reach me on 06 12 34 56 78 if needed.",
            },
        ],
    ),
    "underage": (
        {"panelist_id": "P-BE-000202", "panel_source": "panel_be_b", "sample_cell": "B"},
        [
            {"consent": "accepted"},
            {"age_band": "Under 18", "smoker_type": "I smoke occasionally"},
            {
                "overall_liking": "Like slightly",
                "jar_strength": "Much too strong",
                "purchase_intent": "Might or might not buy",
            },
        ],
    ),
}


def send() -> None:
    state = json.loads(STATE.read_text(encoding="utf-8"))
    env_id, survey_id = state["workspace_id"], state["survey_id"]
    for name, (hidden, steps) in RESPONDENTS.items():
        answers: dict[str, str] = {}
        response_id = None
        for number, step in enumerate(steps, start=1):
            last = number == len(steps)
            payload = {"surveyId": survey_id, "finished": last, "data": step}
            if response_id is None:
                # Hidden fields travel inside `data`, keyed by field id (a top-level key is ignored).
                payload["data"] = {**hidden, **step}
                status, body = call("POST", f"/api/v1/client/{env_id}/responses", payload)
                response_id = body.get("data", {}).get("id")
            else:
                status, body = call(
                    "PUT", f"/api/v1/client/{env_id}/responses/{response_id}", payload
                )
            answers.update(step)
            print(f"{name} step {number}/{len(steps)}: HTTP {status} {json.dumps(body)[:200]}")
            assert status in (200, 201), body


EVENT_NAMES = [
    "01_response_created",
    "02_response_updated_partial",
    "03_response_updated_finished",
    "04_response_finished",
]


def export() -> None:
    """Copy captures to tests/contract/fixtures/formbricks/<respondent>/ with readable names."""
    state = json.loads(STATE.read_text(encoding="utf-8"))
    out = HERE.parents[1] / "tests" / "contract" / "fixtures" / "formbricks"
    captured = sorted((HERE / "captured").glob("*.json"))
    assert len(captured) == len(RESPONDENTS) * len(EVENT_NAMES), (
        f"expected 8 captures, got {len(captured)}"
    )
    for index, name in enumerate(RESPONDENTS):
        folder = out / name
        folder.mkdir(parents=True, exist_ok=True)
        for offset, event_name in enumerate(EVENT_NAMES):
            source = captured[index * len(EVENT_NAMES) + offset]
            record = json.loads(source.read_text(encoding="utf-8"))
            expected = {
                "01": "responseCreated",
                "02": "responseUpdated",
                "03": "responseUpdated",
                "04": "responseFinished",
            }
            assert json.loads(record["body"])["event"] == expected[event_name[:2]], (
                name,
                event_name,
            )
            (folder / f"{event_name}.json").write_text(
                json.dumps(record, indent=2) + "\n", encoding="utf-8"
            )
    key = env()["FB_API_KEY"]
    status, survey = call("GET", f"/api/v1/management/surveys/{state['survey_id']}", key=key)
    assert status == 200, survey
    (out / "survey_definition.json").write_text(
        json.dumps(survey["data"], indent=2) + "\n", encoding="utf-8"
    )
    (out / "webhook_secret.txt").write_text(state["webhook_secret"] + "\n", encoding="utf-8")
    print("exported to", out)


COMMANDS = {"setup": setup, "send": send, "export": export}

if __name__ == "__main__":
    COMMANDS[sys.argv[1] if len(sys.argv) > 1 else "setup"]()
