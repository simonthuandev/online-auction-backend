"""Read and replace the current product vector snapshot in ai_db."""

from collections.abc import Mapping
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import JSON, Column, Connection, MetaData, Table, Uuid, select, text

from app.recommend.content import ProductVector

_PRODUCT_VECTORS = Table(
    "ProductVector",
    MetaData(),
    Column("productId", Uuid(), primary_key=True),
    Column("modelVersion", Uuid(), nullable=False),
    Column("weights", JSON(), nullable=False),
)


def replace_product_vectors(connection: Connection, vectors: Mapping[UUID, ProductVector]) -> UUID:
    """Replace the snapshot inside the caller's transaction."""
    version = uuid4()
    if connection.dialect.name == "postgresql":
        # Serialize rebuilds while allowing concurrent SELECTs of the previous snapshot.
        connection.execute(text('LOCK TABLE "ProductVector" IN SHARE ROW EXCLUSIVE MODE'))
    connection.execute(_PRODUCT_VECTORS.delete())
    if vectors:
        connection.execute(
            _PRODUCT_VECTORS.insert(),
            [
                {"productId": product_id, "modelVersion": version, "weights": weights}
                for product_id, weights in vectors.items()
            ],
        )
    return version


def load_product_vectors(connection: Connection) -> dict[UUID, ProductVector]:
    rows = connection.execute(
        select(_PRODUCT_VECTORS.c.productId, _PRODUCT_VECTORS.c.weights)
    ).tuples()
    return {product_id: cast(ProductVector, weights) for product_id, weights in rows}
