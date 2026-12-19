"""Build the product vector snapshot from an R11-format auction CSV."""

import argparse
import csv
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine

from app.config import get_database_url, sqlalchemy_database_url
from app.recommend.content import ProductContent, build_product_vectors
from app.recommend.product_vectors import replace_product_vectors


def read_products(path: Path) -> list[ProductContent]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, strict=True)
        required = {"productId", "title", "description", "category", "condition"}
        fields = reader.fieldnames or []
        if missing := required.difference(fields):
            raise ValueError(f"Missing CSV columns: {', '.join(sorted(missing))}")
        if len(fields) != len(set(fields)):
            raise ValueError("Duplicate CSV column names")

        products = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Unexpected column count on CSV line {reader.line_num}")
            try:
                product_id = UUID(row["productId"].strip())
            except ValueError as error:
                raise ValueError(f"Invalid productId on CSV line {reader.line_num}") from error
            category = row["category"]
            category_id = None
            if not category.strip() and (raw_category_id := row.get("categoryId", "").strip()):
                try:
                    category_id = UUID(raw_category_id)
                except ValueError as error:
                    raise ValueError(f"Invalid categoryId on CSV line {reader.line_num}") from error
            products.append(
                ProductContent(
                    product_id=product_id,
                    title=row["title"],
                    description=row["description"],
                    category_name=category,
                    category_id=category_id,
                    condition=row["condition"],
                )
            )
    if not products:
        raise ValueError("The CSV contains no products")
    return products


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auctions-csv", required=True, type=Path)
    args = parser.parse_args()
    try:
        vectors = build_product_vectors(read_products(args.auctions_csv))
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))

    engine = create_engine(sqlalchemy_database_url(get_database_url()))
    try:
        with engine.begin() as connection:
            version = replace_product_vectors(connection, vectors)
    finally:
        engine.dispose()
    print(f"Stored {len(vectors)} product vectors in snapshot {version}")


if __name__ == "__main__":
    main()
