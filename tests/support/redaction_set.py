"""A labelled set of synthetic comments with French and English names, emails and phone numbers.

Every comment lists the exact strings that were put into it, so a test can check that none of them
survives redaction. The names, domains and numbers are made up; the phone numbers are in the formats
people really type (spaces, dots, slashes, international prefix, no separator).
"""

import random
import unicodedata
from dataclasses import dataclass

FR_NAMES = [
    "Camille Lefèvre",
    "Jean Dupont",
    "Sophie Martin",
    "Mathieu Lambert",
    "Élodie Bernard",
    "Hugo Moreau",
    "Nadia Benali",
    "Pierre Janssens",
    "Julien Peeters",
    "Claire Dubois",
]
EN_NAMES = [
    "John Smith",
    "Emily Clark",
    "Michael Brown",
    "Sarah Johnson",
    "David Wilson",
    "Olivia Taylor",
    "James Walker",
    "Hannah Roberts",
]
DOMAINS = ["gmail.com", "outlook.fr", "orange.fr", "proximus.be", "example.com", "free.fr"]
PHONES = [
    "06 12 34 56 78",
    "+33 6 12 34 56 78",
    "07.98.76.54.32",
    "0612345678",
    "+32 470 12 34 56",
    "0471/23.45.67",
    "02 123 45 67",
    "+44 7700 900123",
    "+1 415-555-0132",
]
FR_TEMPLATES = {
    "name": [
        "Bon goût, un peu fort. Je m'appelle {name}.",
        "Très agréable en bouche, rien à redire. {name}",
        "Merci pour l'étude, cordialement, {name}.",
        "L'arrière-goût est trop présent pour moi. Signé {name}",
    ],
    "email": [
        "Plutôt lisse. Écrivez-moi à {email} pour la suite.",
        "Arôme correct. Mon mail : {email}",
    ],
    "phone": [
        "Je préfère l'ancien, appelez-moi au {phone}.",
        "Trop de goût de brûlé, mon numéro est le {phone}.",
    ],
    "both": [
        "Bon produit. Contact : {name}, {email}, {phone}.",
        "Je suis {name}, joignable au {phone} ou par mail {email}.",
    ],
    "none": [
        "Le goût est trop fort mais l'arôme est agréable.",
        "Je trouve la fumée un peu âcre, sinon rien à signaler.",
        "Très lisse, je rachèterais sans hésiter.",
    ],
}
EN_TEMPLATES = {
    "name": [
        "Smooth and mild. My name is {name}.",
        "Nice aroma, a bit harsh at the end. Thanks, {name}",
        "Good test overall. Regards, {name}.",
    ],
    "email": [
        "Pleasant taste. You can email me at {email} for follow-ups.",
        "Slightly bitter, reach me at {email}",
    ],
    "phone": [
        "Too strong for me, call me on {phone}.",
        "Would buy again. My number is {phone}.",
    ],
    "both": [
        "Good product. Contact {name}, {email}, {phone}.",
        "This is {name}, phone {phone}, mail {email}.",
    ],
    "none": [
        "The taste is a bit strong but the aroma is pleasant.",
        "Smoother than my usual brand, no complaints.",
        "Harsh aftertaste, otherwise fine.",
    ],
}
KINDS = ("name", "email", "phone", "both", "none")


@dataclass(frozen=True)
class Comment:
    text: str
    language: str
    secrets: tuple[str, ...]  # the strings that must be gone after redaction


def _ascii(value: str) -> str:
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()


def make_comments(count: int = 100, seed: int = 5) -> list[Comment]:
    rng = random.Random(seed)  # noqa: S311 (test data, not a secret)
    comments: list[Comment] = []
    for index in range(count):
        language = "fr" if index % 2 == 0 else "en"
        templates = FR_TEMPLATES if language == "fr" else EN_TEMPLATES
        names = FR_NAMES if language == "fr" else EN_NAMES
        kind = KINDS[index % len(KINDS)]
        name = rng.choice(names)
        first, last = (_ascii(part) for part in name.split(" ", 1))
        values = {
            "name": name,
            "email": f"{first}.{last.replace(' ', '')}@{rng.choice(DOMAINS)}",
            "phone": rng.choice(PHONES),
        }
        text = rng.choice(templates[kind]).format(**values)
        comments.append(Comment(text, language, tuple(v for v in values.values() if v in text)))
    return comments
