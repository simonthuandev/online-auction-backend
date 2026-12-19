"""TF-IDF product vectors and exact cosine ranking for auction candidates."""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

type ProductVector = dict[str, float]

_WORDS = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class ProductContent:
    product_id: UUID
    title: str | None = None
    description: str | None = None
    category_name: str | None = None
    category_id: UUID | None = None
    condition: str | None = None


@dataclass(frozen=True)
class AuctionContent:
    auction_id: UUID
    product_id: UUID


@dataclass(frozen=True)
class SimilarAuction:
    auction_id: UUID
    score: float


def _normalize(value: str | None) -> str:
    return " ".join(unicodedata.normalize("NFC", value or "").casefold().split())


def _terms(product: ProductContent) -> Counter[str]:
    terms = Counter(_WORDS.findall(_normalize(product.title)))
    terms.update(_WORDS.findall(_normalize(product.description)))
    category = _normalize(product.category_name)
    if category:
        terms[f"category:{category}"] += 1
    elif product.category_id is not None:
        terms[f"category_id:{product.category_id}"] += 1
    condition = _normalize(product.condition)
    if condition:
        terms[f"condition:{condition}"] += 1
    return terms


def build_product_vectors(products: Iterable[ProductContent]) -> dict[UUID, ProductVector]:
    """Fit one vocabulary and IDF distribution for the entire product snapshot."""
    documents: dict[UUID, Counter[str]] = {}
    for product in products:
        terms = _terms(product)
        previous = documents.setdefault(product.product_id, terms)
        if previous != terms:
            raise ValueError(f"Conflicting content for product {product.product_id}")

    frequencies: Counter[str] = Counter()
    for terms in documents.values():
        frequencies.update(terms.keys())
    idf = {
        term: math.log((1 + len(documents)) / (1 + frequency)) + 1
        for term, frequency in frequencies.items()
    }

    vectors: dict[UUID, ProductVector] = {}
    for product_id, terms in documents.items():
        weights = {term: terms[term] * idf[term] for term in sorted(terms)}
        norm = math.sqrt(math.fsum(weight * weight for weight in weights.values()))
        vectors[product_id] = (
            {term: weight / norm for term, weight in weights.items()} if norm else {}
        )
    return vectors


def rank_similar_auctions(
    source: AuctionContent,
    candidates: Iterable[AuctionContent],
    vectors: Mapping[UUID, ProductVector],
    *,
    limit: int,
) -> list[SimilarAuction]:
    """Rank caller-selected candidates using L2-normalized product vectors."""
    if limit < 0:
        raise ValueError("limit must be nonnegative")
    source_vector = vectors.get(source.product_id)
    if not source_vector or limit == 0:
        return []

    matches: dict[UUID, SimilarAuction] = {}
    for candidate in candidates:
        if candidate.auction_id == source.auction_id or candidate.auction_id in matches:
            continue
        vector = vectors.get(candidate.product_id)
        if not vector:
            continue
        smaller, larger = sorted((source_vector, vector), key=len)
        score = math.fsum(weight * larger.get(term, 0.0) for term, weight in smaller.items())
        if score > 0:
            matches[candidate.auction_id] = SimilarAuction(candidate.auction_id, min(score, 1.0))
    return sorted(matches.values(), key=lambda result: (-result.score, result.auction_id))[:limit]
