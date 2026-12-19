"""Generate reproducible auction interactions for offline recommendation experiments."""

import argparse
import csv
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random
from typing import Literal, TypedDict
from uuid import NAMESPACE_URL, uuid5

EventType = Literal["view", "watch", "bid", "won"]
DEFAULT_START = datetime(2026, 1, 1, tzinfo=UTC)
INTERACTION_FIELDS = ("eventId", "userId", "auctionId", "type", "occurredAt")
AUCTION_FIELDS = (
    "auctionId",
    "productId",
    "sellerId",
    "title",
    "description",
    "category",
    "condition",
    "startingPrice",
    "bidIncrement",
    "currency",
    "publishedAt",
    "startTime",
    "endTime",
)


@dataclass(frozen=True)
class Persona:
    category: str
    product: str
    min_price: int
    max_budget: int


PERSONAS = (
    Persona("Điện tử", "Máy ảnh", 300_000, 1_500_000),
    Persona("Sách", "Sách minh họa", 30_000, 250_000),
    Persona("Thể thao", "Vợt cầu lông", 120_000, 650_000),
)


@dataclass(frozen=True)
class SimulationConfig:
    seed: int = 42
    days: int = 28
    users: int = 60
    auctions_per_day: int = 12
    noise_rate: float = 0.15
    start_at: datetime = DEFAULT_START

    def __post_init__(self) -> None:
        if self.start_at.utcoffset() is None or self.start_at.astimezone(UTC).microsecond:
            raise ValueError("start_at must include a UTC offset and use whole seconds")
        if self.days < 7 or self.users < 10 or self.auctions_per_day < len(PERSONAS):
            raise ValueError("use at least 7 days, 10 users, and 3 auctions per day")
        if math.isnan(self.noise_rate) or not 0.0 <= self.noise_rate <= 1.0:
            raise ValueError("noise_rate must be between 0 and 1")


@dataclass(frozen=True)
class User:
    id: str
    initial_persona: int
    first_day: int
    switch_day: int | None

    def persona_at(self, day: int) -> Persona:
        switched = self.switch_day is not None and day >= self.switch_day
        return PERSONAS[(self.initial_persona + int(switched)) % len(PERSONAS)]


class AuctionRow(TypedDict):
    auctionId: str
    productId: str
    sellerId: str
    title: str
    description: str
    category: str
    condition: str
    startingPrice: str
    bidIncrement: str
    currency: str
    publishedAt: str
    startTime: str
    endTime: str


class InteractionRow(TypedDict):
    eventId: str
    userId: str
    auctionId: str
    type: EventType
    occurredAt: str


@dataclass(frozen=True)
class BidIntent:
    user_id: str
    time: datetime
    budget: int


def stable_id(seed: int, kind: str, value: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"online-auction/R11/v1/{seed}/{kind}/{value}"))


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def interaction(
    seed: int, user_id: str, auction_id: str, kind: EventType, time: datetime
) -> InteractionRow:
    return {
        "eventId": stable_id(seed, kind, f"{user_id}/{auction_id}"),
        "userId": user_id,
        "auctionId": auction_id,
        "type": kind,
        "occurredAt": timestamp(time),
    }


def make_auctions(
    config: SimulationConfig, rng: Random, users: list[User], day: int, start: datetime
) -> list[AuctionRow]:
    auctions: list[AuctionRow] = []
    sellers = [user.id for user in users if user.first_day <= day]
    for index in range(config.auctions_per_day):
        persona = PERSONAS[index % len(PERSONAS)]
        condition = rng.choice(("NEW", "LIKE_NEW", "USED"))
        description = f"{persona.product} danh mục {persona.category}, tình trạng {condition}"
        item_key = f"{day}/{index}"
        auctions.append(
            {
                "auctionId": stable_id(config.seed, "auction", item_key),
                "productId": stable_id(config.seed, "product", item_key),
                "sellerId": rng.choice(sellers),
                "title": f"{persona.product} {day + 1}-{index + 1}",
                "description": description,
                "category": persona.category,
                "condition": condition,
                "startingPrice": str(rng.randrange(persona.min_price, persona.max_budget, 5_000)),
                "bidIncrement": "5000",
                "currency": "VND",
                "publishedAt": timestamp(start - timedelta(hours=24)),
                "startTime": timestamp(start),
                "endTime": timestamp(start + timedelta(hours=12)),
            }
        )
    return auctions


def choose_auctions(
    rng: Random, auctions: list[AuctionRow], user: User, persona: Persona, noise_rate: float
) -> list[AuctionRow]:
    preferred = [
        auction
        for auction in auctions
        if auction["sellerId"] != user.id and auction["category"] == persona.category
    ]
    other = [
        auction
        for auction in auctions
        if auction["sellerId"] != user.id and auction["category"] != persona.category
    ]
    selected: list[AuctionRow] = []
    for _ in range(min(2, len(preferred) + len(other))):
        pool = other if rng.random() < noise_rate else preferred
        if not pool:
            pool = other or preferred
        selected.append(pool.pop(rng.randrange(len(pool))))
    return selected


