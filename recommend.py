from collections import Counter, defaultdict
import json
from math import exp, log, sqrt
import re

from catalog import ROOT, normalize


def text_features(text):
    words = re.findall(r"[^\W_]+", normalize(text))
    features = Counter(words)
    for word in words:
        for size in (2, 3):
            features.update(word[index:index + size] for index in range(len(word) - size + 1))
    return features


class TextRecommender:
    """Fit category probabilities and corpus weights from labeled product text."""

    def __init__(self, records):
        self.category_counts = Counter()
        self.term_counts = defaultdict(Counter)
        document_frequency = Counter()
        for category, name, description in records:
            features = text_features(f"{name} {description}")
            self.category_counts[category] += 1
            self.term_counts[category].update(features)
            document_frequency.update(features.keys())
        self.idf = {term: log((1 + len(records)) / (1 + count)) + 1
                    for term, count in document_frequency.items()}
        self.denominators = {label: terms.total() + len(self.idf)
                             for label, terms in self.term_counts.items()}

    def vector(self, features):
        return {term: (1 + log(count)) * self.idf[term]
                for term, count in features.items() if term in self.idf}

    def category_probability(self, features, category):
        known = {term: count for term, count in features.items() if term in self.idf}
        length = max(1, sum(known.values()))
        logits = {}
        for label, counts in self.term_counts.items():
            likelihood = sum(count * log((counts[term] + 1) / self.denominators[label])
                             for term, count in known.items())
            logits[label] = log(self.category_counts[label]) + likelihood / length
        largest = max(logits.values())
        return exp(logits[category] - largest) / sum(exp(score - largest) for score in logits.values())

    def score(self, query_vector, category, title, description):
        features = text_features(f"{title} {description}")
        product_vector = self.vector(features)
        dot = sum(weight * product_vector.get(term, 0) for term, weight in query_vector.items())
        norm = sqrt(sum(value ** 2 for value in query_vector.values())
                    * sum(value ** 2 for value in product_vector.values()))
        similarity = dot / norm if norm else 0
        return 0.75 * similarity + 0.25 * self.category_probability(features, category)


def train():
    return TextRecommender(json.loads((ROOT / "training.json").read_text(encoding="utf-8")))
