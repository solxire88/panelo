"""Answer options of `cig_product_test_q1`, in English and French.

Formbricks stores the LABEL TEXT of the chosen option in the response, in the respondent's language
(recorded fixtures: `"overall_liking": "Like moderately"`). Each option carries that text in both
languages plus the numeric value the pipeline must recover from it (meta.scale_label_map).
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Option:
    value: int
    en: str
    fr: str

    def label(self, language: str) -> str:
        return self.fr if language == "fr" else self.en


AGE_BANDS = (
    Option(0, "Under 18", "Moins de 18 ans"),
    Option(1, "18-24", "18-24 ans"),
    Option(2, "25-34", "25-34 ans"),
    Option(3, "35-44", "35-44 ans"),
    Option(4, "45-54", "45-54 ans"),
    Option(5, "55 or older", "55 ans ou plus"),
)
UNDERAGE = AGE_BANDS[0]

# value 1 = daily, 2 = occasional (both qualify for the study); 3 = former, 4 = never (screened out)
SMOKER_TYPES = (
    Option(1, "I smoke every day", "Je fume tous les jours"),
    Option(2, "I smoke occasionally", "Je fume occasionnellement"),
    Option(3, "I used to smoke", "J'ai fumé auparavant"),
    Option(4, "I have never smoked", "Je n'ai jamais fumé"),
)
QUALIFYING_SMOKER_VALUES = frozenset({1, 2})

# 9-point hedonic scale; value 9 is the best.
LIKING = (
    Option(9, "Like extremely", "J'aime extrêmement"),
    Option(8, "Like very much", "J'aime beaucoup"),
    Option(7, "Like moderately", "J'aime modérément"),
    Option(6, "Like slightly", "J'aime légèrement"),
    Option(5, "Neither like nor dislike", "Ni j'aime ni je n'aime pas"),
    Option(4, "Dislike slightly", "Je n'aime pas légèrement"),
    Option(3, "Dislike moderately", "Je n'aime pas modérément"),
    Option(2, "Dislike very much", "Je n'aime pas beaucoup"),
    Option(1, "Dislike extremely", "Je n'aime pas du tout"),
)

# Just-about-right: 3 is "just about right", 1 and 2 too weak, 4 and 5 too strong.
JAR = (
    Option(1, "Much too weak", "Beaucoup trop faible"),
    Option(2, "Somewhat too weak", "Un peu trop faible"),
    Option(3, "Just about right", "Juste comme il faut"),
    Option(4, "Somewhat too strong", "Un peu trop fort"),
    Option(5, "Much too strong", "Beaucoup trop fort"),
)

# Purchase intent, 5 is "definitely would buy"; the top-2-box is values 4 and 5.
PURCHASE_INTENT = (
    Option(5, "Definitely would buy", "Je l'achèterais certainement"),
    Option(4, "Probably would buy", "Je l'achèterais probablement"),
    Option(3, "Might or might not buy", "Je l'achèterais peut-être"),
    Option(2, "Probably would not buy", "Je ne l'achèterais probablement pas"),
    Option(1, "Definitely would not buy", "Je ne l'achèterais certainement pas"),
)

COMMENTS: dict[str, dict[str, tuple[str, ...]]] = {
    "positive": {
        "en": (
            "Smooth and pleasant, I would try it again.",
            "Good taste, easy to smoke.",
            "Better than what I usually buy.",
        ),
        "fr": (
            "Doux et agréable, je le rachèterais.",
            "Bon goût, facile à fumer.",
            "Meilleur que ce que j'achète d'habitude.",
        ),
    },
    "neutral": {
        "en": ("Nothing special, similar to my usual brand.", "Average, a bit light."),
        "fr": ("Rien de spécial, proche de ma marque habituelle.", "Moyen, un peu léger."),
    },
    "negative": {
        "en": (
            "Too harsh for me.",
            "The aftertaste was unpleasant.",
            "Not for me, far too strong.",
        ),
        "fr": (
            "Trop agressif pour moi.",
            "L'arrière-goût était désagréable.",
            "Pas pour moi, beaucoup trop fort.",
        ),
    },
}

# Element ids of the survey, in order. Position gives Formbricks' auto question codes q1..q7.
ELEMENT_IDS = (
    "consent",
    "age_band",
    "smoker_type",
    "overall_liking",
    "jar_strength",
    "purchase_intent",
    "comment",
)
HIDDEN_FIELD_IDS = ("panelist_id", "panel_source", "sample_cell", "product_code", "postcode")
CONSENT_ACCEPTED = "accepted"
# Not recorded yet: how Formbricks encodes a refused consent. Re-record to confirm (see README).
CONSENT_REFUSED = "dismissed"

# The mid-field changes of the demo study (brief section 6, P3); config/surveys/cig_product_test_q1.yml
# carries the same dates. Both are local (Europe/Paris) dates.
TASTE_RENAMED_ON = date(2026, 2, 1)  # field attr_taste became attr_taste_liking
AFTERTASTE_JAR_ADDED_ON = date(
    2026, 1, 25
)  # a just-about-right question appeared (scenario "rename")


def attribute_field_id(attribute: str, on: date) -> str:
    """The source field that carried an attribute rating on a local date."""
    if attribute == "taste" and on >= TASTE_RENAMED_ON:
        return "attr_taste_liking"
    return f"attr_{attribute}"
