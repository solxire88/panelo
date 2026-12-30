"""Who answers what. Every random choice comes from one seeded `random.Random`, so the same seed
always produces the same respondents.

Study design (fictional): three blind-coded cigarette products tested monadically (each respondent
smokes one) by adult smokers from two panels, in quota cells of smoker type x age group.
"""

import random
from dataclasses import dataclass

from generator import scales
from generator.geo import draw_postcode
from generator.scales import Option

SURVEY_KEY = "cig_product_test_q1"
SOURCE_INSTANCE = "formbricks_main"


@dataclass(frozen=True)
class Product:
    code: str  # blind code shown to respondents, never the brand
    alpha: float  # liking = 1 + 8 * Beta(alpha, beta), so most mass sits on the "like" side
    beta: float
    jar: tuple[float, float, float, float, float]  # P(too weak ... too strong)


PRODUCTS = (
    Product("384", 5.0, 2.2, (0.02, 0.10, 0.62, 0.20, 0.06)),
    Product("517", 4.0, 3.0, (0.05, 0.20, 0.55, 0.15, 0.05)),
    Product("921", 2.5, 3.5, (0.03, 0.07, 0.35, 0.30, 0.25)),
)

# name, country, P(source), P(language = fr)
SOURCES = (
    ("panel_fr_a", "FR", 0.65, 1.0),
    ("panel_be_b", "BE", 0.35, 0.6),
)
ADULT_AGE_WEIGHTS = (0.12, 0.25, 0.25, 0.20, 0.18)  # 18-24, 25-34, 35-44, 45-54, 55+
SMOKER_WEIGHTS_QUALIFYING = (0.70, 0.30)  # daily, occasional
DEVICES = (("desktop", 0.45), ("mobile", 0.50), ("tablet", 0.05))
COMMENT_RATE = 0.35

# Defect rates for --defects screener (brief SC13, SC14)
UNDERAGE_RATE = 0.03
REFUSED_CONSENT_RATE = 0.03
UNANSWERED_CONSENT_RATE = 0.01

# Defect rates for --defects quality (brief SC5): one defect per respondent at most. Each is what the
# quality flag of the same name must find; `expected_flags` in the truth file is computed from the final
# answers and timings by the same rules as the dbt models (generator/quality.py), so it also counts
# chance hits (a normal respondent whose four attribute ratings happen to be equal is a straightliner).
QUALITY_RATES = (
    ("honeypot", 0.02),  # a bot fills the hidden field
    ("bot_speed", 0.015),  # done in 1-4 seconds
    ("speeder", 0.03),  # done in 6-20 seconds (normal: 40-180)
    ("straightliner", 0.03),  # the same rating on every attribute
    ("partial", 0.03),  # leaves after the screener
    ("duplicate_payload", 0.02),  # another panelist's answers, copied, within minutes
    ("duplicate_superseded", 0.02),  # the same panelist completes the study again
)
ATTRIBUTE_KEYS = ("taste", "aftertaste", "smoothness", "aroma")
ATTRIBUTE_NOISE = 1.8  # an attribute rating is the liking plus this much noise
DUPLICATE_PAYLOAD_LOOKBACK = 40  # responses; 40 x 7 s arrival gap stays inside the 10-minute window
DUPLICATE_SUPERSEDED_MIN_GAP = 30  # responses (about 3.5 minutes): the repeat clearly submits later


@dataclass
class Respondent:
    index: int
    panelist_id: str
    panel_source: str
    country: str
    language: str
    device: str
    age_band: Option | None
    smoker_type: Option | None
    sample_cell: str
    product_code: str
    consent: str | None  # "accepted" | "dismissed" | None (unanswered)
    liking: Option | None = None
    jar: Option | None = None
    purchase_intent: Option | None = None
    comment: str | None = None
    defect: str | None = None  # underage | no_consent | screener_incomplete
    qualified: bool = True
    attributes: dict[str, Option] | None = None  # the rating grid (only with --defects quality)
    aftertaste_jar: Option | None = None  # only with --scenario rename, from the date it was added
    honeypot: str | None = None  # what a bot typed into the hidden field
    quality_defect: str | None = None  # one of QUALITY_RATES
    gaps: tuple[float, ...] | None = None  # seconds between the steps; None = the default draw
    finished: bool = True  # False = left before the end
    duration_seconds: float = 0.0  # set when the events are built
    postcode: str = ""  # a personal field the pipeline bands (never analysed as given)
    region: str = ""  # ground truth for the band of the postcode

    @property
    def expected_outcome(self) -> str:
        return {
            "underage": "purged_underage",
            "no_consent": "purged_no_consent",
            "screener_incomplete": "purged_screener_incomplete",
        }.get(self.defect or "", "accepted")


