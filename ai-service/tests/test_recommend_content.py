import csv
import os
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text

from app.config import sqlalchemy_database_url, validate_ai_database_url
from app.migrate import upgrade
from app.recommend.content import (
    AuctionContent,
    ProductContent,
    build_product_vectors,
    rank_similar_auctions,
)
from app.recommend.product_vectors import load_product_vectors, replace_product_vectors
from app.recommend.rebuild_vectors import read_products
from app.simulate.recommendation import SimulationConfig, generate_dataset


@pytest.mark.parametrize("suffix", ["", ",NEW,EXTRA"])
def test_csv_rejects_rows_with_the_wrong_column_count(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "auctions.csv"
    row = f"{UUID(int=1)},camera,,electronics{suffix}"
    path.write_text(f"productId,title,description,category,condition\n{row}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Unexpected column count on CSV line 2"):
        read_products(path)


def test_csv_uses_category_id_when_category_name_is_blank(tmp_path: Path) -> None:
    path = tmp_path / "auctions.csv"
    product_id, category_id = UUID(int=1), UUID(int=2)
    path.write_text(
        f"productId,title,description,category,condition,categoryId\n{product_id},,,,,{category_id}\n",
        encoding="utf-8-sig",
    )

    assert build_product_vectors(read_products(path)) == {
        product_id: {f"category_id:{category_id}": 1.0}
    }


def test_content_terms_and_idf() -> None:
    first, second, empty, category = (UUID(int=i) for i in range(1, 5))
    product = ProductContent(first, "  MÁY ", "a\u0309nh máy", condition="LIKE_NEW")
    vectors = build_product_vectors(
        [
            product,
            product,
            ProductContent(second, "máy", category_id=category, condition="LIKE_NEW"),
            ProductContent(empty, " ", "\n"),
        ]
    )

    assert set(vectors[first]) == {"máy", "ảnh", "condition:like_new"}
    assert vectors[first]["ảnh"] > vectors[first]["condition:like_new"]
    assert vectors[first]["máy"] > vectors[first]["ảnh"]
    assert vectors[second][f"category_id:{category}"] > 0
    assert vectors[empty] == {}
    assert (
        vectors[first]
        == build_product_vectors(
            [product, ProductContent(second, "máy", condition="LIKE_NEW"), ProductContent(empty)]
        )[first]
    )


def test_rank_excludes_source_and_handles_ties_and_missing_content() -> None:
    product, other, empty, unknown = (UUID(int=i) for i in range(1, 5))
    vectors = build_product_vectors(
        [
            ProductContent(product, "máy ảnh"),
            ProductContent(other, "máy quay"),
            ProductContent(empty),
        ]
    )
    source = AuctionContent(UUID(int=11), product)
    first = AuctionContent(UUID(int=12), product)
    second = AuctionContent(UUID(int=13), product)
    partial = AuctionContent(UUID(int=14), other)
    empty_auction = AuctionContent(UUID(int=15), empty)
    candidates = [
        source,
        partial,
        second,
        empty_auction,
        first,
        first,
        AuctionContent(UUID(int=16), unknown),
    ]

    results = rank_similar_auctions(source, candidates, vectors, limit=3)
    assert [result.auction_id for result in results] == [
        first.auction_id,
        second.auction_id,
        partial.auction_id,
    ]
    assert results[0].score == pytest.approx(1.0)
    assert 0 < results[-1].score < results[0].score
    assert rank_similar_auctions(source, candidates, vectors, limit=1) == results[:1]
    assert rank_similar_auctions(empty_auction, candidates, vectors, limit=3) == []


@pytest.mark.parametrize(
    "backend", ["sqlite", pytest.param("postgresql", marks=pytest.mark.integration)]
)
def test_r11_snapshot_rebuild_and_rank(tmp_path: Path, backend: str) -> None:
    if backend == "postgresql":
        configured_url = os.getenv("AI_TEST_DATABASE_URL")
        if not configured_url:
            pytest.skip("set AI_TEST_DATABASE_URL to a dedicated empty ai_db database")
        database_url = sqlalchemy_database_url(validate_ai_database_url(configured_url))
    else:
        database_url = f"sqlite:///{(tmp_path / 'r12.sqlite').as_posix()}"

    generate_dataset(SimulationConfig(days=7, users=10, auctions_per_day=6), tmp_path)
    csv_path = tmp_path / "auctions.csv"
    vectors = build_product_vectors(read_products(csv_path))
    with csv_path.open(encoding="utf-8", newline="") as file:
        categories = {
            AuctionContent(UUID(row["auctionId"]), UUID(row["productId"])): row["category"]
            for row in csv.DictReader(file)
        }
    source = next(iter(categories))
    upgrade(database_url)
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            if load_product_vectors(connection):
                pytest.skip("snapshot replacement test requires an empty ProductVector table")
        try:
            with engine.begin() as connection:
                replace_product_vectors(connection, vectors)
            with engine.begin() as connection:
                version = replace_product_vectors(connection, vectors)
            with pytest.raises(RuntimeError, match="abort rebuild"), engine.begin() as connection:
                replace_product_vectors(connection, {source.product_id: {}})
                raise RuntimeError("abort rebuild")

            with engine.connect() as connection:
                stored_vectors = load_product_vectors(connection)
                versions = (
                    connection.execute(text('SELECT DISTINCT "modelVersion" FROM "ProductVector"'))
                    .scalars()
                    .all()
                )
            assert stored_vectors == vectors
            assert [UUID(str(value)) for value in versions] == [version]
            matches = rank_similar_auctions(source, categories, stored_vectors, limit=3)
            same_category_ids = {
                auction.auction_id
                for auction, category in categories.items()
                if category == categories[source] and auction != source
            }
            assert len(matches) == 3
            assert {item.auction_id for item in matches} <= same_category_ids
        finally:
            with engine.begin() as connection:
                for product_id in vectors:
                    connection.execute(
                        text('DELETE FROM "ProductVector" WHERE "productId" = :id'),
                        {"id": product_id if backend == "postgresql" else product_id.hex},
                    )
    finally:
        engine.dispose()
