"""Build the webhook events of one respondent, shaped exactly like the recorded Formbricks 6.2.3
deliveries (tests/contract/fixtures/formbricks/): same keys, same compact JSON, same event sequence.

A normal response sends four events: responseCreated (consent + hidden fields), responseUpdated
(screener), responseUpdated with finished=true, responseFinished. Answers are cumulative
at every step.
"""

import hashlib
import json
import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from generator import scales
from generator.sampling import SOURCE_INSTANCE, SURVEY_KEY, Respondent

ARRIVAL_GAP_SECONDS = 7
TIMEZONE = ZoneInfo("Europe/Paris")


@dataclass(frozen=True)
class Event:
    event_type: str
    response_id: str
    webhook_id: str
    body: str  # the exact text that will be signed and sent


def _iso(moment: datetime) -> str:
    return (
        moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
    )


def _derived_id(*parts: str) -> str:
    """Stable cuid-like id (a letter then 24 lowercase alphanumerics) for survey and webhook ids."""
    return "c" + hashlib.sha256(":".join(parts).encode()).hexdigest()[:24]


class PayloadBuilder:
    def __init__(
        self, seed: int, start: datetime, *, gap_seconds: float = ARRIVAL_GAP_SECONDS
    ) -> None:
        self._rng = random.Random(f"{seed}:payload-ids")  # noqa: S311 (simulation, not security)
        self._start = start
        self._gap = gap_seconds
        self.survey_id = _derived_id("survey", SURVEY_KEY)
        self.webhook_registration_id = _derived_id("webhook", SOURCE_INSTANCE)

    def _new_id(self) -> str:
        return "c" + "".join(self._rng.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=24))

    def _webhook_id(self) -> str:
        return hashlib.sha256(self._rng.randbytes(32)).hexdigest()

    def _steps(self, person: Respondent, on: date) -> list[tuple[dict[str, Any], bool]]:
        """Cumulative `data` after each step, and whether the response is finished then."""
        lang = person.language
        hidden: dict[str, Any] = {
            "panelist_id": person.panelist_id,
            "panel_source": person.panel_source,
            "sample_cell": person.sample_cell,
            "product_code": person.product_code,
            "postcode": person.postcode,
        }
        if person.honeypot:
            hidden["website"] = person.honeypot  # the hidden honeypot field (bots fill it)
        first = dict(hidden)
        if person.consent is not None:
            first["consent"] = person.consent
        if person.defect == "screener_incomplete":
            return [(first, False)]
        if person.defect == "no_consent":
            return [(first, False), (dict(first), True)]

        if person.age_band is None or person.smoker_type is None:
            raise ValueError("a respondent past the consent step must have a screener answer")
        second = {
            **first,
            "age_band": person.age_band.label(lang),
            "smoker_type": person.smoker_type.label(lang),
        }
        if not person.qualified:
            return [(first, False), (second, False), (dict(second), True)]
        if not person.finished:  # a respondent who left after the screener
            return [(first, False), (second, False)]
        if not (person.liking and person.jar and person.purchase_intent):
            raise ValueError("a qualified respondent must have product answers")
        third = {
            **second,
            "overall_liking": person.liking.label(lang),
            "jar_strength": person.jar.label(lang),
            "purchase_intent": person.purchase_intent.label(lang),
        }
        if person.comment:
            third["comment"] = person.comment
        for key, option in (person.attributes or {}).items():
            third[scales.attribute_field_id(key, on)] = option.label(lang)
        if person.aftertaste_jar is not None:
            third["jar_aftertaste"] = person.aftertaste_jar.label(lang)
        return [(first, False), (second, False), (third, True)]

    def events(self, person: Respondent) -> list[Event]:
        response_id = self._new_id()
        created = self._start + timedelta(seconds=person.index * self._gap)
        on = created.astimezone(TIMEZONE).date()
        if on < scales.AFTERTASTE_JAR_ADDED_ON:
            person.aftertaste_jar = None  # not asked yet
        steps = self._steps(person, on)
        moment = created
        events: list[Event] = []
        for number, (data, finished) in enumerate(steps):
            if number:
                # quality mode fixes the pace of a speeder or a bot; otherwise the default draw
                gap = person.gaps[number - 1] if person.gaps else self._rng.randint(20, 90)
                moment += timedelta(seconds=gap)
            events.append(
                self._event(
                    "responseCreated" if number == 0 else "responseUpdated",
                    person,
                    response_id,
                    created,
                    moment,
                    data,
                    finished,
                )
            )
        if steps[-1][1]:  # finishing a response fires responseFinished right after the last update
            moment += timedelta(milliseconds=15)
            events.append(
                self._event(
                    "responseFinished", person, response_id, created, moment, steps[-1][0], True
                )
            )
        person.duration_seconds = (moment - created).total_seconds()
        return events

    def _event(
        self,
        event_type: str,
        person: Respondent,
        response_id: str,
        created: datetime,
        updated: datetime,
        data: dict[str, Any],
        finished: bool,
    ) -> Event:
        body = {
            "webhookId": self.webhook_registration_id,
            "event": event_type,
            "data": {
                "id": response_id,
                "createdAt": _iso(created),
                "updatedAt": _iso(updated),
                "surveyId": self.survey_id,
                "displayId": None,
                "contact": None,
                "contactAttributes": None,
                "finished": finished,
                "endingId": None,
                "data": data,
                "variables": {},
                "ttc": {"_total": 0} if finished else {},
                "tags": [],
                "meta": {"userAgent": {"device": person.device}},
                "singleUseId": None,
                "language": person.language,
                "outcome": None,
                "dataByQuestionCode": {
                    f"q{n}": data.get(element_id)
                    for n, element_id in enumerate(scales.ELEMENT_IDS, start=1)
                },
                "survey": {
                    "title": SURVEY_KEY,
                    "type": "link",
                    "status": "inProgress",
                    "createdAt": _iso(self._start),
                    "updatedAt": _iso(self._start),
                },
            },
        }
        text = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        return Event(event_type, response_id, self._webhook_id(), text)


