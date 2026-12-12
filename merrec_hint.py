"""Local, opt-in category hint using a model trained from Mercari US MerRec."""
from collections import Counter
from functools import lru_cache
from hashlib import blake2s
import json
import logging
import math
import os
from pathlib import Path
import re
import unicodedata

BINS = 8192
VERSION = 2
SIGNAL = re.compile(
    r"\b(?:nintendo|switch|playstation|xbox|game[ -]?boy|wii|snes|sega|steam deck|ps[2-5])\b"
)
EXCLUDED = re.compile(
    r"\b(?:cases?|covers?|skins?|pouches?|stands?|holders?|straps?|cables?|cords?|"
    r"adapt[eo]rs?|chargers?|controllers?|replacement|spare|parts?|guides?|"
    r"headsets?|headphones?|earbuds?|dock(?:ing)?|protectors?)\b"
)


def normalize(title):
    return unicodedata.normalize("NFKC", title).casefold().strip()


def eligible_title(title):
    title = " ".join(normalize(title).split())
    return title.isascii() and bool(SIGNAL.search(title)) and not EXCLUDED.search(title)


def features(title):
    text = " " + " ".join(re.findall(r"[a-z0-9]+", normalize(title))) + " "
    counts = Counter(
        int.from_bytes(blake2s(text[i:i+n].encode("ascii"), digest_size=2).digest(), "little") % BINS
        for n in (2, 3, 4) for i in range(len(text) - n + 1)
    )
    norm = math.sqrt(sum(value * value for value in counts.values())) or 1
    return {key: value / norm for key, value in counts.items()}


@lru_cache(maxsize=1)
def load_hint_model(path):
    try:
        with Path(path).open(encoding="utf-8") as file:
            data = json.load(file)
        weights, intercept, threshold = data["weights"], data["intercept"], data["threshold"]
        if (data["version"] != VERSION or len(weights) != BINS
                or not all(math.isfinite(x) for x in [*weights, intercept, threshold])):
            raise ValueError("unsupported model")
        return weights, intercept, threshold
    except (OSError, KeyError, ValueError, TypeError):
        logging.getLogger(__name__).warning("MerRec category hint disabled because the local model could not be loaded")
        return None


def category_hint(title):
    path = os.environ.get("WAN_MERREC_HINT_MODEL")
    if not path or not eligible_title(title):
        return None
    model = load_hint_model(path)
    if model is None:
        return None
    weights, intercept, threshold = model
    score = intercept + sum(weights[key] * value for key, value in features(title).items())
    return "hobby" if score >= threshold else None