def _age_group(band: Option) -> str:
    return {1: "18_34", 2: "18_34", 3: "35_54", 4: "35_54", 5: "55p"}.get(band.value, "u18")


class Sampler:
    def __init__(
        self,
        seed: int,
        *,
        defects: frozenset[str] = frozenset(),
        screen_out_rate: float = 0.10,
        scenarios: frozenset[str] = frozenset(),
    ) -> None:
        self.rng = random.Random(seed)  # noqa: S311 (simulation, not security)
        self.defects = defects
        self.screen_out_rate = screen_out_rate
        self.scenarios = scenarios
        self.srng = random.Random(f"{seed}:scenario")  # noqa: S311 (its own stream)
        self._cell_product_counts: dict[str, list[int]] = {}
        # a second stream, so quality mode never changes what the base stream draws
        self.qrng = random.Random(f"{seed}:quality")  # noqa: S311 (simulation, not security)
        self.grng = random.Random(f"{seed}:geo")  # noqa: S311 (a third stream: postcodes)
        self._clean: list[Respondent] = []  # finished, defect-free respondents, for the duplicates

    def _pick(self, weights: tuple[float, ...]) -> int:
        return self.rng.choices(range(len(weights)), weights=weights)[0]

    def _assign_product(self, cell: str) -> Product:
        """Balanced rotation: the product tested least so far in this quota cell comes next."""
        counts = self._cell_product_counts.setdefault(cell, [0] * len(PRODUCTS))
        lowest = min(counts)
        product = PRODUCTS[self.rng.choice([i for i, n in enumerate(counts) if n == lowest])]
        counts[PRODUCTS.index(product)] += 1
        return product

    def _liking(self, product: Product) -> Option:
        value = 1 + round(8 * self.rng.betavariate(product.alpha, product.beta))
        return next(o for o in scales.LIKING if o.value == value)

    def _intent(self, liking: int) -> Option:
        score = (liking - 1) / 8 + self.rng.gauss(0, 0.15)
        value = 1 + sum(score >= threshold for threshold in (0.2, 0.4, 0.6, 0.8))
        return next(o for o in scales.PURCHASE_INTENT if o.value == value)

    def _comment(self, language: str, liking: int) -> str | None:
        if self.rng.random() >= COMMENT_RATE:
            return None
        tone = "positive" if liking >= 7 else "neutral" if liking >= 5 else "negative"
        return self.rng.choice(scales.COMMENTS[tone][language])

    def respondent(self, index: int) -> Respondent:
        rng = self.rng
        source, country, _, p_fr = SOURCES[self._pick(tuple(s[2] for s in SOURCES))]
        language = "fr" if rng.random() < p_fr else "en"
        device = rng.choices([d[0] for d in DEVICES], weights=[d[1] for d in DEVICES])[0]
        panelist_id = f"P-{country}-{index + 1:06d}"

        roll = rng.random()
        defect: str | None = None
        if "screener" in self.defects:
            if roll < UNDERAGE_RATE:
                defect = "underage"
            elif roll < UNDERAGE_RATE + REFUSED_CONSENT_RATE:
                defect = "no_consent"
            elif roll < UNDERAGE_RATE + REFUSED_CONSENT_RATE + UNANSWERED_CONSENT_RATE:
                defect = "screener_incomplete"

        age: Option = (
            scales.UNDERAGE
            if defect == "underage"
            else scales.AGE_BANDS[1 + self._pick(ADULT_AGE_WEIGHTS)]
        )
        qualified = rng.random() >= self.screen_out_rate
        if qualified:
            smoker = scales.SMOKER_TYPES[self._pick(SMOKER_WEIGHTS_QUALIFYING)]
        else:
            smoker = scales.SMOKER_TYPES[2 + rng.randrange(2)]
        cell = f"{'daily' if smoker.value == 1 else 'occasional'}_{_age_group(age)}"
        product = self._assign_product(cell)

        consent: str | None = scales.CONSENT_ACCEPTED
        if defect == "no_consent":
            consent = scales.CONSENT_REFUSED
        elif defect == "screener_incomplete":
            consent = None

        person = Respondent(
            index=index,
            panelist_id=panelist_id,
            panel_source=source,
            country=country,
            language=language,
            device=device,
            age_band=age,
            smoker_type=smoker,
            sample_cell=cell,
            product_code=product.code,
            consent=consent,
            defect=defect,
            qualified=qualified,
        )
        person.postcode, person.region = draw_postcode(self.grng, country)
        if defect in ("no_consent", "screener_incomplete"):
            person.age_band = person.smoker_type = None  # they never got to the screener
            person.qualified = False
            return person
        if qualified:
            person.liking = self._liking(product)
            person.purchase_intent = self._intent(person.liking.value)
            jar_value = 1 + self._pick(product.jar)  # draw once, outside the lookup
            person.jar = next(o for o in scales.JAR if o.value == jar_value)
            person.comment = self._comment(language, person.liking.value)
        if "quality" in self.defects:
            self._apply_quality(person)
        if "rename" in self.scenarios and person.liking is not None:
            value = 1 + self.srng.choices(range(5), weights=product.jar)[0]
            person.aftertaste_jar = next(o for o in scales.JAR if o.value == value)
        return person

    # ------------------------------------------------------------------ quality defects (SC5)

    def _rating(self, value: int) -> Option:
        return next(o for o in scales.LIKING if o.value == min(9, max(1, value)))

    def _grid(self, liking: int) -> dict[str, Option]:
        return {
            key: self._rating(round(liking + self.qrng.gauss(0, ATTRIBUTE_NOISE)))
            for key in ATTRIBUTE_KEYS
        }

    def _apply_quality(self, person: Respondent) -> None:
        """Add the attribute grid and maybe one defect to a respondent who passed the screener."""
        if person.defect is not None or not person.qualified or person.liking is None:
            return
        q = self.qrng
        person.attributes = self._grid(person.liking.value)
        roll, kind = q.random(), None
        edge = 0.0
        for name, rate in QUALITY_RATES:
            edge += rate
            if roll < edge:
                kind = name
                break
        pool = self._clean
        if kind == "duplicate_payload":
            recent = [p for p in pool if person.index - p.index <= DUPLICATE_PAYLOAD_LOOKBACK]
            if not recent:
                kind = None
            else:
                self._copy_answers(person, q.choice(recent))
        elif kind == "duplicate_superseded":
            older = [p for p in pool if person.index - p.index >= DUPLICATE_SUPERSEDED_MIN_GAP]
            if not older:
                kind = None
            else:
                first = q.choice(older)  # the same panelist, new answers
                person.panelist_id, person.panel_source = first.panelist_id, first.panel_source
                person.country = first.country
                person.postcode, person.region = first.postcode, first.region
        person.quality_defect = kind
        if kind == "honeypot":
            person.honeypot = q.choice(("http://example.invalid", "n/a", "https://spam.invalid/x"))
        elif kind == "bot_speed":
            person.gaps = (q.uniform(0.5, 2.0), q.uniform(0.5, 2.0))
        elif kind == "speeder":
            person.gaps = (float(q.randint(3, 10)), float(q.randint(3, 10)))
        elif kind == "straightliner":
            value = q.randint(1, 9)
            person.attributes = {key: self._rating(value) for key in ATTRIBUTE_KEYS}
        elif kind == "partial":
            person.finished = False
            person.liking = person.jar = person.purchase_intent = None
            person.attributes = person.comment = None
        else:
            person.gaps = (float(q.randint(25, 90)), float(q.randint(25, 90)))
        if kind is None and person.finished:
            pool.append(person)

    @staticmethod
    def _copy_answers(person: Respondent, source: Respondent) -> None:
        person.language = source.language
        person.age_band, person.smoker_type = source.age_band, source.smoker_type
        person.liking, person.jar = source.liking, source.jar
        person.purchase_intent, person.comment = source.purchase_intent, source.comment
        person.attributes = dict(source.attributes or {})