def truth_record(person: Respondent, events: list[Event], survey_id: str) -> dict[str, Any]:
    """The oracle line for one response: what the pipeline must end up with."""
    return {
        "survey_key": SURVEY_KEY,
        "source_system": "formbricks",
        "source_instance": SOURCE_INSTANCE,
        "source_survey_id": survey_id,
        "source_response_id": events[0].response_id,
        "event_ids": [e.webhook_id for e in events],
        "event_types": [e.event_type for e in events],
        "panelist_id": person.panelist_id,
        "panel_source": person.panel_source,
        "country": person.country,
        "language": person.language,
        "sample_cell": person.sample_cell,
        "product_code": person.product_code,
        "postcode": person.postcode,
        "region": person.region,
        "age_band": person.age_band.label("en") if person.age_band else None,
        "smoker_type": person.smoker_type.label("en") if person.smoker_type else None,
        "qualified": person.qualified,
        "liking": person.liking.value if person.liking else None,
        "jar": person.jar.value if person.jar else None,
        "purchase_intent": person.purchase_intent.value if person.purchase_intent else None,
        "has_comment": person.comment is not None,
        "defect": person.defect,
        "expected_outcome": person.expected_outcome,
        "attributes": {k: o.value for k, o in (person.attributes or {}).items()},
        "aftertaste_jar": person.aftertaste_jar.value if person.aftertaste_jar else None,
        "quality_defect": person.quality_defect,
        "finished": steps_finished(events),
        "duration_seconds": round(person.duration_seconds, 3),
        "created_at": _created_at(events[0]),
        "expected_flags": [],  # filled by generator.quality.add_expected_flags
    }


def steps_finished(events: list[Event]) -> bool:
    return events[-1].event_type == "responseFinished"


def _created_at(event: Event) -> str:
    created: str = json.loads(event.body)["data"]["createdAt"]
    return created