def simulate_day(
    config: SimulationConfig,
    rng: Random,
    users: list[User],
    day: int,
    start: datetime,
    auctions: list[AuctionRow],
) -> list[InteractionRow]:
    events: list[InteractionRow] = []
    intents: dict[str, list[BidIntent]] = defaultdict(list)
    for user in users:
        if day < user.first_day or (day > user.first_day and rng.random() < 0.25):
            continue
        persona = user.persona_at(day)
        for auction in choose_auctions(rng, auctions, user, persona, config.noise_rate):
            auction_id = auction["auctionId"]
            preferred = auction["category"] == persona.category
            viewed_at = start + timedelta(minutes=rng.randrange(-120, 241))
            events.append(interaction(config.seed, user.id, auction_id, "view", viewed_at))
            if rng.random() < (0.65 if preferred else 0.25):
                watched_at = viewed_at + timedelta(minutes=1)
                events.append(interaction(config.seed, user.id, auction_id, "watch", watched_at))
            if rng.random() < (0.65 if preferred else 0.25):
                bid_at = start + timedelta(seconds=rng.randrange(5 * 3600, 11 * 3600))
                budget = rng.randint(persona.min_price, persona.max_budget)
                intents[auction_id].append(BidIntent(user.id, bid_at, budget))

    for auction in auctions:
        auction_id = auction["auctionId"]
        price = int(auction["startingPrice"])
        winner: str | None = None
        for intent in sorted(intents[auction_id], key=lambda bid: (bid.time, bid.user_id)):
            if intent.budget < price:
                continue
            events.append(interaction(config.seed, intent.user_id, auction_id, "bid", intent.time))
            winner = intent.user_id
            price += int(auction["bidIncrement"])
        if winner is not None:
            won_at = start + timedelta(hours=12, seconds=1)
            events.append(interaction(config.seed, winner, auction_id, "won", won_at))
    return events


def write_csv(path: Path, fields: tuple[str, ...], rows: Iterable[Mapping[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def generate_dataset(config: SimulationConfig, output_dir: Path) -> None:
    """Write a synthetic catalog, chronological interaction splits, and the run manifest."""
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise ValueError("output directory must be empty")

    rng = Random(config.seed)
    start_at = config.start_at.astimezone(UTC)
    validation_day = config.days * 7 // 10
    test_day = config.days * 85 // 100
    validation_at = timestamp(start_at + timedelta(days=validation_day))
    test_at = timestamp(start_at + timedelta(days=test_day))
    users = [
        User(
            id=stable_id(config.seed, "user", str(index)),
            initial_persona=(index + config.seed) % len(PERSONAS),
            first_day=test_day if index % 10 == 0 else 0,
            switch_day=config.days // 2 if index % 10 == 5 else None,
        )
        for index in range(config.users)
    ]

    auctions: list[AuctionRow] = []
    events: list[InteractionRow] = []
    for day in range(config.days):
        start = start_at + timedelta(days=day, hours=6)
        day_auctions = make_auctions(config, rng, users, day, start)
        auctions.extend(day_auctions)
        events.extend(simulate_day(config, rng, users, day, start, day_auctions))
    events.sort(key=lambda event: (event["occurredAt"], event["eventId"]))

    write_csv(output_dir / "auctions.csv", AUCTION_FIELDS, auctions)
    splits = {
        "train": [event for event in events if event["occurredAt"] < validation_at],
        "validation": [event for event in events if validation_at <= event["occurredAt"] < test_at],
        "test": [event for event in events if event["occurredAt"] >= test_at],
    }
    for name, rows in splits.items():
        write_csv(output_dir / f"interactions_{name}.csv", INTERACTION_FIELDS, rows)

    cold_start_ids = [user.id for user in users if user.first_day == test_day]
    cold_start_set = set(cold_start_ids)
    test_user_ids = {event["userId"] for event in splits["test"]}
    warm_start_ids = [
        user.id for user in users if user.id in test_user_ids and user.id not in cold_start_set
    ]

    manifest = {
        "schemaVersion": 1,
        "seed": config.seed,
        "startAt": timestamp(start_at),
        "days": config.days,
        "users": config.users,
        "auctionsPerDay": config.auctions_per_day,
        "noiseRate": config.noise_rate,
        "auctionCount": len(auctions),
        "splitStartsAt": {
            "train": timestamp(start_at),
            "validation": validation_at,
            "test": test_at,
        },
        "interactionCounts": {name: len(rows) for name, rows in splits.items()},
        "warmStartUserIds": warm_start_ids,
        "coldStartUserIds": cold_start_ids,
        "personaChanges": [
            {
                "userId": user.id,
                "occurredAt": timestamp(start_at + timedelta(days=user.switch_day)),
                "fromCategory": PERSONAS[user.initial_persona].category,
                "toCategory": user.persona_at(user.switch_day).category,
            }
            for user in users
            if user.switch_day is not None
        ],
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = SimulationConfig()
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=defaults.seed)
    parser.add_argument("--days", type=int, default=defaults.days)
    parser.add_argument("--users", type=int, default=defaults.users)
    parser.add_argument("--auctions-per-day", type=int, default=defaults.auctions_per_day)
    parser.add_argument("--noise-rate", type=float, default=defaults.noise_rate)
    parser.add_argument("--start-at", type=datetime.fromisoformat, default=defaults.start_at)
    args = parser.parse_args()
    try:
        config = SimulationConfig(
            args.seed,
            args.days,
            args.users,
            args.auctions_per_day,
            args.noise_rate,
            args.start_at,
        )
        generate_dataset(config, args.output_dir)
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
